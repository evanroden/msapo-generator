"""Scanned PDF pages print as high-quality JPEG; drawn pages stay lossless (#1418)."""
from io import BytesIO

import numpy as np
import pymupdf as fitz
from PIL import Image

from app import ocr
from app.monthly_report_print_pages import is_scanned_page, print_page_image


def _scan_jpeg(seed=1, gray=False):
    rng = np.random.default_rng(seed)
    height, width = 1650, 1275  # a 150 dpi letter scan
    y, x = np.mgrid[0:height, 0:width]
    base = np.stack([x / width * 200 + 30, y / height * 180 + 40, (x + y) / (width + height) * 150 + 60], -1)
    pixels = np.clip(base + rng.normal(0, 12, base.shape), 0, 255).astype("uint8")
    image = Image.fromarray(pixels)
    if gray:
        image = image.convert("L")
    raw = BytesIO()
    image.save(raw, "JPEG", quality=85)
    return raw.getvalue()


def _png(seed=1):
    raw = BytesIO()
    Image.open(BytesIO(_scan_jpeg(seed))).save(raw, "PNG")
    return raw.getvalue()


def _page(stream=None, *, text=None, invisible=None, line=False):
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    if stream:
        page.insert_image(page.rect, stream=stream)
    if text:
        page.insert_text((40, 60), text)
    if invisible:
        page.insert_text((40, 90), invisible, render_mode=3)
    if line:
        page.draw_line((40, 400), (570, 400), width=0.5)
    return document, page


def _print(page):
    return print_page_image(page, max_pixels=ocr._MAX_PIXELS_PER_FRAME)


def test_full_page_jpeg_scan_prints_as_smaller_jpeg_at_print_size():
    document, page = _page(_scan_jpeg())
    with document:
        assert is_scanned_page(page)
        printed = _print(page)
        assert printed.extension == "jpg"
        decoded = Image.open(BytesIO(printed.data))
        assert decoded.format == "JPEG" and decoded.size == (printed.width, printed.height)
        # About 200 dpi in the 7 x 9 inch frame, like every printed page.
        assert printed.height / 9 >= 195
        lossless = page.get_pixmap(dpi=163, alpha=False).tobytes("png")
        assert len(printed.data) < len(lossless) / 2


def test_invisible_ocr_text_still_counts_as_a_scan():
    document, page = _page(_scan_jpeg(), invisible="Searchable OCR words")
    with document:
        assert is_scanned_page(page)
        assert _print(page).extension == "jpg"


def test_gray_scan_stays_single_channel():
    document, page = _page(_scan_jpeg(gray=True))
    with document:
        printed = _print(page)
        assert printed.extension == "jpg"
        assert Image.open(BytesIO(printed.data)).mode == "L"


def test_visible_text_lines_or_lossless_pictures_stay_png():
    cases = (
        _page(_scan_jpeg(), text="Native typed note over the scan"),
        _page(_scan_jpeg(), line=True),
        _page(_png()),  # a lossless picture is not a lossy scan
        _page(text="Ordinary native text page", line=True),
    )
    for document, page in cases:
        with document:
            assert not is_scanned_page(page)
            printed = _print(page)
            assert printed.extension == "png"
            assert Image.open(BytesIO(printed.data)).format == "PNG"


def test_small_jpeg_on_a_drawn_page_is_not_a_scan():
    document = fitz.open()
    with document:
        page = document.new_page(width=612, height=792)
        page.insert_image(fitz.Rect(40, 40, 300, 300), stream=_scan_jpeg())
        assert not is_scanned_page(page)
        assert _print(page).extension == "png"


def test_scan_cache_has_its_own_purpose():
    from app.monthly_report_print_pages import PRINT_CACHE_PURPOSE
    assert PRINT_CACHE_PURPOSE == "print-v3"
