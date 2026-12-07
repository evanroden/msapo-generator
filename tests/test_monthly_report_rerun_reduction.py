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


def _summary_caption(app):
    return next(c.value for c in app.caption if "sections included" in c.value)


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
    # The summary panel renders before the section bodies (so its expander
    # cannot stream in late and shift a focused correction target), yet it
    # must still report the post-toggle inclusion in this same pass.
    assert "1 deliberately left out" in _summary_caption(app)
    assert any("Left out:" in m.value and "Sub-Contractor Status" in m.value
               for m in app.markdown)
    assert sum(calls.values()) == 0, dict(calls)

    _toggle(app, label).check().run()
    assert not app.exception
    headings = _headings(app)
    assert "6. Sub-Contractor Status" in headings
    assert "7. Water Treatment Reports" in headings
    assert "deliberately left out" not in _summary_caption(app)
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


def _preview_state(app):
    return next(value for key, value in app.session_state.filtered_state.items()
                if key.endswith("_ordered_previews"))


def _requested_number(state, section_key):
    scope = state["requests"][section_key][1]
    return next(s.number for s in scope.sections if s.key == section_key)


def test_section_toggle_reconciles_renumbered_preview_requests(monkeypatch, tmp_path):
    # A toggle renumbers every following section without editing it. Those
    # sections' preview requests were registered under the old numbering
    # before the deferred apply, and preview fragments only consume stored
    # requests — so the toggle pass itself must re-register them against
    # the post-toggle draft, or the Water preview keeps showing section 7
    # after Sub-Contractor Status is left out.
    from datetime import date
    from dataclasses import replace
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    from app import monthly_report_guided as guided, monthly_report_library as library
    from app import monthly_report_section_preview_ui as preview_ui
    from app.contracts import RRH_CONTRACT
    from app.monthly_report_model import ResolvedBlock
    from report_preview_test_support import completed_entry, immediate_worker

    calls = _rerun_counter(monkeypatch)
    immediate_worker(monkeypatch)
    monkeypatch.setattr(
        preview_ui, "_build_preview_entry",
        lambda draft, key, assets, title, owner=None, is_current=None, revision=None:
        completed_entry({"owner": owner}))
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(guided, "operator_today", lambda tz: date(2026, 10, 7))
    profile = replace(synthetic_profiles()[0], contract=RRH_CONTRACT, key="synthetic-guided")
    library.save_profile(profile, expected_revision=0, actor="Synthetic Editor", confirmed=True)
    library.replace_block(profile.contract, profile.key, "activity_summary",
                          ResolvedBlock("activity_summary", "Library", text="Synthetic initial activity."),
                          expected_revision=1, actor="Synthetic Editor", confirmed=True,
                          label="Synthetic activity")
    app = AppTest.from_file(Path(__file__).resolve().parents[1] / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Monthly report").run()
    choose_report(app, profile.facilities[0].title)
    assert not app.exception
    state = _preview_state(app)
    assert _requested_number(state, "water") == "7"
    calls.clear()

    _toggle(app, "Include Sub-Contractor Status in this report").uncheck().run()
    assert not app.exception
    assert "6. Water Treatment Reports" in _headings(app)
    state = _preview_state(app)
    assert _requested_number(state, "water") == "6", (
        "unchanged Water preview request still carries pre-toggle numbering")
    assert "subcontractors" not in state["preparation_order"]
    assert "subcontractors" not in state["requests"]
    assert sum(calls.values()) == 0, dict(calls)

    _toggle(app, "Include Sub-Contractor Status in this report").check().run()
    assert not app.exception
    state = _preview_state(app)
    assert _requested_number(state, "water") == "7"
    assert "subcontractors" in state["preparation_order"]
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
