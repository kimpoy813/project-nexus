"""Tests for the Neon/serverless database settings in ``conf.db``.

These rules are pure functions of the environment, so they are tested without a
database: a wrong connection string on Vercel shows up as a 500 on every
request, which is exactly what the deployment cannot afford.
"""

import pathlib

from django.test import SimpleTestCase

from conf.db import build_database_config, is_serverless, normalize_url

NEON_DIRECT = (
    "postgresql://nexus_user:p%40ss@ep-cool-name-123456.us-east-2.aws.neon.tech/neondb"
)
NEON_POOLED = (
    "postgresql://nexus_user:p%40ss@ep-cool-name-123456-pooler.us-east-2.aws.neon.tech/neondb"
)
BASE_DIR = pathlib.Path("/srv/nexus")


class NormalizeUrlTests(SimpleTestCase):
    def test_the_legacy_postgres_scheme_is_rewritten(self):
        url, warnings = normalize_url("postgres://user:pass@db.example.org:5432/app")

        self.assertEqual(url, "postgresql://user:pass@db.example.org:5432/app")
        self.assertEqual(warnings, [])

    def test_tls_is_added_for_a_hosted_database(self):
        url, _warnings = normalize_url(NEON_DIRECT)

        self.assertIn("sslmode=require", url)

    def test_tls_is_not_added_for_a_local_database(self):
        url, _warnings = normalize_url("postgresql://postgres:postgres@localhost:5432/nexus")

        self.assertNotIn("sslmode", url)

    def test_an_explicit_sslmode_is_preserved(self):
        url, _warnings = normalize_url(NEON_DIRECT + "?sslmode=verify-full")

        self.assertIn("sslmode=verify-full", url)

    def test_channel_binding_is_removed_with_an_explanation(self):
        url, warnings = normalize_url(NEON_POOLED + "?channel_binding=require")

        self.assertNotIn("channel_binding", url)
        self.assertTrue(any("channel_binding" in warning for warning in warnings))

    def test_an_empty_value_stays_empty(self):
        self.assertEqual(normalize_url("   "), ("", []))


class BuildDatabaseConfigTests(SimpleTestCase):
    def build(self, env, serverless=None):
        return build_database_config(env, BASE_DIR, serverless=serverless)

    def test_no_url_locally_falls_back_to_sqlite_with_a_warning(self):
        config = self.build({})

        self.assertFalse(config.is_remote)
        self.assertEqual(config.name, str(BASE_DIR / "db.sqlite3"))
        self.assertFalse(config.errors)
        self.assertTrue(any("DATABASE_URL is not set" in warning for warning in config.warnings))

    def test_no_url_on_serverless_is_an_error(self):
        config = self.build({"VERCEL": "1"})

        self.assertTrue(config.errors)
        self.assertTrue(any("DATABASE_URL" in error for error in config.errors))

    def test_the_pooled_neon_url_is_accepted_on_serverless(self):
        config = self.build({"DATABASE_URL": NEON_POOLED, "VERCEL": "1"})

        self.assertTrue(config.is_remote)
        self.assertTrue(config.is_neon)
        self.assertTrue(config.uses_pooler)
        self.assertEqual(config.errors, ())
        self.assertEqual(config.warnings, ())

    def test_named_cursors_are_disabled_behind_the_pooler(self):
        config = self.build({"DATABASE_URL": NEON_POOLED, "VERCEL": "1"})

        self.assertTrue(config.disable_server_side_cursors)
        self.assertNotIn("options", config.options)

    def test_the_direct_url_on_serverless_warns_about_connection_exhaustion(self):
        config = self.build({"DATABASE_URL": NEON_DIRECT, "VERCEL": "1"})

        self.assertFalse(config.disable_server_side_cursors)
        self.assertTrue(any("-pooler" in warning for warning in config.warnings))

    def test_persistent_connections_are_off_on_serverless_and_on_locally(self):
        serverless = self.build({"DATABASE_URL": NEON_POOLED, "VERCEL": "1"})
        long_lived = self.build({"DATABASE_URL": NEON_POOLED}, serverless=False)

        self.assertEqual(serverless.conn_max_age, 0)
        self.assertGreater(long_lived.conn_max_age, 0)

    def test_conn_max_age_can_be_configured(self):
        config = self.build(
            {"DATABASE_URL": NEON_POOLED, "DATABASE_CONN_MAX_AGE": "45"}, serverless=True
        )

        self.assertEqual(config.conn_max_age, 45)

    def test_a_documentation_placeholder_url_is_rejected(self):
        config = self.build(
            {"DATABASE_URL": "postgresql://user:password@host:5432/dbname", "VERCEL": "1"}
        )

        self.assertTrue(any("placeholder" in error for error in config.errors))

    def test_a_non_postgres_scheme_is_rejected(self):
        config = self.build({"DATABASE_URL": "mysql://user:pass@host:3306/app"}, serverless=True)

        self.assertFalse(config.is_remote)
        self.assertTrue(any("postgresql://" in error for error in config.errors))

    def test_postgres_url_is_accepted_as_a_fallback_variable(self):
        config = self.build({"POSTGRES_URL": NEON_POOLED}, serverless=True)

        self.assertTrue(config.is_remote)
        self.assertTrue(config.uses_pooler)

    def test_the_django_dictionary_keeps_credentials_encoded_and_tls(self):
        config = self.build({"DATABASE_URL": NEON_POOLED, "VERCEL": "1"})
        database = config.as_django()

        self.assertEqual(database["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(database["NAME"], "neondb")
        self.assertEqual(database["USER"], "nexus_user")
        self.assertEqual(database["PASSWORD"], "p@ss")
        self.assertEqual(database["HOST"], "ep-cool-name-123456-pooler.us-east-2.aws.neon.tech")
        self.assertEqual(database["OPTIONS"]["sslmode"], "require")
        self.assertEqual(database["OPTIONS"]["connect_timeout"], 10)
        self.assertTrue(database["DISABLE_SERVER_SIDE_CURSORS"])

    def test_the_statement_timeout_is_passed_to_psycopg(self):
        config = self.build({"DATABASE_URL": NEON_DIRECT}, serverless=False)

        self.assertEqual(config.options["options"], "-c statement_timeout=30000")


class ServerlessDetectionTests(SimpleTestCase):
    def test_vercel_sets_the_vercel_variable(self):
        self.assertTrue(is_serverless({"VERCEL": "1"}))

    def test_a_plain_shell_is_not_serverless(self):
        self.assertFalse(is_serverless({}))

    def test_the_explicit_opt_in_wins(self):
        self.assertTrue(is_serverless({"SERVERLESS": "true"}))
