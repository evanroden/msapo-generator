"""Large PDF conversion must retain Word when available memory is too low."""

from io import BytesIO
from hashlib import sha256
from contextlib import contextmanager

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_docx as renderer
from app import monthly_report_render_jobs as jobs
from app import pdf_converter
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles


def _word():
    document = Document()
    document.add_paragraph("Synthetic nonfinancial activity.")
    stream = BytesIO()
    document.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize("offset,admitted", [(-1, False), (0, True), (1, True)])
def test_pdf_conversion_checks_available_memory_before_office(monkeypatch, tmp_path, offset, admitted):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    word = _word()
    original_hash = sha256(word).digest()
    required = renderer._pdf_conversion_headroom(len(word))
    monkeypatch.setattr(jobs, "memory_headroom", lambda: required + offset)
    calls = []

    def convert(path, **_kwargs):
        calls.append(path.read_bytes())
        result = tmp_path / "synthetic.pdf"
        result.write_bytes(b"%PDF-1.4\nsynthetic")
        return result

    monkeypatch.setattr(jobs, "convert_to_pdf", convert)
    pdf, notice = renderer._convert_report_pdf(draft, word)
    if admitted:
        assert calls == [word]
        assert pdf == b"%PDF-1.4\nsynthetic" and not notice
    else:
        assert not calls and pdf is None
        assert "memory" in notice.lower() and "Word" in notice
    assert sha256(word).digest() == original_hash


def test_pdf_budget_counts_large_decoded_images_not_only_compressed_docx(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    picture = BytesIO()
    Image.new("RGB", (2000, 2000), "navy").save(picture, "PNG")
    picture.seek(0)
    document = Document()
    document.add_picture(picture)
    raw = BytesIO()
    document.save(raw)
    word = raw.getvalue()
    assert len(word) < 1024 * 1024
    # Enough for the small ZIP alone, but not its decoded raster working set.
    monkeypatch.setattr(jobs, "memory_headroom", lambda: 200 * 1024 * 1024)
    monkeypatch.setattr(jobs, "convert_to_pdf", lambda *_args, **_kwargs: pytest.fail(
        "The large decoded image must be refused before starting Office."))
    pdf, notice = renderer._convert_report_pdf(draft, word)
    assert pdf is None and "memory" in notice.lower() and "Word" in notice


def test_pdf_budget_is_checked_after_acquiring_the_conversion_slot(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    state = {"admitted": False}

    @contextmanager
    def slot(**_kwargs):
        state["admitted"] = True
        try:
            yield
        finally:
            state["admitted"] = False

    def headroom():
        assert state["admitted"], "Headroom must be checked after the conversion wait."
        return 1024 * 1024 * 1024

    def convert(_path, **_kwargs):
        assert state["admitted"]
        result = tmp_path / "synthetic.pdf"
        result.write_bytes(b"%PDF-1.4\nsynthetic")
        return result

    monkeypatch.setattr(jobs, "conversion_slot", slot)
    monkeypatch.setattr(jobs, "memory_headroom", headroom)
    monkeypatch.setattr(jobs, "convert_to_pdf", convert)
    pdf, notice = renderer._convert_report_pdf(draft, _word())
    assert pdf == b"%PDF-1.4\nsynthetic" and not notice


def test_unknown_container_headroom_uses_a_bounded_fallback(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(jobs, "memory_headroom", lambda: None)
    monkeypatch.setattr(renderer, "_pdf_conversion_headroom", lambda *_args: 257 * 1024 * 1024)
    monkeypatch.setattr(jobs, "convert_to_pdf", lambda *_args, **_kwargs: pytest.fail(
        "Unknown memory must not be treated as unlimited."))
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    pdf, notice = renderer._convert_report_pdf(draft, _word())
    assert pdf is None and "memory" in notice.lower() and "Word" in notice
