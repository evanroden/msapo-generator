"""#1780 items 12-15: one writing panel also drafts other sections' narrative parts."""

import json

from streamlit.testing.v1 import AppTest

from app import monthly_report_ai as ai
from app.monthly_report_model import EvidenceFact, ReportPeriod, ReportSource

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
