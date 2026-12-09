"""#1243 owner decision (30 Nov 2026): compression is silent.

An oversized progress photo is compressed in the background and the copy
is used; the original is kept internally. The page shows no "Compressed
from ..." line and no "Use original" choice.
"""
from io import BytesIO

from streamlit.testing.v1 import AppTest

from app import monthly_report_image_upload as upload_mod
from app import monthly_report_visual_ui as visual_ui
from app.monthly_report_image_upload import load_original
from test_monthly_report_photo_review_ui import SCRIPT
from test_monthly_size_caps_1243 import noisy_jpeg


class Upload(BytesIO):
    def __init__(self, data, name="site-photo.jpg"):
        super().__init__(data)
        self.name = name
        self.size = len(data)


def test_oversized_progress_photo_is_compressed_and_used_without_any_notice(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload_mod, "image_byte_limit", lambda **kw: 2_000_000)
    raw = noisy_jpeg()
    assert len(raw) > 2_000_000
    kept = []
    real_keep = upload_mod.keep_original

    def keep(original, **kwargs):
        name = real_keep(original, **kwargs)
        kept.append(name)
        return name

    monkeypatch.setattr(upload_mod, "keep_original", keep)
    real_uploader = visual_ui.st.file_uploader

    def uploader(label, *args, **kwargs):
        if label == "Progress photos":
            return [Upload(raw)]
        return real_uploader(label, *args, **kwargs)

    monkeypatch.setattr(visual_ui.st, "file_uploader", uploader)
    # The add run reruns straight after storing the photos, so record every
    # caption and checkbox drawn on the way rather than reading the final page.
    drawn = []
    for name in ("caption", "checkbox", "info", "markdown", "write", "warning"):
        real = getattr(visual_ui.st, name)

        def spy(*args, _real=real, **kwargs):
            drawn.append(" ".join(str(a) for a in args[:1]) + " " + str(kwargs.get("label", "")))
            return _real(*args, **kwargs)

        monkeypatch.setattr(visual_ui.st, name, spy)
    app = AppTest.from_string(SCRIPT, default_timeout=60).run()
    assert not app.exception
    next(b for b in app.button if b.label == "Add these photos").click().run()
    assert not app.exception
    assert not app.error

    assert drawn, "the spies saw nothing; the test would pass vacuously"
    assert not any("compress" in text.casefold() for text in drawn), drawn
    assert not any("use original" in text.casefold() for text in drawn), drawn

    # The original was kept internally and is byte-identical.
    assert len(kept) == 1 and kept[0]
    assert load_original(kept[0]) == raw
    # The compressed copy, not the original, became the report's photo.
    added = app.session_state.photos_draft.blocks[0].asset_hashes
    assert len(added) == 3
