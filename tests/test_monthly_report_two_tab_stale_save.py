"""Issue #287: a second tab saving over a newer shared revision must park.

Served (2026-12-05, QA isolated workspace): tab 1 edited Activity and
saved; tab 2 (same report, opened before tab 1's save, never reloaded)
edited Activity differently and saved with no stale-state refusal, no
warning and no Apply/Keep choice. After reload each tab showed its own
text from its own browser draft.

Trace: the served tabs were not on the same report. Tab 1 was set to
October 2026 while tab 2, a fresh session, took the QA fixture's own
period — September 2026 (`monthly_report_testing_ui.py` seeds
``report_month_number`` from the fixture period for a fresh session).
September and October are different period keys, hence different
snapshot files and different browser journals; no shared state existed
between the tabs, so no guard could fire. The same-report path below
proves every guard does fire when the tabs share one report: the
journal CAS refuses the stale tab's autosave, the conflict warning
shows with the per-field merge choice, both shared-save routes stay
blocked, the winning revision stays durable, and a reload shows the
canonical text. The served re-check must set the same month in both
tabs before editing.
"""
from pathlib import Path

from app import monthly_report_active_work as active
from app import monthly_report_library as library
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import ReportPeriod
from test_monthly_report_ui import monthly, choose_report

ROOT = Path(__file__).resolve().parents[1]
PERIOD = ReportPeriod(2026, 9)
TOKEN = "81818181818181818181818181818181"


def _value(app, label, kind="text_area"):
    return next(w for w in getattr(app, kind) if w.label == label)


def _save_button(app):
    return next(b for b in app.button if b.label == "Save shared version")


def _activity_text(app):
    return _value(app, "Activity summary").value


def _head():
    snapshot = library.load_snapshot(RRH_CONTRACT, "synthetic-guided", PERIOD)
    assert snapshot is not None
    return snapshot.revision, next(
        b.text for b in snapshot.draft.blocks if b.key == "activity_summary"), snapshot.draft.prepared_by


def _second_tab(monkeypatch, tmp_path):
    """Open a second tab on the same report without re-saving the profile."""
    from datetime import date

    from app import monthly_report_guided as guided
    from app import monthly_report_section_preview_ui
    from streamlit.testing.v1 import AppTest
    monkeypatch.setattr(monthly_report_section_preview_ui, "render_section_preview", lambda *a, **kw: None)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(guided, "operator_today", lambda tz: date(2026, 10, 7))
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=60).run()
    app.segmented_control[0].set_value("Monthly report").run()
    choose_report(app, "Demonstration North Facility")
    assert not app.exception
    return app


def _open_tabs(monkeypatch, tmp_path):
    from app import web_ui
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: TOKEN)
    tab_a = monthly(monkeypatch, tmp_path)
    tab_b = _second_tab(monkeypatch, tmp_path)
    _value(tab_a, "Prepared by", "text_input").set_value("Synthetic A").run()
    _value(tab_b, "Prepared by", "text_input").set_value("Synthetic B").run()
    return tab_a, tab_b


def _assert_parked(tab, winner):
    assert not tab.exception
    assert any("Another version was saved" in w.value for w in tab.warning), (
        "stale tab must see the conflict warning")
    assert _save_button(tab).disabled, "stale tab's shared save must stay blocked"
    assert any("Another version was saved" in c.value for c in tab.caption), (
        "stale tab's generate path must stay blocked")
    assert any(r.label.startswith("Resolve ") for r in tab.radio), (
        "stale tab must get the per-field Apply/Keep choice")
    assert any("I compared the saved version" in c.label for c in tab.checkbox), (
        "stale tab must get the merge-accept choice")
    revision, text, _ = _head()
    assert (revision, text) == (1, winner), "winning revision must stay durable"


def test_second_tab_shared_save_parks_after_first_tab_saves(monkeypatch, tmp_path):
    tab_a, tab_b = _open_tabs(monkeypatch, tmp_path)
    _value(tab_a, "Activity summary").set_value("Tab A wording.").run()
    assert not _save_button(tab_a).disabled
    _save_button(tab_a).click().run()
    assert not tab_a.exception
    assert _head()[:2] == (1, "Tab A wording.")

    _value(tab_b, "Activity summary").set_value("Tab B wording.").run()
    _assert_parked(tab_b, "Tab A wording.")
    # Tab B was not the last journal writer, so its autosave also refuses
    # instead of journaling the divergent draft.
    assert any("Another tab or a new working copy has newer changes" in e.value
               for e in tab_b.error), "stale tab's autosave must refuse, not journal"

    # A reload shows the canonical text, not tab 2's parked wording.
    reloaded = _second_tab(monkeypatch, tmp_path)
    assert _activity_text(reloaded) == "Tab A wording."
    assert not any("Tab B wording." in w.value for w in reloaded.text_area)


def test_first_tab_shared_save_parks_after_second_tab_saves(monkeypatch, tmp_path):
    # Reverse direction: the park is symmetric, not tied to tab order.
    tab_a, tab_b = _open_tabs(monkeypatch, tmp_path)
    _value(tab_b, "Activity summary").set_value("Tab B wording.").run()
    assert not _save_button(tab_b).disabled
    _save_button(tab_b).click().run()
    assert not tab_b.exception
    assert _head()[:2] == (1, "Tab B wording.")

    _value(tab_a, "Activity summary").set_value("Tab A wording.").run()
    _assert_parked(tab_a, "Tab B wording.")


def test_parked_tab_resolves_through_merge_choice_and_saves_next_version(monkeypatch, tmp_path):
    tab_a, tab_b = _open_tabs(monkeypatch, tmp_path)
    _value(tab_a, "Activity summary").set_value("Tab A wording.").run()
    _save_button(tab_a).click().run()
    assert _head()[:2] == (1, "Tab A wording.")

    _value(tab_b, "Activity summary").set_value("Tab B wording.").run()
    _assert_parked(tab_b, "Tab A wording.")
    # Resolve every conflict by retaining the newer saved value, accept the
    # comparison, and continue: the parked tab re-bases onto the head.
    for radio in [r for r in tab_b.radio if r.label.startswith("Resolve ")]:
        radio.set_value("Retain newer value").run()
    next(c for c in tab_b.checkbox if "I compared the saved version" in c.label).check().run()
    next(b for b in tab_b.button if b.label == "Continue with my draft").click().run()
    assert not tab_b.exception
    assert any("Reconciled this draft with shared version 1" in m.value for m in tab_b.info)
    assert not _save_button(tab_b).disabled
    _save_button(tab_b).click().run()
    assert not tab_b.exception
    # The winner's Activity text survives; the parked tab's save lands as
    # the next version instead of overwriting it.
    assert _head() == (2, "Tab A wording.", "Synthetic A")
