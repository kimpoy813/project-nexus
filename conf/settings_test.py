"""
Settings used when running the test suite.

Run with:
    python manage.py test --settings=conf.settings_test

Production settings are imported unchanged; only the pieces that make tests
slow, brittle, or dependent on external services are overridden.
"""

from . import settings as _production

# Django settings are the uppercase module attributes, so copying exactly those
# is equivalent to ``from .settings import *`` (the documented way to derive a
# settings module) without also dragging helper functions, imports and
# module-level state into a namespace Django will read.
globals().update(
    {name: value for name, value in vars(_production).items() if name.isupper()}
)


# ``CompressedManifestStaticFilesStorage`` requires ``collectstatic`` to have
# been run and raises on any missing entry, which would make every view test
# fail for reasons unrelated to the code under test.
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.InMemoryStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# Keep uploads out of the real media directory.
MEDIA_ROOT = BASE_DIR / "test-media"

# Fast, deterministic password hashing. The default PBKDF2 hasher dominates
# runtime once a suite creates more than a handful of users.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

# django-axes locks accounts after repeated failures, which interferes with
# tests that deliberately submit bad credentials.
AXES_ENABLED = False

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

# Tests assert on responses, not log output.
LOGGING_CONFIG = None

DEBUG = False
