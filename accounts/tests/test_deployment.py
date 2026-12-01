"""Guards for the Vercel deployment surface.

The deployment files are configuration, not Python, so nothing else in the
suite notices when they drift from the application: a rewrite that misses
``/api/index``, a build step that forgets collectstatic, or a health endpoint
that lies about a dead database. These tests keep the three in sync.
"""

import json
import pathlib
import re
import stat
import subprocess

from django.core.checks import run_checks
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


class VercelConfigurationTests(SimpleTestCase):
    def setUp(self):
        self.config = json.loads((REPO_ROOT / "vercel.json").read_text())

    def test_the_build_commands_exist_and_are_executable(self):
        for key in ("installCommand", "buildCommand"):
            script = self.config[key].split()[-1]
            path = REPO_ROOT / script
            with self.subTest(command=self.config[key]):
                self.assertTrue(path.is_file(), f"{script} is missing")
                mode = path.stat().st_mode
                self.assertTrue(mode & stat.S_IXUSR, f"{script} is not executable")

    def test_static_files_are_published_from_the_output_directory(self):
        self.assertEqual(self.config["outputDirectory"], "public")
        build_script = (REPO_ROOT / "scripts/vercel_build.sh").read_text()
        self.assertIn("collectstatic", build_script)
        self.assertIn("public/static", build_script)

    def test_every_non_static_request_reaches_the_django_function(self):
        rewrites = self.config["rewrites"]
        destinations = [rewrite["destination"] for rewrite in rewrites]

        self.assertIn("/api/index", destinations)
        self.assertIn("static/", rewrites[0]["source"])

    def test_the_function_bundles_the_project_and_its_static_manifest(self):
        function = self.config["functions"]["api/index.py"]

        # Vercel rejects a hand-written runtime here ("Function Runtimes must
        # have a valid version"): the Python version comes from .python-version
        # and the function is detected from api/. Asserting that nothing pins it
        # keeps a well-meant edit from breaking the next deploy.
        self.assertNotIn("runtime", function)
        self.assertTrue((REPO_ROOT / ".python-version").read_text().startswith("3.12"))
        # An exact patch is a trap: Vercel's uv only carries the Python builds
        # it manages, so "3.12.8" fails the function build with "No interpreter
        # found for Python 3.12.8" while "3.12" resolves to the one it has.
        pinned = (REPO_ROOT / ".python-version").read_text().strip()
        self.assertEqual(
            len(pinned.split(".")),
            2,
            f".python-version must name a minor version only, not '{pinned}'.",
        )
        included = function["includeFiles"]
        # A brace-expanded glob keeps the bundled file list short.
        self.assertTrue(included.startswith("{"))
        for entry in ("conf", "accounts", "proposals", "details", "templates", "staticfiles"):
            self.assertIn(entry, included.split("}", 1)[0])

    def test_the_entry_point_exposes_a_wsgi_app(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("vercel_entry", REPO_ROOT / "api/index.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        self.assertTrue(callable(module.app))
        self.assertEqual(module.app, module.application)

    def test_migrations_run_against_the_unpooled_database(self):
        build_script = (REPO_ROOT / "scripts/vercel_build.sh").read_text()

        self.assertIn("DATABASE_URL_UNPOOLED", build_script)
        self.assertIn("migrate --noinput", build_script)
        self.assertIn("manage.py check", build_script)

    def test_the_render_blueprint_is_gone(self):
        self.assertFalse((REPO_ROOT / "render.yaml").exists())
        self.assertFalse((REPO_ROOT / "build.sh").exists())


class EnvironmentDocumentationTests(SimpleTestCase):
    def setUp(self):
        self.example = (REPO_ROOT / ".env.example").read_text()

    def test_every_variable_the_settings_read_is_documented(self):
        for name in (
            "DATABASE_URL",
            "BLOB_STORE_ID",
            "BLOB_READ_WRITE_TOKEN",
            "MAX_UPLOAD_BYTES",
            "SECRET_KEY",
            "ALLOWED_HOSTS",
            "CSRF_TRUSTED_ORIGINS",
        ):
            with self.subTest(variable=name):
                self.assertIn(name, self.example)

    def test_the_only_supabase_settings_left_are_the_one_off_import(self):
        """Supabase is no longer a runtime dependency, only an import source.

        The application must never read ``SUPABASE_*`` again (storage and the
        database are Neon + Vercel Blob now); only the one-off copy command may,
        so any other variable name would mean a stale code path.
        """
        settings_source = (REPO_ROOT / "conf" / "settings.py").read_text()
        self.assertNotIn("SUPABASE_", settings_source)

        documented = set(re.findall(r"\bSUPABASE_[A-Z_]+\b", self.example))
        self.assertTrue(documented)
        self.assertTrue(
            documented.issubset({"SUPABASE_DB_URL", "SUPABASE_STORAGE_URL", "SUPABASE_STORAGE_BUCKET", "SUPABASE_SERVICE_KEY"}),
            documented,
        )

    def test_boto3_is_only_an_optional_extra(self):
        requirement_lines = [
            line.strip()
            for line in (REPO_ROOT / "requirements.txt").read_text().splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]

        for line in requirement_lines:
            with self.subTest(requirement=line):
                self.assertNotIn("boto3", line)
                self.assertNotIn("django-storages", line)


class HealthEndpointTests(TestCase):
    def test_a_healthy_deployment_reports_ok(self):
        response = self.client.get(reverse("health_check"))

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "ok")
        self.assertTrue(payload["database"]["ok"])

    @override_settings(MEDIA_STORAGE_CONFIGURATION_ERROR="BLOB_READ_WRITE_TOKEN is not set.")
    def test_a_broken_storage_configuration_is_reported_as_degraded(self):
        response = self.client.get(reverse("health_check"))

        self.assertEqual(response.status_code, 503)
        payload = response.json()
        self.assertFalse(payload["storage"]["ok"])
        self.assertIn("BLOB_READ_WRITE_TOKEN", payload["storage"]["detail"])

    def test_the_endpoint_is_not_cached(self):
        response = self.client.get(reverse("health_check"))

        self.assertIn("no-cache", response["Cache-Control"])


class DeploymentCheckTests(TestCase):
    """The checks read settings only; TestCase gives them a real database."""


    def check_ids(self):
        return {message.id for message in run_checks()}

    @override_settings(DATABASE_CONFIGURATION_ERROR="DATABASE_URL is not set on Vercel.")
    def test_a_missing_database_url_fails_the_check(self):
        self.assertIn("nexus.E001", self.check_ids())

    @override_settings(
        IS_SERVERLESS=True,
        MEDIA_STORAGE_IS_REMOTE=False,
        MEDIA_STORAGE_CONFIGURATION_ERROR="",
    )
    def test_local_storage_on_serverless_fails_the_check(self):
        self.assertIn("nexus.E003", self.check_ids())

    @override_settings(IS_SERVERLESS=True, SECRET_KEY="django-insecure-dev-only-change-this-in-production")
    def test_the_development_secret_key_fails_the_check_on_serverless(self):
        self.assertIn("nexus.E004", self.check_ids())

    @override_settings(IS_SERVERLESS=True, DEBUG=True)
    def test_debug_on_serverless_fails_the_check(self):
        self.assertIn("nexus.E005", self.check_ids())


class RepositoryHygieneTests(SimpleTestCase):
    def test_the_generated_public_directory_is_gitignored(self):
        ignore = (REPO_ROOT / ".gitignore").read_text()

        self.assertIn("public/", ignore)
        self.assertIn(".vercel/", ignore)

    def test_no_deployment_artifact_is_tracked(self):
        try:
            result = subprocess.run(
                ["git", "ls-files", "public/"],
                cwd=REPO_ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:  # pragma: no cover - git is absent
            self.skipTest("git is unavailable in this environment")
        if result.returncode != 0:
            self.skipTest("git is unavailable in this environment")
        self.assertEqual(result.stdout.strip(), "")


class UploadLimitTests(SimpleTestCase):
    def test_the_limit_stays_below_the_platform_request_limit(self):
        from accounts.upload_limits import VERCEL_REQUEST_LIMIT_BYTES, upload_limit_bytes

        self.assertLess(upload_limit_bytes(), VERCEL_REQUEST_LIMIT_BYTES)

    def test_the_label_matches_the_configured_limit(self):
        from accounts.upload_limits import upload_limit_label

        self.assertEqual(upload_limit_label(), "4 MB")

    @override_settings(MAX_UPLOAD_BYTES=2_097_152)
    def test_per_flow_limits_never_exceed_the_platform_limit(self):
        from accounts.upload_limits import documentation_photo_limit_bytes

        self.assertEqual(documentation_photo_limit_bytes(), 2_097_152)
