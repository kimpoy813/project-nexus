"""Stream uploaded files the storage provider will not serve to a browser.

Vercel Blob puts a store's access mode in the hostname it serves files from:
``<store>.public.blob.vercel-storage.com`` answers anyone, while
``<store>.private.blob.vercel-storage.com`` only answers a request signed with
the store credential. A visitor's browser cannot sign one, so pointing an
``<img src>`` at a private blob yields a 404 — and a browser paints the ``alt``
attribute over a failed image, which is how a personnel card on the home page
came to show a name where a face belonged.

``settings.MEDIA_SERVED_BY_APP`` is set for that configuration, ``MEDIA_URL``
stays ``/media/``, and this view answers those URLs by reading through the
storage backend, which does sign the request. Every other configuration keeps
linking at the provider directly and never routes through here.
"""

from __future__ import annotations

import logging
import mimetypes

from django.core.files.storage import default_storage
from django.http import FileResponse, Http404
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)

#: Stored uploads are immutable — Vercel adds a random suffix to every name — so
#: a week at the CDN edge and a day in the browser keeps a page of photos from
#: invoking the function once per image on every visit.
CACHE_CONTROL = "public, max-age=86400, s-maxage=604800, stale-while-revalidate=86400"

NOT_FOUND = "No file is stored at that address."


def stored_name(name):
    """The storage-relative path ``name`` refers to, or ``""`` when unsafe.

    The URL is the only input, so it is the only thing standing between a
    visitor and the rest of the store: a leading slash, an empty segment or a
    ``..`` would reach outside the media prefix. Windows separators are folded
    first so ``..\\`` cannot slip past a check written for ``../``.
    """
    cleaned = str(name or "").replace("\\", "/")
    if not cleaned.strip() or cleaned.startswith("/") or "//" in cleaned:
        return ""
    if any(segment in ("", ".", "..") for segment in cleaned.split("/")):
        return ""
    return cleaned


@require_GET
def serve_uploaded_file(request, name):
    """Send one uploaded file, inline, with a content type from its extension."""
    path = stored_name(name)
    if not path:
        raise Http404(NOT_FOUND)

    try:
        handle = default_storage.open(path, "rb")
    except FileNotFoundError as error:
        raise Http404(NOT_FOUND) from error
    except OSError as error:
        # A storage outage is a broken image on a public page, not a stack
        # trace; the log is where the real cause stays visible.
        logger.warning("Could not read uploaded file %r: %s", path, error)
        raise Http404(NOT_FOUND) from error

    response = FileResponse(
        handle, content_type=mimetypes.guess_type(path)[0] or "application/octet-stream"
    )
    response["Cache-Control"] = CACHE_CONTROL
    response["X-Content-Type-Options"] = "nosniff"
    return response
