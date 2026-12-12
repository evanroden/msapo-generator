"""Printed source pages: one raster rule for the direct and worker paths (#1418).

A PDF page is printed inside the report's 7 x 9 inch page frame. It used to be
rendered at 150 dpi of its own size and then shrunk to fit, so a letter page
printed at 150 dpi and a larger sheet at less. Render it straight at the size
the frame keeps, so it prints at about 200 dpi, and never at more pixels than
the frame keeps. A page with no color is kept as exact single-channel PNG, which
costs about what the old 150 dpi color raster did.

The derivative cache has its own purpose key, so earlier 150 dpi derivatives
and the drafts that reference them stay exactly as they were.
"""

from __future__ import annotations

import math

PRINT_PAGE_DPI = 200
PRINT_FRAME = (7, 9)
PRINT_CACHE_PURPOSE = "print-v2"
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


def print_page_image(page, *, max_pixels: int):
    """Rasterize one PyMuPDF page for print and normalize it losslessly."""
    from app.monthly_report_docx import normalize_report_image

    width_points, height_points = page.rect.width, page.rect.height
    dpi = raster_dpi(width_points, height_points)
    # Admit exactly the pages the earlier 150 dpi rule admitted, so a sheet
    # that was refused is still refused rather than shrunk past legibility.
    admitted = width_points * height_points * (ADMISSION_DPI / 72) ** 2
    if admitted > max_pixels or width_points * height_points * (dpi / 72) ** 2 > max_pixels:
        raise ValueError("This PDF page is too large to rasterize safely.")
    png = page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
    return normalize_report_image(png, ".png", line_art=True, dpi=PRINT_PAGE_DPI,
                                  frame=PRINT_FRAME, exact_gray=True)
