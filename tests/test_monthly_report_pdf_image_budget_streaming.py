"""PDF photo preparation must not duplicate unrelated large source artwork."""
from io import BytesIO
from pathlib import Path
import tracemalloc
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from docx import Document
from PIL import Image
import pytest

from app.monthly_report_pdf_image_budget import compact_native_photos_for_pdf
from scripts.qa_large_starting_report_fixture import write_source


def _pinned_design(path: Path) -> Path:
    image = BytesIO()
    Image.new('RGB', (16, 16), 'navy').save(image, 'JPEG')
    image.seek(0)
    document = Document()
    document.add_picture(image)
    document.save(path)
    return path


def test_unrelated_large_media_does_not_duplicate_package_in_pdf_photo_preparation(tmp_path):
    source = write_source(tmp_path / 'synthetic-85mib.docx')
    raw = source.read_bytes()
    pinned = _pinned_design(tmp_path / 'synthetic-pinned.docx')
    tracemalloc.start()
    try:
        converted = compact_native_photos_for_pdf(raw, pinned_source=pinned)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert converted is raw
    assert peak < 16 * 1024 * 1024, f'Unchanged artwork allocated {peak} extra bytes'


def test_unrelated_media_crc_is_still_checked_when_no_photo_is_reduced(tmp_path):
    pinned = _pinned_design(tmp_path / 'synthetic-pinned.docx')
    stream = BytesIO()
    with ZipFile(stream, 'w', ZIP_STORED) as archive:
        archive.writestr('word/document.xml', b'<synthetic/>')
        archive.writestr('word/media/unrelated.png', b'synthetic-image-payload')
    raw = bytearray(stream.getvalue())
    offset = raw.find(b'synthetic-image-payload')
    assert offset >= 0
    raw[offset] ^= 1
    with pytest.raises(BadZipFile, match='CRC'):
        compact_native_photos_for_pdf(bytes(raw), pinned_source=pinned)
