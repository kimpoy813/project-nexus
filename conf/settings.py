"""
Django settings for conf project.

Deployment target: Vercel (Python function + CDN) with Neon PostgreSQL.
- DATABASE_URL holds the Neon connection string (the pooled one).
- Uploaded media lives in Vercel Blob (BLOB_READ_WRITE_TOKEN) or, optionally,
  in any S3-compatible bucket.
- Keep secrets in environment variables, never in source code.
"""

from pathlib import Path
import os

from conf.db import build_database_config, is_serverless
from conf.storage_config import (
    PROVIDER_LOCAL,
    PROVIDER_S3,
    PROVIDER_VERCEL,
    build_storage_config,
)

BASE_DIR = Path(__file__).resolve().parent.parent

# Load a project-local .env into the environment, so the README's
# `cp .env.example .env` flow actually works. Variables already present in the
# environment are never overridden: real deployments (Vercel, CI, shells that
# export) keep exactly what they set. Blank lines and `#` comments are skipped;
# values may be optionally quote-wrapped.
_env_file = BASE_DIR / ".env"
if _env_file.is_file():
    for _line in _env_file.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _key, _, _value = _line.partition("=")
        _key, _value = _key.strip(), _value.strip()
        if len(_value) >= 2 and _value[0] == _value[-1] and _value[0] in "\"'":
            _value = _value[1:-1]
        if _key:
            os.environ.setdefault(_key, _value)


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name, default=""):
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# ==============================
# CORE / SECURITY
# ==============================

SECRET_KEY = os.environ.get(
    "SECRET_KEY",
    "django-insecure-dev-only-change-this-in-production",
)

# Default to False so an unset or misspelled DEBUG in production can never
# expose stack traces, settings, and local variables to visitors.
# Local development opts in explicitly via .env or the environment.
DEBUG = env_bool("DEBUG", False)

IS_SERVERLESS = is_serverless(os.environ)

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS", "localhost,127.0.0.1")
# Django validates the complete Origin (scheme, host, and port) for unsafe
# requests.  Include the standard local development origins so the login form
# works when run with `python manage.py runserver` at localhost:8000. Deployments
# should set CSRF_TRUSTED_ORIGINS explicitly with their HTTPS public URLs.
CSRF_TRUSTED_ORIGINS = env_list(
    "CSRF_TRUSTED_ORIGINS",
    "http://localhost:8000,http://127.0.0.1:8000",
)

# Vercel injects the deployment's own hostname for every build: VERCEL_URL is
# the unique deployment (and preview) host, VERCEL_PROJECT_PRODUCTION_URL the
# stable production domain. Trusting them keeps preview deployments working
# without a wildcard host, which would accept every *.vercel.app site.
VERCEL_HOSTNAMES = [
    host
    for host in (
        os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "").strip(),
        os.environ.get("VERCEL_BRANCH_URL", "").strip(),
        os.environ.get("VERCEL_URL", "").strip(),
    )
    if host
]
for _hostname in VERCEL_HOSTNAMES:
    if _hostname not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_hostname)
    _origin = f"https://{_hostname}"
    if _origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_origin)


# ==============================
# APPLICATIONS
# ==============================

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django_ckeditor_5",
    "details",
    "accounts",
    "axes",
    "proposals",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "conf.oidc.OidcTokenMiddleware",
    "accounts.middleware.SiteControlMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    # Must run after MessageMiddleware so an oversized upload can return a safe
    # redirect with the limit instead of the platform's connection reset.
    "accounts.middleware.UploadSizeLimitMiddleware",
    # Must run after MessageMiddleware so failed uploads can return a safe
    # redirect with a user-facing message instead of an unhandled 500.
    "accounts.middleware.UploadStorageErrorMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "accounts.middleware.InactiveLogoutMiddleware",
    "axes.middleware.AxesMiddleware",
]

ROOT_URLCONF = "conf.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "accounts.context_processors.site_configuration",
                "accounts.context_processors.skeleton_variant",
                "accounts.context_processors.undo_bar",
                "accounts.context_processors.upload_limits",
            ],
        },
    },
]

WSGI_APPLICATION = "conf.wsgi.application"


# ==============================
# DATABASE (Neon PostgreSQL)
# ==============================
# Local default: SQLite at BASE_DIR/db.sqlite3.
# Production: DATABASE_URL holds Neon's *pooled* connection string, e.g.
#   postgresql://USER:PASSWORD@ep-cool-name-123456-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require
#
# conf/db.py explains why the pooled host, sslmode and
# DISABLE_SERVER_SIDE_CURSORS matter on Vercel. The parsed result is exposed as
# DATABASE_* below so `manage.py check` and the deployment docs can quote it.

DATABASE = build_database_config(os.environ, BASE_DIR)
DATABASES = {"default": DATABASE.as_django()}
DATABASE_URL_CONFIGURED = bool(DATABASE.url)
DATABASE_CONFIGURATION_WARNINGS = DATABASE.warnings
DATABASE_CONFIGURATION_ERROR = " ".join(DATABASE.errors)


# ==============================
# PASSWORD VALIDATION
# ==============================

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# ==============================
# INTERNATIONALIZATION
# ==============================

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Manila"
USE_I18N = True
USE_TZ = True


# ==============================
# RICH TEXT EDITOR (CKEditor 5)
# ==============================
# Used by the admin Page Content editor (Home, Services, Reports, Achievements).

CKEDITOR_5_FILE_STORAGE = None  # fall back to DEFAULT_FILE_STORAGE / STORAGES
CKEDITOR_5_UPLOAD_FILE_TYPES = ["jpeg", "jpg", "png", "gif", "webp", "svg"]

_CKEDITOR_5_TOOLBAR = [
    "heading", "|",
    "bold", "italic", "underline", "link", "|",
    "bulletedList", "numberedList", "|",
    "outdent", "indent", "|",
    "blockQuote", "insertTable", "imageUpload", "|",
    "undo", "redo", "|",
    "sourceEditing",
]

CKEDITOR_5_CONFIGS = {
    "default": {
        "toolbar": _CKEDITOR_5_TOOLBAR,
        "height": 320,
        "image": {
            "toolbar": [
                "imageTextAlternative",
                "imageStyle:alignLeft",
                "imageStyle:full",
                "imageStyle:alignRight",
            ],
        },
        "table": {
            "contentToolbar": ["tableColumn", "tableRow", "mergeTableCells"],
        },
        "link": {"addTargetToExternalLinks": True},
    },
}


# ==============================
# STATIC FILES
# ==============================

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]


# ==============================
# MEDIA / FILE UPLOAD STORAGE
# ==============================
# Local default: filesystem under MEDIA_ROOT (development only).
#
# Production: **Vercel Blob**, the object store of the platform this project
# deploys to. Connecting a store to the project in the Vercel dashboard sets
# BLOB_STORE_ID and Vercel signs each upload with the invocation's short-lived
# OIDC token (conf/oidc.py). An older connection that injects
# BLOB_READ_WRITE_TOKEN works too. `MEDIA_STORAGE_BACKEND` may be left on its
# default of "auto".
#
# Optional: any S3-compatible bucket (AWS S3, Cloudflare R2, Backblaze B2,
# MinIO, ...) by setting MEDIA_STORAGE_BACKEND=s3 plus S3_BUCKET,
# S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY, S3_REGION_NAME and S3_ENDPOINT_URL.
# Install the extra dependency in that case: pip install "django-storages[s3]".
#
# Values are validated by conf/storage_config.py. When something is missing or
# malformed the upload views refuse to write files and
# MEDIA_STORAGE_CONFIGURATION_ERROR explains what to fix: accepting an upload
# that then disappears from /tmp is worse than a clear error.
# Run `python manage.py check_file_storage` to test a live configuration.

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
#: True when uploaded files are streamed by this application (conf/media_views.py)
#: instead of being linked straight at the storage provider's own hostname. Set
#: below for a private Vercel Blob store, whose host only answers a request
#: signed with the store credential - a browser cannot sign one, so an <img src>
#: pointed at it is a 404.
MEDIA_SERVED_BY_APP = False

STORAGES = {
    "staticfiles": {
        # DEBUG serves files straight from the source folders via runserver's
        # finders, so local work needs no collectstatic (unhashed names — the
        # hashed manifest entries only exist in STATIC_ROOT). Production keeps
        # WhiteNoise's hashed + compressed manifest, which also answers the
        # requests Vercel's CDN does not have a file for.
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}

MEDIA_STORAGE = build_storage_config(os.environ)
MEDIA_STORAGE_PROVIDER = MEDIA_STORAGE.provider
MEDIA_STORAGE_IS_REMOTE = MEDIA_STORAGE.is_remote
MEDIA_STORAGE_CONFIGURATION_WARNINGS = MEDIA_STORAGE.warnings
# Fatal problems. Upload views and the upload middleware refuse to write files
# while this is set, so nothing lands on the function's ephemeral filesystem.
MEDIA_STORAGE_CONFIGURATION_ERROR = " ".join(MEDIA_STORAGE.errors)

if MEDIA_STORAGE_PROVIDER == PROVIDER_VERCEL and MEDIA_STORAGE.is_usable:
    STORAGES["default"] = {
        "BACKEND": "conf.blob_storage.VercelBlobStorage",
        "OPTIONS": {
            "token": MEDIA_STORAGE.blob_token,
            # Empty for OIDC connections: the store id selects the store and
            # Vercel's per-request identity token signs the upload.
            "store_id": MEDIA_STORAGE.blob_store_id,
            "base_url": MEDIA_STORAGE.blob_public_url,
            # Uploads get a random suffix (Vercel's own default), which makes
            # every file immutable and safe to cache forever at the CDN edge.
            "add_random_suffix": True,
            # The store's own access mode. The API refuses a write that asks for
            # the other mode, and the mode also picks the hostname the file is
            # served from, so reads depend on it too.
            "access": MEDIA_STORAGE.blob_access,
            "cache_control_max_age": int(
                os.environ.get("BLOB_CACHE_CONTROL_MAX_AGE", "86400")
            ),
            "api_url": os.environ.get("VERCEL_BLOB_API_URL", "")
            or "https://vercel.com/api/blob",
        },
    }
    if MEDIA_STORAGE.is_publicly_readable:
        MEDIA_URL = f"{MEDIA_STORAGE.blob_public_url}/"
    else:
        # A private store's hostname rejects an anonymous request, so linking at
        # it would leave every uploaded image broken on the public pages. The
        # application streams the bytes instead, signing the read itself.
        MEDIA_SERVED_BY_APP = True
elif MEDIA_STORAGE_PROVIDER == PROVIDER_S3 and MEDIA_STORAGE.is_usable:
    S3_STORAGE_BUCKET = MEDIA_STORAGE.bucket
    S3_STORAGE_ENDPOINT_URL = MEDIA_STORAGE.endpoint_url
    S3_STORAGE_REGION_NAME = MEDIA_STORAGE.region_name

    s3_options = {
        "bucket_name": MEDIA_STORAGE.bucket,
        "access_key": MEDIA_STORAGE.access_key,
        "secret_key": MEDIA_STORAGE.secret_key,
        "region_name": MEDIA_STORAGE.region_name,
        "addressing_style": MEDIA_STORAGE.addressing_style,
        "file_overwrite": False,
        "querystring_auth": False,
        "object_parameters": {"CacheControl": "max-age=86400"},
    }
    if MEDIA_STORAGE.endpoint_url:
        s3_options["endpoint_url"] = MEDIA_STORAGE.endpoint_url

    try:
        from botocore.config import Config as _BotoConfig
    except ImportError:
        # django-storages needs boto3, which is only installed for S3
        # deployments (`pip install "django-storages[s3]"`). Fail loudly instead
        # of selecting a backend that cannot import.
        MEDIA_STORAGE_CONFIGURATION_ERROR = (
            "S3 storage is selected but boto3/django-storages are not installed. "
            'Run `pip install "django-storages[s3]"` or switch to Vercel Blob.'
        )
    else:
        s3_options["client_config"] = _BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": MEDIA_STORAGE.addressing_style},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            connect_timeout=10,
            read_timeout=60,
            retries={"max_attempts": 3, "mode": "standard"},
        )
        if MEDIA_STORAGE.public_url:
            s3_options["custom_domain"] = MEDIA_STORAGE.custom_domain
            # django-storages defaults url_protocol to https: and ignores the
            # scheme of MEDIA_URL when a custom domain is set, which would break
            # local S3-compatible servers served over plain http.
            s3_options["url_protocol"] = MEDIA_STORAGE.public_url_scheme
            MEDIA_URL = f"{MEDIA_STORAGE.public_url}/"

        STORAGES["default"] = {
            "BACKEND": "storages.backends.s3.S3Storage",
            "OPTIONS": s3_options,
        }
else:
    # Local development. The upload views block new file writes when
    # MEDIA_STORAGE_CONFIGURATION_ERROR is set, so templates are never silently
    # placed on a filesystem that disappears with the next deployment.
    STORAGES["default"] = {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    }


# ==============================
# UPLOAD LIMITS
# ==============================
# Vercel rejects request bodies above 4.5 MB before Django ever sees them, which
# looks like a broken form rather than a size limit. The same value is enforced
# here so the user gets an explanation, and so local development behaves like
# production. Raise it only if the platform limit is raised as well.
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(4 * 1024 * 1024)))
FILE_UPLOAD_MAX_MEMORY_SIZE = min(MAX_UPLOAD_BYTES, 2_621_440)
DATA_UPLOAD_MAX_MEMORY_SIZE = MAX_UPLOAD_BYTES

# ==============================
# AUTH / SESSIONS
# ==============================

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard_redirect"
LOGOUT_REDIRECT_URL = "details_page"

AUTHENTICATION_BACKENDS = [
    "axes.backends.AxesStandaloneBackend",
    "django.contrib.auth.backends.ModelBackend",
]

AXES_FAILURE_LIMIT = int(os.environ.get("AXES_FAILURE_LIMIT", "5"))
AXES_COOLOFF_TIME = int(os.environ.get("AXES_COOLOFF_TIME", "1"))  # hours

SESSION_ENGINE = "django.contrib.sessions.backends.db"
IDLE_TIMEOUT_SECONDS = max(60, int(os.environ.get("IDLE_TIMEOUT_SECONDS", "600")))
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_COOKIE_AGE", str(IDLE_TIMEOUT_SECONDS)))
SESSION_SAVE_EVERY_REQUEST = True


# ==============================
# EMAIL
# ==============================

EMAIL_BACKEND = os.environ.get("EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.environ.get("EMAIL_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.environ.get("EMAIL_PORT", "587"))
EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", True)
EMAIL_HOST_USER = os.environ.get("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.environ.get("EMAIL_HOST_PASSWORD", "")
DEFAULT_FROM_EMAIL = os.environ.get(
    "DEFAULT_FROM_EMAIL",
    f"NExUS System <{EMAIL_HOST_USER or 'no-reply@example.com'}>",
)


# ==============================
# PRODUCTION SECURITY SWITCHES
# ==============================

# Vercel terminates TLS and forwards the original scheme in X-Forwarded-Proto.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", IS_SERVERLESS)
SESSION_COOKIE_SECURE = env_bool("SESSION_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_SECURE = env_bool("CSRF_COOKIE_SECURE", not DEBUG)
CSRF_COOKIE_HTTPONLY = env_bool("CSRF_COOKIE_HTTPONLY", False)
CSRF_USE_SESSIONS = env_bool("CSRF_USE_SESSIONS", False)
CSRF_COOKIE_SAMESITE = os.environ.get("CSRF_COOKIE_SAMESITE", "Lax")


# ==============================
# LOGGING
# ==============================
# Without this, Django's default configuration discards application logs
# entirely outside of DEBUG, so a swallowed exception left no trace at all.
# Everything goes to stdout, which is what Vercel's function logs capture.

LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO").upper()

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{asctime} {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
    "loggers": {
        # Application loggers. Use logging.getLogger(__name__) in each module.
        "accounts": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "proposals": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        "details": {"handlers": ["console"], "level": LOG_LEVEL, "propagate": False},
        # Unhandled view exceptions.
        "django.request": {"handlers": ["console"], "level": "ERROR", "propagate": False},
    },
}

# Preserve the existing schema explicitly instead of Django inferring PK types.
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"


# ==============================
# DEPLOYMENT CHECKS
# ==============================
# `manage.py check` reports a missing DATABASE_URL or a broken media-storage
# configuration instead of letting the first request (or upload) fail.
from conf import checks as _deployment_checks  # noqa: E402,F401  (registers system checks)
