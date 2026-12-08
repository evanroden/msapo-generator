from io import BytesIO

import pytest
from PIL import Image

from app import monthly_report_sources as sources
from app.monthly_report_image_shrink import shrink_image_bytes
from tests.test_monthly_report_section_uploads import reviewed_content


def _noisy_png():
    import os
    img = Image.frombytes("RGB", (400, 400), os.urandom(400 * 400 * 3))
    out = BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


def test_shrink_returns_smaller_jpeg_within_limit():
    raw = _noisy_png()
    result = shrink_image_bytes(raw, 60_000)
    assert result is not None
    data, ext, width, height = result
    assert ext == "jpg" and len(data) <= 60_000 and width <= 400
    assert Image.open(BytesIO(data)).size == (width, height)


def test_shrink_gives_up_quietly_on_bad_input_or_zero_budget():
    assert shrink_image_bytes(b"not an image", 1000) is None
    assert shrink_image_bytes(_noisy_png(), 0) is None


def test_prepare_pages_compresses_instead_of_rejecting(monkeypatch, tmp_path):
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=2)
    sizes = [len(sources.page_image(profile, content, n).data) for n in (1, 2)]
    # Budget fits page 1 but not page 2 at full size.
    monkeypatch.setattr(sources, "MAX_PREPARED_IMAGES_BYTES", sizes[0] + sizes[1] // 2)
    blocks = sources.prepare_pages(profile, (content,), ((content.source.id, "water_reports"),))
    assert len(blocks[0].asset_hashes) == 2


def test_prepare_pages_still_errors_when_nothing_can_fit(monkeypatch, tmp_path):
    profile, content = reviewed_content(monkeypatch, tmp_path, pages=1)
    monkeypatch.setattr(sources, "MAX_PREPARED_IMAGES_BYTES", 10)
    with pytest.raises(ValueError, match="exceed"):
        sources.prepare_pages(profile, (content,), ((content.source.id, "water_reports"),))
