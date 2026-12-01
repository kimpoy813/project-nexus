"""Database configuration, tuned for Neon Postgres on Vercel.

Serverless functions and long-lived web dynos need different connection
settings, and Neon's pooled endpoint is not a drop-in replacement for a direct
one.  The three failure modes this module prevents are:

* **Exhausted connections.**  Every Vercel invocation is a fresh process, so a
  persistent connection (``CONN_MAX_AGE``) is paid for on every cold start and
  never reused.  Neon's pooler (``-pooler`` host) is what keeps the connection
  count flat.
* **Broken named cursors.**  Django switches on server-side cursors for large
  querysets.  PgBouncer in transaction mode cannot keep a named cursor alive
  between statements, so ``DISABLE_SERVER_SIDE_CURSORS`` must be on whenever
  the pooled host is used.
* **Silent TLS downgrade.**  Neon only accepts TLS.  A connection string copied
  without ``sslmode`` makes psycopg fail with a generic "connection refused"
  message instead of a clear TLS error, so the mode is added here.

Everything is a pure function of the environment so the rules are unit-tested
without a database.
"""

import logging
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

#: Suffix of a Neon database host (``ep-cool-name-123456.us-east-2.aws.neon.tech``).
logger = logging.getLogger(__name__)

#: Suffix of a Neon database host (``ep-cool-name-123456.us-east-2.aws.neon.tech``).
NEON_HOST_SUFFIX = ".neon.tech"

#: Neon's pooling endpoint is the same host with ``-pooler`` added to the
#: endpoint id: ``ep-cool-name-123456-pooler.us-east-2.aws.neon.tech``.
NEON_POOLER_MARKER = "-pooler."

#: Facts that only make sense for a database reached over the network.
REMOTE_SUFFIXES = (".neon.tech", ".supabase.co", ".rds.amazonaws.com", ".render.com")

DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_STATEMENT_TIMEOUT_MS = 30_000
DEFAULT_KEEPALIVE_MAX_AGE = 600

#: Values that mean "the connection string was copied from the docs".
PLACEHOLDER_FRAGMENTS = (
    "user:password",
    "user:pass",
    "host:5432",
    "your-project",
    "project_ref",
    "changeme",
    "ep-xxx",
    "dbname",
)


@dataclass(frozen=True)
class DatabaseConfig:
    """Normalized database settings plus everything Django needs to connect."""

    url: str = ""
    engine: str = "django.db.backends.sqlite3"
    name: str = ""
    conn_max_age: int = 0
    conn_health_checks: bool = True
    disable_server_side_cursors: bool = False
    options: dict = field(default_factory=dict)
    warnings: tuple = ()
    errors: tuple = ()

    @property
    def is_remote(self):
        return self.engine == "django.db.backends.postgresql"

    @property
    def is_neon(self):
        return NEON_HOST_SUFFIX in (urlparse(self.url).hostname or "")

    @property
    def uses_pooler(self):
        return NEON_POOLER_MARKER in (urlparse(self.url).hostname or "")

    @property
    def host(self):
        return urlparse(self.url).hostname or ""

    def as_django(self):
        """Return the ``DATABASES['default']`` dictionary for these settings.

        The URL is split here rather than through dj-database-url so the
        deployment has one fewer runtime dependency and so the parsed query
        parameters (``sslmode`` and friends) reach psycopg as ``OPTIONS``.
        """
        if not self.is_remote:
            return {"ENGINE": self.engine, "NAME": self.name}

        parsed = urlparse(self.url)
        options = dict(self.options)
        options.update(dict(parse_qsl(parsed.query, keep_blank_values=True)))

        return {
            "ENGINE": self.engine,
            "NAME": unquote((parsed.path or "/postgres").lstrip("/")) or "postgres",
            "USER": unquote(parsed.username or ""),
            "PASSWORD": unquote(parsed.password or ""),
            "HOST": parsed.hostname or "",
            "PORT": str(parsed.port or ""),
            "CONN_MAX_AGE": self.conn_max_age,
            "CONN_HEALTH_CHECKS": self.conn_health_checks,
            "DISABLE_SERVER_SIDE_CURSORS": self.disable_server_side_cursors,
            "OPTIONS": options,
        }


def first_database_url(env):
    """Return the first configured connection string.

    Vercel's Neon integration writes ``DATABASE_URL``; older projects and some
    CI setups use ``POSTGRES_URL``.  ``DATABASE_URL_UNPOOLED`` is deliberately
    ignored here: it exists so migrations can bypass PgBouncer, not so the
    running application can.
    """
    for name in ("DATABASE_URL", "POSTGRES_URL", "NEON_DATABASE_URL"):
        value = clean(env.get(name))
        if value:
            return value
    return ""


def clean(value):
    """Strip whitespace and surrounding quotes copied from a dashboard."""
    value = (value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1].strip()
    return value


def normalize_url(url):
    """Normalize a Postgres URL and return ``(url, warnings)``.

    * ``postgres://`` is rewritten to ``postgresql://`` because psycopg only
      understands the latter.
    * ``sslmode`` is added for hosted providers, where it is mandatory.
    * ``channel_binding=require`` is dropped: Neon documents it for libpq, but
      the binary psycopg wheel bundles a libpq that may not support it, which
      turns a copy/paste detail into a connection failure.
    """
    warnings = []
    url = clean(url)
    if not url:
        return "", warnings

    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    query = parse_qsl(parsed.query, keep_blank_values=True)
    params = dict(query)

    if "channel_binding" in params:
        params.pop("channel_binding")
        warnings.append(
            "DATABASE_URL contained channel_binding; it was removed because the packaged "
            "libpq may not support it. TLS is still enforced with sslmode=require."
        )

    # Only providers known to require TLS get the parameter added: forcing it on
    # an arbitrary host would break a self-hosted server without TLS.
    if not params.get("sslmode") and host.endswith(REMOTE_SUFFIXES):
        params["sslmode"] = "require"
    elif params.get("sslmode") == "disable" and host.endswith(NEON_HOST_SUFFIX):
        warnings.append(
            "DATABASE_URL sets sslmode=disable, but Neon only accepts TLS connections. "
            "Remove sslmode=disable so the connection can use sslmode=require."
        )

    rebuilt = urlunparse(parsed._replace(query=urlencode(params)))
    return rebuilt, warnings


def build_database_config(env, base_dir, serverless=None):
    """Build the database settings for the current environment.

    ``serverless`` is inferred from Vercel's own environment variables
    (``VERCEL=1``) unless the caller passes an explicit value, which keeps the
    function usable from tests and from the build script.
    """
    if serverless is None:
        serverless = is_serverless(env)

    url, warnings = normalize_url(first_database_url(env))
    errors = []

    if not url:
        message = (
            "DATABASE_URL is not set, so the app is using a local SQLite file. "
            "Local development can keep doing that, but a deployed environment must set "
            "DATABASE_URL to the Neon connection string (Vercel dashboard -> Storage -> "
            "Neon -> .env.local, or the Neon integration's DATABASE_URL)."
        )
        if serverless:
            errors.append(message)
        else:
            warnings.append(message)
        return DatabaseConfig(
            engine="django.db.backends.sqlite3",
            name=str(base_dir / "db.sqlite3"),
            warnings=tuple(warnings),
            errors=tuple(errors),
        )

    parsed = urlparse(url)
    if parsed.scheme not in ("postgres", "postgresql"):
        return DatabaseConfig(
            engine="django.db.backends.sqlite3",
            name=str(base_dir / "db.sqlite3"),
            warnings=tuple(warnings),
            errors=(
                f"DATABASE_URL uses scheme '{parsed.scheme}'. This project runs on PostgreSQL "
                "(Neon); use a postgresql:// connection string.",
            ),
        )

    placeholder = next(
        (fragment for fragment in PLACEHOLDER_FRAGMENTS if fragment in url.lower()), ""
    )
    if placeholder:
        errors.append(
            f"DATABASE_URL still contains the placeholder '{placeholder}'. Copy the real "
            "connection string from the Neon dashboard (Connection details) or from the "
            "Vercel Neon integration."
        )

    host = (parsed.hostname or "").lower()
    is_neon = host.endswith(NEON_HOST_SUFFIX)
    uses_pooler = NEON_POOLER_MARKER in host

    if serverless and is_neon and not uses_pooler:
        warnings.append(
            f"DATABASE_URL points at Neon's direct host ({host}). Serverless functions open a "
            "new connection per invocation, which is what exhausts a Neon project's connection "
            "limit. Use the pooled connection string (the host that contains '-pooler')."
        )
    if not serverless and uses_pooler:
        warnings.append(
            "DATABASE_URL uses Neon's pooled host on a long-lived server. That works, but the "
            "direct connection string avoids a second network hop and supports named cursors."
        )

    conn_max_age = _conn_max_age(env, serverless)
    options = {
        "connect_timeout": _int_env(env, "DATABASE_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT),
        "application_name": env.get("DATABASE_APPLICATION_NAME", "nexus"),
        "options": f"-c statement_timeout={_int_env(env, 'DATABASE_STATEMENT_TIMEOUT_MS', DEFAULT_STATEMENT_TIMEOUT_MS)}",
    }
    if uses_pooler:
        # PgBouncer transaction mode does not preserve session state, and psycopg
        # rejects `options` passed through it.
        options.pop("options", None)

    return DatabaseConfig(
        url=url,
        engine="django.db.backends.postgresql",
        conn_max_age=conn_max_age,
        conn_health_checks=True,
        disable_server_side_cursors=uses_pooler,
        options=options,
        warnings=tuple(warnings),
        errors=tuple(errors),
    )


def is_serverless(env):
    """True on Vercel (and similar platforms) where the process is frozen."""
    if clean(env.get("SERVERLESS")).lower() in {"1", "true", "yes", "on"}:
        return True
    if clean(env.get("VERCEL")):
        return True
    return bool(clean(env.get("AWS_LAMBDA_FUNCTION_NAME")))


def _conn_max_age(env, serverless):
    """Persistent connections only help when the process outlives a request."""
    raw = clean(env.get("DATABASE_CONN_MAX_AGE"))
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            logger.debug("Ignoring non-numeric DATABASE_CONN_MAX_AGE=%r.", raw)
    if serverless:
        return 0
    return DEFAULT_KEEPALIVE_MAX_AGE


def _int_env(env, name, default):
    try:
        return max(1, int(clean(env.get(name)) or default))
    except ValueError:
        return default
