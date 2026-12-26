"""Shrinks athlete photos before they are saved.

The app shows them at up to 120 points (360 pixels on the sharpest iPhones),
while the gallery may send files of more than 1.5 MB.
"""
import base64
import binascii
import io
import logging
from typing import Optional

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MAX_SIDE = 480
JPEG_QUALITY = 80
SMALL_ENOUGH = 100_000  # characters; keeps an already reduced photo untouched
MAX_PIXELS = 50_000_000


def shrink_photo(photo: Optional[str]) -> Optional[str]:
    """Return a smaller JPEG data URI, or the photo as received if it cannot be reduced."""
    if not photo or len(photo) <= SMALL_ENOUGH:
        return photo
    try:
        payload = photo.split(",", 1)[1] if photo.startswith("data:") else photo
        with Image.open(io.BytesIO(base64.b64decode(payload))) as original:
            if original.width * original.height > MAX_PIXELS:
                return photo
            image = ImageOps.exif_transpose(original)
            image.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
            if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
                image = image.convert("RGBA")
                white = Image.new("RGBA", image.size, "white")
                image = Image.alpha_composite(white, image)
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=JPEG_QUALITY, optimize=True)
    except (binascii.Error, ValueError, OSError, SyntaxError, Image.DecompressionBombError) as error:
        # Never block saving an athlete because of the photo.
        logger.warning("Athlete photo kept as received: %s", type(error).__name__)
        return photo
    # Same prefix rule as the app: a bare base64 stays bare.
    prefix = "data:image/jpeg;base64," if photo.startswith("data:") else ""
    smaller = prefix + base64.b64encode(output.getvalue()).decode("ascii")
    return smaller if len(smaller) < len(photo) else photo
