"""#1322 first slice: opening a report and toggling a section no longer cost
a second full script run.

Synthetic site/month only. AppTest counts explicit st.rerun() calls by call
site; the browser's own interaction rerun is the one pass each step already
takes. Behavior pins: same-event edits survive a toggle, headings renumber
in the toggle pass itself, and leaving Activity out keeps its one redraw
rerun (its editor mounts the shared source manager, which the fallback
mounts again — a keyed widget cannot be instantiated twice in one pass).
Refs #1322, #491.
"""
import inspect
from collections import Counter

import streamlit as st

from app.contracts import RRH_CONTRACT
from app.monthly_report_model import synthetic_profiles
from test_monthly_report_ui import choose_report, monthly

ORIGINAL_RERUN = st.rerun


def _rerun_counter(monkeypatch):
    calls = Counter()

    def counted(*args, **kwargs):
        for frame in inspect.stack():
            if "/app/" in frame.filename:
                calls[f"{frame.filename.rsplit('/app/', 1)[1]}:{frame.lineno}"] += 1
                break
        return ORIGINAL_RERUN(*args, **kwargs)

    monkeypatch.setattr(st, "rerun", counted)
    return calls


def _toggle(app, label):
    return next(w for w in app.checkbox if w.label == label)


def _headings(app):
    return [h.value for h in app.subheader]


def test_opening_a_report_needs_no_explicit_rerun(monkeypatch, tmp_path):
    calls = _rerun_counter(monkeypatch)
    app = monthly(monkeypatch, tmp_path)
    assert not app.exception
    assert sum(calls.values()) == 0, dict(calls)
    # The editor is fully present in the same pass that chose the contract.
    assert next(w for w in app.text_area if w.label == "Activity summary")


def test_change_contract_and_back_needs_no_explicit_rerun(monkeypatch, tmp_path):
    calls = _rerun_counter(monkeypatch)
    app = monthly(monkeypatch, tmp_path)
    calls.clear()
    next(b for b in app.button if b.label == "Change contract").click().run()
    assert not app.exception
    assert any(b.label == RRH_CONTRACT for b in app.button), "cards appear in the click pass"
    choose_report(app, synthetic_profiles()[0].facilities[0].title)
    assert not app.exception
    assert next(w for w in app.text_area if w.label == "Activity summary")
    assert sum(calls.values()) == 0, dict(calls)


def test_section_toggle_renumbers_in_the_toggle_pass(monkeypatch, tmp_path):
    calls = _rerun_counter(monkeypatch)
    app = monthly(monkeypatch, tmp_path)
    calls.clear()
    label = "Include Sub-Contractor Status in this report"
    _toggle(app, label).uncheck().run()
    assert not app.exception
    headings = _headings(app)
    assert "6. Water Treatment Reports" in headings
    assert not any("Sub-Contractor Status" in h and h[0].isdigit() for h in headings)
    assert any("Not included in this report" in c.value for c in app.caption)
    assert sum(calls.values()) == 0, dict(calls)

    _toggle(app, label).check().run()
    assert not app.exception
    headings = _headings(app)
    assert "6. Sub-Contractor Status" in headings
    assert "7. Water Treatment Reports" in headings
    assert sum(calls.values()) == 0, dict(calls)


def test_same_event_edit_survives_section_toggle(monkeypatch, tmp_path):
    calls = _rerun_counter(monkeypatch)
    app = monthly(monkeypatch, tmp_path)
    calls.clear()
    # One delivered event carrying both a text edit and a section toggle:
    # the edit must reach its collector before the section body is swapped.
    next(w for w in app.text_area if w.label == "Activity summary").set_value(
        "Synthetic same-event activity edit.")
    _toggle(app, "Include Sub-Contractor Status in this report").uncheck().run()
    assert not app.exception
    assert next(w for w in app.text_area if w.label == "Activity summary").value == (
        "Synthetic same-event activity edit.")
    assert "6. Water Treatment Reports" in _headings(app)
    assert sum(calls.values()) == 0, dict(calls)


def test_leaving_activity_out_keeps_one_redraw_and_its_edit(monkeypatch, tmp_path):
    calls = _rerun_counter(monkeypatch)
    app = monthly(monkeypatch, tmp_path)
    calls.clear()
    next(w for w in app.text_area if w.label == "Activity summary").set_value(
        "Synthetic activity edit kept while left out.")
    _toggle(app, "Include Monthly Activity Summary in this report").uncheck().run()
    assert not app.exception
    # Exactly the one documented redraw: Activity's editor mounts the shared
    # source manager, which the fallback mounts again once Activity is out.
    assert sum(calls.values()) == 1, dict(calls)
    assert not any(w.label == "Activity summary" for w in app.text_area)
    assert any(b.label in {"Done with source files", "Manage source files"} for b in app.button)
    _toggle(app, "Include Monthly Activity Summary in this report").check().run()
    assert not app.exception
    assert next(w for w in app.text_area if w.label == "Activity summary").value == (
        "Synthetic activity edit kept while left out.")
