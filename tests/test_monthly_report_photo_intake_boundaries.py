"""Synthetic ordinary-photo intake protects the actual configured budgets."""

from io import BytesIO
import random

from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_image_upload as photos
from app import monthly_report_library as library
from app import monthly_report_visual_ui as visual_ui
from test_monthly_report_photo_review_ui import SCRIPT


class Upload(BytesIO):
    def __init__(self, data, *, name="synthetic-photo.png", advertised=None):
        super().__init__(data)
        self.name = name
        self.size = len(data) if advertised is None else advertised


def _noise_png(size, *, transparent=False):
    width, height = size
    random_bytes = random.Random(451).randbytes(width * height * (4 if transparent else 3))
    image = Image.frombytes("RGBA" if transparent else "RGB", size, random_bytes)
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def test_photo_uses_lower_configured_library_cap_and_keeps_original(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 50_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 10_000)
    raw = _noise_png((80, 80))
    assert 10_000 < len(raw) < 50_000
    outcome = photos.read_photo_upload_detailed(Upload(raw), allow_lower_cap_shrink=True)
    assert len(outcome.data) <= library.MAX_ASSET_BYTES
    assert outcome.compressed and photos.load_original(outcome.original_name) == raw
    with Image.open(BytesIO(outcome.data)) as picture:
        picture.verify()


def test_unknown_role_does_not_gain_lossy_shrink_at_lower_library_cap(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 50_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 10_000)
    raw = _noise_png((80, 80))
    assert 10_000 < len(raw) < 50_000
    with pytest.raises(ValueError, match="synthetic-opaque-diagram.png.*10,000 bytes"):
        photos.read_photo_upload_detailed(Upload(raw, name="synthetic-opaque-diagram.png"))
    assert not list(tmp_path.rglob("*.orig"))


def test_unknown_role_retains_existing_shrink_only_if_it_fits(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 12_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 10_000)
    raw = _noise_png((80, 80))
    previous = photos.shrink_image(raw, 12_000)
    assert previous is not None and len(previous) <= 10_000 < 12_000 < len(raw)
    outcome = photos.read_photo_upload_detailed(Upload(raw, name="synthetic-existing-photo.png"))
    assert outcome.data == previous and photos.load_original(outcome.original_name) == raw


def test_unknown_role_refuses_when_existing_shrink_misses_library_cap(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 12_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 1_000)
    raw = _noise_png((80, 80))
    previous = photos.shrink_image(raw, 12_000)
    assert previous is not None and 1_000 < len(previous) <= 12_000 < len(raw)
    with pytest.raises(ValueError, match="synthetic-opaque-diagram.png.*1,000 bytes"):
        photos.read_photo_upload_detailed(Upload(raw, name="synthetic-opaque-diagram.png"))
    assert not list(tmp_path.rglob("*.orig"))


def test_progress_photo_uses_lower_library_cap_silently(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 50_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 10_000)
    raw = _noise_png((80, 80))
    upload = Upload(raw, name="synthetic-progress.png")
    real_uploader = visual_ui.st.file_uploader

    def uploader(label, *args, **kwargs):
        if label == "Progress photos":
            return [upload]
        return real_uploader(label, *args, **kwargs)

    monkeypatch.setattr(visual_ui.st, "file_uploader", uploader)
    app = AppTest.from_string(SCRIPT, default_timeout=60).run()
    next(button for button in app.button if button.label == "Add these photos").click().run()
    assert not app.exception and not app.error
    assert len(app.session_state.photos_draft.blocks[0].asset_hashes) == 3
    assert not any("compress" in caption.value.lower() for caption in app.caption)
    originals = list(tmp_path.rglob("*.orig"))
    assert len(originals) == 1 and originals[0].read_bytes() == raw


@pytest.mark.parametrize("advertised", [30_000, 70_000])
def test_actual_photo_bytes_cannot_exceed_admission_limit(monkeypatch, tmp_path, advertised):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "MAX_REPORT_IMAGE_UPLOAD_BYTES", 100_000)
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 60_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 60_000)
    raw = _noise_png((200, 200))
    assert len(raw) > 100_000
    upload = Upload(raw, name="/synthetic-private/oversized-photo.png", advertised=advertised)
    with pytest.raises(ValueError) as error:
        photos.read_photo_upload_detailed(upload)
    assert "oversized-photo.png" in str(error.value)
    assert "100,000 bytes" in str(error.value)
    assert "synthetic-private" not in str(error.value)
    assert not list(tmp_path.rglob("*.orig"))


@pytest.mark.parametrize("length,accepted", [(999, True), (1000, True), (1001, False)])
def test_photo_upload_limit_boundaries_preserve_cursor(monkeypatch, length, accepted):
    monkeypatch.setattr(photos, "MAX_REPORT_IMAGE_UPLOAD_BYTES", 1000)
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 1000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 1000)
    upload = Upload(b"x" * length)
    upload.seek(7)
    if accepted:
        assert photos.read_photo_upload_detailed(upload).data == b"x" * length
    else:
        with pytest.raises(ValueError, match="1,000 bytes"):
            photos.read_photo_upload_detailed(upload)
    assert upload.tell() == 7


def test_photo_size_mismatch_is_refused_before_reading_or_retaining(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "MAX_REPORT_IMAGE_UPLOAD_BYTES", 1000)
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 500)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 500)

    class Changed(Upload):
        def read(self, *args, **kwargs):
            raise AssertionError("Changed input was read before its size was checked")

        def getvalue(self):
            raise AssertionError("Changed input was materialized")

    upload = Changed(b"x" * 750, name="synthetic-changed.png", advertised=100)
    upload.seek(3)
    with pytest.raises(ValueError, match="synthetic-changed.png.*size changed"):
        photos.read_photo_upload_detailed(upload)
    assert upload.tell() == 3
    assert not list(tmp_path.rglob("*.orig"))


def test_stream_without_size_keeps_the_existing_photo_read_limit(monkeypatch, tmp_path):
    from app import monthly_report_cover_images as cover
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "MAX_REPORT_IMAGE_UPLOAD_BYTES", 10_000)
    monkeypatch.setattr(cover, "MAX_REPORT_IMAGE_BYTES", 2_000)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 2_000)
    raw = _noise_png((30, 30))
    assert 2_000 < len(raw) < 10_000
    with pytest.raises(ValueError, match="2,000 bytes"):
        photos.read_photo_upload_detailed(BytesIO(raw))
    assert not list(tmp_path.rglob("*.orig"))


def test_unreadable_photo_names_only_the_selected_file(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))

    class Unreadable(Upload):
        def seek(self, *args, **kwargs):
            raise ValueError("Synthetic private read failure")

    upload = Unreadable(b"synthetic", name="/synthetic-private/unreadable.png")
    with pytest.raises(ValueError) as error:
        photos.read_photo_upload_detailed(upload)
    assert "unreadable.png" in str(error.value)
    assert "synthetic-private" not in str(error.value)
    assert "Synthetic private read failure" not in str(error.value)
    assert not list(tmp_path.rglob("*.orig"))


def test_unshrinkable_photo_names_file_and_actual_cap_without_changing_review(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 2_048)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 2_048)
    raw = _noise_png((80, 80), transparent=True)
    upload = Upload(raw, name="/synthetic-private/transparent-photo.png")
    real_uploader = visual_ui.st.file_uploader

    def uploader(label, *args, **kwargs):
        if label == "Progress photos":
            return [upload]
        return real_uploader(label, *args, **kwargs)

    monkeypatch.setattr(visual_ui.st, "file_uploader", uploader)
    app = AppTest.from_string(SCRIPT, default_timeout=60).run()
    original = app.session_state.photos_draft
    next(button for button in app.button if button.label == "Add these photos").click().run()
    assert not app.exception
    assert app.session_state.photos_draft == original
    assert any("transparent-photo.png" in error.value and "2 KiB" in error.value
               and "synthetic-private" not in error.value for error in app.error)
    assert not list(tmp_path.rglob("*.orig"))


def test_bad_photo_in_a_batch_preserves_existing_review_and_does_not_add_sibling(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 2_048)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 2_048)
    good = BytesIO()
    Image.new("RGB", (20, 20), "orange").save(good, "PNG")
    uploads = [Upload(good.getvalue(), name="synthetic-good.png"),
               Upload(_noise_png((80, 80), transparent=True), name="synthetic-bad.png")]
    real_uploader = visual_ui.st.file_uploader

    def uploader(label, *args, **kwargs):
        if label == "Progress photos":
            return uploads
        return real_uploader(label, *args, **kwargs)

    monkeypatch.setattr(visual_ui.st, "file_uploader", uploader)
    app = AppTest.from_string(SCRIPT, default_timeout=60).run()
    original = app.session_state.photos_draft
    next(button for button in app.button if button.label == "Add these photos").click().run()
    assert not app.exception
    assert app.session_state.photos_draft == original
    assert any("synthetic-bad.png" in error.value for error in app.error)


def test_logo_refusal_reports_safe_filename_and_effective_cap(monkeypatch, tmp_path):
    from app import monthly_report_cover_ui as cover_ui

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(photos, "image_byte_limit", lambda: 2_048)
    monkeypatch.setattr(library, "MAX_ASSET_BYTES", 2_048)
    upload = Upload(_noise_png((80, 80), transparent=True),
                    name="/synthetic-private/rejected-logo.png")
    monkeypatch.setattr(cover_ui, "picture_uploader", lambda *args, **kwargs: upload)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_cover_ui import _upload_picture
from app.monthly_report_model import ResolvedBlock
st.session_state.setdefault("logo", ResolvedBlock("brand_logo", "Omit"))
st.session_state.setdefault("assets", {})
st.session_state.logo = _upload_picture(st.session_state.logo, "ENFRA logo", "test", st.session_state.assets)
''').run()
    original = app.session_state.logo
    next(button for button in app.button if button.label == "Use this ENFRA logo").click().run()
    assert not app.exception
    assert app.session_state.logo == original and not app.session_state.assets
    assert any("rejected-logo.png" in error.value and "2 KiB" in error.value
               and "synthetic-private" not in error.value for error in app.error)
    assert "private details" not in cover_ui._picture_error(ValueError("Photo private details"))
