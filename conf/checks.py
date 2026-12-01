"""Deployment checks that run with ``manage.py check``.

A Vercel function that boots with an empty ``DATABASE_URL`` or an unusable media
store still answers requests — it just serves SQLite in /tmp and drops uploads.
These checks turn that into a build-time (``manage.py check``) or CI failure
with the same explanation the deployment docs give.
"""

from django.conf import settings
from django.core.checks import Error, Tags, Warning, register

INSECURE_SECRET_KEY = "django-insecure-dev-only-change-this-in-production"

LOCAL_HOSTS = {"localhost", "127.0.0.1", "[::1]", "0.0.0.0", "testserver"}


@register(Tags.database)
def check_database_configuration(app_configs, **kwargs):
    """Report a missing or malformed Neon connection string."""
    messages = []
    error = getattr(settings, "DATABASE_CONFIGURATION_ERROR", "")
    if error:
        messages.append(Error(error, id="nexus.E001"))

    for warning in getattr(settings, "DATABASE_CONFIGURATION_WARNINGS", ()):
        messages.append(Warning(warning, id="nexus.W001"))
    return messages


@register(Tags.files)
def check_media_storage_configuration(app_configs, **kwargs):
    """Report an unusable Vercel Blob / S3 configuration."""
    messages = []
    error = getattr(settings, "MEDIA_STORAGE_CONFIGURATION_ERROR", "")
    if error and not getattr(settings, "DEBUG", False):
        messages.append(Error(error, id="nexus.E002"))
    elif error:
        messages.append(Warning(error, id="nexus.W002"))

    for warning in getattr(settings, "MEDIA_STORAGE_CONFIGURATION_WARNINGS", ()):
        messages.append(Warning(warning, id="nexus.W003"))

    if (
        getattr(settings, "IS_SERVERLESS", False)
        and not getattr(settings, "DEBUG", False)
        and not getattr(settings, "MEDIA_STORAGE_IS_REMOTE", False)
    ):
        messages.append(
            Error(
                "Uploads are configured for the local filesystem on a serverless "
                "deployment, where /tmp is discarded. Connect a Vercel Blob store "
                "(Storage -> Blob, which sets BLOB_STORE_ID) or configure the S3_* "
                "variables.",
                id="nexus.E003",
            )
        )
    return messages


@register(Tags.security)
def check_production_secrets(app_configs, **kwargs):
    """Catch the two settings that make a public deployment unsafe."""
    messages = []
    if not getattr(settings, "IS_SERVERLESS", False):
        return messages

    if getattr(settings, "SECRET_KEY", "") == INSECURE_SECRET_KEY:
        messages.append(
            Error(
                "SECRET_KEY is still the development default. Every session cookie and "
                "password-reset token would be forgeable. Set SECRET_KEY in the Vercel "
                "project's environment variables.",
                id="nexus.E004",
            )
        )

    if getattr(settings, "DEBUG", False):
        messages.append(
            Error(
                "DEBUG=True on a deployed function exposes stack traces, settings and "
                "local variables to visitors. Unset DEBUG in the Vercel environment.",
                id="nexus.E005",
            )
        )

    hosts = set(getattr(settings, "ALLOWED_HOSTS", ()))
    if hosts and hosts <= LOCAL_HOSTS and (settings.ALLOWED_HOSTS == list(LOCAL_HOSTS) or not hosts - LOCAL_HOSTS):
        messages.append(
            Warning(
                "ALLOWED_HOSTS only contains local hostnames. Set ALLOWED_HOSTS to the "
                "public domain (Vercel's own hostnames are added automatically).",
                id="nexus.W004",
            )
        )
    return messages
