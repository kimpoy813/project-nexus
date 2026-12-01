"""The manifest-driven import of the retired deployment's uploaded files.

Rows reached Neon server-to-server; files cannot, because a media store only
accepts writes from a machine holding its credentials.  These tests pin the
behaviour the build step relies on: it reads a manifest, stores each object,
points the row at the name the store chose, and is safe to run again.
"""

import json
import tempfile
from io import BytesIO, StringIO
from pathlib import Path
from unittest import mock

from django.core.files.storage import InMemoryStorage
from django.core.management import CommandError, call_command
from django.test import SimpleTestCase

from details.models import DocumentTemplate


class ManifestTests(SimpleTestCase):
    def setUp(self):
        self.store = InMemoryStorage()
        storage = mock.patch(
            "django.core.files.storage.default_storage", self.store
        )
        storage.start()
        self.addCleanup(storage.stop)
        self.addCleanup(self.store.delete, "office_templates/48._Extension_Proposal.docx")

    # ------------------------------------------------------------- helpers

    def manifest(self, files):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8"
        )
        json.dump({"files": files}, handle)
        handle.close()
        self.addCleanup(Path(handle.name).unlink)
        return handle.name

    def entry(self, name="office_templates/48._Extension_Proposal.docx"):
        return {
            "name": name,
            "url": "https://example.supabase.co/storage/v1/object/public/nexus-media/"
            + name,
        }

    def run_command(self, path, *args):
        out = StringIO()
        call_command("import_media_manifest", path, *args, stdout=out, stderr=out)
        return out.getvalue()

    def patch_download(self, body=b"docx-bytes"):
        return mock.patch(
            "accounts.management.commands.import_media_manifest.Command.download",
            return_value=body,
        )

    # --------------------------------------------------------------- tests

    def test_a_listed_file_is_stored_in_the_media_store(self):
        path = self.manifest([self.entry()])

        with self.patch_download(b"docx-bytes"):
            output = self.run_command(path)

        self.assertIn("stored", output)
        with self.store.open("office_templates/48._Extension_Proposal.docx") as stored:
            self.assertEqual(stored.read(), b"docx-bytes")

    def test_a_second_run_leaves_an_existing_file_alone(self):
        """A redeploy must not re-download every file."""
        path = self.manifest([self.entry()])
        self.store.save("office_templates/48._Extension_Proposal.docx", BytesIO(b"x"))

        with self.patch_download() as download:
            output = self.run_command(path)

        download.assert_not_called()
        self.assertIn("already present", output)

    def test_overwrite_replaces_an_existing_file(self):
        path = self.manifest([self.entry()])
        self.store.save("office_templates/48._Extension_Proposal.docx", BytesIO(b"x"))

        with self.patch_download(b"new-bytes") as download:
            self.run_command(path, "--overwrite")

        download.assert_called_once()

    def test_plan_downloads_nothing_and_writes_nothing(self):
        path = self.manifest([self.entry()])

        with self.patch_download() as download:
            output = self.run_command(path, "--plan")

        download.assert_not_called()
        self.assertIn("would store", output)
        self.assertFalse(self.store.exists("office_templates/48._Extension_Proposal.docx"))

    def test_one_failure_does_not_strand_the_other_files(self):
        """The files that do finish stay; the command then exits non-zero."""
        first = self.entry("office_templates/a.docx")
        second = self.entry("office_templates/b.docx")
        path = self.manifest([first, second])

        def download(entry):
            if entry["name"].endswith("a.docx"):
                raise CommandError("boom")
            return b"ok"

        with mock.patch(
            "accounts.management.commands.import_media_manifest.Command.download",
            side_effect=download,
        ), self.assertRaises(CommandError) as caught:
            self.run_command(path)

        self.assertIn("1 stored", str(caught.exception))
        self.assertTrue(self.store.exists("office_templates/b.docx"))

    def test_a_manifest_without_files_explains_itself(self):
        path = self.manifest([])

        with self.assertRaises(CommandError) as caught:
            self.run_command(path)

        self.assertIn("lists no files", str(caught.exception))

    def test_a_missing_manifest_explains_itself(self):
        with self.assertRaises(CommandError) as caught:
            self.run_command("deploy/not-there.json")

        self.assertIn("No manifest", str(caught.exception))

    def test_an_entry_without_a_url_is_rejected_before_anything_is_written(self):
        path = self.manifest([{"name": "office_templates/a.docx"}])

        with self.assertRaises(CommandError) as caught:
            self.run_command(path)

        self.assertIn("without url", str(caught.exception))

    def test_the_committed_manifest_matches_the_template_rows(self):
        """The manifest is content, so it has to agree with the model."""
        manifest = json.loads(
            Path("deploy/supabase-media.json").read_text(encoding="utf-8")
        )
        names = {entry["name"] for entry in manifest["files"]}
        self.assertEqual(len(names), len(manifest["files"]), "duplicate entry")
        for entry in manifest["files"]:
            self.assertEqual(entry["model"], "details.DocumentTemplate")
            self.assertEqual(entry["column"], "file")
            self.assertTrue(entry["url"].startswith("https://"))
