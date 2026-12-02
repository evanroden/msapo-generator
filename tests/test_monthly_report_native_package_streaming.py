"""Passive native package copies retain checks without whole-media reads."""

from hashlib import file_digest
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from PIL import Image
import pytest

from app import monthly_report_native_package as native


def test_passive_native_copy_streams_media_and_preserves_original(monkeypatch, tmp_path):
    picture = BytesIO()
    Image.new("RGB", (64, 48), "navy").save(picture, "PNG")
    picture.seek(0)
    document = Document()
    document.add_paragraph("Synthetic report source.")
    document.add_picture(picture)
    original = tmp_path / "source.docx"
    document.save(original)
    with original.open("rb") as stream:
        original_hash = file_digest(stream, "sha256").hexdigest()

    real_read = ZipFile.read

    def bounded_read(archive, name, *args, **kwargs):
        filename = name.filename if hasattr(name, "filename") else name
        assert not filename.startswith("word/media/"), "Media must use the bounded streaming reader."
        return real_read(archive, name, *args, **kwargs)

    target = tmp_path / "passive.docx"
    with monkeypatch.context() as patch:
        patch.setattr(ZipFile, "read", bounded_read)
        with target.open("w+b") as stream:
            native.passive_docx_into(original, stream)
    with original.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == original_hash
    rendered = Document(target)
    assert rendered.paragraphs[0].text == "Synthetic report source."
    assert len(rendered.inline_shapes) == 1


def test_passive_copy_rejects_media_changed_after_validation(monkeypatch, tmp_path):
    picture = BytesIO()
    Image.new("RGB", (64, 48), "green").save(picture, "PNG")
    picture.seek(0)
    document = Document()
    document.add_paragraph("Synthetic report source.")
    document.add_picture(picture)
    original = tmp_path / "source.docx"
    document.save(original)
    with ZipFile(original) as package:
        name = next(n for n in package.namelist() if n.startswith("word/media/"))
        media = package.read(name)

    real_open = ZipFile.open
    reads = []

    def changed_on_copy(archive, member, mode="r", *args, **kwargs):
        filename = member.filename if hasattr(member, "filename") else member
        if filename == name and mode == "r":
            reads.append(filename)
            if len(reads) == 4:
                return BytesIO(media + b"changed")
        return real_open(archive, member, mode, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "open", changed_on_copy)
    with pytest.raises(native.ImportError, match="changed while being copied"):
        native.passive_docx_into(original, BytesIO())


def test_native_scratch_failure_preserves_the_source_and_reports_retry(monkeypatch, tmp_path):
    from app import monthly_report_native_layout as layout
    from app.monthly_report_model import ResolvedBlock
    from test_monthly_report_native_layout import draft, source

    original = source(tmp_path)
    with original.open("rb") as stream:
        original_hash = file_digest(stream, "sha256").digest()

    def no_scratch(*_args, **_kwargs):
        raise OSError("synthetic scratch failure")

    monkeypatch.setattr(layout.tempfile, "TemporaryFile", no_scratch)
    with pytest.raises(layout.NativeLayoutError, match="retry|Retry"):
        layout.build_native_docx(draft(ResolvedBlock("activity_summary", "This month", text="Synthetic current work.")),
                                 original)
    with original.open("rb") as stream:
        assert file_digest(stream, "sha256").digest() == original_hash
