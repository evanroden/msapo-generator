"""Issue #1240: a same-session second edit delivered with pre-first-edit
callback args must chain onto the first edit it follows, not park.

Trace (served, bb23078f): the draft commit (capture) runs early in the
script while the Activity text area re-registers its on_change args late.
A rerun interrupted between the commit and the re-registration leaves the
second edit's callback bound to the pre-first-edit block while canonical
already holds the first edit. The receipt baseline then mismatches and the
second wording parks in the recovery panel ("shown as the earlier value");
after reload the parked wording is gone ("saved as the earlier value").

The fix chains the receipt when this session's previous receipt was made
against the exact block the stale callback still carries: canonical equal
to that previous edit's result is this session's own product, so the new
edit is sequential, not conflicting. Any other canonical revision still
parks fail-closed.
"""
from dataclasses import replace

from streamlit.testing.v1 import AppTest

APP = '''
import streamlit as st
from app.monthly_report_guided import (
    _edit_content, _mark_explicit_rich_text_edit, _rich_text_editor_key,
    _rich_text_scope)
from app.monthly_report_model import BlockSpec, ResolvedBlock
from app.monthly_report_ui import _field

block = st.session_state.setdefault(
    "canonical_block",
    ResolvedBlock("activity_summary", "This month",
                  text="Three September work orders: 3 total, 2 completed, 1 open (66.7%)."))
# The block the text area's on_change args were first registered with. An
# interrupted rerun can deliver the next edit against these stale args even
# after the draft commit moved canonical past them.
args_block = st.session_state.setdefault("args_block", block)
spec = BlockSpec("activity_summary", "rich_text")
editor_key = _rich_text_editor_key("race_probe", block)
marker = editor_key + "_explicitly_edited"
scope = _rich_text_scope("race_probe")

def deliver_stale_second():
    st.session_state[editor_key] = st.session_state.get(
        "stale_text", "Second edit delivered with stale args.")
    _mark_explicit_rich_text_edit(marker, editor_key, args_block, scope)

st.button("Deliver stale second edit", on_click=deliver_stale_second)
result = _edit_content(spec, block, None, "race_probe", {}, _field)
st.session_state["result"] = result
st.session_state["canonical_block"] = result
st.session_state["editor_key"] = editor_key
'''


def editor(app):
    return next(w for w in app.text_area if w.label == "Activity summary")


def test_second_edit_with_stale_callback_args_chains_onto_own_first_edit():
    app = AppTest.from_string(APP, default_timeout=15).run()
    assert not app.exception
    # First edit commits through the ordinary path; canonical now holds it
    # while the stored callback args still carry the pre-edit block (the
    # interrupted-rerun interleaving from the served trace).
    editor(app).set_value("First edit committed before interruption.").run()
    assert app.session_state["canonical_block"].text == (
        "First edit committed before interruption.")
    next(b for b in app.button if b.label == "Deliver stale second edit").click().run()
    assert not app.exception
    # Sequential own edit: applied, not parked.
    assert app.session_state["canonical_block"].text == (
        "Second edit delivered with stale args.")
    assert editor(app).value == "Second edit delivered with stale args."
    assert not any("earlier edit was interrupted" in w.value for w in app.warning)
    marker = app.session_state["editor_key"] + "_explicitly_edited"
    assert marker + "_recovery" not in app.session_state
    # And it stays applied on the next ordinary rerun.
    app.run()
    assert app.session_state["canonical_block"].text == (
        "Second edit delivered with stale args.")


def test_repeated_stale_args_edits_keep_chaining_onto_own_lineage():
    # Two consecutive interrupted renders: each stale-args edit commits
    # without the callback args ever refreshing. Own sequential edits must
    # keep chaining instead of parking at the second interruption.
    app = AppTest.from_string(APP, default_timeout=15).run()
    editor(app).set_value("First edit committed before interruption.").run()
    assert app.session_state["canonical_block"].text == (
        "First edit committed before interruption.")
    deliver = next(b for b in app.button if b.label == "Deliver stale second edit")
    deliver.click().run()
    assert app.session_state["canonical_block"].text == (
        "Second edit delivered with stale args.")
    app.session_state["stale_text"] = "Third edit delivered with stale args."
    next(b for b in app.button if b.label == "Deliver stale second edit").click().run()
    assert not app.exception
    assert app.session_state["canonical_block"].text == (
        "Third edit delivered with stale args.")
    assert editor(app).value == "Third edit delivered with stale args."
    assert not any("earlier edit was interrupted" in w.value for w in app.warning)
    marker = app.session_state["editor_key"] + "_explicitly_edited"
    assert marker + "_recovery" not in app.session_state


def test_stale_args_edit_still_parks_against_unseen_newer_revision():
    app = AppTest.from_string(APP, default_timeout=15).run()
    editor(app).set_value("First edit committed before interruption.").run()
    # A different writer moved canonical to wording this session never made.
    newer = replace(app.session_state["canonical_block"],
                    text="Newer wording from another editing session.")
    app.session_state["canonical_block"] = newer
    next(b for b in app.button if b.label == "Deliver stale second edit").click().run()
    assert not app.exception
    # Fail-closed: the unseen newer revision is kept; the stale-args edit
    # parks for an explicit choice instead of overwriting it.
    assert app.session_state["canonical_block"] == newer
    assert editor(app).value == newer.text
    assert any("earlier edit was interrupted" in w.value for w in app.warning)
    marker = app.session_state["editor_key"] + "_explicitly_edited"
    assert app.session_state[marker + "_recovery"]["text"] == (
        "Second edit delivered with stale args.")
    next(b for b in app.button if b.label == "Apply interrupted edit").click().run()
    assert app.session_state["canonical_block"].text == (
        "Second edit delivered with stale args.")
