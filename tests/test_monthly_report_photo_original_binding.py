"""A compressed progress photo's kept original is bound to its report's project (#1418).

Synthetic data only. Refs #1418.
"""
from io import BytesIO

from PIL import Image
from streamlit.testing.v1 import AppTest

from app import monthly_report_image_upload as images
from app.monthly_report_model import synthetic_profiles


SCRIPT = '''
from dataclasses import replace
import streamlit as st
from app.monthly_report_model import synthetic_draft, synthetic_profiles, ReportPeriod, ResolvedBlock
from app.monthly_report_ui import _field
from app.monthly_report_visual_ui import edit_photos
if "photos_draft" not in st.session_state:
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    st.session_state.photos_draft = replace(draft, blocks=(ResolvedBlock("improvements", "Last month"),))
draft = st.session_state.photos_draft
block = edit_photos(draft, draft.blocks[0], "photos", {}, _field)
st.session_state.photos_draft = replace(draft, blocks=(block,))
'''


class Upload(BytesIO):
    name = "synthetic-progress.png"

    @property
    def size(self):
        return len(self.getvalue())


def test_compressed_photo_original_is_readable_only_by_its_project(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(images, "image_byte_limit", lambda **_: 60_000)
    photo = BytesIO()
    Image.linear_gradient("L").resize((2400, 1600)).convert("RGB").save(photo, "PNG", compress_level=0)
    raw = photo.getvalue()
    from app import monthly_report_visual_ui as ui
    monkeypatch.setattr(ui.st, "file_uploader", lambda *a, **k: [Upload(raw)])
    app = AppTest.from_string(SCRIPT, default_timeout=30).run()
    next(b for b in app.button if b.label == "Add these photos").click().run()
    assert not app.exception
    assert len(app.session_state.photos_draft.blocks[0].asset_hashes) == 1
    import hashlib
    name = hashlib.sha256(raw).hexdigest() + ".orig"
    profile = synthetic_profiles()[0]
    assert images.rehydrate_original(name, contract=profile.contract, key=profile.key) == raw
    assert images.rehydrate_original(name, contract=profile.contract, key="another-project") is None
    assert images.rehydrate_original(name, contract="OTHER", key=profile.key) is None
