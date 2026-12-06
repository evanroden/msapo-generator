"""Privacy checks can inspect unchanged images without whole-media reads."""

from io import BytesIO
from zipfile import BadZipFile, ZIP_STORED, ZipFile

from PIL import Image, PngImagePlugin
import pytest

from app.monthly_report_media_privacy import sanitize_package_media, sanitize_package_transparency
from app import monthly_report_render_jobs as jobs


def _opaque_package():
    image = BytesIO()
    Image.new("RGB", (64, 48), "purple").save(image, "PNG")
    package = BytesIO()
    with ZipFile(package, "w", ZIP_STORED) as archive:
        archive.writestr("word/document.xml", b"<document>Synthetic only</document>")
        archive.writestr("word/media/image1.png", image.getvalue())
    return package.getvalue()


@pytest.mark.parametrize("sanitize", [sanitize_package_media, sanitize_package_transparency])
def test_unchanged_opaque_image_is_checked_without_whole_media_read(monkeypatch, sanitize):
    package = _opaque_package()
    original_read = ZipFile.read

    def read(archive, name, *args, **kwargs):
        filename = name.filename if hasattr(name, "filename") else name
        assert not filename.startswith("word/media/"), "Unchanged media must be checked in chunks."
        return original_read(archive, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "read", read)
    assert sanitize(package) == package


@pytest.mark.parametrize("sanitize", [sanitize_package_media, sanitize_package_transparency])
def test_streamed_unchanged_image_still_checks_zip_crc(sanitize):
    package = bytearray(_opaque_package())
    with ZipFile(BytesIO(package)) as archive:
        info = archive.getinfo("word/media/image1.png")
        offset = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    package[offset + info.file_size - 1] ^= 1
    with pytest.raises(BadZipFile, match="CRC"):
        sanitize(bytes(package))


def test_changed_images_keep_privacy_and_visible_pixels_in_a_multi_image_package():
    rgba = Image.new("RGBA", (2, 1))
    rgba.putdata([(200, 30, 90, 0), (4, 80, 30, 255)])
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Author", "Synthetic author")
    first, second = BytesIO(), BytesIO()
    rgba.save(first, "PNG", pnginfo=metadata)
    Image.new("RGB", (2, 1), "purple").save(second, "PNG", pnginfo=metadata)
    output = BytesIO()
    with ZipFile(output, "w", ZIP_STORED) as archive:
        archive.writestr("word/document.xml", b"<document>Synthetic only</document>")
        archive.writestr("word/media/image1.png", first.getvalue())
        archive.writestr("word/media/image2.png", second.getvalue())
    original = output.getvalue()
    clean = sanitize_package_media(sanitize_package_transparency(original))
    assert clean != original
    with ZipFile(BytesIO(clean)) as archive:
        assert archive.read("word/document.xml") == b"<document>Synthetic only</document>"
        for name in ("word/media/image1.png", "word/media/image2.png"):
            with Image.open(BytesIO(archive.read(name))) as image:
                assert "Author" not in image.info
                if name.endswith("image1.png"):
                    assert image.getpixel((0, 0)) == (0, 0, 0, 0)
                    assert image.getpixel((1, 0)) == (4, 80, 30, 255)
                else:
                    assert image.getpixel((0, 0)) == (128, 0, 128)


def test_metadata_rewrite_refuses_before_whole_image_read_when_memory_is_low(monkeypatch):
    image = BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Author", "Synthetic author")
    Image.new("RGB", (64, 48), "purple").save(image, "PNG", pnginfo=metadata)
    package = BytesIO()
    with ZipFile(package, "w", ZIP_STORED) as archive:
        archive.writestr("word/media/image1.png", image.getvalue())
    monkeypatch.setattr(jobs, "memory_headroom", lambda: 32 * 1024 * 1024)
    original_read = ZipFile.read

    def read(archive, name, *args, **kwargs):
        filename = name.filename if hasattr(name, "filename") else name
        assert not filename.startswith("word/media/"), "Refuse before materializing the image."
        return original_read(archive, name, *args, **kwargs)

    monkeypatch.setattr(ZipFile, "read", read)
    with pytest.raises(ValueError, match="memory"):
        sanitize_package_media(package.getvalue())


def test_privacy_scratch_failure_is_a_safe_retryable_error(monkeypatch):
    from app import monthly_report_media_privacy as privacy

    image = BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Author", "Synthetic author")
    Image.new("RGB", (64, 48), "purple").save(image, "PNG", pnginfo=metadata)
    package = BytesIO()
    with ZipFile(package, "w", ZIP_STORED) as archive:
        archive.writestr("word/media/image1.png", image.getvalue())
    original = package.getvalue()

    def no_scratch(*_args, **_kwargs):
        raise OSError("synthetic scratch failure")

    monkeypatch.setattr(privacy.tempfile, "TemporaryFile", no_scratch)
    with pytest.raises(ValueError, match="safely|retry"):
        sanitize_package_media(original)
    assert package.getvalue() == original
