"""Oversized report photos are quietly shrunk instead of rejected (#1243)."""
import random
from io import BytesIO

import pytest
from PIL import Image

from app import monthly_report_cover_images as cover
from app import monthly_report_image_upload as images


def noisy_jpeg(size=(1800, 1800)):
    rnd = random.Random(1)
    image = Image.frombytes("RGB", size, bytes(rnd.randrange(256) for _ in range(size[0] * size[1] * 3)))
    out = BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


class Upload(BytesIO):
    @property
    def size(self):
        return len(self.getvalue())


def test_oversized_photo_is_shrunk_under_the_limit(monkeypatch):
    raw = noisy_jpeg()
    limit = len(raw) // 2
    monkeypatch.setattr(cover, "MAX_REPORT_IMAGE_BYTES", limit)
    monkeypatch.setattr(images, "_SHRINK_MIN_EDGE", 300)
    result = images.read_photo_upload(Upload(raw))
    assert len(result) <= limit
    assert Image.open(BytesIO(result)).format == "JPEG"


def test_small_photo_is_unchanged():
    raw = noisy_jpeg((64, 64))
    assert images.read_photo_upload(Upload(raw)) == raw


def test_cover_photo_is_never_shrunk(monkeypatch):
    raw = noisy_jpeg()
    monkeypatch.setattr(cover, "MAX_COVER_PHOTO_BYTES", len(raw) // 2)
    with pytest.raises(ValueError):
        cover.read_picture_upload(Upload(raw), cover_photo=True)


def test_transparent_png_falls_back_to_the_size_message(monkeypatch):
    out = BytesIO()
    Image.new("RGBA", (400, 400), (1, 2, 3, 4)).save(out, "PNG")
    raw = out.getvalue()
    monkeypatch.setattr(cover, "MAX_REPORT_IMAGE_BYTES", 10)
    with pytest.raises(ValueError):
        images.read_photo_upload(Upload(raw))


def test_unshrinkable_stays_rejected(monkeypatch):
    raw = noisy_jpeg()
    monkeypatch.setattr(cover, "MAX_REPORT_IMAGE_BYTES", 1000)
    with pytest.raises(ValueError):
        images.read_photo_upload(Upload(raw))


def test_unshrinkable_refusal_names_file_size_and_effective_cap(monkeypatch):
    raw = b"\xff" * (5 * 1024 * 1024)
    monkeypatch.setattr(cover, "MAX_REPORT_IMAGE_BYTES", 4 * 1024 * 1024)
    monkeypatch.setattr(images, "shrink_image", lambda data, limit: None)
    upload = Upload(raw)
    upload.name = "pump-room.png"
    with pytest.raises(ValueError) as error:
        images.read_photo_upload(upload)
    message = str(error.value)
    assert "pump-room.png" in message and "5.0 MB" in message and "4 MiB storage cap" in message
    assert "30 MiB" not in message


def test_photo_storage_cap_follows_the_environment(monkeypatch):
    import importlib
    monkeypatch.setenv("MSAPO_MAX_REPORT_IMAGE_STORAGE_MB", "48")
    try:
        importlib.reload(cover)
        assert cover.MAX_REPORT_IMAGE_BYTES == 48 * 1024 * 1024
    finally:
        monkeypatch.delenv("MSAPO_MAX_REPORT_IMAGE_STORAGE_MB")
        importlib.reload(cover)
    assert cover.MAX_REPORT_IMAGE_BYTES == 30 * 1024 * 1024


def test_progress_photo_upload_cap_is_raised_and_configurable():
    assert images.MAX_REPORT_IMAGE_UPLOAD_BYTES >= 100 * 1024 * 1024
    assert images.image_upload_limit() == images.MAX_REPORT_IMAGE_UPLOAD_BYTES
    assert images.image_upload_limit(cover_photo=True) == images.MAX_COVER_PHOTO_BYTES


def test_print_normalization_accepts_a_photo_between_the_old_and_new_cap(monkeypatch):
    from app import monthly_report_docx as docx
    raw = noisy_jpeg((300, 300))
    monkeypatch.setattr(cover, "MAX_REPORT_IMAGE_BYTES", len(raw) // 2)
    assert docx.normalize_report_image(raw, ".jpg").data


def test_oversized_original_is_kept(tmp_path, monkeypatch):
    import app.monthly_report_library as lib
    monkeypatch.setattr(lib, "_root", lambda: tmp_path)
    monkeypatch.setattr(lib, "_qa_path_guard", lambda path: None)
    name = images.keep_original(b"original-bytes")
    assert name and (tmp_path / "originals" / name).read_bytes() == b"original-bytes"


def _jpeg(size=(400, 300), exif_orientation=None):
    from io import BytesIO
    from PIL import Image
    out = BytesIO()
    image = Image.new("RGB", size, (200, 30, 30))
    exif = Image.Exif()
    if exif_orientation:
        exif[0x0112] = exif_orientation
    image.save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_shrink_applies_exif_orientation():
    from io import BytesIO
    from PIL import Image
    shrunk = images.shrink_image(_jpeg((400, 300), 6), 10 * 1024 * 1024)
    assert Image.open(BytesIO(shrunk)).size == (300, 400)


def test_shrink_rejects_animated_and_huge_images(monkeypatch):
    from io import BytesIO
    from PIL import Image
    frames = [Image.new("RGB", (40, 40), c) for c in ((255, 0, 0), (0, 255, 0))]
    out = BytesIO()
    frames[0].save(out, "WEBP", save_all=True, append_images=frames[1:], duration=50)
    assert images.shrink_image(out.getvalue(), 1024 * 1024) is None
    monkeypatch.setattr(images, "_MAX_PIXELS", 100)
    assert images.shrink_image(_jpeg(), 1024 * 1024) is None


def test_normalize_report_image_keeps_oversized_photo_original(tmp_path, monkeypatch):
    import app.monthly_report_library as lib
    import app.monthly_report_docx as docx
    monkeypatch.setattr(lib, "_root", lambda: tmp_path)
    monkeypatch.setattr(lib, "_qa_path_guard", lambda path: None)
    monkeypatch.setattr(docx, "image_byte_limit", lambda cover_photo=False: 1000)
    raw = _jpeg((600, 400))
    assert len(raw) > 1000
    docx.normalize_report_image(raw, ".jpg")
    kept = list((tmp_path / "originals").glob("*.orig"))
    assert len(kept) == 1 and kept[0].read_bytes() == raw
    assert list((tmp_path / "originals" / "index").glob("*.json"))


def test_fully_opaque_alpha_png_is_shrunk_but_real_transparency_is_not():
    import os
    from io import BytesIO
    from PIL import Image
    from app.monthly_report_image_upload import shrink_image
    opaque = Image.frombytes("RGBA", (1800, 1800), os.urandom(1800 * 1800 * 4))
    opaque.putalpha(255)
    buf = BytesIO(); opaque.save(buf, "PNG")
    out = shrink_image(buf.getvalue(), 8 * 1024 * 1024)
    assert out is not None and len(out) <= 8 * 1024 * 1024
    clear = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    buf = BytesIO(); clear.save(buf, "PNG")
    assert shrink_image(buf.getvalue(), 10) is None
