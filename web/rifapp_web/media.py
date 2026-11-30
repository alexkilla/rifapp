"""Raffle pictures: resized on upload so pages load fast on phones and WhatsApp shows a preview."""

from __future__ import annotations

import io
import secrets
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 15 * 1024 * 1024
# Shown on the raffle page. Wide enough for any phone screen at 2x.
PAGE_MAX_SIZE = (1200, 1200)
# Link preview. 1.91:1 is the shape WhatsApp, Facebook and others show as a large card;
# keeping it well under 300 KB makes WhatsApp reliably fetch it.
PREVIEW_SIZE = (1200, 630)


# Shown, and used for the link preview, when a raffle has no picture. Already 1200x630.
DEFAULT_PICTURE = "/static/default-raffle.jpg"


class InvalidImage(ValueError):
    pass


def preview_name(name: str) -> str:
    return name.removesuffix(".jpg") + "-og.jpg"


def save_raffle_picture(data: bytes, media_dir: str | Path) -> str:
    """Stores a page-sized and a preview-sized JPEG. Returns the page image's file name."""
    if len(data) > MAX_UPLOAD_BYTES:
        raise InvalidImage("La imagen pesa demasiado (máximo 15 MB).")
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise InvalidImage("No pudimos leer la imagen. Usa una foto JPG, PNG o WebP.") from e

    # Phone photos are often stored sideways with an EXIF rotation flag.
    image = ImageOps.exif_transpose(image)
    if image.mode != "RGB":
        background = Image.new("RGB", image.size, "white")
        rgba = image.convert("RGBA")
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background

    folder = Path(media_dir)
    folder.mkdir(parents=True, exist_ok=True)
    name = secrets.token_urlsafe(12) + ".jpg"

    page = image.copy()
    page.thumbnail(PAGE_MAX_SIZE, Image.Resampling.LANCZOS)
    page.save(folder / name, "JPEG", quality=82, optimize=True, progressive=True)

    preview = ImageOps.fit(image, PREVIEW_SIZE, Image.Resampling.LANCZOS)
    preview.save(folder / preview_name(name), "JPEG", quality=75, optimize=True, progressive=True)
    return name


def is_saved_picture(name: str, media_dir: str | Path) -> bool:
    """Whether name is a picture save_raffle_picture stored (as carried in a re-shown form)."""
    if not name or "/" in name or "\\" in name or name.startswith(".") or not name.endswith(".jpg") or name.endswith("-og.jpg"):
        return False
    return (Path(media_dir) / name).is_file()
