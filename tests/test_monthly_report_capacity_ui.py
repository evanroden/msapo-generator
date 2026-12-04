from dataclasses import replace
from io import BytesIO
from concurrent.futures import Future

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_capacity_ui as ui
from app.monthly_report_model import ResolvedBlock
from test_monthly_report_capacity import profile as capacity_profile, CSV, draft, saved


@pytest.fixture
def profile(tmp_path, monkeypatch):
    return capacity_profile.__wrapped__(tmp_path, monkeypatch)


APP = '''
import streamlit as st
from app.monthly_report_capacity_ui import render_capacity
def field(key, value):
    if key not in st.session_state:
        st.session_state[key] = value
    return key
draft = st.session_state['test_draft']
block = next(b for b in draft.blocks if b.key == 'thermal_capacity')
draft, block = render_capacity(draft, block, 'test', field)
st.session_state['test_draft'] = draft
st.session_state['test_block'] = block
'''


def app_for(monkeypatch, profile, initial=None):
    upload = BytesIO(CSV)
    upload.name = "capacity.csv"
    monkeypatch.setattr(ui.st, "file_uploader", lambda *args, **kwargs: upload)
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = initial or draft(profile)
    return app.run()


def test_upload_reviews_and_saves_all_sites_once(profile, monkeypatch):
    app = app_for(monkeypatch, profile)
    assert not app.exception
    assert capacity.load_capacity(profile.contract).revision == 1
    assert not app.checkbox
    assert not any(b.label.startswith("Save capacity") for b in app.button)
    assert {s for t in capacity.load_capacity(profile.contract).tables for s in t.site_keys} == {"north", "south"}
    block = app.session_state["test_block"]
    assert len(block.extra_tables[0].rows) == 4
    assert block.extra_tables[0].bold_rows == (
        (0, block.extra_tables[0].rows[0]),
        (1, block.extra_tables[0].rows[1]),
    )
    app.run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract).revision == 1
    assert not any(b.label.startswith("Save capacity") for b in app.button)
    assert next(w for w in app.toggle if w.label == "Correct existing reusable capacity").value is False


def test_actor_missing_disables_contract_save(profile, monkeypatch):
    app = app_for(monkeypatch, profile, replace(draft(profile), prepared_by=""))
    assert not app.exception
    assert next(b for b in app.button if b.label == "Apply reviewed capacity for 2 sites").disabled
    assert capacity.load_capacity(profile.contract) is None


def test_shared_save_keeps_existing_manual_report_content(profile, monkeypatch):
    manual = ResolvedBlock("thermal_capacity", "This month", text="Manual plant note", rows=(("NH", "Steam", "123", "lb/hr"),))
    app = app_for(monkeypatch, profile, draft(profile, manual))
    assert not app.exception
    assert capacity.load_capacity(profile.contract).revision == 1
    assert app.session_state["test_block"] == manual


def test_existing_capacity_does_not_get_overwritten_by_repeated_upload(profile, monkeypatch):
    app = app_for(monkeypatch, profile)
    assert capacity.load_capacity(profile.contract).revision == 1
    app.run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract).revision == 1
    assert not any(b.label.startswith("Apply reviewed capacity") for b in app.button)
    next(w for w in app.toggle if w.label == "Correct existing reusable capacity").set_value(True).run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract).revision == 1


def test_image_upload_requires_explicit_read_then_reviews_all_sites(profile, monkeypatch):
    upload = BytesIO()
    Image.new("RGB", (200, 100), "white").save(upload, "PNG")
    upload.name = "capacity.png"
    monkeypatch.setattr(ui.st, "file_uploader", lambda *args, **kwargs: upload)
    requests = []
    def start(prepare, read):
        requests.append(prepare())
        future = Future()
        future.set_result({"tables": [{"title": "Thermal capacity", "page": 1,
            "columns": ["Facility", "Service", "Capacity", "Units"],
            "rows": [["NH", "Chilled water", "1200", "tons"], ["SH", "Steam", "40000", "lb/hr"]]}]})
        return future
    monkeypatch.setattr(ui, "start_receipt", start)
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = draft(profile)
    app.run()
    assert not app.exception
    assert requests == []
    next(b for b in app.button if b.label == "Read capacity file").click().run()
    assert not app.exception
    assert len(requests) == 1 and any(part["type"] == "image" for part in requests[0])
    assert not any("Check reading" in b.label for b in app.button)
    assert capacity.load_capacity(profile.contract) is None
    next(b for b in app.button if b.label == "Apply reviewed capacity for 2 sites").click().run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract).revision == 1


def test_saved_contract_capacity_uses_secondary_edit_control_and_preserves_version(profile, monkeypatch):
    app = app_for(monkeypatch, profile)
    assert not app.exception
    saved = capacity.load_capacity(profile.contract)
    assert saved and saved.revision == 1
    assert next(item for item in app.expander if item.label == "Capacity source and reusable data").proto.expanded is True

    app.run()
    assert not app.exception
    assert next(item for item in app.expander if item.label == "Capacity source and reusable data").proto.expanded is True
    # app_for stubs st.file_uploader and therefore emits no native widget delta.\n    # The real uploader and stable identity are verified by the re-entry test below.
    assert any("Edit this report’s capacity values in the table above" in item.value for item in app.caption)
    assert any(item.value == "Capacity · reused contract rows; this report's sites are emphasized"
               for item in app.caption)
    assert "Previously saved report versions stay unchanged" in app.toggle("test_capacity_change").proto.help
    assert next(item for item in app.toggle
                if item.label == "Correct existing reusable capacity").value is False
    assert capacity.load_capacity(profile.contract) == saved

    next(item for item in app.toggle
         if item.label == "Correct existing reusable capacity").set_value(True).run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract) == saved
    assert next(item for item in app.toggle
                if item.label == "Correct existing reusable capacity").value is True


def test_first_time_capacity_upload_stays_primary_and_requires_no_optional_maintenance(
        profile, monkeypatch):
    monkeypatch.setattr(ui.st, "file_uploader", lambda *args, **kwargs: None)
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = draft(profile)
    app.run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract) is None
    assert next(item for item in app.expander if item.label == "Capacity source and reusable data").proto.expanded is True
    assert any("upload a thermal capacity file below" in item.value for item in app.caption)
    assert any("Clear site matches fill missing reusable capacity automatically" in item.value
               for item in app.get("caption"))
    # No empty upload should alter the report or create a shared site table.
    original = app.session_state["test_block"].fingerprint
    app.run()
    assert not app.exception
    assert app.session_state["test_block"].fingerprint == original
    assert capacity.load_capacity(profile.contract) is None


def test_saved_thermal_capacity_file_is_directly_reachable_on_first_and_reentry(profile):
    """An existing value must not conceal the supported upload route."""
    from test_monthly_report_capacity import saved as save_values
    state = save_values(profile)
    current = draft(profile, capacity.capacity_block(profile, state))
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = current
    app.run()
    assert not app.exception
    panel = next(e for e in app.expander if e.label == "Capacity source and reusable data")
    assert panel.proto.expanded is True
    uploads = [u for u in app.get("file_uploader") if u.label == "Thermal capacity file"]
    assert len(uploads) == 1
    assert any("Existing reusable-site values change only after an explicit correction" in c.value
               for c in app.caption)
    first_id = uploads[0].id
    app.run()
    assert not app.exception
    uploads = [u for u in app.get("file_uploader") if u.label == "Thermal capacity file"]
    assert len(uploads) == 1 and uploads[0].id == first_id
    assert app.session_state["test_draft"] == current
    assert capacity.load_capacity(profile.contract) == state
