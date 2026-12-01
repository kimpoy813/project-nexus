"""Copy the retired Supabase data into Neon.

The move from Supabase (Postgres + Supabase Storage) to Neon (Postgres +
Vercel Blob) is covered by migrations only as far as the *schema* goes: those
create the tables on Neon but carry no rows.  ``manage.py import_supabase``
uses this module to do the part migrations cannot.

Rules the copy follows, and why:

* **Primary keys are preserved.**  Foreign keys, audit rows and file
  references keep pointing at the same record.  Inventing new ids would let a
  child row attach itself to a different parent without any error.
* **The target is either empty or declared.**  The build step migrates a fresh
  Neon database and bootstraps an admin into it, so "empty" is not automatic.
  Copying into a populated table would skip the ids that collide and leave
  their children mis-linked, so ``--clear-tables`` or ``--merge`` is required.
* **The source is only read.**  Every statement issued on the Supabase side is
  a ``SELECT``.
* **A failed batch does not stop the run.**  Each batch is its own transaction;
  a batch that fails is retried row by row so one bad row becomes a reported
  skip instead of a lost page of data.

Uploaded files are the second half: :class:`MediaUploader` fetches each file a
``FileField``/``ImageField`` column points at and stores it in the backend the
deployment uses now, rewriting the column when that backend has to rename it.
"""

from __future__ import annotations

import logging
import mimetypes
from dataclasses import dataclass, field
from typing import Callable, Iterable, Iterator, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen

import psycopg
from psycopg import sql

from conf.db import normalize_url

logger = logging.getLogger(__name__)

#: Tables that must not be copied: ``django_migrations`` would describe the
#: target's own (different) history and ``django_session`` rows are cookies the
#: new deployment has never issued.
SKIPPED_BY_DEFAULT = ("django_migrations", "django_session")

#: Source tables whose content a migration already carries onto the target.
#: Copying them would double-publish the same copy, so the command names the
#: migration that owns the content instead of asking for a blind --skip.
SUPERSEDED_TABLES = {
    "details_servicesectioncopy": (
        "details.0058_workflow_and_wizard_blocks seeds every Services heading as "
        "a PageSection (WORKFLOW, PROPOSAL_WIZARD), reusing the copy in this table"
    ),
    "details_homesdg": (
        "duplicate of details_sustainabledevelopmentgoal (same 17 SDG codes, "
        "titles, visibility and order), which is copied normally"
    ),
}

#: Apps whose models are inspected for uploaded-file columns.
MEDIA_APPS = ("accounts", "details", "proposals")

#: Marker of a public object in the Supabase Storage REST API.
SUPABASE_PUBLIC_MARKER = "/storage/v1/object/public/"

#: Rows per INSERT.  Keeps every statement well under Postgres' 65 535 bind
#: parameters and every transaction short enough for PgBouncer.
DEFAULT_BATCH_SIZE = 500

#: Retries for rows whose foreign key was not there yet.  Self-referencing
#: trees (``details_pagesection.parent``) need them whatever the row order.
MAX_DEFERRED_PASSES = 5

#: Seconds to wait for one file download.
DEFAULT_MEDIA_TIMEOUT = 60

#: Placeholders that mean "the connection string was never filled in".
_PLACEHOLDERS = ("user:password", "your-project", "[your-password]", "<password>", "changeme")


class MigrationError(RuntimeError):
    """A problem the operator has to fix before anything is copied."""


# ---------------------------------------------------------------------------
# Connection strings and identifiers
# ---------------------------------------------------------------------------


def clean_dsn(value: str, *, label: str) -> str:
    """Normalize a Postgres URL and refuse an empty or placeholder one."""
    url, _warnings = normalize_url((value or "").strip())
    if not url:
        raise MigrationError(
            f"{label} is empty. Supabase: Project Settings -> Database -> Connection string -> URI."
        )
    lowered = url.lower()
    if any(marker in lowered for marker in _PLACEHOLDERS):
        raise MigrationError(f"{label} still holds the placeholder from the documentation, not a real URL.")
    return url


def split_qualified(name: str) -> tuple[str, str]:
    """Split ``schema.table`` (``public`` when unqualified)."""
    schema, has_dot, table = name.strip().partition(".")
    if not has_dot:
        return "public", schema
    return schema, table


def qualified(schema: str, table: str) -> sql.Composed:
    """Return safely quoted ``schema.table``."""
    return sql.SQL(".").join((sql.Identifier(schema), sql.Identifier(table)))


# ---------------------------------------------------------------------------
# What both databases have
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TableShape:
    """What one database says about a table."""

    name: str
    columns: tuple[str, ...]
    primary_key: tuple[str, ...] = ()
    serial_column: str | None = None
    foreign_keys: tuple[str, ...] = ()
    #: ``NOT NULL`` columns with no default and no identity: a row cannot be
    #: inserted without a value for each of them.
    required_columns: tuple[str, ...] = ()


def table_shapes(conn: psycopg.Connection, schema: str = "public") -> dict[str, TableShape]:
    """Return the columns, primary key, id sequence and FK parents per table."""
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT table_name, column_name, is_nullable, column_default, is_identity
            FROM information_schema.columns
            WHERE table_schema = %s
            ORDER BY table_name, ordinal_position
            """,
            (schema,),
        )
        columns: dict[str, list[str]] = {}
        serial: dict[str, str] = {}
        required: dict[str, list[str]] = {}
        for table, column, nullable, default, identity in cur.fetchall():
            columns.setdefault(table, []).append(column)
            auto = identity == "YES" or (default or "").startswith("nextval(")
            if auto and table not in serial:
                serial[table] = column
            if nullable == "NO" and not default and identity != "YES" and not auto:
                required.setdefault(table, []).append(column)

        cur.execute(
            """
            SELECT rel.relname, att.attname
            FROM pg_constraint con
            JOIN pg_class rel ON rel.oid = con.conrelid
            JOIN pg_namespace ns ON ns.oid = rel.relnamespace
            JOIN pg_attribute att ON att.attrelid = con.conrelid AND att.attnum = ANY (con.conkey)
            WHERE con.contype = 'p' AND ns.nspname = %s
            ORDER BY rel.relname, att.attnum
            """,
            (schema,),
        )
        primary: dict[str, list[str]] = {}
        for table, column in cur.fetchall():
            primary.setdefault(table, []).append(column)

        cur.execute(
            """
            SELECT child.relname, parent.relname
            FROM pg_constraint con
            JOIN pg_class child ON child.oid = con.conrelid
            JOIN pg_class parent ON parent.oid = con.confrelid
            JOIN pg_namespace ns ON ns.oid = child.relnamespace
            WHERE con.contype = 'f' AND ns.nspname = %s
            """,
            (schema,),
        )
        parents: dict[str, set[str]] = {}
        for child, parent in cur.fetchall():
            parents.setdefault(child, set()).add(parent)

    return {
        name: TableShape(
            name=name,
            columns=tuple(found),
            primary_key=tuple(primary.get(name, ())),
            serial_column=serial.get(name),
            foreign_keys=tuple(sorted(parents.get(name, ()))),
            required_columns=tuple(required.get(name, ())),
        )
        for name, found in columns.items()
    }


def dependency_order(shapes: dict[str, TableShape], tables: Iterable[str]) -> tuple[list[str], list[str]]:
    """Order ``tables`` so every parent is copied before its children.

    Returns ``(ordered, warnings)``.  A cycle cannot be ordered away, so the
    involved tables are appended alphabetically and the caller says why; the
    deferred-retry pass in :class:`TableCopier` is what makes them load.
    """
    wanted = set(tables)
    remaining = {
        name: {dep for dep in shapes[name].foreign_keys if dep in wanted and dep != name} for name in wanted
    }
    ordered: list[str] = []
    while remaining:
        ready = sorted(name for name, deps in remaining.items() if not deps)
        if not ready:
            break
        for name in ready:
            ordered.append(name)
            del remaining[name]
        for deps in remaining.values():
            deps.difference_update(ready)

    warnings: list[str] = []
    if remaining:
        warnings.append(
            "Circular foreign keys between "
            + ", ".join(sorted(remaining))
            + "; those rows are copied alphabetically and retried while a referenced row is missing."
        )
        ordered.extend(sorted(remaining))
    return ordered, warnings


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TablePlan:
    """One table to copy, limited to the columns both databases have."""

    name: str
    schema: str
    columns: tuple[str, ...]
    primary_key: tuple[str, ...] = ()
    serial_column: str | None = None
    media_columns: tuple[str, ...] = ()

    @property
    def single_key(self) -> str | None:
        """The primary key when it is a single column (paging needs one)."""
        return self.primary_key[0] if len(self.primary_key) == 1 else None


@dataclass
class ImportPlan:
    """Everything the run intends to do, decided before the first write."""

    tables: list[TablePlan] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Tables whose rows cannot be written because the target requires values
    #: Supabase has no column for.  Reported before anything is copied.
    blocked: list[str] = field(default_factory=list)



def media_column_map(app_labels: Sequence[str] = MEDIA_APPS) -> dict[str, tuple[str, ...]]:
    """Map ``db_table`` to the columns that hold uploaded-file names."""
    from django.apps import apps
    from django.db.models import FileField

    mapping: dict[str, tuple[str, ...]] = {}
    for label in app_labels:
        for model in apps.get_app_config(label).get_models():
            columns = tuple(
                sorted(field.column for field in model._meta.concrete_fields if isinstance(field, FileField))
            )
            if columns:
                mapping[model._meta.db_table] = columns
    return mapping


def build_plan(
    source: dict[str, TableShape],
    target: dict[str, TableShape],
    *,
    schema: str = "public",
    skip: Iterable[str] = SKIPPED_BY_DEFAULT,
    only: Sequence[str] = (),
    media: dict[str, tuple[str, ...]] | None = None,
) -> ImportPlan:
    """Decide which tables to copy and which columns of each.

    ``missing`` lists tables that exist only in Supabase: they hold data with
    nowhere to go (a migration has not run or the model was dropped), which is
    exactly the kind of silent loss this command must not produce.
    ``skipped`` lists the intentionally excluded ones plus the reverse case — a
    table the target has and the source does not — which simply has no rows.
    """
    plan = ImportPlan()
    skip = set(skip)
    media = media or {}

    if only:
        wanted = [split_qualified(name)[1] for name in only]
        absent = sorted(name for name in wanted if name not in source)
        if absent:
            raise MigrationError("Not a table in the source database: " + ", ".join(absent))
    else:
        wanted = sorted(source)

    candidates = [name for name in wanted if name not in skip]
    plan.missing = sorted(name for name in candidates if name not in target)
    plan.skipped = sorted(set(wanted) & skip) + sorted(name for name in target if name not in source)

    order, warnings = dependency_order(target, [name for name in candidates if name in target])
    plan.warnings.extend(warnings)
    for name in order:
        table_plan, unfillable = _table_plan(name, schema, source[name], target[name], media)
        plan.tables.append(table_plan)
        if unfillable:
            plan.blocked.append(
                f"{name} needs {', '.join(unfillable)}, which Supabase has no value for "
                "(NOT NULL on the target, no default)"
            )
    plan.warnings.extend(_column_warnings(plan, source, target))
    return plan


def _table_plan(
    name: str, schema: str, source: TableShape, target: TableShape, media: dict[str, tuple[str, ...]]
) -> tuple[TablePlan, list[str]]:
    """Return the copy plan for one table, plus the values it cannot supply.

    Only the columns both sides have are copied, so a target column that is
    ``NOT NULL`` with no default and absent from the source would reject every
    row.  That is a schema question (a migration added a required field), not
    something a copy can invent, so it is reported before the run starts.
    """
    target_columns = set(target.columns)
    shared = tuple(column for column in source.columns if column in target_columns)
    if not shared:
        raise MigrationError(
            f"{name}: not one column exists on both sides, so the table cannot be copied. "
            "Run `python manage.py migrate` against this database first."
        )
    unfillable = [
        column
        for column in target.required_columns
        if column not in set(source.columns) and column not in set(target.primary_key)
    ]
    return TablePlan(
        name=name,
        schema=schema,
        columns=shared,
        primary_key=tuple(column for column in target.primary_key if column in set(shared)),
        serial_column=target.serial_column,
        media_columns=tuple(column for column in media.get(name, ()) if column in set(shared)),
    ), unfillable


def _column_warnings(plan: ImportPlan, source: dict[str, TableShape], target: dict[str, TableShape]) -> list[str]:
    """Describe column drift, the usual reason a copy looks incomplete."""
    warnings = []
    for table in plan.tables:
        shared = set(table.columns)
        dropped = [column for column in source[table.name].columns if column not in shared]
        added = [
            column
            for column in target[table.name].columns
            if column not in set(source[table.name].columns) and column not in set(table.primary_key)
        ]
        if dropped:
            warnings.append(
                f"{table.name}: the source has columns the target does not ({', '.join(dropped)}); "
                "their values are not copied."
            )
        if added:
            warnings.append(
                f"{table.name}: the target has columns the source does not ({', '.join(added)}); "
                "they keep their defaults."
            )
    return warnings


def media_plans(
    shapes: dict[str, TableShape], media: dict[str, tuple[str, ...]]
) -> list[TablePlan]:
    """Return a plan just for the tables that hold file references.

    ``--media-only`` runs after the rows are already in the target, so it reads
    the shape from one database only.
    """
    return [
        TablePlan(name, "public", shapes[name].columns, shapes[name].primary_key, media_columns=columns)
        for name, columns in sorted(media.items())
        if name in shapes and columns
    ]


def count_rows(conn: psycopg.Connection, schema: str, table: str) -> int:
    """Return the number of rows in ``table``."""
    with conn.cursor() as cur:
        cur.execute(sql.SQL("SELECT count(*) FROM {table}").format(table=qualified(schema, table)))
        return int(cur.fetchone()[0])


# ---------------------------------------------------------------------------
# Row copying
# ---------------------------------------------------------------------------


@dataclass
class TableResult:
    """What happened to one table."""

    table: str
    total: int = 0
    inserted: int = 0
    conflicts: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    deferred_resolved: int = 0

    @property
    def ok(self) -> bool:
        return not self.failures

    def summary(self) -> str:
        parts = [f"{self.inserted}/{self.total} rows"]
        if self.conflicts:
            parts.append(f"{len(self.conflicts)} already present")
        if self.deferred_resolved:
            parts.append(f"{self.deferred_resolved} late foreign keys resolved")
        if self.failures:
            parts.append(f"{len(self.failures)} failed")
        return f"{self.table}: " + ", ".join(parts)


def insert_statement(
    plan: TablePlan, row_count: int, *, keep_existing_rows: bool, skip_new_rows: bool
) -> sql.Composed:
    """Return the parameterized INSERT for a batch of ``row_count`` rows.

    Two Postgres clauses do the policy work, so no row is ever silently
    overwritten:

    * ``ON CONFLICT DO NOTHING`` -- an id that is already in the target is
      left exactly as it is.
    * ``ON CONFLICT DO UPDATE`` -- only when ``keep_existing_rows`` is off, which
      lets a primary key the source does not even have (a table the target's
      own migration already filled) be written as well.

    ``RETURNING 1`` makes the count exact; without it "inserted" could only be
    guessed from the batch size.
    """
    row_placeholder = sql.SQL("({})").format(
        sql.SQL(", ").join(sql.Placeholder() for _ in plan.columns)
    )
    statement = sql.SQL("INSERT INTO {table} ({columns}) VALUES {values}").format(
        table=qualified(plan.schema, plan.name),
        columns=sql.SQL(", ").join(sql.Identifier(column) for column in plan.columns),
        values=sql.SQL(", ").join(row_placeholder for _ in range(row_count)),
    )
    if plan.primary_key:
        keys = sql.SQL(", ").join(sql.Identifier(column) for column in plan.primary_key)
        writable = [column for column in plan.columns if column not in set(plan.primary_key)]
        if skip_new_rows:
            if writable and not keep_existing_rows:
                assignments = sql.SQL(", ").join(
                    sql.SQL("{column} = EXCLUDED.{column}").format(column=sql.Identifier(column))
                    for column in writable
                )
                statement = statement + sql.SQL(
                    " ON CONFLICT ({keys}) DO UPDATE SET {assignments}"
                ).format(keys=keys, assignments=assignments)
            else:
                statement = statement + sql.SQL(" ON CONFLICT ({keys}) DO NOTHING").format(keys=keys)
    return statement + sql.SQL(" RETURNING 1")


def batched(rows: Iterable[Sequence], size: int) -> Iterator[list[Sequence]]:
    """Yield consecutive groups of ``size`` rows."""
    batch: list[Sequence] = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def classify_error(error: psycopg.Error) -> str:
    """Return ``"conflict"``, ``"missing_parent"`` or ``"invalid"`` for one error.

    A unique violation means the row's id is already in the target; a foreign
    key violation means its parent has simply not been copied yet, which the
    caller retries.  Anything else is a real problem with the row.
    """
    if isinstance(error, psycopg.errors.UniqueViolation):
        return "conflict"
    if isinstance(error, psycopg.errors.ForeignKeyViolation):
        return "missing_parent"
    return "invalid"


def describe_failure(error: Exception, row: Sequence, plan: TablePlan) -> str:
    """Render a failed row as one line the operator can act on."""
    diag = getattr(error, "diag", None)
    detail = (getattr(diag, "message_primary", None) or str(error)).strip()
    if not plan.primary_key:
        return f"{plan.name} (no primary key, values started {tuple(row[:4])!r}): {detail}"
    positions = [plan.columns.index(column) for column in plan.primary_key]
    key = ", ".join(
        f"{column}={row[position]!r}" for column, position in zip(plan.primary_key, positions)
    )
    return f"{plan.name} ({key}): {detail}"


class TableCopier:
    """Copy the rows of one table, primary keys included.

    Reads are paged by primary key rather than done through a named cursor:
    Neon's PgBouncer endpoint does not keep server-side cursors alive between
    statements (`conf/db.py` disables them for the same reason).
    """

    def __init__(
        self,
        source: psycopg.Connection,
        target: psycopg.Connection,
        plan: TablePlan,
        *,
        batch_size: int = DEFAULT_BATCH_SIZE,
        merge: bool = False,
        dry_run: bool = False,
        progress: Callable[[str], None] | None = None,
    ):
        self.source = source
        self.target = target
        self.plan = plan
        self.batch_size = max(1, int(batch_size))
        self.merge = merge
        self.dry_run = dry_run
        self.progress = progress or (lambda message: None)
        self._statements: dict[tuple, sql.Composed] = {}
        self.result = TableResult(table=plan.name)

    # ---------------------------------------------------------------- reading

    def _select_rows(self) -> Iterator[Sequence]:
        """Stream the source rows of this table."""
        columns = sql.SQL(", ").join(sql.Identifier(column) for column in self.plan.columns)
        base = sql.SQL("SELECT {columns} FROM {table}").format(
            columns=columns, table=qualified(self.plan.schema, self.plan.name)
        )
        key = self.plan.single_key
        with self.source.cursor() as cur:
            if not key:
                cur.execute(base)
                yield from cur.fetchall()
                return
            position = self.plan.columns.index(key)
            last: object | None = None
            while True:
                if last is None:
                    cur.execute(
                        base + sql.SQL(" ORDER BY {key} LIMIT %s").format(key=sql.Identifier(key)),
                        (self.batch_size,),
                    )
                else:
                    cur.execute(
                        base
                        + sql.SQL(" WHERE {key} > %s ORDER BY {key} LIMIT %s").format(key=sql.Identifier(key)),
                        (last, self.batch_size),
                    )
                rows = cur.fetchall()
                if not rows:
                    return
                yield from rows
                last = rows[-1][position]

    # ---------------------------------------------------------------- writing

    def _statement(self, row_count: int, policies: tuple[bool, bool]) -> sql.Composed:
        """Return (and remember) the INSERT for a batch of this size and policy."""
        key = (row_count, policies)
        if key not in self._statements:
            self._statements[key] = insert_statement(
                self.plan, row_count, keep_existing_rows=policies[0], skip_new_rows=policies[1]
            )
        return self._statements[key]

    def _insert_batch(self, batch: list[Sequence], policies: tuple[bool, bool]) -> int:
        """Insert one batch in its own transaction and return the rows written."""
        statement = self._statement(len(batch), policies)
        params = [value for row in batch for value in row]
        with self.target.transaction():
            with self.target.cursor() as cur:
                cur.execute(statement, params)
                return len(cur.fetchall())

    def _insert_one_by_one(self, batch: list[Sequence], retry: list[Sequence]) -> None:
        """Insert the rows of a failed batch singly and sort out what went wrong."""
        for row in batch:
            try:
                self.result.inserted += self._insert_batch([row], self._policies())
            except psycopg.Error as exc:
                kind = classify_error(exc)
                if kind == "conflict":
                    # The id already exists in the target.  In --merge that is
                    # the intended no-op; without it the row is being skipped.
                    if not self.merge:
                        self.result.conflicts.append(describe_failure(exc, row, self.plan))
                elif kind == "missing_parent":
                    retry.append(row)
                else:
                    self.result.failures.append(describe_failure(exc, row, self.plan))

    def _policies(self) -> tuple[bool, bool]:
        """Return ``(keep_existing, any_change)`` for ``insert_statement``.

        A plain copy never overwrites or extends a target row, so both flags
        are off; ``--merge`` leaves existing rows untouched but lets a primary
        key the target's own migrations created be written too.
        """
        return (True, self.merge)

    def _insert_rows(self, rows: list[Sequence], retry: list[Sequence]) -> None:
        """Write ``rows`` in batches, collecting the rows to retry at the end."""
        for batch in batched(rows, self.batch_size):
            try:
                self.result.inserted += self._insert_batch(batch, self._policies())
            except (psycopg.errors.IntegrityError, psycopg.errors.DataError) as exc:
                # Only row-level problems are worth a per-row retry; a dropped
                # connection or a missing table would just fail 500 more times.
                logger.debug("%s: a batch of %d failed (%s); retrying row by row", self.plan.name, len(batch), exc)
                self._insert_one_by_one(batch, retry)
            self.progress(self.result.summary())

    # ------------------------------------------------------------------- main

    def run(self) -> TableResult:
        """Copy the whole table, then move its id sequence past the copies."""
        deferred: list[Sequence] = []
        for row in self._select_rows():
            self.result.total += 1
            if self.dry_run:
                continue
            deferred.append(row)
            if len(deferred) >= self.batch_size:
                batch, deferred = deferred, []
                self._insert_rows(batch, deferred)
        if self.dry_run or not self.result.total:
            return self.result

        if deferred:
            batch, deferred = deferred, []
            self._insert_rows(batch, deferred)

        passes = 0
        while deferred and passes < MAX_DEFERRED_PASSES:
            passes += 1
            batch, deferred = deferred, []
            before = self.result.inserted
            self._insert_rows(batch, deferred)
            self.result.deferred_resolved += self.result.inserted - before
        for row in deferred:
            self.result.failures.append(
                describe_failure(MigrationError("a referenced row is missing after all retries"), row, self.plan)
            )
        self.sync_sequence()
        return self.result

    def sync_sequence(self) -> None:
        """Point the table's id sequence past the highest copied id.

        Primary keys are copied verbatim, so the sequence that generates them
        is still at 1; without this the first insert after the import collides
        with data that is already there.
        """
        column = self.plan.serial_column
        if not column or self.dry_run:
            return
        with self.target.transaction():
            with self.target.cursor() as cur:
                cur.execute(
                    "SELECT pg_get_serial_sequence(%s, %s)",
                    (f"{self.plan.schema}.{self.plan.name}", column),
                )
                row = cur.fetchone()
                sequence = row[0] if row else None
                if not sequence:
                    return
                cur.execute(
                    sql.SQL("SELECT COALESCE(MAX({column}), 0) FROM {table}").format(
                        column=sql.Identifier(column), table=qualified(self.plan.schema, self.plan.name)
                    )
                )
                highest = int(cur.fetchone()[0])
                if highest:
                    cur.execute("SELECT setval(%s, %s)", (sequence, highest))
                    logger.info("%s.%s sequence set to %d", self.plan.name, column, highest)


# ---------------------------------------------------------------------------
# Uploaded files
# ---------------------------------------------------------------------------


def supabase_object_path(value: str) -> str:
    """Return the object path inside a Supabase Storage public URL (``""`` otherwise)."""
    marker = value.find(SUPABASE_PUBLIC_MARKER)
    if marker < 0:
        return ""
    remainder = value[marker + len(SUPABASE_PUBLIC_MARKER) :]
    _bucket, _, path = remainder.partition("/")
    return path


def is_absolute_url(value: str) -> bool:
    return bool(urlparse(value or "").scheme)


@dataclass
class MediaSourceSpec:
    """Where uploaded files are read from."""

    base_url: str = ""
    bucket: str = ""
    service_key: str = ""
    directory: str = ""
    timeout: int = DEFAULT_MEDIA_TIMEOUT

    def describe(self) -> str:
        if self.directory:
            return f"local directory {self.directory}"
        return self.base_url or "not configured"


class MediaReader:
    """Fetch one uploaded file from the old deployment."""

    def __init__(self, spec: MediaSourceSpec, *, opener=urlopen):
        self.spec = spec
        self._opener = opener

    def url_for(self, reference: str) -> str:
        """Return the absolute URL of ``reference``."""
        if is_absolute_url(reference):
            return reference
        base = (self.spec.base_url or "").rstrip("/")
        if not base:
            raise MigrationError(
                "Uploaded files cannot be downloaded: set SUPABASE_STORAGE_URL to the project URL, "
                "e.g. https://abcdefgh.supabase.co (or pass --source-media-dir for a local copy)."
            )
        path = (supabase_object_path(reference) or reference.lstrip("/")).lstrip("/")
        if self.spec.bucket:
            return f"{base}{SUPABASE_PUBLIC_MARKER}{quote(self.spec.bucket)}/{quote(path)}"
        return urljoin(base + "/", quote(path))

    def read(self, reference: str) -> bytes:
        """Return the bytes of ``reference``, from disk or over HTTP."""
        if self.spec.directory:
            from pathlib import Path

            local = Path(self.spec.directory) / (supabase_object_path(reference) or reference.lstrip("/"))
            try:
                return local.read_bytes()
            except OSError as exc:
                raise MigrationError(f"{local} could not be read: {exc}") from exc

        request = Request(self.url_for(reference), headers=self._headers())
        try:
            with self._opener(request, timeout=self.spec.timeout) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code == 404:
                raise MigrationError(
                    f"{request.full_url} returned 404: the object is gone or its bucket is not public."
                ) from exc
            raise MigrationError(f"{request.full_url} returned HTTP {exc.code}.") from exc
        except URLError as exc:
            raise MigrationError(f"{request.full_url} could not be reached: {exc.reason}") from exc

    def _headers(self) -> dict:
        headers = {"user-agent": "project-nexus-import/1.0"}
        if self.spec.service_key:
            # A private bucket needs the key; a public one ignores it.
            headers["authorization"] = f"Bearer {self.spec.service_key}"
            headers["apikey"] = self.spec.service_key
        return headers


@dataclass
class MediaResult:
    """What happened to the uploaded files."""

    found: int = 0
    copied: int = 0
    already_present: int = 0
    renamed: int = 0
    missing: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failed

    def summary(self) -> str:
        parts = [f"{self.found} references", f"{self.copied} uploaded", f"{self.already_present} already in the store"]
        if self.renamed:
            parts.append(f"{self.renamed} renamed in the database")
        if self.missing:
            parts.append(f"{len(self.missing)} missing at the source")
        if self.failed:
            parts.append(f"{len(self.failed)} failed")
        return ", ".join(parts)


def collect_media_references(
    conn: psycopg.Connection, plans: Sequence[TablePlan]
) -> list[tuple[str, str, str]]:
    """Return ``(table, column, reference)`` for every non-empty file reference."""
    found: list[tuple[str, str, str]] = []
    for plan in plans:
        if not plan.media_columns:
            continue
        with conn.cursor() as cur:
            for column in plan.media_columns:
                cur.execute(
                    sql.SQL(
                        "SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL AND {column} <> ''"
                    ).format(column=sql.Identifier(column), table=qualified(plan.schema, plan.name))
                )
                found.extend((plan.name, column, row[0]) for row in cur.fetchall())
    return found


class MediaUploader:
    """Store the files the database points at in the deployment's backend.

    Files keep their name whenever the backend allows it, so the value in the
    column stays valid.  Vercel Blob normally appends a random suffix to make
    every upload immutable and S3 refuses to overwrite an object; in those
    cases the new name is what gets written back, which is why the column is
    updated rather than the file silently becoming unreachable.
    """

    def __init__(
        self,
        reader: MediaReader,
        target: psycopg.Connection,
        *,
        storage=None,
        overwrite: bool = False,
        dry_run: bool = False,
    ):
        self.reader = reader
        self.target = target
        self.storage = storage
        self.overwrite = overwrite
        self.dry_run = dry_run
        self._rename_allowed = True
        self.result = MediaResult()

    def _get_storage(self):
        if self.storage is None:
            from django.core.files.storage import default_storage

            self.storage = default_storage
        return self.storage

    def _keep_name(self, storage) -> None:
        """Turn off Blob's random suffix so the copy keeps the database's name."""
        from conf.blob_storage import VercelBlobStorage

        if isinstance(storage, VercelBlobStorage):
            storage.add_random_suffix = False

    @staticmethod
    def _name_for(reference: str) -> str:
        return (supabase_object_path(reference) or reference.lstrip("/")).strip("/")

    def copy(self, table: str, column: str, reference: str) -> None:
        """Copy one file and rewrite the reference when its name had to change."""
        name = self._name_for(reference)
        if not name:
            return
        self.result.found += 1
        if self.dry_run:
            return

        storage = self._get_storage()
        self._keep_name(storage)
        if not self.overwrite:
            try:
                if storage.exists(name):
                    self.result.already_present += 1
                    return
            except OSError as exc:  # pragma: no cover - storage outage
                logger.warning("Could not check whether %s exists: %s", name, exc)

        try:
            body = self.reader.read(reference)
        except MigrationError as exc:
            self.result.missing.append(f"{table}.{column}: {reference} ({exc})")
            return

        try:
            saved = storage.save(name, self._content(name, body))
        except OSError as exc:
            self.result.failed.append(f"{table}.{column}: {reference} ({exc})")
            return

        self.result.copied += 1
        if saved and saved != name:
            self._rewrite(table, column, reference, saved)

    @staticmethod
    def _content(name: str, body: bytes):
        """Return the upload object, with a guessed content type for Blob."""
        from django.core.files.base import ContentFile

        content = ContentFile(body, name=name)
        content.content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        return content

    def _rewrite(self, table: str, column: str, old: str, new: str) -> None:
        """Point every reference to ``old`` at ``new`` in that table and column."""
        statement = sql.SQL("UPDATE {table} SET {column} = %s WHERE {column} = %s").format(
            table=qualified(*split_qualified(table)), column=sql.Identifier(column)
        )
        with self.target.transaction():
            with self.target.cursor() as cur:
                cur.execute(statement, (new, old))
                self.result.renamed += max(cur.rowcount, 0)

# ---------------------------------------------------------------------------
# Media copy driver
# ---------------------------------------------------------------------------


@dataclass
class MediaCopyReport:
    """The outcome of copying every referenced file."""

    references: list[tuple[str, str, str]] = field(default_factory=list)
    result: MediaResult | None = None

    @property
    def succeeded(self) -> bool:
        return self.result is not None and self.result.ok


def copy_referenced_files(
    target: psycopg.Connection,
    plans: Sequence[TablePlan],
    reader: MediaReader,
    *,
    storage=None,
    overwrite: bool = False,
    dry_run: bool = False,
    progress: Callable[[str], None] | None = None,
) -> MediaCopyReport:
    """Copy every file the database points at and report what happened.

    Kept here rather than in the command because the rule it implements — the
    database reference must never outlive the file — is part of the migration
    contract, not of the command-line surface.
    """
    references = collect_media_references(target, plans)
    if not references or dry_run:
        return MediaCopyReport(references=references, result=MediaResult(found=len(references)))

    uploader = MediaUploader(reader, target, storage=storage, overwrite=overwrite)
    for index, (table, column, reference) in enumerate(references, start=1):
        uploader.copy(table, column, reference)
        if progress and index % 10 == 0:
            progress(uploader.result.summary())
    return MediaCopyReport(references=references, result=uploader.result)
