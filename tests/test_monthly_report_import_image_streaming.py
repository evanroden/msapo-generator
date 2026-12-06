"""Large embedded pictures are read without duplicating the compressed image."""
from io import BytesIO
from random import Random
from zipfile import ZIP_STORED, ZipExtFile, ZipFile

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_docx as report_docx
from app import monthly_report_import as importer
from app.monthly_report_docx import normalize_imported_report_image, normalize_report_image
from app.monthly_report_import import inspect_docx, read_import_image


def test_large_imported_artwork_is_read_in_bounded_chunks(tmp_path, monkeypatch):
    width, height = 1500, 1100
    picture = Image.frombytes('RGB', (width, height), Random(271).randbytes(width * height * 3))
    image_bytes = BytesIO()
    picture.save(image_bytes, 'PNG')
    raw = image_bytes.getvalue()
    assert 4 * 1024 * 1024 < len(raw) < 30 * 1024 * 1024
    expected = normalize_report_image(raw, '.png', line_art=True)
    document = Document()
    document.add_heading('Organization', 1)
    document.add_picture(BytesIO(raw))
    path = tmp_path / 'synthetic-reference.docx'
    document.save(path)
    original = path.read_bytes()
    item = next(item for item in inspect_docx(path).items if item.kind == 'image')

    reads = []
    real_read = ZipExtFile.read

    def bounded_media_read(stream, size=-1):
        if getattr(stream, 'name', '').startswith('word/media/'):
            reads.append(size)
            assert 0 < size <= 1024 * 1024, 'Imported artwork must be read in bounded chunks.'
        return real_read(stream, size)

    monkeypatch.setattr(ZipExtFile, 'read', bounded_media_read)
    assert read_import_image(path, item, line_art=True) == expected
    assert reads
    assert path.read_bytes() == original


@pytest.mark.parametrize('format_name,suffix,mode,line_art,transparent,rotate', [
    ('PNG', '.png', 'RGB', True, False, False),
    ('PNG', '.png', 'RGBA', True, True, False),
    ('JPEG', '.jpg', 'RGB', False, False, False),
    ('JPEG', '.jpg', 'RGB', False, False, True),
    ('GIF', '.gif', 'RGB', True, False, False),
    ('TIFF', '.tiff', 'RGB', True, False, False),
])
def test_streamed_normalization_matches_original_bytes(
        format_name, suffix, mode, line_art, transparent, rotate):
    image = Image.new(mode, (53, 32), (35, 68, 92, 128) if mode == 'RGBA' else (35, 68, 92))
    source = BytesIO()
    options = {}
    if rotate:
        exif = Image.Exif()
        exif[274] = 6
        options['exif'] = exif
    image.save(source, format_name, **options)
    raw = source.getvalue()
    options = {'line_art': line_art, 'preserve_transparency': transparent}
    assert normalize_imported_report_image(BytesIO(raw), len(raw), suffix, **options) == (
        normalize_report_image(raw, suffix, **options))


def test_explicit_original_photo_and_streamed_import_keep_their_own_size_policy():
    """An explicit original choice must not change ordinary imported artwork."""
    image = BytesIO()
    Image.new('RGB', (600, 400), 'teal').save(image, 'PNG')
    raw = image.getvalue()
    options = {'frame': (1, 1), 'dpi': 96}
    ordinary = normalize_report_image(raw, '.png', **options)
    retained = normalize_report_image(raw, '.png', use_original=True, **options)
    imported = normalize_imported_report_image(BytesIO(raw), len(raw), '.png', **options)
    assert (ordinary.width, ordinary.height) == (96, 64)
    assert (retained.width, retained.height) == (600, 400)
    assert imported == ordinary


def test_streamed_normalization_keeps_size_frame_and_pixel_guards(monkeypatch):
    source = BytesIO()
    Image.new('RGB', (3, 3), 'navy').save(source, 'PNG')
    raw = source.getvalue()
    monkeypatch.setattr(report_docx, 'image_byte_limit', lambda **kwargs: len(raw))
    assert normalize_imported_report_image(BytesIO(raw), len(raw), '.png').data
    with pytest.raises(ValueError, match='larger'):
        normalize_imported_report_image(BytesIO(raw), len(raw) + 1, '.png')
    with pytest.raises(ValueError, match='supported image format'):
        normalize_imported_report_image(BytesIO(raw), len(raw), '.exe')
    animated = BytesIO()
    first = Image.new('RGB', (3, 3), 'navy')
    first.save(animated, 'GIF', save_all=True,
               append_images=[Image.new('RGB', (3, 3), 'teal')])
    frames = animated.getvalue()
    monkeypatch.setattr(report_docx, 'image_byte_limit', lambda **kwargs: max(len(raw), len(frames)))
    for normalize in (
            lambda: normalize_report_image(frames, '.gif'),
            lambda: normalize_imported_report_image(BytesIO(frames), len(frames), '.gif')):
        with pytest.raises(ValueError, match='single image'):
            normalize()
    monkeypatch.setattr(report_docx, '_MAX_PIXELS_PER_FRAME', 8)
    for normalize in (
            lambda: normalize_report_image(raw, '.png'),
            lambda: normalize_imported_report_image(BytesIO(raw), len(raw), '.png')):
        with pytest.raises(ValueError, match='too large to decode safely'):
            normalize()


def test_streamed_import_rejects_corrupt_media_before_decoding(tmp_path, monkeypatch):
    picture = BytesIO()
    Image.new('RGB', (16, 16), 'navy').save(picture, 'PNG')
    document = Document()
    document.add_picture(BytesIO(picture.getvalue()))
    original = tmp_path / 'source.docx'
    document.save(original)
    staged = tmp_path / 'stored.docx'
    with ZipFile(original) as source, ZipFile(staged, 'w') as target:
        for info in source.infolist():
            data = source.read(info)
            if info.filename.startswith('word/media/'):
                info.compress_type = ZIP_STORED
            target.writestr(info, data)
    item = next(item for item in inspect_docx(staged).items if item.kind == 'image')
    raw = bytearray(staged.read_bytes())
    offset = raw.find(picture.getvalue())
    assert offset >= 0
    raw[offset + len(picture.getvalue()) - 1] ^= 1
    staged.write_bytes(raw)
    monkeypatch.setattr(importer, '_INLINE_IMPORT_IMAGE_BYTES', 0)
    with pytest.raises(importer.ImportError, match='picture could not be read'):
        read_import_image(staged, item)


def test_image_staging_failure_keeps_original_unchanged(tmp_path, monkeypatch):
    picture = BytesIO()
    Image.new('RGB', (16, 16), 'navy').save(picture, 'PNG')
    document = Document()
    document.add_picture(BytesIO(picture.getvalue()))
    path = tmp_path / 'synthetic-reference.docx'
    document.save(path)
    original = path.read_bytes()
    item = next(item for item in inspect_docx(path).items if item.kind == 'image')
    monkeypatch.setattr(importer, '_INLINE_IMPORT_IMAGE_BYTES', 0)

    def no_temporary_space(*args, **kwargs):
        raise OSError('synthetic temporary-storage failure')

    monkeypatch.setattr(importer.tempfile, 'TemporaryFile', no_temporary_space)
    with pytest.raises(importer.ImportError, match='Saved versions were not changed'):
        read_import_image(path, item)
    assert path.read_bytes() == original
