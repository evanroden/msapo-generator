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
    assert calls == ([] if mode == 'missing' else [(len(original), 0, 0, 4)] * 2)
    assert source.read_bytes() == original


def test_large_image_releases_source_cache_before_staging(tmp_path, monkeypatch):
    """Stage only after advising the OS that source cache is reclaimable."""
    from zipfile import ZipExtFile

    picture = BytesIO()
    Image.new('RGB', (24, 16), 'navy').save(picture, 'PNG')
    document = Document()
    document.add_picture(BytesIO(picture.getvalue()))
    source = tmp_path / 'synthetic.docx'
    document.save(source)
    original = source.read_bytes()
    item = next(i for i in importer.inspect_docx(source).items if i.kind == 'image')
    monkeypatch.setattr(importer, '_INLINE_IMPORT_IMAGE_BYTES', 0)
    events = []
    read = ZipExtFile.read

    def advice(fd, offset, length, hint):
        assert os.fstat(fd).st_size == len(original)
        events.append('advice')

    def observed_read(stream, size=-1):
        if getattr(stream, 'name', '').startswith('word/media/'):
            events.append('image read')
        return read(stream, size)

    monkeypatch.setattr(os, 'posix_fadvise', advice, raising=False)
    monkeypatch.setattr(os, 'POSIX_FADV_DONTNEED', 4, raising=False)
    monkeypatch.setattr(ZipExtFile, 'read', observed_read)
    result = importer.read_import_image(source, item)
    assert result.data and source.read_bytes() == original
    assert events.index('advice') < events.index('image read')
