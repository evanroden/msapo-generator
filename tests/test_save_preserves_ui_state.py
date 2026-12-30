"""Owner decision 2026-12-29: saving must not change any UI state.

The tool autosaves on navigation, so a disclosure whose label or expanded
default is recomputed from saved data closes itself after a save. Disclosure
identity (label + expanded default) is seeded once per panel identity;
later saves only change the contents.
"""
from dataclasses import replace
from datetime import date

from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app.monthly_report_model import synthetic_profiles


APP = '''
import streamlit as st
from app.monthly_report_upload_ui import render_source_details
from app.monthly_report_model import synthetic_profiles

def field(key, value):
    st.session_state.setdefault(key, value)
    return key
st.session_state["_monthly_source_detail_anchors"] = set()
source = st.session_state["source"]
problems = tuple(st.session_state.get("problems", ()))
source = render_source_details(source, synthetic_profiles()[0], "view", field,
                               compact_problems=problems)
st.session_state["source"] = source
'''


def _app(monkeypatch, tmp_path, problems=()):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = b"Inspected pump. Bearing replacement remains recommended."
    content, _ = sources.ingest(profile, "2026-09-DemoNorth-synthetic.txt", raw)
    source = replace(content.source, service_date="", facility="",
                     classification="Vendor service")
    app = AppTest.from_string(APP)
    app.session_state["source"] = source
    app.session_state["problems"] = problems
    app.run()
    assert not app.exception
    return app, profile


def test_saving_source_details_keeps_disclosure_open_and_labelled(monkeypatch, tmp_path):
    app, profile = _app(monkeypatch, tmp_path)
    panel = app.expander[0]
    assert panel.proto.expanded is True  # missing date/site opens it first
    label = panel.label
    app.date_input[0].set_value(date(2026, 9, 16))
    app.selectbox[0].set_value(profile.facilities[0].key)
    app.button[0].click().run()
    assert not app.exception
    assert app.session_state["source"].service_date == "2026-09-16"
    # The autosave/navigation rerun after the save must not close or rename it.
    app.run()
    panel = app.expander[0]
    assert panel.label == label
    assert panel.proto.expanded is True


def test_cleared_problems_do_not_rename_or_close_the_panel(monkeypatch, tmp_path):
    app, _ = _app(monkeypatch, tmp_path, problems=("date unknown", "site unknown"))
    panel = app.expander[0]
    label = panel.label
    assert "date unknown" not in label  # problems live inside, not in identity
    assert any("date unknown" in c.value for c in app.caption)
    # Save elsewhere/autosave clears the problems; panel identity must hold.
    app.session_state["problems"] = ()
    app.run()
    assert not app.exception
    assert app.expander[0].label == label
    assert app.expander[0].proto.expanded == panel.proto.expanded


def test_seeded_disclosure_ignores_save_flips_until_identity_changes():
    from app.monthly_report_source_expander import seeded_disclosure

    state = {}
    assert seeded_disclosure(state, "k", ("report-1", "src"), True, "Panel") == (True, "Panel")
    # Saving flips the requested default and label; seeded identity holds.
    assert seeded_disclosure(state, "k", ("report-1", "src"), False, "Renamed") == (True, "Panel")
    # A different panel identity reseeds from its own first render.
    assert seeded_disclosure(state, "k", ("report-2", "src"), False, "Other") == (False, "Other")
    assert seeded_disclosure(state, "k", ("report-2", "src"), True, "Panel") == (False, "Other")
