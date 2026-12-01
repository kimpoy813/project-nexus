"""One source of truth for the upload ceiling.

Vercel rejects request bodies above 4.5 MB before Django runs, so the
application keeps its own ceiling below that (``MAX_UPLOAD_BYTES``, 4 MB by
default). Per-flow validators, the upload guard middleware and the help text in
templates all read the number from here, so a raised limit is not contradicted
by a hard-coded "12 MB" somewhere in the UI.
"""

from django.conf import settings

#: Vercel's documented request-body limit is 4.5 MB; staying below it leaves
#: room for multipart headers and every browser's form overhead.
VERCEL_REQUEST_LIMIT_BYTES = 4_500_000

DEFAULT_MAX_UPLOAD_BYTES = 4 * 1024 * 1024


def upload_limit_bytes():
    """Return the configured upload ceiling in bytes."""
    configured = getattr(settings, "MAX_UPLOAD_BYTES", DEFAULT_MAX_UPLOAD_BYTES)
    try:
        limit = int(configured)
    except (TypeError, ValueError):
        return DEFAULT_MAX_UPLOAD_BYTES
    return limit if limit > 0 else DEFAULT_MAX_UPLOAD_BYTES


def format_bytes(size):
    """Format a byte count as ``4 MB`` or ``1.5 MB`` for user-facing text."""
    megabytes = max(0, int(size or 0)) / (1024 * 1024)
    if megabytes >= 10 or float(megabytes).is_integer():
        return f"{megabytes:.0f} MB"
    return f"{megabytes:.1f} MB"


def upload_limit_label():
    """Return the configured upload ceiling as display text."""
    return format_bytes(upload_limit_bytes())


def documentation_photo_limit_bytes(hard_cap=12 * 1024 * 1024):
    """Photo documentation cap: the flow's own limit, never above the platform."""
    return min(hard_cap, upload_limit_bytes())
