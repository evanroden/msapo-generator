"""Quietly shrink one prepared page image so a report stays inside the image budget.

Asset managers should never meet a size error: when the next page would push the
report over budget, re-encode that page smaller instead of rejecting it.
"""
from __future__ import annotations

from io import BytesIO

from PIL import Image

_STEPS = ((1.0, 78), (0.85, 72), (0.7, 65), (0.55, 58), (0.4, 50))


def shrink_image_bytes(data: bytes, max_bytes: int) -> tuple[bytes, str, int, int] | None:
    """Return (data, extension, width, height) no larger than max_bytes, or None."""
    if max_bytes <= 0:
        return None
    try:
        with Image.open(BytesIO(data)) as opened:
            opened.load()
            image = opened.convert("RGB")
    except Exception:
        return None
    for scale, quality in _STEPS:
        size = (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
        candidate = image if scale == 1.0 else image.resize(size, Image.LANCZOS)
        out = BytesIO()
        candidate.save(out, "JPEG", quality=quality, optimize=True)
        if out.tell() <= max_bytes:
            return out.getvalue(), "jpg", candidate.width, candidate.height
    return None
