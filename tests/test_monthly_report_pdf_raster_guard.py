"""Synthetic oversized raster headers must not reach the PDF backend."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from struct import pack
from zipfile import ZipFile
import zlib

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_docx as renderer
from app import monthly_report_render_jobs as jobs
from app import pdf_converter
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles


def _oversized_header_docx():
    image = BytesIO()
    Image.new("RGB", (1, 1), "navy").save(image, "PNG")
    document = Document()
    document.add_picture(BytesIO(image.getvalue()))
    original = BytesIO()
    document.save(original)

    def chunk(kind, data):
        return pack(">I", len(data)) + kind + data + pack(">I", zlib.crc32(kind + data) & 0xffffffff)

    # Header-only synthetic bomb: Pillow refuses these dimensions before any
    # full raster allocation. The byte stream itself is only a few bytes.
    bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", pack(">IIBBBBB", 20000, 20000, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\0\0\0")) + chunk(b"IEND", b""))
    result = BytesIO()
    with ZipFile(BytesIO(original.getvalue())) as source, ZipFile(result, "w") as output:
        for entry in source.infolist():
            output.writestr(entry, bomb if entry.filename.startswith("word/media/") else source.read(entry))
    return result.getvalue()


@contextmanager
def _slot(**_kwargs):
    yield


def test_pdf_estimator_refuses_an_oversized_raster_header(tmp_path):
    path = tmp_path / "synthetic.docx"
    path.write_bytes(_oversized_header_docx())
    with pytest.raises(renderer._PDFMemoryBudget):
        renderer._pdf_decoded_image_budget(path)


def test_oversized_raster_header_is_refused_before_pdf_backend(monkeypatch, tmp_path):
    path = tmp_path / "synthetic.docx"
    original = _oversized_header_docx()
    path.write_bytes(original)
    monkeypatch.setattr(jobs, "conversion_slot", _slot)
    monkeypatch.setattr(pdf_converter, "convert_to_pdf", lambda *_args, **_kwargs: pytest.fail(
        "An oversized raster header reached the PDF backend."))

    with pytest.raises(renderer._PDFMemoryBudget):
        jobs.convert_to_pdf(path, lossless_images=True)
    assert path.read_bytes() == original


def test_pdf_refusal_keeps_word_and_explains_memory(monkeypatch, tmp_path):
    from app import monthly_report_designs as designs

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(renderer, "rendering_docx", lambda raw, **_kwargs: raw)
    monkeypatch.setattr(designs, "source_for", lambda _profile: None)
    monkeypatch.setattr(jobs, "conversion_slot", _slot)
    monkeypatch.setattr(jobs, "memory_headroom", lambda: 512 * 1024 * 1024)
    monkeypatch.setattr(pdf_converter, "convert_to_pdf", lambda *_args, **_kwargs: pytest.fail(
        "An oversized raster header reached the PDF backend."))
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    word = _oversized_header_docx()
    original_hash = sha256(word).digest()

    pdf, notice = renderer._convert_report_pdf(draft, word)

    assert pdf is None and "memory" in notice.lower() and "Word" in notice
    assert sha256(word).digest() == original_hash
