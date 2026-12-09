"""Synthetic passive Word media stays validated while being copied in chunks."""

from hashlib import file_digest
from io import BytesIO
import random
from zipfile import ZipExtFile, ZipFile

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_native_package as native


def _source(tmp_path):
    image = BytesIO()
    Image.new("RGB", (64, 48), "navy").save(image, "PNG")
    image.seek(0)
    document = Document()
    document.add_paragraph("Synthetic native report.")
    document.add_picture(image)
    path = tmp_path / "synthetic-source.docx"
    document.save(path)
    return path


def test_passive_package_streams_media_and_preserves_original(monkeypatch, tmp_path):
    original = _source(tmp_path)
    with original.open("rb") as source:
        original_hash = file_digest(source, "sha256").digest()
    real_read = ZipFile.read

    def bounded_read(archive, member, *args, **kwargs):
        name = member.filename if hasattr(member, "filename") else member
        assert not name.startswith("word/media/"), "A raster must not be read as one full ZIP member."
        return real_read(archive, member, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(ZipFile, "read", bounded_read)
        output = native.passive_docx(original)
    with original.open("rb") as source:
        assert file_digest(source, "sha256").digest() == original_hash
    rendered = Document(BytesIO(output))
    assert rendered.paragraphs[0].text == "Synthetic native report."
    assert len(rendered.inline_shapes) == 1
    with ZipFile(original) as before, ZipFile(BytesIO(output)) as after:
        name = next(name for name in before.namelist() if name.startswith("word/media/"))
        assert after.read(name) == before.read(name)


@pytest.mark.parametrize("same_length", [False, True])
def test_passive_package_refuses_media_changed_after_validation(monkeypatch, tmp_path, same_length):
    original = _source(tmp_path)
    with ZipFile(original) as archive:
        name = next(name for name in archive.namelist() if name.startswith("word/media/"))
        media = archive.read(name)
    real_open = ZipFile.open
    reads = []

    def changed_on_copy(archive, member, mode="r", *args, **kwargs):
        filename = member.filename if hasattr(member, "filename") else member
        if filename == name and mode == "r":
            reads.append(filename)
            if len(reads) == 2:
                changed = (media[:-1] + bytes([media[-1] ^ 1]) if same_length else
                           media + b"synthetic changed bytes")
                return BytesIO(changed)
        return real_open(archive, member, mode, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", changed_on_copy)
    with pytest.raises(native.ImportError, match="changed while being copied"):
        native.passive_docx(original)


def test_large_raster_reads_are_bounded_and_preserve_bytes(monkeypatch, tmp_path):
    image = BytesIO()
    pixels = random.Random(88).randbytes(1024 * 1024 * 3)
    Image.frombytes("RGB", (1024, 1024), pixels).save(image, "PNG")
    image.seek(0)
    document = Document()
    document.add_picture(image)
    original = tmp_path / "synthetic-large.docx"
    document.save(original)
    reads = []
    real_read = ZipExtFile.read

    def bounded_read(stream, size=-1):
        if getattr(stream, "name", "").startswith("word/media/"):
            reads.append(size)
            assert 0 < size <= 1024 * 1024
        return real_read(stream, size)

    with monkeypatch.context() as patch:
        patch.setattr(ZipExtFile, "read", bounded_read)
        output = native.passive_docx(original)
    assert len(reads) >= 6
    with ZipFile(original) as before, ZipFile(BytesIO(output)) as after:
        name = next(name for name in before.namelist() if name.startswith("word/media/"))
        assert after.read(name) == before.read(name)


def test_scratch_failure_refuses_without_changing_original(monkeypatch, tmp_path):
    original = _source(tmp_path)
    with original.open("rb") as source:
        original_hash = file_digest(source, "sha256").digest()

    def unavailable(*args, **kwargs):
        raise OSError("Synthetic scratch failure")

    monkeypatch.setattr(native.tempfile, "TemporaryFile", unavailable)
    with pytest.raises(native.ImportError, match="Retry; the original is unchanged"):
        native.passive_docx(original)
    with original.open("rb") as source:
        assert file_digest(source, "sha256").digest() == original_hash
