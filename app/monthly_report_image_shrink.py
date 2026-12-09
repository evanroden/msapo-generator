"""Losslessly shrink a prepared report raster without changing print geometry."""
from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageChops

from app.image_open import open_image


def shrink_image_bytes(data: bytes, max_bytes: int) -> tuple[bytes, str, int, int] | None:
    """Return a byte-budget fit only when prepared page pixels are unchanged.

    Prepared pages can contain fine text, charts, signatures or transparency.
    They are already normalized for print; further lossy JPEG conversion or
    downscaling cannot establish the #1243 print-quality floor. A page that
    cannot fit losslessly is refused rather than silently losing detail.
    """
    if max_bytes <= 0:
        return None
    try:
        with open_image(BytesIO(data), formats=("PNG", "JPEG")) as opened:
            if opened.format not in ("PNG", "JPEG") or getattr(opened, "n_frames", 1) != 1:
                return None
            opened.load()
            extension = "png" if opened.format == "PNG" else "jpg"
            if len(data) <= max_bytes:
                return data, extension, opened.width, opened.height
            if opened.format != "PNG" or opened.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
                return None
            original = opened.convert("RGBA")
            metadata = {key: opened.info[key] for key in ("icc_profile", "dpi", "exif")
                        if key in opened.info}

            def encode(candidate):
                out = BytesIO()
                candidate.save(out, "PNG", optimize=True, **metadata)
                if out.tell() > max_bytes:
                    return None
                raw = out.getvalue()
                with open_image(BytesIO(raw), formats=("PNG",)) as check:
                    if check.size != original.size or any(high for _, high in
                            ImageChops.difference(original, check.convert("RGBA")).getextrema()):
                        return None
                return raw, "png", *original.size

            result = encode(opened)
            if result is not None:
                return result
            # Text/vector rasters often have <=256 distinct RGBA values. An
            # indexed PNG can store exactly those pixels in fewer bytes. Never
            # change a color-managed image's color space or quantize high-color art.
            if not metadata.get("icc_profile") and original.getcolors(256) is not None:
                if original.getchannel("A").getextrema() == (255, 255):
                    palette = original.convert("RGB").quantize(colors=256, dither=Image.Dither.NONE)
                else:
                    palette = original.quantize(colors=256, dither=Image.Dither.NONE)
                return encode(palette)
    except (OSError, ValueError, TypeError, Image.DecompressionBombError):
        return None
    return None
