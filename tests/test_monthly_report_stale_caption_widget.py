"""A stale blank caption widget must not erase a water page's caption.

The cloud browser keeps Streamlit session state between tasks (proven by the
Step 2(a) Demo North chip on the #1169 re-run). When a caption widget key
already holds "" from an earlier task, the page review consumed that blank as
a delivered edit: Include stored an empty source caption, the Add built a
water block with an empty caption, and the generated Word/PDF showed the
water screenshot with no caption line while the Activity pages kept theirs.
_sync_source_fields now refreshes a blank caption widget from the source (or
its generated default) whenever the view has no canonical view yet, or the
canonical source changed; a deliberate blank cleared by the operator in this
session is still stored, because then the canonical view matches the source
and the refresh does not run.
"""
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_qa_fixture as fixture
from app import monthly_report_sources as sources
from app.monthly_report_qa_imperfect_docs import load_pack
from app.monthly_report_testing import isolated


APP = '''
import streamlit as st
# AppTest runs the script on a different thread, so the test's isolated()
# contextvar does not propagate: bind the same QA identity here so the app
# resolves storage into the isolated bucket the test ingested into.
from hashlib import sha256
from app.monthly_report_testing import _SCOPE
_SCOPE.set(sha256(("monthly-qa-v1:" + "e" * 32).encode("ascii")).hexdigest()[:32])
from app.monthly_report_upload_ui import _render_section_page_review, render_uploads
from app.monthly_report_ui import _field
profile = st.session_state["profile"]
period = st.session_state["period"]
draft = st.session_state["draft"]
contents = st.session_state["evidence"]
blocks = st.session_state.get("blocks", {})
if not st.session_state.get("section7_done"):
    content = contents[0]
    revised = _render_section_page_review(
        profile, content, "test_prefix", _field, blocks,
        period=period, auto_include=True, contents=contents,
        editor_prefix="test_prefix", destination="water_reports")
    st.session_state["evidence"] = (revised,)
    st.session_state["returned_source"] = revised.source
    if dict(revised.source.captions).get(1):
        st.session_state["section7_done"] = True
else:
    st.session_state["test_prefix_evidence"] = contents
    srcs, additions, _specs = render_uploads(
        profile, period, "test_prefix", _field, attached_blocks=blocks,
        scope_draft=draft, section_page_owners=(contents[0].source.id,))
    st.session_state["manager_sources"] = srcs
    st.session_state["manager_additions"] = additions
    st.session_state["manager_blocks"] = blocks
'''

CAPTION = "QA_Water_Treatment_MixedPages.pdf · page/item 1"


def _water_content():
    with ZipFile(BytesIO(load_pack())) as archive:
        return archive.read("QA_Water_Treatment_MixedPages.pdf")


@contextmanager
def _editor(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with isolated("e" * 32):
        draft = fixture.prepare("prefill")
        profile = fixture.profile()
        water, _ = sources.ingest(profile, "QA_Water_Treatment_MixedPages.pdf", _water_content())
        app = AppTest.from_string(APP, default_timeout=60)
        app.session_state["profile"] = profile
        app.session_state["period"] = fixture.PERIOD
        app.session_state["draft"] = draft
        app.session_state["evidence"] = (water,)
        app.session_state["blocks"] = {}
        yield app, water


def _include(app):
    app.run()
    assert not app.exception, app.exception
    keep = [b for b in app.button if b.label == "Include page"]
    assert keep and not keep[0].disabled
    keep[0].click().run()
    assert not app.exception, app.exception


def _add(app):
    app.run()  # advance to the manager phase now section7_done is set
    assert not app.exception, app.exception
    add = [b for b in app.button if b.label == "Add selected pages and tables to report"]
    assert add, "no Add button"
    add[0].click().run()
    assert not app.exception, app.exception
    water_block = app.session_state["manager_additions"].get("water_reports")
    assert water_block is not None, "no water_reports block after Add"
    return water_block


def test_section7_include_stores_water_caption(monkeypatch, tmp_path):
    with _editor(monkeypatch, tmp_path) as (app, _water):
        _include(app)
        assert dict(app.session_state["returned_source"].captions).get(1) == CAPTION


def test_manager_add_keeps_water_caption(monkeypatch, tmp_path):
    with _editor(monkeypatch, tmp_path) as (app, _water):
        _include(app)
        assert _add(app).asset_captions == (CAPTION,)


def test_stale_blank_caption_widget_does_not_erase_water_caption(monkeypatch, tmp_path):
    with _editor(monkeypatch, tmp_path) as (app, water):
        # Stale value restored from an earlier task: the section-7 caption
        # widget key already holds "" before the review ever renders here.
        app.session_state["test_prefix_" + water.source.id + "_caption_1"] = ""
        _include(app)
        assert dict(app.session_state["returned_source"].captions).get(1) == CAPTION
        assert _add(app).asset_captions == (CAPTION,)


def test_stale_blank_caption_widget_with_prior_canonical_view(monkeypatch, tmp_path):
    with _editor(monkeypatch, tmp_path) as (app, water):
        app.session_state["test_prefix_" + water.source.id + "_caption_1"] = ""
        # The restored session also carries the previous task's canonical view:
        # a differently-fingerprinted source, so the sync refresh runs on change.
        old = replace(water.source, captions=((1, "stale caption from prior task"),))
        app.session_state["test_prefix_" + water.source.id + "_canonical_view"] = old
        _include(app)
        assert dict(app.session_state["returned_source"].captions).get(1) == CAPTION
        assert _add(app).asset_captions == (CAPTION,)


def test_deliberate_blank_caption_survives(monkeypatch, tmp_path):
    """An operator who deliberately clears the caption field (after it was
    shown with the generated default) still gets a blank caption stored."""
    with _editor(monkeypatch, tmp_path) as (app, _water):
        app.run()
        assert not app.exception, app.exception
        caption_widgets = [w for w in app.text_input if w.label == "Page caption"]
        assert caption_widgets and caption_widgets[0].value == CAPTION
        caption_widgets[0].set_value("").run()
        assert not app.exception, app.exception
        keep = [b for b in app.button if b.label == "Include page"]
        assert keep and not keep[0].disabled
        keep[0].click().run()
        assert not app.exception, app.exception
        assert dict(app.session_state["returned_source"].captions).get(1) == ""
