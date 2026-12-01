"""Copy the retired Supabase data into the Neon database.

Run this once against a Neon database whose schema is up to date; it moves the
rows that ``migrate`` cannot.  The source is only read: every statement against
Supabase is a ``SELECT``.

Typical deploy sequence (from a machine that can reach both databases)::

    # 1. schema on Neon, no rows yet
    DATABASE_URL="$NEON_UNPOOLED" python manage.py migrate

    # 2. inspect what would happen (no writes, no downloads)
    python manage.py import_supabase --plan

    # 3. copy the rows, emptying the target tables first
    SUPABASE_DB_URL="postgresql://postgres:...@db.<ref>.supabase.co:5432/postgres" \\
    SUPABASE_STORAGE_URL="https://<ref>.supabase.co" \\
    python manage.py import_supabase --clear-tables --with-media

Both URLs are also read from the environment, so a ``.env`` or a shell export
is enough.  ``.env.example`` documents every variable this command reads.

Why it refuses to start in some cases:

* A target table that already has rows is ambiguous.  Copying into it skips
  every id that collides, and their children then point at the wrong parent
  without any error, so the command stops and asks for ``--clear-tables``
  (empty those tables) or ``--merge`` (accept the risk explicitly).
* A source table that does not exist on the target would lose its rows
  silently, so it is reported as an error until the migrations are applied.
"""

from __future__ import annotations

import os

import psycopg
from django.core.management.base import BaseCommand, CommandError
from psycopg import sql

from accounts import supabase_migration as engine
from conf.db import clean as clean_env_value

#: Environment variables holding each side's connection string.  The target is
#: the deployment's own database, so its usual variable comes first.
TARGET_ENV = ("DATABASE_URL_UNPOOLED", "DATABASE_URL", "POSTGRES_URL")
SOURCE_ENV = ("SUPABASE_DB_URL", "SUPABASE_DATABASE_URL", "SOURCE_DATABASE_URL")


class Command(BaseCommand):
    help = "Copy the rows (and optionally the uploaded files) of the old Supabase database into Neon."

    def add_arguments(self, parser):
        parser.add_argument("--source", default="", help="Supabase connection string (default: $SUPABASE_DB_URL).")
        parser.add_argument(
            "--target",
            default="",
            help="Target Postgres URL (default: $DATABASE_URL_UNPOOLED, then the deployment's DATABASE_URL).",
        )
        parser.add_argument(
            "--clear-tables",
            action="store_true",
            help="Delete every row from the copied tables before inserting (right after a fresh migrate).",
        )
        parser.add_argument(
            "--merge",
            action="store_true",
            help="Copy into tables that already hold rows, keeping existing rows (NOT NULL columns the "
            "source cannot fill make those rows fail).",
        )
        parser.add_argument("--plan", action="store_true", help="Print the plan and exit without writing.")
        parser.add_argument(
            "--only",
            action="append",
            default=[],
            metavar="TABLE",
            help="Copy only this table (repeatable). Default: every table on both sides.",
        )
        parser.add_argument(
            "--skip",
            action="append",
            default=[],
            metavar="TABLE",
            help="Leave this table out (repeatable). django_migrations and django_session are always skipped.",
        )
        parser.add_argument(
            "--skip-blocked",
            action="store_true",
            help="Copy the tables that can be written and report the ones whose required columns "
            "Supabase has no value for (instead of stopping).",
        )
        parser.add_argument("--batch-size", type=int, default=engine.DEFAULT_BATCH_SIZE)
        parser.add_argument("--with-media", action="store_true", help="Also copy the uploaded files.")
        parser.add_argument(
            "--media-only",
            action="store_true",
            help="Copy uploaded files only (uses the tables already in the target).",
        )
        parser.add_argument(
            "--source-media-base",
            default="",
            help="Supabase project URL for files, e.g. https://<ref>.supabase.co (default: $SUPABASE_STORAGE_URL).",
        )
        parser.add_argument(
            "--source-media-bucket",
            default="",
            help="Bucket name, when the file column holds a bare name (default: $SUPABASE_STORAGE_BUCKET).",
        )
        parser.add_argument(
            "--source-media-dir",
            default="",
            help="Read files from a local copy of the bucket instead of over HTTP.",
        )
        parser.add_argument("--overwrite-media", action="store_true", help="Re-upload files that already exist.")

    # ------------------------------------------------------------------ setup

    def handle(self, *args, **options):
        if options["clear_tables"] and options["merge"]:
            raise CommandError("--clear-tables and --merge contradict each other; pick one.")
        target_dsn = engine.clean_dsn(options["target"] or first_env(TARGET_ENV), label="The target connection string")
        source_dsn = engine.clean_dsn(options["source"] or first_env(SOURCE_ENV), label="The Supabase connection string")
        if target_dsn == source_dsn:
            raise CommandError("The source and target connection strings are the same database.")
        self.dry_run = options["plan"]

        self.stdout.write(f"source      {describe_dsn(source_dsn)}")
        self.stdout.write(f"target      {describe_dsn(target_dsn)}")
        if self.dry_run:
            self.stdout.write(self.style.WARNING("--plan: nothing is written and no file is downloaded."))

        with psycopg.connect(source_dsn, connect_timeout=20) as source, psycopg.connect(
            target_dsn, connect_timeout=20
        ) as target:
            if options["media_only"]:
                self.copy_media(target, options)
                return
            plan = self.make_plan(source, target, options)
            if options["skip_blocked"]:
                blocked = {warning.split(" needs ")[0] for warning in plan.blocked}
                plan.tables = [table for table in plan.tables if table.name not in blocked]
            self.report_plan(plan, source, target)
            if self.dry_run:
                self.stdout.write(self.style.SUCCESS("Plan complete: no rows were written."))
                return
            self.guard_target(target, plan, options)
            results = self.copy_tables(source, target, plan, options)
            if options["with_media"]:
                self.copy_media(target, options, plans=plan.tables)
            self.finish(results)

    # ------------------------------------------------------------------- plan

    def make_plan(self, source, target, options) -> engine.ImportPlan:
        """Read both schemas and decide what to copy."""
        self.stdout.write("Inspecting both databases ...")
        plan = engine.build_plan(
            engine.table_shapes(source),
            engine.table_shapes(target),
            skip=[*engine.SKIPPED_BY_DEFAULT, *options["skip"]],
            only=options["only"],
            media=engine.media_column_map(),
        )
        if plan.missing:
            # The row count is what the operator needs: it says how much data
            # would be dropped by passing --skip, and a count of 0 means the
            # table is vestigial and skipping it costs nothing.
            counts = [
                f"{name} ({engine.count_rows(source, 'public', name)} rows)" for name in plan.missing
            ]
            unreplaced = [
                name
                for name in plan.missing
                if name not in engine.SUPERSEDED_TABLES
            ]
            superseded = [
                f"{name}: {engine.SUPERSEDED_TABLES[name]}"
                for name in plan.missing
                if name in engine.SUPERSEDED_TABLES
            ]
            notes = ""
            if superseded:
                notes += "\nAlready carried by a migration, so copying them would duplicate content:\n  " + "\n  ".join(
                    superseded
                )
            if unreplaced:
                notes += (
                    "\nRun `python manage.py migrate` against the target first. If the model was removed on "
                    "purpose, pass --skip for each of those tables; the rows stay in Supabase and nothing else "
                    "on the target references them."
                )
            elif superseded:
                notes += "\nPass --skip for those tables; they hold no data of their own."
            raise CommandError(
                "These tables exist in Supabase but not on the target: "
                + ", ".join(counts)
                + "."
                + notes
            )
        blocked = [name for name in plan.blocked if name.split(" needs ")[0] not in set(options["skip"])]
        if blocked and not options["skip_blocked"]:
            raise CommandError(
                "These tables cannot be written as they are, so the run stopped before copying anything:\n  "
                + "\n  ".join(blocked)
                + "\n\nThe target and Supabase disagree about required columns. Either:\n"
                "  * give the column a default on the target (ALTER TABLE ... ALTER COLUMN ... SET DEFAULT), or\n"
                "  * make it nullable if the application already tolerates an empty value, or\n"
                "  * copy the rest and handle those tables yourself with --skip-blocked."
            )
        for warning in plan.blocked:
            self.stdout.write(self.style.WARNING("skipping " + warning))
        return plan

    def report_plan(self, plan: engine.ImportPlan, source, target) -> None:
        """Print the tables, their row counts and every warning."""
        if not plan.tables:
            raise CommandError("There is nothing to copy: no table exists on both sides.")
        self.stdout.write("")
        self.stdout.write("Tables, in copy order (source rows -> rows already in the target):")
        total = 0
        for table in plan.tables:
            rows = engine.count_rows(source, table.schema, table.name)
            total += rows
            present = engine.count_rows(target, table.schema, table.name)
            self.stdout.write(f"  {table.name:<40} {rows:>8} -> {present:>8}")
        self.stdout.write(f"{len(plan.tables)} tables, {total} rows in Supabase.")
        if plan.skipped:
            self.stdout.write("  skipped: " + ", ".join(plan.skipped))
        for warning in plan.warnings:
            self.stdout.write(self.style.WARNING("  warning: " + warning))

    # ------------------------------------------------------------------ guard

    def guard_target(self, target, plan: engine.ImportPlan, options) -> None:
        """Refuse to write into a target that is not empty unless told how."""
        populated = [
            table.name
            for table in plan.tables
            if engine.count_rows(target, table.schema, table.name) > 0
        ]
        if options["clear_tables"]:
            if populated:
                self.stdout.write(
                    "Emptying " + ", ".join(populated) + " in the target (one TRUNCATE, so foreign keys stay consistent)."
                )
                self.truncate(target, plan)
            return
        if populated and not options["merge"]:
            raise CommandError(
                "The target already has rows in: "
                + ", ".join(populated[:10])
                + (" ..." if len(populated) > 10 else "")
                + ".\nRe-run with --clear-tables (empty them and copy cleanly) or --merge (keep them and copy only "
                "what does not collide). Copying into non-empty tables without one of those silently detaches "
                "rows from their parents, which is why it is refused."
            )

    def truncate(self, target, plan: engine.ImportPlan) -> None:
        """Empty every copied table in one statement."""
        names = [engine.qualified(table.schema, table.name) for table in plan.tables]
        with target.transaction():
            with target.cursor() as cur:
                cur.execute(
                    sql.SQL("TRUNCATE {tables} RESTART IDENTITY CASCADE").format(
                        tables=sql.SQL(", ").join(names)
                    )
                )

    # ------------------------------------------------------------------- copy

    def copy_tables(self, source, target, plan: engine.ImportPlan, options) -> list[engine.TableResult]:
        """Copy every planned table, reporting progress as it goes."""
        results = []
        self.stdout.write("")
        for table in plan.tables:
            copier = engine.TableCopier(
                source,
                target,
                table,
                batch_size=options["batch_size"],
                merge=options["merge"],
                progress=self.progress,
            )
            result = copier.run()
            results.append(result)
            # A colouring warning is right for a table with failed rows and
            # wrong for a clean one, so the two cases are written differently.
            self.stdout.write(result.summary() if result.ok else self.style.WARNING(result.summary()))
        return results

    def progress(self, message: str) -> None:
        """Report each finished batch, so a long table is visibly moving."""
        self.stdout.write(f"  ... {message}")

    # ------------------------------------------------------------------ media

    def copy_media(self, target, options, plans=None) -> None:
        """Copy the files the rows point at into the store this deployment uses."""
        spec = engine.MediaSourceSpec(
            base_url=options["source_media_base"] or clean_env_value(os.environ.get("SUPABASE_STORAGE_URL")),
            bucket=options["source_media_bucket"] or clean_env_value(os.environ.get("SUPABASE_STORAGE_BUCKET")),
            service_key=clean_env_value(os.environ.get("SUPABASE_SERVICE_KEY"))
            or clean_env_value(os.environ.get("SUPABASE_SERVICE_ROLE_KEY")),
            directory=options["source_media_dir"],
        )
        self.stdout.write("")
        self.stdout.write(f"Uploaded files are read from: {spec.describe()}")
        plans = plans or engine.media_plans(engine.table_shapes(target), engine.media_column_map())
        report = engine.copy_referenced_files(
            target,
            plans,
            engine.MediaReader(spec),
            overwrite=options["overwrite_media"],
            dry_run=self.dry_run,
            progress=self.progress,
        )
        self.stdout.write(f"{len(report.references)} file references found.")
        self.stdout.write(report.result.summary())
        for missing in report.result.missing:
            self.stdout.write(self.style.WARNING("  missing: " + missing))
        for failure in report.result.failed:
            self.stdout.write(self.style.ERROR("  failed: " + failure))
        if not self.dry_run and not report.succeeded:
            # The rows are already in place, so only the files need another run.
            raise CommandError(
                f"{len(report.result.failed)} file(s) could not be copied. Fix the cause and run "
                "`python manage.py import_supabase --media-only` again."
            )

    # ----------------------------------------------------------------- finish

    def finish(self, results: list[engine.TableResult]) -> None:
        """Print the failures and exit non-zero when anything was not copied."""
        failures = [failure for result in results for failure in result.failures]
        conflicts = [conflict for result in results for conflict in result.conflicts]
        for conflict in conflicts[:20]:
            self.stdout.write(self.style.WARNING("  already present: " + conflict))
        if failures:
            for failure in failures[:50]:
                self.stdout.write(self.style.ERROR("  failed: " + failure))
            raise CommandError(
                f"{len(failures)} row(s) could not be copied; see the messages above. The rows that did copy are "
                "committed, so fixing the cause and re-running with --merge continues where this run stopped."
            )
        self.stdout.write(self.style.SUCCESS("Done. Check /healthz/ and sign in with an account from the import."))


def first_env(names) -> str:
    """Return the first set, non-empty variable in ``names``."""
    for name in names:
        value = clean_env_value(os.environ.get(name))
        if value:
            return value
    return ""


def describe_dsn(dsn: str) -> str:
    """Return a URL without its password, safe to print."""
    scheme, _, rest = dsn.partition("://")
    credentials, _, host = rest.rpartition("@")
    user = credentials.partition(":")[0] or "(no user)"
    database = host.partition("/")[2].split("?")[0]
    return f"{scheme}://{user}@{host.partition('/')[0]}/{database}"


