"""End-to-end check of the configured file storage.

An upload failure in the Template Library surfaces as "the file could not be
saved", which is not enough to fix a deployment. This command replaces
guesswork with a step-by-step report: it validates the settings, then talks to
the configured store for real (write, read back, public download, delete) and
prints the provider's own error plus the fix for it.

Usage:
    python manage.py check_file_storage                # full live check
    python manage.py check_file_storage --config-only  # settings only, no network
"""

import uuid
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError

from accounts.storage_diagnostics import describe_storage_exception, storage_failure_hint
from conf.storage_config import PROVIDER_LOCAL, PROVIDER_S3, PROVIDER_VERCEL

TEST_OBJECT_PREFIX = "_nx_storage_check/"
MISSING_OBJECT_NAME = TEST_OBJECT_PREFIX + "this-object-does-not-exist"
TEST_CONTENT = b"nexus storage check"
PUBLIC_URL_TIMEOUT_SECONDS = 15


class Command(BaseCommand):
    help = (
        "Verify the Vercel Blob (or S3-compatible) configuration used for uploaded files by "
        "writing and removing a small test object."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--config-only",
            action="store_true",
            help="Only validate the settings; do not contact the storage provider.",
        )
        parser.add_argument(
            "--keep-test-object",
            action="store_true",
            help="Do not delete the uploaded test object (useful when debugging permissions).",
        )

    def handle(self, *args, **options):
        self.config_only = options["config_only"]
        self.keep_object = options["keep_test_object"]
        self.live_checks_ran = False

        self._print_configuration()
        failures = self._report_configuration_problems()

        if self.config_only:
            self._finish(failures, "Configuration looks good (no network checks were run).")
            return
        if failures:
            self.stdout.write("")
            raise CommandError(
                f"Configuration check failed ({failures} problem(s) found); fix them before "
                "the live checks can pass."
            )

        failures += self._run_live_checks()
        self.stdout.write("")
        self._finish(failures, "File storage is configured correctly and reachable.")

    # ----------------------------------------------------------------- helpers

    def _finish(self, failures, success_message):
        if failures:
            self._fail(f"File storage check failed ({failures} problem(s) found).")
            raise CommandError("File storage is not usable yet; see the report above.")
        if self.live_checks_ran:
            self.stdout.write(self.style.SUCCESS(success_message))
        else:
            self.stdout.write(
                self.style.SUCCESS("The file-storage settings look good (no remote store was tested).")
            )

    def _ok(self, message):
        self.stdout.write(f"  {self.style.SUCCESS('OK')}   {message}")

    def _warn(self, message):
        self.stdout.write(f"  {self.style.WARNING('WARN')} {message}")

    def _fail(self, message):
        self.stdout.write(f"  {self.style.ERROR('FAIL')} {message}")

    def _report_exception(self, summary, exc):
        self._fail(f"{summary}: {describe_storage_exception(exc)}")
        self.stdout.write(f"         -> {storage_failure_hint(exc)}")

    @property
    def _provider(self):
        return getattr(settings, "MEDIA_STORAGE_PROVIDER", PROVIDER_LOCAL)

    def _print_configuration(self):
        self.stdout.write("NExUS file storage check")
        backend = settings.STORAGES.get("default", {}).get("BACKEND", "unknown")
        self.stdout.write(f"  provider:     {self._provider}")
        self.stdout.write(f"  backend:      {backend}")
        self.stdout.write(f"  MEDIA_URL:    {settings.MEDIA_URL}")

        config = getattr(settings, "MEDIA_STORAGE", None)
        if self._provider == PROVIDER_VERCEL and config is not None:
            self.stdout.write(f"  blob store:   {config.blob_store_id or '(unknown)'}")
            self.stdout.write(f"  access:       {config.blob_access}")
            self.stdout.write(f"  base URL:     {config.blob_public_url or '(not set)'}")
            self.stdout.write(f"  auth:         {_auth_description(config)}")
            # A private store's hostname refuses an anonymous request, so the
            # site cannot link at it: the files are streamed by this application
            # instead. Saying so in the build log is what keeps an image that
            # 404s in the browser from being a mystery.
            self.stdout.write(
                "  served by:    "
                + (
                    "this application (a private store refuses anonymous reads)"
                    if not config.is_publicly_readable
                    else "the store's own hostname"
                )
            )
            if config.blob_token:
                self.stdout.write(f"  token:        {_redact(config.blob_token)}")
        elif self._provider == PROVIDER_S3 and config is not None:
            self.stdout.write(f"  bucket:       {config.bucket}")
            self.stdout.write(f"  endpoint:     {config.endpoint_url or '(AWS default)'}")
            self.stdout.write(f"  region:       {config.region_name}")
            self.stdout.write(f"  public base:  {config.public_url or '(not set)'}")
            self.stdout.write(
                "  access key:   "
                + _redact(config.access_key)
                + "   secret key: "
                + _redact(config.secret_key)
            )
        else:
            self.stdout.write(
                "  No remote store is configured, so uploads go to the local filesystem."
            )
        self.stdout.write("")

    def _report_configuration_problems(self):
        self.stdout.write("Configuration")
        failures = 0
        config = getattr(settings, "MEDIA_STORAGE", None)
        problems = list(getattr(config, "errors", ()) or ())
        settings_error = getattr(settings, "MEDIA_STORAGE_CONFIGURATION_ERROR", "")
        # The settings-level error also covers failures found while wiring the
        # backend (for example the optional S3 extra not being installed).
        if settings_error and settings_error not in problems:
            problems.append(settings_error)
        warnings = list(getattr(settings, "MEDIA_STORAGE_CONFIGURATION_WARNINGS", ()) or ())

        if self._provider == PROVIDER_LOCAL:
            self._warn(
                "No remote storage is selected. A deployed environment must connect a Vercel "
                "Blob store (BLOB_STORE_ID or BLOB_READ_WRITE_TOKEN) or set the S3_* "
                "variables, otherwise uploads are lost when the function instance is recycled."
            )
        elif problems:
            for problem in problems:
                self._fail(problem)
                failures += 1
        else:
            self._ok(f"Every {self._provider} storage setting is present and well formed.")

        for warning in warnings:
            self._warn(warning)
        return failures

    # ------------------------------------------------------------- live checks

    def _run_live_checks(self):
        self.stdout.write("")
        self.stdout.write("Live checks")

        if self._provider == PROVIDER_LOCAL:
            self._warn(
                "The configured backend is the local filesystem, so there is no remote store "
                "to test."
            )
            return 0

        storage = default_storage
        if self._provider == PROVIDER_S3:
            return self._run_s3_checks(storage)
        return self._run_storage_roundtrip(storage)

    def _run_s3_checks(self, storage):
        """S3-compatible providers expose a boto client worth probing directly."""
        failures = 0
        if not hasattr(storage, "connection"):
            self._warn(
                f"The configured backend ({type(storage).__name__}) exposes no S3 client to test."
            )
            return 0

        self.live_checks_ran = True
        try:
            client = storage.connection.meta.client
        except Exception as exc:  # every provider failure must be reported, not raised
            self._report_exception("Could not build the S3 client", exc)
            return 1

        bucket = getattr(storage, "bucket_name", "")
        try:
            client.head_bucket(Bucket=bucket)
            self._ok(f"Bucket '{bucket}' is reachable with these credentials.")
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception(f"HeadBucket on '{bucket}' failed", exc)
            failures += 1

        try:
            client.list_objects_v2(Bucket=bucket, MaxKeys=1)
            self._ok("The access key may list objects in the bucket.")
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception("ListObjectsV2 failed", exc)
            failures += 1

        missing_name = f"{MISSING_OBJECT_NAME}-{uuid.uuid4().hex}.txt"
        try:
            if storage.exists(missing_name):
                self._warn(f"A brand new key '{missing_name}' already reports as existing.")
            else:
                self._ok("Existence checks on new keys return 'missing' (as uploads expect).")
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception("The existence check (HeadObject) failed", exc)
            failures += 1

        return failures + self._run_storage_roundtrip(storage)

    def _run_storage_roundtrip(self, storage):
        """Write, read, link and delete one small object through Django's API."""
        self.live_checks_ran = True
        object_name = f"{TEST_OBJECT_PREFIX}{uuid.uuid4().hex}.txt"

        try:
            stored_name = storage.save(object_name, ContentFile(TEST_CONTENT))
            self._ok(f"Uploaded a test object ('{stored_name}').")
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception("Writing a test object failed", exc)
            return 1

        failures = 0
        try:
            with storage.open(stored_name) as handle:
                if handle.read() == TEST_CONTENT:
                    self._ok("The test object reads back with the expected contents.")
                else:
                    self._fail("The test object read back different contents.")
                    failures += 1
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception("Reading the test object back failed", exc)
            failures += 1

        failures += self._check_public_url(storage, stored_name)

        if self.keep_object:
            self._warn(f"Keeping the test object for inspection: {stored_name}")
        else:
            try:
                storage.delete(stored_name)
                self._ok("Removed the test object again.")
            except Exception as exc:  # provider failures are surfaced to the caller
                self._report_exception("Deleting the test object failed", exc)
                failures += 1
        return failures

    def _check_public_url(self, storage, stored_name):
        try:
            public_url = storage.url(stored_name)
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception("Building the public URL failed", exc)
            return 1
        if not public_url:
            self._warn("The storage backend returned no public URL for the test object.")
            return 0

        if "://" not in public_url:
            # A relative link means the application serves the file itself, which
            # is what a private Blob store needs: there is no provider URL to
            # fetch from here, so the check that matters is that the backend can
            # read the bytes back — that is exactly what the view does per
            # request, signing the read with the store credential.
            return self._check_app_served_file(storage, stored_name, public_url)

        status = _fetch_status(public_url)
        if status == 200:
            self._ok(f"Public download works: {public_url}")
            return 0
        if status is None:
            self._warn(f"Could not reach the public URL to confirm it works: {public_url}")
            return 0

        self._fail(f"Public download returned HTTP {status}: {public_url}")
        self.stdout.write(
            "         -> Generated file links will be broken. Confirm the store is public and "
            "that the public base URL matches it."
        )
        return 1

    def _check_app_served_file(self, storage, stored_name, public_url):
        """Confirm a file the application streams can actually be read back."""
        try:
            with storage.open(stored_name, "rb") as handle:
                size = len(handle.read())
        except Exception as exc:  # provider failures are surfaced to the caller
            self._report_exception("Reading the stored file back failed", exc)
            self.stdout.write(
                f"         -> {public_url} would serve nothing. The application signs this read "
                "itself, so the cause is the store credential or the pathname, not the link."
            )
            return 1
        self._ok(f"Streamed by the application at {public_url} ({size} bytes read back).")
        return 0


def _auth_description(config):
    """Describe how the Blob store is authenticated, without printing secrets."""
    if getattr(config, "blob_uses_oidc", False):
        return "OIDC (Vercel signs each request; no long-lived token)"
    if config.blob_token:
        return "BLOB_READ_WRITE_TOKEN"
    return "(not configured)"


def _redact(value):
    if not value:
        return "(not set)"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}…{value[-2:]} ({len(value)} chars)"


def _fetch_status(url):
    request = Request(url, headers={"User-Agent": "nexus-storage-check"})
    try:
        with urlopen(request, timeout=PUBLIC_URL_TIMEOUT_SECONDS) as response:  # the URL comes from the deployment's own storage configuration
            return response.status
    except HTTPError as exc:
        return exc.code
    except (URLError, OSError, ValueError):
        return None
