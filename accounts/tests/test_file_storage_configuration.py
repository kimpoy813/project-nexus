"""Regression tests for the Vercel Blob / S3 storage configuration checks.

The Template Library can only report "the file could not be uploaded"; these
tests pin down that the deployment settings catch the usual misconfigurations
*before* an upload is attempted, and that the failure message finally names the
provider error.
"""

import importlib
import io
import os
import unittest
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import Profile
from accounts.storage_diagnostics import describe_storage_exception, storage_failure_hint
from conf.blob_storage import VercelBlobError
from conf.storage_config import (
    PROVIDER_LOCAL,
    PROVIDER_S3,
    PROVIDER_VERCEL,
    build_storage_config,
)

from . import factories

BLOB_TOKEN = "vercel_blob_rw_store1234567890_secretvalue"

#: boto3 is an optional extra (only S3 deployments install it), so the tests
#: that exercise the S3 branch are skipped when it is absent.
try:  # pragma: no cover - depends on the installed extras
    import botocore.exceptions  # noqa: F401
    import storages  # noqa: F401

    S3_EXTRA_INSTALLED = True
except ImportError:  # pragma: no cover
    S3_EXTRA_INSTALLED = False

VALID_VERCEL_ENV = {"BLOB_READ_WRITE_TOKEN": BLOB_TOKEN}

VALID_S3_ENV = {
    "MEDIA_STORAGE_BACKEND": "s3",
    "S3_BUCKET": "nexus-media",
    "S3_ACCESS_KEY_ID": "AKIAIOSFODNN7EXAMPLE",
    "S3_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "S3_REGION_NAME": "ap-southeast-1",
    "S3_PUBLIC_URL": "https://nexus-media.s3.ap-southeast-1.amazonaws.com",
}


class StorageConfigTests(SimpleTestCase):
    def build(self, env):
        return build_storage_config(env)

    def assertErrorContains(self, config, fragment):
        self.assertTrue(
            any(fragment in error for error in config.errors),
            f"no error containing {fragment!r} in {config.errors!r}",
        )

    def test_a_blob_token_selects_vercel_blob_automatically(self):
        config = self.build(VALID_VERCEL_ENV)

        self.assertEqual(config.provider, PROVIDER_VERCEL)
        self.assertTrue(config.is_usable)
        self.assertEqual(config.errors, ())
        self.assertEqual(config.blob_store_id, "store1234567890")
        self.assertEqual(
            config.blob_public_url,
            "https://store1234567890.public.blob.vercel-storage.com",
        )
        self.assertEqual(config.public_base_url, config.blob_public_url)

    def test_the_token_is_stripped_of_copied_whitespace_and_quotes(self):
        config = self.build({"BLOB_READ_WRITE_TOKEN": f'  "{BLOB_TOKEN}"\n'})

        self.assertTrue(config.is_usable)
        self.assertEqual(config.blob_token, BLOB_TOKEN)

    def test_a_missing_credential_names_both_variables_and_the_dashboard_path(self):
        config = self.build({"MEDIA_STORAGE_BACKEND": "vercel"})

        self.assertEqual(config.provider, PROVIDER_VERCEL)
        self.assertFalse(config.is_usable)
        self.assertEqual(
            config.missing_env_vars, ("BLOB_READ_WRITE_TOKEN", "BLOB_STORE_ID")
        )
        self.assertErrorContains(config, "Storage -> Blob")

    def test_a_store_id_alone_selects_vercel_blob_with_oidc(self):
        config = self.build({"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox"})

        self.assertEqual(config.provider, PROVIDER_VERCEL)
        self.assertTrue(config.is_usable)
        self.assertTrue(config.blob_uses_oidc)
        self.assertEqual(config.blob_token, "")
        self.assertEqual(config.blob_store_id, "izVIuzwe8eZ1hCox")
        self.assertEqual(
            config.public_base_url,
            "https://izVIuzwe8eZ1hCox.public.blob.vercel-storage.com",
        )

    def test_a_read_write_token_reports_token_authentication(self):
        config = self.build(VALID_VERCEL_ENV)

        self.assertFalse(config.blob_uses_oidc)
        self.assertEqual(config.blob_auth, "token")

    def test_a_placeholder_store_id_is_rejected(self):
        config = self.build({"BLOB_STORE_ID": "store_your-store"})

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "placeholder")

    def test_a_token_wins_when_both_credentials_are_present(self):
        config = self.build({**VALID_VERCEL_ENV, "BLOB_STORE_ID": "store_other123"})

        self.assertTrue(config.is_usable)
        self.assertFalse(config.blob_uses_oidc)
        self.assertEqual(config.blob_store_id, "store1234567890")
        self.assertTrue(any("both set" in warning for warning in config.warnings))

    def test_a_client_token_is_rejected_because_it_cannot_upload(self):
        config = self.build(
            {"BLOB_READ_WRITE_TOKEN": "vercel_blob_client_store123_secret"}
        )

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "client token")

    def test_a_token_with_the_wrong_shape_is_rejected(self):
        config = self.build({"BLOB_READ_WRITE_TOKEN": "not-a-blob-token"})

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "vercel_blob_rw_")

    def test_a_placeholder_token_is_rejected(self):
        config = self.build({"BLOB_READ_WRITE_TOKEN": "vercel_blob_rw_your-store_x"})

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "placeholder")

    def test_a_public_base_url_override_is_normalized_and_checked(self):
        config = self.build(
            {
                **VALID_VERCEL_ENV,
                "BLOB_PUBLIC_BASE_URL": "https://cdn.example.org/blobs/ ",
            }
        )

        self.assertTrue(config.is_usable)
        self.assertEqual(config.blob_public_url, "https://cdn.example.org/blobs")
        self.assertTrue(any("custom domain" in warning for warning in config.warnings))

    def test_a_malformed_public_base_url_falls_back_to_the_store_host(self):
        config = self.build({**VALID_VERCEL_ENV, "BLOB_PUBLIC_BASE_URL": "cdn.example.org"})

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "not a valid URL")

    def test_the_legacy_supabase_flag_only_warns(self):
        config = self.build({**VALID_VERCEL_ENV, "USE_SUPABASE_STORAGE": "True"})

        self.assertTrue(config.is_usable)
        self.assertTrue(any("USE_SUPABASE_STORAGE" in warning for warning in config.warnings))

    def test_no_configuration_at_all_falls_back_to_local_storage(self):
        config = self.build({})

        self.assertEqual(config.provider, PROVIDER_LOCAL)
        self.assertTrue(config.is_usable)
        self.assertFalse(config.is_remote)
        self.assertEqual(config.warnings, ())

    def test_local_storage_on_a_serverless_host_warns_about_the_ephemeral_disk(self):
        config = self.build({"VERCEL": "1"})

        self.assertEqual(config.provider, PROVIDER_LOCAL)
        self.assertTrue(any("/tmp" in warning for warning in config.warnings))

    def test_an_unknown_backend_name_warns_instead_of_crashing(self):
        config = self.build({**VALID_VERCEL_ENV, "MEDIA_STORAGE_BACKEND": "dropbox"})

        self.assertEqual(config.provider, PROVIDER_VERCEL)
        self.assertTrue(any("not a known provider" in warning for warning in config.warnings))

    # ------------------------------------------------------------- S3 backend

    def test_a_complete_s3_configuration_is_accepted(self):
        config = self.build(VALID_S3_ENV)

        self.assertEqual(config.provider, PROVIDER_S3)
        self.assertTrue(config.is_usable)
        self.assertEqual(config.bucket, "nexus-media")
        self.assertEqual(config.region_name, "ap-southeast-1")
        self.assertEqual(config.public_url, VALID_S3_ENV["S3_PUBLIC_URL"])

    def test_an_s3_configuration_missing_credentials_is_rejected(self):
        env = dict(VALID_S3_ENV)
        env.pop("S3_SECRET_ACCESS_KEY")
        config = self.build(env)

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "is missing: S3_SECRET_ACCESS_KEY")

    def test_an_endpoint_with_a_bucket_path_is_rejected(self):
        config = self.build(
            {**VALID_S3_ENV, "S3_ENDPOINT_URL": "https://s3.example.org/nexus-media/files"}
        )

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "more than one path segment")

    def test_an_endpoint_without_a_scheme_is_rejected(self):
        config = self.build({**VALID_S3_ENV, "S3_ENDPOINT_URL": "s3.example.org"})

        self.assertErrorContains(config, "not a valid URL")

    def test_a_jwt_pasted_as_an_s3_key_is_rejected(self):
        config = self.build(
            {**VALID_S3_ENV, "S3_ACCESS_KEY_ID": "eyJhbGciOiJIUzI1NiJ9.abc.def"}
        )

        self.assertErrorContains(config, "not valid for the S3 protocol")

    def test_identical_access_key_and_secret_are_rejected(self):
        config = self.build(
            {**VALID_S3_ENV, "S3_SECRET_ACCESS_KEY": VALID_S3_ENV["S3_ACCESS_KEY_ID"]}
        )

        self.assertErrorContains(config, "are identical")

    def test_a_public_url_pointing_at_another_bucket_is_rejected(self):
        config = self.build(
            {**VALID_S3_ENV, "S3_PUBLIC_URL": "https://cdn.example.org/other-bucket"}
        )

        self.assertFalse(config.is_usable)
        self.assertErrorContains(config, "points at bucket 'other-bucket'")

    def test_a_missing_public_url_warns_but_keeps_uploads_working(self):
        env = dict(VALID_S3_ENV)
        env.pop("S3_PUBLIC_URL")
        config = self.build(env)

        self.assertTrue(config.is_usable)
        self.assertTrue(any("MEDIA_URL stays /media/" in warning for warning in config.warnings))

    def test_an_unknown_addressing_style_is_rejected(self):
        config = self.build({**VALID_S3_ENV, "S3_ADDRESSING_STYLE": "dns"})

        self.assertErrorContains(config, "is not supported")


class PrivateBlobStoreTests(SimpleTestCase):
    """A store created private is not readable from a browser.

    ``BLOB_ACCESS`` exists because the API rejects a write that asks for the
    other mode, but the mode also decides which hostname serves the file and
    whether that hostname answers an anonymous request. Getting it wrong is
    invisible server-side — uploads succeed — and shows up as every image on the
    public site failing to load.
    """

    PRIVATE_OIDC_ENV = {"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox", "BLOB_ACCESS": "private"}

    def build(self, env):
        return build_storage_config(env)

    def test_a_private_store_reports_itself_and_its_own_host(self):
        config = self.build(self.PRIVATE_OIDC_ENV)

        self.assertTrue(config.is_usable)
        self.assertEqual(config.blob_access, "private")
        self.assertFalse(config.is_publicly_readable)
        self.assertEqual(
            config.blob_public_url,
            "https://izVIuzwe8eZ1hCox.private.blob.vercel-storage.com",
        )

    def test_the_default_store_is_publicly_readable(self):
        config = self.build({"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox"})

        self.assertEqual(config.blob_access, "public")
        self.assertTrue(config.is_publicly_readable)

    def test_the_access_mode_is_case_insensitive(self):
        config = self.build({**self.PRIVATE_OIDC_ENV, "BLOB_ACCESS": " Private "})

        self.assertEqual(config.blob_access, "private")
        self.assertEqual(config.errors, ())

    def test_an_access_mode_that_does_not_exist_is_reported_not_guessed(self):
        config = self.build({**self.PRIVATE_OIDC_ENV, "BLOB_ACCESS": "internal"})

        self.assertEqual(config.blob_access, "public")
        self.assertTrue(
            any("BLOB_ACCESS" in error for error in config.errors),
            config.errors,
        )

    def test_an_s3_bucket_stays_linked_directly(self):
        config = self.build(VALID_S3_ENV)

        self.assertTrue(config.is_publicly_readable)


class SettingsWiringTests(SimpleTestCase):
    """The validated values must reach the storage backend."""

    def load_settings(self, env):
        import conf.settings as settings_module

        with patch.dict(os.environ, env, clear=True):
            return importlib.reload(settings_module)

    def test_a_blob_token_selects_the_vercel_storage_backend(self):
        settings_module = self.load_settings(VALID_VERCEL_ENV)
        try:
            backend = settings_module.STORAGES["default"]
            self.assertEqual(backend["BACKEND"], "conf.blob_storage.VercelBlobStorage")
            self.assertEqual(backend["OPTIONS"]["token"], BLOB_TOKEN)
            self.assertTrue(backend["OPTIONS"]["add_random_suffix"])
            self.assertEqual(settings_module.MEDIA_STORAGE_CONFIGURATION_ERROR, "")
            self.assertEqual(
                settings_module.MEDIA_URL,
                "https://store1234567890.public.blob.vercel-storage.com/",
            )
        finally:
            self.load_settings({})

    def test_a_store_id_wires_the_vercel_backend_with_oidc(self):
        settings_module = self.load_settings({"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox"})
        try:
            backend = settings_module.STORAGES["default"]
            self.assertEqual(backend["BACKEND"], "conf.blob_storage.VercelBlobStorage")
            self.assertEqual(backend["OPTIONS"]["token"], "")
            self.assertEqual(backend["OPTIONS"]["store_id"], "izVIuzwe8eZ1hCox")
            self.assertTrue(backend["OPTIONS"]["add_random_suffix"])
            self.assertEqual(settings_module.MEDIA_STORAGE_CONFIGURATION_ERROR, "")
            self.assertEqual(
                settings_module.MEDIA_URL,
                "https://izVIuzwe8eZ1hCox.public.blob.vercel-storage.com/",
            )
        finally:
            self.load_settings({})

    def test_a_private_store_is_streamed_by_the_application(self):
        """The site cannot link at a private host, so MEDIA_URL stays local."""
        settings_module = self.load_settings(
            {"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox", "BLOB_ACCESS": "private"}
        )
        try:
            backend = settings_module.STORAGES["default"]
            self.assertEqual(backend["BACKEND"], "conf.blob_storage.VercelBlobStorage")
            self.assertEqual(backend["OPTIONS"]["access"], "private")
            self.assertEqual(
                backend["OPTIONS"]["base_url"],
                "https://izVIuzwe8eZ1hCox.private.blob.vercel-storage.com",
            )
            self.assertEqual(settings_module.MEDIA_URL, "/media/")
            self.assertTrue(settings_module.MEDIA_SERVED_BY_APP)
        finally:
            self.load_settings({})

    def test_a_public_store_is_still_linked_directly(self):
        settings_module = self.load_settings({"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox"})
        try:
            self.assertFalse(settings_module.MEDIA_SERVED_BY_APP)
            self.assertEqual(
                settings_module.MEDIA_URL,
                "https://izVIuzwe8eZ1hCox.public.blob.vercel-storage.com/",
            )
        finally:
            self.load_settings({})

    def test_a_malformed_configuration_keeps_local_storage_with_an_explanation(self):
        settings_module = self.load_settings(
            {"BLOB_READ_WRITE_TOKEN": "vercel_blob_client_store_secret"}
        )
        try:
            self.assertEqual(
                settings_module.STORAGES["default"]["BACKEND"],
                "django.core.files.storage.FileSystemStorage",
            )
            self.assertIn("client token", settings_module.MEDIA_STORAGE_CONFIGURATION_ERROR)
            self.assertEqual(settings_module.MEDIA_URL, "/media/")
        finally:
            self.load_settings({})

    @unittest.skipUnless(S3_EXTRA_INSTALLED, "the s3 extra is not installed")
    def test_s3_settings_reach_django_storages(self):
        settings_module = self.load_settings({**VALID_S3_ENV, "S3_ENDPOINT_URL": ""})
        try:
            backend = settings_module.STORAGES["default"]
            self.assertEqual(backend["BACKEND"], "storages.backends.s3.S3Storage")
            self.assertEqual(backend["OPTIONS"]["bucket_name"], "nexus-media")
            self.assertEqual(backend["OPTIONS"]["region_name"], "ap-southeast-1")
            self.assertFalse(backend["OPTIONS"]["file_overwrite"])
            self.assertEqual(
                settings_module.MEDIA_URL, f"{VALID_S3_ENV['S3_PUBLIC_URL']}/"
            )
        finally:
            self.load_settings({})


class StorageDiagnosticsTests(SimpleTestCase):
    def test_a_blob_token_failure_points_at_the_token(self):
        error = VercelBlobError("PUT ?pathname=x failed with HTTP 401", status=401, code="forbidden")

        described = describe_storage_exception(error)

        self.assertIn("HTTP 401", described)
        self.assertIn("BLOB_READ_WRITE_TOKEN", storage_failure_hint(error))

    def test_a_missing_store_points_at_the_dashboard(self):
        error = VercelBlobError(
            "PUT ?pathname=x failed with HTTP 404 (store_not_found): Store not found",
            status=404,
            code="store_not_found",
        )

        self.assertIn("Blob store", storage_failure_hint(error))

    def test_an_oversized_upload_points_at_the_limit(self):
        error = VercelBlobError(
            "PUT ?pathname=x failed with HTTP 413 (file_too_large): too large", status=413
        )

        self.assertIn("MAX_UPLOAD_BYTES", storage_failure_hint(error))

    @unittest.skipUnless(S3_EXTRA_INSTALLED, "the s3 extra is not installed")
    def test_an_s3_client_error_is_reported_with_code_and_status(self):
        from botocore.exceptions import ClientError

        error = ClientError(
            {
                "Error": {"Code": "SignatureDoesNotMatch", "Message": "Check your key"},
                "ResponseMetadata": {"HTTPStatusCode": 403},
            },
            "PutObject",
        )

        described = describe_storage_exception(error)

        self.assertIn("SignatureDoesNotMatch", described)
        self.assertIn("HTTP 403", described)
        self.assertIn("S3_REGION_NAME", storage_failure_hint(error))

    def test_unknown_errors_fall_back_to_the_check_command(self):
        self.assertIn("check_file_storage", storage_failure_hint(OSError("boom")))


class CheckFileStorageCommandTests(SimpleTestCase):
    @staticmethod
    def _capture_output(*args):
        buffer = io.StringIO()
        with patch("sys.stdout", buffer):
            call_command(*args)
        return buffer.getvalue()

    def test_configuration_only_run_reports_the_local_filesystem(self):
        out = self._capture_output("check_file_storage", "--config-only")

        self.assertIn("NExUS file storage check", out)
        self.assertIn("No remote storage is selected", out)

    def test_a_full_run_skips_live_checks_without_a_remote_store(self):
        out = self._capture_output("check_file_storage")

        self.assertIn("no remote store to test", out)
        self.assertIn("no remote store was tested", out)

    @override_settings(
        MEDIA_STORAGE_PROVIDER=PROVIDER_VERCEL,
        MEDIA_STORAGE=build_storage_config(
            {"BLOB_STORE_ID": "store_izVIuzwe8eZ1hCox", "BLOB_ACCESS": "private"}
        ),
        MEDIA_URL="/media/",
    )
    def test_the_report_says_a_private_store_is_streamed_by_the_application(self):
        """The build log is where a 404ing image stops being a mystery."""
        out = self._capture_output("check_file_storage", "--config-only")

        self.assertIn("access:       private", out)
        self.assertIn("https://izVIuzwe8eZ1hCox.private.blob.vercel-storage.com", out)
        self.assertIn("this application (a private store refuses anonymous reads)", out)

    @override_settings(
        MEDIA_STORAGE_PROVIDER="vercel",
        MEDIA_STORAGE_CONFIGURATION_ERROR="BLOB_READ_WRITE_TOKEN is not set.",
    )
    def test_a_broken_configuration_fails_the_command(self):
        with self.assertRaises(CommandError):
            call_command("check_file_storage", "--config-only")


class TemplateUploadErrorMessageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = factories.make_user("storage_message_admin", Profile.ROLE_ADMIN)

    def setUp(self):
        self.client = factories.make_client(self.admin)

    def _payload(self):
        return {
            "title": "Extension Work Plan",
            "category": "PROPOSAL",
            "version_label": "2026 v1",
            "description": "Official office template.",
            "is_active": "on",
            "file": SimpleUploadedFile(
                "extension-work-plan.docx",
                b"a small document for upload testing",
                content_type=(
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
                ),
            ),
        }

    def test_provider_error_code_and_hint_are_shown_to_the_administrator(self):
        error = VercelBlobError(
            "PUT ?pathname=office_templates/x.docx failed with HTTP 401", status=401
        )

        with patch("accounts.views.builders.DocumentTemplateForm.save", side_effect=error):
            with self.assertLogs("accounts.views.builders", level="ERROR"):
                response = self.client.post(reverse("document_template_create"), self._payload())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The template could not be uploaded to file storage")
        self.assertContains(response, "HTTP 401")
        self.assertContains(response, "BLOB_READ_WRITE_TOKEN")
