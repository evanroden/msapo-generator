"""A cache hint must never alter or block verified imported artwork."""
from io import BytesIO
import os

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_import as importer


@pytest.mark.parametrize('mode', ['available', 'unsupported', 'missing'])
def test_large_picture_cache_hint_keeps_source_and_result(tmp_path, monkeypatch, mode):
    image = BytesIO()
    Image.new('RGB', (24, 16), 'navy').save(image, 'PNG')
    document = Document()
    document.add_picture(BytesIO(image.getvalue()))
    source = tmp_path / 'synthetic.docx'
    document.save(source)
    original = source.read_bytes()
    item = next(i for i in importer.inspect_docx(source).items if i.kind == 'image')
    monkeypatch.setattr(importer, '_INLINE_IMPORT_IMAGE_BYTES', 0)
    calls = []

    def advise(fd, offset, length, advice):
        calls.append((os.fstat(fd).st_size, offset, length, advice))
        if mode == 'unsupported':
            raise OSError('synthetic unsupported filesystem')

    if mode == 'missing':
        monkeypatch.delattr(os, 'posix_fadvise', raising=False)
    else:
        monkeypatch.setattr(os, 'posix_fadvise', advise, raising=False)
    monkeypatch.setattr(os, 'POSIX_FADV_DONTNEED', 4, raising=False)
    result = importer.read_import_image(source, item)
    assert result.data and (result.width, result.height) == (24, 16)
    assert calls == ([] if mode == 'missing' else [(len(original), 0, 0, 4)])
    assert source.read_bytes() == original
