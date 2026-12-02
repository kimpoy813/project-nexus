"""Preparing an uploaded photograph for the site.

The admin-facing forms hand the raw ``request.FILES`` entry straight to an
``ImageField``, which stores whatever arrived: a phone portrait is 4000x3000 and
several megabytes, an HEIC or a renamed spreadsheet is accepted without a
second look, and a photo taken sideways keeps its EXIF orientation only in the
browser that honours it. Everything downstream then pays for that — a slow
upload against the 4 MB ceiling in :mod:`accounts.upload_limits`, a round avatar
whose framing differs per person, and a picture that looks rotated on one screen
and straight on another.

So every photograph is passed through here on the way in. The browser cropper
(:mod:`static/js/nexus-image-cropper.js`) already produces a square JPEG; this
is the guarantee that holds when it did not run, because a form can be posted
with JavaScript disabled, from an older browser, or by a script.

Only photographs go through this. Documents keep their own validators, which
accept the formats an office actually produces.
"""

from __future__ import annotations

import logging
import os
from io import BytesIO

from django.core.files.base import ContentFile

logger = logging.getLogger(__name__)

#: Longest edge kept, in pixels. The site shows these at 96px and the largest
#: display is a 2x screen, so 800 leaves room for a redesign without storing a
#: camera's full frame.
MAX_EDGE = 800

#: JPEG quality for the stored photo: visually identical to the original at this
#: size, and roughly a twentieth of its bytes.
JPEG_QUALITY = 88

#: What an unusable upload is told, in the words the form shows.
NOT_AN_IMAGE_MESSAGE = (
    "That file could not be read as an image. Choose a photo saved as JPG, PNG or WebP."
)
TOO_LARGE_MESSAGE = (
    "That image is too large to process. Choose a smaller photo, or crop it first."
)


def _jpeg_name(name):
    """``ana.png`` -> ``ana.jpg``: the stored bytes are always JPEG."""
    stem = os.path.splitext(str(name or "photo"))[0] or "photo"
    return f"{stem}.jpg"


def _flatten(image):
    """An RGB image, compositing transparency onto white.

    JPEG has no alpha channel, so a PNG logo or a WebP portrait with a
    transparent edge would otherwise come out black.
    """
    if image.mode == "RGB":
        return image
    if image.mode in ("RGBA", "LA", "P"):
        from PIL import Image

        canvas = Image.new("RGB", image.size, (255, 255, 255))
        rgba = image.convert("RGBA")
        canvas.paste(rgba, mask=rgba.split()[-1])
        return canvas
    return image.convert("RGB")


def prepare_portrait(upload, *, max_edge=MAX_EDGE, quality=JPEG_QUALITY):
    """Return ``(file, error)`` for one uploaded photograph.

    ``file`` is a right-side-up JPEG no longer than ``max_edge`` on its longest
    side, named after the upload, ready to assign to an ``ImageField``. When the
    upload is not a usable image, ``file`` is ``None`` and ``error`` is the
    sentence to show the admin — the caller decides whether that is fatal (a new
    person needs a photo) or ignorable (an edit may keep the current one).
    """
    from PIL import Image, ImageOps

    if upload is None:
        return None, ""

    try:
        upload.seek(0)
        with Image.open(upload) as opened:
            image = ImageOps.exif_transpose(opened)
            image = _flatten(image)
            image.thumbnail((max_edge, max_edge), Image.LANCZOS)
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=quality, optimize=True, progressive=True)
            width, height = image.size
    except Image.DecompressionBombError:
        logger.warning("Rejected an image bomb named %r", getattr(upload, "name", ""))
        return None, TOO_LARGE_MESSAGE
    except (Image.UnidentifiedImageError, OSError, ValueError) as error:
        # Not an image, a truncated one, or a format Pillow has no decoder for.
        logger.info("Rejected upload %r: %s", getattr(upload, "name", ""), error)
        return None, NOT_AN_IMAGE_MESSAGE

    prepared = ContentFile(buffer.getvalue(), name=_jpeg_name(getattr(upload, "name", "")))
    logger.debug(
        "Prepared %r as %dx%d JPEG (%d bytes)", prepared.name, width, height, prepared.size
    )
    return prepared, ""
