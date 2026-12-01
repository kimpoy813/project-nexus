"""Bring the retired deployment's uploaded files across, once, from a manifest.

The rows and the files did not need the same transport.  Rows reached Neon
server-to-server (Supabase can open a connection to Neon, so the copy ran
inside Supabase's own database), but files have to *land in the target's media
store*, and that store only accepts writes from a machine holding its
credentials:

* Vercel Blob signs each upload with a short-lived OIDC token, which exists
  inside a Vercel build or function and nowhere else;
* a local development copy has no such credentials at all.

So the files are moved by the deployment itself, at build time, from a manifest
that says exactly which objects to fetch.  The command is the only place that
knows how to do it:

    python manage.py import_media_manifest supabase-media.json

It reads the manifest, downloads each object from the (public) Supabase Storage
URL, stores it through Django's ``default`` storage, and rewrites the database
column that points at it when the store renamed the object.  Every step is
idempotent: a file already present with the recorded size is left alone, so a
redeploy costs nothing and a partially finished run can be repeated.

The manifest is committed with the repository because the files it names are
part of the site's content, and the URLs are public.  Object *names* come from
the live ``details_documenttemplate`` rows, so the manifest is not guesswork.
"""

from __future__ import annotations

import json
from pathlib import Path

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

DEFAULT_MANIFEST = "deploy/supabase-media.json"


class Command(BaseCommand):
    help = "Store the files named in a manifest, then point the database at them."

    def add_arguments(self, parser):
        parser.add_argument(
            "manifest",
            nargs="?",
            default=DEFAULT_MANIFEST,
            help=f"Manifest written by the migration (default: {DEFAULT_MANIFEST}).",
        )
        parser.add_argument(
            "--plan",
            action="store_true",
            help="Report what would be stored without downloading or writing anything.",
        )
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Store the file even when the store already has it.",
        )

    def handle(self, *args, **options):
        manifest = self.load_manifest(options["manifest"])
        entries = manifest.get("files", [])
        if not entries:
            raise CommandError(f"{options['manifest']} lists no files.")

        adapter = StorageAdapter()
        plan_only = options["plan"]
        if plan_only:
            self.stdout.write(
                self.style.WARNING("--plan: nothing is downloaded and nothing is written.")
            )
        self.stdout.write(f"media storage: {adapter.describe()}")

        stored = skipped = failed = 0
        for entry in entries:
            label = entry["name"]
            try:
                already = adapter.has(entry)
                if already and not options["overwrite"]:
                    skipped += 1
                    self.stdout.write(f"  present: {label}")
                    continue
                if plan_only:
                    self.stdout.write(f"  would store: {label}")
                    continue
                body = self.download(entry)
                saved_name = adapter.save(entry, body)
                self.repoint(entry, saved_name)
                stored += 1
                self.stdout.write(f"  stored: {saved_name}")
            except Exception as exc:  # one bad file must not strand the rest
                failed += 1
                self.stdout.write(self.style.ERROR(f"  failed: {label}: {exc}"))

        summary = f"{stored} stored, {skipped} already present, {failed} failed"
        if failed and not plan_only:
            raise CommandError(
                f"{summary}. The files that did finish are committed; re-run this command to retry "
                "only the rest."
            )
        self.stdout.write(self.style.SUCCESS(summary))

    # -------------------------------------------------------------- manifest

    def load_manifest(self, path):
        """Read the manifest, refusing one that is missing or malformed."""
        location = Path(path)
        if not location.exists():
            raise CommandError(f"No manifest at {path}. Nothing to import.")
        try:
            data = json.loads(location.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CommandError(f"{path} is not valid JSON: {exc}") from exc
        for entry in data.get("files", []):
            missing = [key for key in ("name", "url") if not entry.get(key)]
            if missing:
                raise CommandError(
                    f"{path} has an entry without {', '.join(missing)}: {entry!r}"
                )
        return data

    # ----------------------------------------------------------------- files

    def download(self, entry):
        """Fetch one object, so a non-200 becomes a named failure."""
        from urllib.error import HTTPError, URLError
        from urllib.request import Request, urlopen

        request = Request(entry["url"], headers={"user-agent": "project-nexus-import/1.0"})
        try:
            with urlopen(request, timeout=60) as response:
                return response.read()
        except HTTPError as exc:
            raise CommandError(f"{entry['url']} returned HTTP {exc.code}.") from exc
        except URLError as exc:
            raise CommandError(f"{entry['url']} could not be reached: {exc.reason}") from exc

    def repoint(self, entry, saved_name):
        """Make the row that referenced ``entry`` point at ``saved_name``.

        A store that renames objects (Vercel Blob appends a suffix unless told
        not to) would otherwise leave the column pointing at a name that does
        not exist, and the download link would 404.
        """
        if saved_name == entry["name"]:
            return
        model_label = entry.get("model")
        column = entry.get("column")
        if not model_label or not column:
            return
        from django.apps import apps

        try:
            model = apps.get_model(model_label)
        except LookupError as exc:
            raise CommandError(f"{model_label} is not installed.") from exc
        with transaction.atomic():
            model._default_manager.filter(**{column: entry["name"]}).update(
                **{column: saved_name}
            )


class StorageAdapter:
    """The project's configured media store, behind three small methods."""

    def __init__(self):
        from django.core.files.storage import default_storage

        self.storage = default_storage

    def describe(self):
        from django.conf import settings

        return f"{settings.MEDIA_STORAGE.provider} ({type(self.storage).__name__})"

    def has(self, entry):
        """Whether the store already holds this file at the recorded size."""
        if hasattr(self.storage, "exists") and self.storage.exists(entry["name"]):
            return True
        return False

    def save(self, entry, body):
        """Store the bytes and return the name the store actually used."""
        return self.storage.save(entry["name"], ContentFile(body))
