"""Native Word assembly must read ZIP artwork in bounded chunks."""
from io import BytesIO
from hashlib import sha256
from random import Random
from zipfile import BadZipFile, ZIP_STORED, ZipExtFile, ZipFile, _ZipWriteFile

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE as RT
from PIL import Image
import pytest

from app.monthly_report_model import ResolvedBlock
from app.monthly_report_native_document import read_native_document, write_native_document
from app.monthly_report_native_layout import build_native_docx
from tests.test_monthly_report_native_layout import draft, source


def test_native_assembly_reads_source_artwork_in_bounded_chunks(monkeypatch, tmp_path):
    path = source(tmp_path)
    document = Document(path)
    picture = BytesIO()
    Image.new('RGB', (128, 96), 'navy').save(picture, 'PNG')
    document.add_picture(BytesIO(picture.getvalue()))
    document.save(path)
    original = path.read_bytes()

    reads = []
    real_read = ZipExtFile.read

    def bounded_media_read(stream, size=-1):
        if getattr(stream, 'name', '').startswith('word/media/'):
            reads.append(size)
            assert 0 < size <= 1024 * 1024, 'Native artwork must be read in bounded chunks.'
        return real_read(stream, size)

    with monkeypatch.context() as patch:
        patch.setattr(ZipExtFile, 'read', bounded_media_read)
        result = build_native_docx(
            draft(ResolvedBlock('activity_summary', 'This month', text='Synthetic current activity.')),
            path,
        )
    assert reads
    assert path.read_bytes() == original
    with ZipFile(BytesIO(result)) as archive:
        assert b'Synthetic current activity.' in archive.read('word/document.xml')
        assert all(picture.getvalue() != archive.read(name)
                   for name in archive.namelist() if name.startswith('word/media/'))


def test_native_assembly_writes_preserved_artwork_in_bounded_chunks(monkeypatch, tmp_path):
    """Native Word serialization must not duplicate a large preserved media part."""
    path = source(tmp_path)
    document = Document(path)
    width, height = 1000, 700
    picture = BytesIO()
    Image.frombytes('RGB', (width, height), Random(470).randbytes(width * height * 3)).save(picture, 'PNG')
    raw = picture.getvalue()
    assert len(raw) > 1024 * 1024
    document.sections[0].header.paragraphs[0].add_run().add_picture(BytesIO(raw))
    document.save(path)
    original = path.read_bytes()

    real_write = ZipFile.writestr
    real_member_write = _ZipWriteFile.write
    writes = []

    def bounded_media_write(archive, name, data, *args, **kwargs):
        filename = name.filename if hasattr(name, 'filename') else name
        assert not (filename.startswith('word/media/') and len(data) > 1024 * 1024), (
            'Native artwork must be written in bounded chunks.')
        return real_write(archive, name, data, *args, **kwargs)

    def bounded_member_write(stream, data):
        if stream._zinfo.filename.startswith('word/media/'):
            writes.append(len(data))
            assert len(data) <= 1024 * 1024, 'Native artwork chunks must stay bounded.'
        return real_member_write(stream, data)

    with monkeypatch.context() as patch:
        patch.setattr(ZipFile, 'writestr', bounded_media_write)
        patch.setattr(_ZipWriteFile, 'write', bounded_member_write)
        result = build_native_docx(
            draft(ResolvedBlock('activity_summary', 'This month', text='Synthetic current activity.')),
            path,
        )
    assert writes and max(writes) == 1024 * 1024
    assert path.read_bytes() == original
    rendered = Document(BytesIO(result))
    assert any(part.blob == raw for part in rendered.sections[0].header.part.related_parts.values())
    assert 'Synthetic current activity.' in '\n'.join(p.text for p in rendered.paragraphs)


def _package_contents(document):
    def relationships(owner):
        return sorted((key, rel.reltype, rel.target_ref, rel.is_external)
                      for key, rel in owner.rels.items())

    package = document.part.package
    parts = {str(part.partname): (part.content_type, sha256(part.blob).hexdigest(), relationships(part))
             for part in package.iter_parts()}
    return relationships(package), parts


def test_chunked_native_reader_preserves_all_parts_and_relationships(tmp_path):
    path = source(tmp_path)
    document = Document(path)
    picture = BytesIO()
    Image.new('RGB', (24, 16), 'teal').save(picture, 'PNG')
    document.add_picture(BytesIO(picture.getvalue()))
    document.add_table(rows=2, cols=2).cell(1, 1).text = 'Synthetic cell'
    document.part.relate_to('https://example.invalid/synthetic', RT.HYPERLINK, is_external=True)
    document.save(path)
    raw = path.read_bytes()

    regular = Document(BytesIO(raw))
    streamed = read_native_document(BytesIO(raw))
    assert _package_contents(streamed) == _package_contents(regular)


def test_chunked_native_writer_matches_python_docx_package_contents(tmp_path):
    path = source(tmp_path)
    document = Document(path)
    picture = BytesIO()
    Image.new('RGB', (24, 16), 'teal').save(picture, 'PNG')
    document.add_picture(BytesIO(picture.getvalue()))
    document.sections[0].header.paragraphs[0].add_run().add_picture(BytesIO(picture.getvalue()))
    document.add_table(rows=2, cols=2).cell(1, 1).text = 'Synthetic cell'
    document.part.relate_to('https://example.invalid/synthetic', RT.HYPERLINK, is_external=True)

    regular, streamed = BytesIO(), BytesIO()
    document.save(regular)
    write_native_document(document, streamed)
    with ZipFile(regular) as expected, ZipFile(streamed) as actual:
        def contents(archive):
            return {info.filename: (info.compress_type, info.external_attr, archive.read(info))
                    for info in archive.infolist()}
        assert contents(actual) == contents(expected)


def test_chunked_native_reader_rejects_corrupted_referenced_media(tmp_path):
    document = Document()
    picture = BytesIO()
    Image.new('RGB', (24, 16), 'teal').save(picture, 'PNG')
    document.add_picture(BytesIO(picture.getvalue()))
    original = tmp_path / 'original.docx'
    document.save(original)
    staged = tmp_path / 'stored.docx'
    with ZipFile(original) as source_archive, ZipFile(staged, 'w') as target:
        for info in source_archive.infolist():
            data = source_archive.read(info)
            if info.filename.startswith('word/media/'):
                info.compress_type = ZIP_STORED
            target.writestr(info, data)
    raw = bytearray(staged.read_bytes())
    offset = raw.find(picture.getvalue())
    assert offset >= 0
    raw[offset + len(picture.getvalue()) - 1] ^= 1
    with pytest.raises(BadZipFile, match='CRC'):
        read_native_document(BytesIO(raw))
