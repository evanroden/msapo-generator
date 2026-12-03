"""Ordinary report photos: raised upload cap, quiet shrink to the storage cap.

Cover photos, logos, line art and transparent marks keep their own stricter
admission rules in monthly_report_cover_images.
"""
from __future__ import annotations

from io import BytesIO

from app.monthly_report_cover_images import MAX_COVER_PHOTO_BYTES, image_byte_limit, read_picture_upload
from app.monthly_report_size_limits import limit_bytes

# Largest ordinary photo a person may upload. It is shrunk to print size or
# re-encoded to fit the 30 MiB storage cap before it is kept.
MAX_REPORT_IMAGE_UPLOAD_BYTES = limit_bytes("MSAPO_MAX_REPORT_IMAGE_MB", 100)
_SHRINK_MIN_EDGE = 2000


def image_upload_limit(*, cover_photo: bool = False) -> int:
    """Admission size before print normalization; storage stays at image_byte_limit."""
    return MAX_COVER_PHOTO_BYTES if cover_photo else MAX_REPORT_IMAGE_UPLOAD_BYTES


def shrink_image(raw: bytes, limit: int) -> bytes | None:
    """Quietly re-encode an oversized opaque photo as JPEG at or under ``limit``.

    The caller keeps the original elsewhere. Returns None when the image cannot
    be shrunk safely (transparent, unreadable, or still too big at JPEG quality
    85 and a long edge of about 2000 px).
    """
    try:
        from PIL import Image
        with Image.open(BytesIO(raw)) as image:
            if image.format not in ("JPEG", "PNG", "TIFF", "BMP", "WEBP"):
                return None
            if "A" in image.getbands() or (image.mode in ("P", "LA", "PA") and "transparency" in image.info):
                return None
            if image.format == "JPEG":
                image.draft("RGB", (max(image.width // 2, _SHRINK_MIN_EDGE), max(image.height // 2, _SHRINK_MIN_EDGE)))
            work = image.convert("RGB")
        edge = max(work.size)
        while True:
            out = BytesIO()
            work.save(out, "JPEG", quality=85, optimize=True)
            if out.tell() <= limit:
                return out.getvalue()
            edge = int(edge * 0.8)
            if edge < _SHRINK_MIN_EDGE:
                return None
            work.thumbnail((edge, edge))
    except Exception:
        return None


def keep_original(raw: bytes) -> str | None:
    """Keep the uploaded original, content-addressed, beside the library. Returns its name."""
    import hashlib
    try:
        from app.monthly_report_library import _atomic_write, _root
        name = hashlib.sha256(raw).hexdigest() + ".orig"
        _atomic_write(_root() / "originals" / name, raw)
        return name
    except Exception:
        return None


def read_photo_upload(upload) -> bytes:
    """Read an ordinary (non-cover) photo upload, shrinking it when over the storage cap.

    An oversized original is kept in the originals store before the shrunk copy is used.
    """
    limit = image_byte_limit()
    size = getattr(upload, "size", 0)
    if size > limit:
        if size > MAX_REPORT_IMAGE_UPLOAD_BYTES or not hasattr(upload, "getvalue"):
            return read_picture_upload(upload)  # raises the ordinary size message
        original = bytes(upload.getvalue())
        shrunk = shrink_image(original, limit)
        if shrunk is None or keep_original(original) is None:
            return read_picture_upload(upload)
        return shrunk
    return read_picture_upload(upload)
