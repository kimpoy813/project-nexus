"""Liveness endpoint for the platform and for deployments checks.

Vercel retries a function that fails to boot, and a Neon project that has run
out of connections looks exactly like a broken deployment from the outside.
``/healthz/`` separates the two: it proves the function started, that it can
reach Postgres, and which media backend is active.
"""

import logging

from django.conf import settings
from django.db import DatabaseError, connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)


@require_GET
@never_cache
def health_check(request):
    """Return ``200`` when the app can serve requests, ``503`` otherwise."""
    database_ok, database_detail = _check_database()
    storage_provider = getattr(settings, "MEDIA_STORAGE_PROVIDER", "local")
    storage_error = getattr(settings, "MEDIA_STORAGE_CONFIGURATION_ERROR", "")

    storage_ok = not storage_error
    payload = {
        "status": "ok" if database_ok and storage_ok else "degraded",
        "database": {"ok": database_ok, "detail": database_detail},
        "storage": {
            "provider": storage_provider,
            "ok": storage_ok,
            "detail": storage_error[:300] or "configured",
        },
    }
    return JsonResponse(payload, status=200 if payload["status"] == "ok" else 503)


def _check_database():
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        return True, "reachable"
    except DatabaseError as exc:
        logger.warning("Health check could not reach the database: %s", exc)
        return False, exc.__class__.__name__
