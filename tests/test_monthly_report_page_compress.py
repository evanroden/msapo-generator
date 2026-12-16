from io import BytesIO
import random

import pytest
from PIL import Image

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_image_shrink import shrink_image_bytes
from tests.test_monthly_report_section_uploads import reviewed_content


def _png(image, **options):
    out = BytesIO()
    image.save(out, "PNG", **options)
    return out.getvalue()


def _noisy_png():
    return _png(Image.frombytes("RGBA", (400, 400), random.Random(1243).randbytes(400 * 400 * 4)))


def test_exact_palette_compression_preserves_print_pixels_and_geometry():
    image = Image.frombytes("L", (400, 400), random.Random(1243).randbytes(400 * 400)).convert("RGB")
    raw = _png(image, optimize=True)
    assert len(raw) > 200_000
    result = shrink_image_bytes(raw, 200_000)
    assert result is not None
    data, ext, width, height = result
    assert ext == "png" and len(data) <= 200_000 and (width, height) == image.size
    with Image.open(BytesIO(data)) as decoded:
        assert decoded.size == image.size
        assert decoded.convert("RGBA").tobytes() == image.convert("RGBA").tobytes()


def test_transparent_png_keeps_exact_alpha_and_geometry():
    image = Image.new("RGBA", (400, 400), (31, 200, 90, 81))
    raw = _png(image, compress_level=0)
    result = shrink_image_bytes(raw, 10_000)
    assert result is not None
    data, ext, width, height = result
    assert ext == "png" and (width, height) == image.size
    with Image.open(BytesIO(data)) as decoded:
        assert decoded.convert("RGBA").tobytes() == image.tobytes()


def test_high_entropy_art_refuses_instead_of_lossy_resize_or_alpha_drop():
    raw = _noisy_png()
    # The old helper returned a much smaller opaque 160x160 JPEG here.
    assert shrink_image_bytes(raw, 10_000) is None
    assert shrink_image_bytes(raw, 60_000) is None


def test_shrink_gives_up_quietly_on_bad_input_or_zero_budget():
    assert shrink_image_bytes(b"not an image", 1000) is None
    assert shrink_image_bytes(_noisy_png(), 0) is None


def _colored_reviewed_content(monkeypatch, tmp_path, pages=2):
    # Printed pages with no color are already stored as exact grayscale (#1418),
    # so the palette step is exercised with a colored page.
    import pymupdf as fitz
    from dataclasses import replace
    from app.monthly_report_content_policy import page_fingerprint
    from app.monthly_report_model import synthetic_profiles

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with fitz.open() as pdf:
        for i in range(pages):
            pdf.new_page().insert_text((50, 50), f"Synthetic service report page {i+1}.",
                                       color=(0.7, 0.1, 0.1))
        raw = pdf.tobytes()
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-service.pdf", raw)
    source = replace(content.source, client_page_reviews=tuple(
        (n, page_fingerprint(content.source, n)) for n in range(1, pages + 1)))
    return profile, replace(content, source=source)


def test_prepare_pages_compresses_instead_of_rejecting(monkeypatch, tmp_path):
    profile, content = _colored_reviewed_content(monkeypatch, tmp_path, pages=2)
    original = sources.source_bytes(profile, content.source)
    prepared = [sources.page_image(profile, content, n) for n in (1, 2)]
    sizes = [len(p.data) for p in prepared]
    # Budget fits page 1 but not page 2 at full encoded size. Lossless palette
    # compression keeps the same text/line pixels and the original source.
    monkeypatch.setattr(sources, "MAX_PREPARED_IMAGES_BYTES", sizes[0] + sizes[1] // 2)
    blocks = sources.prepare_pages(profile, (content,), ((content.source.id, "water_reports"),))
    assert len(blocks[0].asset_hashes) == 2
    ref = blocks[0].asset_hashes[1]
    stored = library.read_asset(profile.contract, profile.key, ref)
    assert len(stored) <= sizes[1] // 2 and ref.endswith(".png")
    with Image.open(BytesIO(prepared[1].data)) as before, Image.open(BytesIO(stored)) as after:
        assert before.size == after.size
        assert before.convert("RGBA").tobytes() == after.convert("RGBA").tobytes()
    assert sources.source_bytes(profile, content.source) == original


def test_prepare_pages_still_errors_when_nothing_can_fit(monkeypatch, tmp_path):
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=1)
    original = sources.source_bytes(profile, content.source)
    monkeypatch.setattr(sources, "MAX_PREPARED_IMAGES_BYTES", 10)
    with pytest.raises(ValueError, match="exceed"):
        sources.prepare_pages(profile, (content,), ((content.source.id, "water_reports"),))
    assert sources.source_bytes(profile, content.source) == original


def test_later_page_refusal_publishes_no_project_assets(monkeypatch, tmp_path):
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=2)
    original = sources.source_bytes(profile, content.source)
    first = sources.page_image(profile, content, 1)
    folder = library._profile_path(profile.contract, profile.key) / "assets"
    assert not list(folder.glob("*"))
    with pytest.raises(ValueError, match=r"page 2 of synthetic-service\.pdf.*No pages were added"):
        sources.prepare_pages(profile, (content,), ((content.source.id, "water_reports"),),
                              remaining_image_bytes=len(first.data))
    assert not list(folder.glob("*"))
    assert sources.source_bytes(profile, content.source) == original
