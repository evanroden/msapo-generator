"""Printed PDF pages reach about 200 dpi at printed geometry (#1418).

Synthetic PDFs only. Refs #1418.
"""

from io import BytesIO

import pymupdf as fitz
from PIL import Image
import pytest

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import ocr
from app.monthly_report_docx import normalize_report_image
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_print_pages import (PRINT_CACHE_PURPOSE, PRINT_FRAME, PRINT_PAGE_DPI,
                                            print_page_image, raster_dpi)


def _pdf(width=612, height=792, *, color=False, pages=1):
    with fitz.open() as pdf:
        for index in range(pages):
            page = pdf.new_page(width=width, height=height)
            for line in range(30):
                page.insert_text((36, 48 + line * 14),
                                 f"Synthetic chiller log line {line} supply 44.1 F", fontsize=8)
            page.draw_rect(fitz.Rect(36, 520, 300, 700), color=(0, 0, 0))
            if color:
                page.draw_rect(fitz.Rect(320, 520, 560, 700), color=(0.8, 0.1, 0.1),
                               fill=(0.2, 0.5, 0.9))
        return pdf.tobytes()


def _page_image(raw, number=1):
    with fitz.open(stream=raw, filetype="pdf") as pdf:
        return print_page_image(pdf[number - 1], max_pixels=ocr._MAX_PIXELS_PER_FRAME)


def _printed_dpi(image):
    # The report places a source page inside the 7 x 9 inch frame, keeping its shape.
    scale = min(PRINT_FRAME[0] / image.width, PRINT_FRAME[1] / image.height)
    return 1 / scale


def test_letter_page_prints_at_about_200_dpi_and_was_150_before():
    image = _page_image(_pdf())
    assert _printed_dpi(image) == pytest.approx(PRINT_PAGE_DPI, abs=1)
    assert image.width <= 7 * PRINT_PAGE_DPI and image.height <= 9 * PRINT_PAGE_DPI
    with fitz.open(stream=_pdf(), filetype="pdf") as pdf:
        png = pdf[0].get_pixmap(dpi=150, alpha=False).tobytes("png")
    before = normalize_report_image(png, ".png", line_art=True, dpi=150)
    assert _printed_dpi(before) == pytest.approx(150, abs=1)


def test_black_and_white_page_is_stored_as_exact_grayscale():
    image = _page_image(_pdf())
    assert image.extension == "png"
    with Image.open(BytesIO(image.data)) as stored:
        assert stored.mode == "L"
        gray = stored.copy()
    with fitz.open(stream=_pdf(), filetype="pdf") as pdf:
        page = pdf[0]
        dpi = raster_dpi(page.rect.width, page.rect.height)
        png = page.get_pixmap(dpi=dpi, alpha=False).tobytes("png")
    color = normalize_report_image(png, ".png", line_art=True, dpi=PRINT_PAGE_DPI)
    with Image.open(BytesIO(color.data)) as rgb:
        assert rgb.mode == "RGB"
        # Lossless: every pixel of the RGB page equals the stored gray value.
        assert rgb.tobytes() == gray.convert("RGB").tobytes()
    assert len(image.data) < len(color.data)


def test_colored_page_stays_in_color():
    image = _page_image(_pdf(color=True))
    with Image.open(BytesIO(image.data)) as stored:
        assert stored.mode == "RGB"


def test_photo_and_logo_paths_do_not_change_without_the_opt_in():
    output = BytesIO()
    Image.new("RGB", (300, 200), (90, 90, 90)).save(output, "PNG")
    kept = normalize_report_image(output.getvalue(), ".png", line_art=True, dpi=150)
    with Image.open(BytesIO(kept.data)) as stored:
        assert stored.mode == "RGB"


def test_large_drawing_renders_no_more_pixels_than_the_frame_keeps():
    # 48 x 36 inch sheet: 200 dpi at its own size would be 69 million pixels.
    image = _page_image(_pdf(48 * 72, 36 * 72))
    assert image.width <= 7 * PRINT_PAGE_DPI and image.height <= 9 * PRINT_PAGE_DPI
    # Whole raster dpi steps are coarse for a big sheet; still close to 200 on paper.
    assert _printed_dpi(image) == pytest.approx(PRINT_PAGE_DPI, abs=8)
    assert raster_dpi(48 * 72, 36 * 72) <= 30


@pytest.mark.parametrize("size", [(0, 792), (612, float("nan"))])
def test_degenerate_page_size_is_refused(size):
    with pytest.raises(ValueError, match="too large to rasterize"):
        raster_dpi(*size)


@pytest.fixture
def profile(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    library.save_profile(profile, expected_revision=0, actor="Synthetic Editor", confirmed=True)
    return profile


def test_new_print_cache_leaves_old_150_dpi_derivative_untouched(profile):
    content, _ = sources.ingest(profile, "synthetic-print.pdf", _pdf(pages=2))
    folder = sources._path(profile, content.source.sha256, ".pdf").parent / "prepared" / content.source.sha256
    folder.mkdir(parents=True, exist_ok=True)
    legacy = folder / "1-print.json"
    legacy.write_bytes(b'{"schema": 1, "asset": "legacy-reference"}')
    before = legacy.read_bytes()
    printed = sources.page_image(profile, content, 1)
    assert legacy.read_bytes() == before
    saved = library._read(folder / f"1-{PRINT_CACHE_PURPOSE}.json")
    assert (saved["width"], saved["height"]) == (printed.width, printed.height)
    assert _printed_dpi(printed) == pytest.approx(PRINT_PAGE_DPI, abs=1)
    assert sources.page_image(profile, content, 1) == printed
