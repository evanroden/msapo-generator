"""#1780 items 12-15: one writing panel also drafts other sections' narrative parts."""

import json

from streamlit.testing.v1 import AppTest

from app import monthly_report_ai as ai
from app.monthly_report_model import EvidenceFact, ReportPeriod, ReportSource
from test_monthly_report_training_retention import training  # noqa: F401  (fixture)

PERIOD = ReportPeriod(2026, 9)


def _source(kind, text):
    source = ReportSource("synthetic-notes", "synthetic.txt", "b" * 64, ".txt", page_texts=(text,))
    fact = EvidenceFact("fact-" + kind, source.id, 1, kind, text, text)
    from dataclasses import replace
    return replace(source, facts=(fact,)), fact


def test_service_call_notes_and_subcontractor_intro_can_be_drafted_from_facts():
    source, fact = _source("action", "Synthetic staff replaced a pump seal.")
    for key in ("service_calls", "subcontractor_matrix"):
        _, payload, selected = ai.drafting_request(key, (source,), PERIOD)
        assert selected == (fact,)
        assert json.loads(payload[0]["text"].splitlines()[-1])["facts"][0]["id"] == fact.id


def test_new_parts_only_use_their_own_fact_kinds():
    source, _ = _source("training", "Synthetic operators attended a controls class.")
    for key in ("service_calls", "subcontractor_matrix"):
        try:
            _, _, selected = ai.drafting_request(key, (source,), PERIOD)
        except ValueError:
            selected = ()
        assert selected == ()


def test_drafts_for_the_new_parts_pass_the_usual_checks():
    source, fact = _source("action", "Synthetic staff replaced a pump seal.")
    value = {"paragraphs": [{"text": "Synthetic staff replaced a pump seal.",
                             "fact_ids": [fact.id], "uncertain": False}]}
    for key in ("service_calls", "subcontractor_matrix"):
        block = ai.normalize_draft(value, key, (fact,), (source,))
        assert block.key == key and "pump seal" in block.text


APP = """
import streamlit as st
from app.monthly_report_ai_ui import render_drafting
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_ui import _field
draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
render_drafting(draft, {}, 'shared', _field, allowed_keys={'activity_summary'},
                extra_targets=EXTRA)
"""


def test_activity_panel_offers_the_other_sections_parts():
    app = AppTest.from_string(APP.replace("EXTRA", repr(("service_calls", "subcontractor_matrix"))))
    app.run()
    assert not app.exception
    picker = next(box for box in app.selectbox if box.label == "Part to help write")
    assert list(picker.options) == ["Work done this month", "Service call notes",
                                    "Subcontractor introduction"]


def test_activity_panel_without_extra_parts_is_unchanged():
    app = AppTest.from_string(APP.replace("EXTRA", "()"))
    app.run()
    assert not app.exception
    assert not any(box.label == "Part to help write" for box in app.selectbox)


def test_ai_written_training_wording_has_one_editor(training):
    from dataclasses import replace
    from streamlit.testing.v1 import AppTest
    from test_monthly_report_training_retention import APP as TRAINING_APP
    from app.monthly_report_model import DraftParagraph as AiParagraph
    app, draft, *_ = training
    assert any(w.label == "Training notes" for w in app.text_area)
    block = app.session_state['blocks']['training_summary']
    linked = replace(block, text="Synthetic operators attended a controls class.",
                     ai_paragraphs=(AiParagraph("Synthetic operators attended a controls class.", ("fact-x",), ()),))
    again = AppTest.from_string(TRAINING_APP, default_timeout=30)
    again.session_state['draft'] = draft
    again.session_state['blocks'] = {linked.key: linked}
    again.run()
    assert not again.exception
    assert not any(w.label == "Training notes" for w in again.text_area)
    assert again.session_state['blocks']['training_summary'].text == linked.text


def test_left_out_sections_are_not_offered_in_the_shared_panel():
    from dataclasses import replace
    from app.monthly_report_guided import shared_writing_targets
    from app.monthly_report_model import synthetic_draft, synthetic_profiles
    from app.monthly_report_model import default_sections
    draft = replace(synthetic_draft(synthetic_profiles()[0], PERIOD), sections=default_sections())
    offered = shared_writing_targets(draft)
    assert {"service_calls", "subcontractor_matrix", "equipment_issues"} <= set(offered)
    left_out = replace(draft, sections=tuple(replace(s, included=False) if s.key == "maintenance" else s
                                             for s in draft.sections))
    assert "service_calls" not in shared_writing_targets(left_out)
    assert "subcontractor_matrix" in shared_writing_targets(left_out)
