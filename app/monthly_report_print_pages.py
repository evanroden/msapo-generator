"""Printed source pages: one raster rule for the direct and worker paths (#1418).

A PDF page is printed inside the report's 7 x 9 inch page frame. It used to be
rendered at 150 dpi of its own size and then shrunk to fit, so a letter page
printed at 150 dpi and a larger sheet at less. Render it straight at the size
the frame keeps, so it prints at about 200 dpi, and never at more pixels than
the frame keeps. A page with no color is kept as exact single-channel PNG, which
costs about what the old 150 dpi color raster did.

A scanned page is different: its picture is already a lossy JPEG scan, so a
lossless copy only stores the scan noise at about twice the bytes, and fewer
scanned pages fit in the report's image allowance. A page that is one JPEG
scan covering the page, with no drawn lines and no visible text of its own
(an invisible OCR text layer is fine), is kept as a high-quality JPEG. Native
text, line drawings and anything with visible text stay lossless.

The derivative cache has its own purpose key, so earlier 150 dpi derivatives
and the drafts that reference them stay exactly as they were.
"""

from __future__ import annotations

import math

PRINT_PAGE_DPI = 200
PRINT_FRAME = (7, 9)
PRINT_CACHE_PURPOSE = "print-v3"
SCAN_COVERAGE = 0.9
SCAN_JPEG_QUALITY = 90
ADMISSION_DPI = 150


def raster_dpi(width_points: float, height_points: float, *, dpi: int = PRINT_PAGE_DPI,
               frame: tuple[float, float] = PRINT_FRAME) -> int:
    """Render resolution that fills the printed frame at ``dpi`` and no more."""
    if not all(math.isfinite(n) and n > 0 for n in (width_points, height_points)):
        raise ValueError("This PDF page is too large to rasterize safely.")
    fit = min(frame[0] * 72 / width_points, frame[1] * 72 / height_points)
    # Round down: a raster one pixel over the frame would be resampled, which
    # softens text and adds blended colors for nothing.
    return max(1, math.floor(dpi * fit))


def is_scanned_page(page) -> bool:
    """A page that is one JPEG/JPEG 2000 scan with nothing crisp drawn on it."""
    area = page.rect.width * page.rect.height
    if area <= 0:
        return False
    covered = False
    for info in page.get_image_info(xrefs=True):
        xref = info.get("xref") or 0
        if not xref:
            continue
        box = page.rect & info["bbox"]
        if box.is_empty or box.width * box.height < SCAN_COVERAGE * area:
            continue
        kind, value = page.parent.xref_get_key(xref, "Filter")
        if kind != "null" and ("DCTDecode" in value or "JPXDecode" in value):
            covered = True
            break
    if not covered or page.get_drawings():
        return False
    # Text render mode 3 is invisible (an OCR layer over the scan).
    return all(span.get("type") == 3 for span in page.get_texttrace())


def _scan_jpeg(image):
    """Re-encode a normalized scan as JPEG when that is smaller."""
    from io import BytesIO
    from PIL import Image
    from app.image_open import open_image
    from app.monthly_report_docx import ReportImage

    with open_image(BytesIO(image.data), formats=("PNG",)) as opened:
        picture = opened.convert("L" if opened.mode == "L" else "RGB")
    output = BytesIO()
    # 4:4:4 keeps colored ink and stamp edges as sharp as the scan has them.
    picture.save(output, format="JPEG", quality=SCAN_JPEG_QUALITY, subsampling=0, optimize=True)
    data = output.getvalue()
    if len(data) >= len(image.data):
        return image
    return ReportImage(data, "jpg", picture.width, picture.height)


def print_page_image(page, *, max_pixels: int, cover=()):
    """Rasterize one PyMuPDF page for print; lossless unless it is a scan.

    `cover` holds page boxes (unrotated page points) to fill with solid black
    in the raster, as for a vendor's prices (#1780).
    """
    from app.monthly_report_docx import normalize_report_image

    width_points, height_points = page.rect.width, page.rect.height
    dpi = raster_dpi(width_points, height_points)
    # Admit exactly the pages the earlier 150 dpi rule admitted, so a sheet
    # that was refused is still refused rather than shrunk past legibility.
    admitted = width_points * height_points * (ADMISSION_DPI / 72) ** 2
    if admitted > max_pixels or width_points * height_points * (dpi / 72) ** 2 > max_pixels:
        raise ValueError("This PDF page is too large to rasterize safely.")
    pixmap = page.get_pixmap(dpi=dpi, alpha=False)
    if cover:
        import pymupdf as fitz
        from app.monthly_report_price_cover import paint_boxes
        paint_boxes(pixmap, cover, page.rotation_matrix * fitz.Matrix(dpi / 72, dpi / 72))
    png = pixmap.tobytes("png")
    image = normalize_report_image(png, ".png", line_art=True, dpi=PRINT_PAGE_DPI,
                                   frame=PRINT_FRAME, exact_gray=True)
    return _scan_jpeg(image) if is_scanned_page(page) else image
