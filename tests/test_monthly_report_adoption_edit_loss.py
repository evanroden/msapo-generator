"""Issue #1240 cycle 3: delivered Activity input must survive journal adoption.

Served trace (2026-12-08, build 160c5ed2, three tabs on the Activity
summary textbox): tab 1 saved FIRST-3; tab 2 entered SECOND-3 and
blurred. Tab 2 then showed FIRST-3 with "Saved <tab 1's exact
timestamp>" and no conflict wording. The delivered edit was silently
discarded by the adoption rerun — fresh entry rotated the editor epoch,
orphaning the delivered widget state, and the editor's
unreceipted-divergence reset dropped what remained — while the no-op
journal save reported the other copy's timestamp as this session's save.

These tests deliver widget input without a callback receipt (the
session-replacement / lost-callback interleaving) and require it to park
for an explicit choice instead of vanishing, and require the save status
to distinguish a recovered copy from this session's own save.
"""
import re
from pathlib import Path

from streamlit.testing.v1 import AppTest

from app import monthly_report_active_work as active
from app.contracts import RRH_CONTRACT
from app.monthly_report_editor import _signature
from app.monthly_report_model import ReportPeriod
from test_monthly_report_ui import monthly, choose_report

ROOT = Path(__file__).resolve().parents[1]
PERIOD = ReportPeriod(2026, 9)
TOKEN = "42424242424242424242424242424242"
PROFILE_KEY = "synthetic-guided"


def _visit(monkeypatch):
    from app import web_ui
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: TOKEN)


def _tab(monkeypatch, tmp_path):
    """Open a fresh tab (new Streamlit session) on the same report."""
    from datetime import date

    from app import monthly_report_guided as guided
    from app import monthly_report_section_preview_ui
    monkeypatch.setattr(monthly_report_section_preview_ui,
                        "render_section_preview", lambda *a, **kw: None)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(guided, "operator_today", lambda tz: date(2026, 10, 7))
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=60).run()
    app.segmented_control[0].set_value("Monthly report").run()
    return app


def _open(monkeypatch, tmp_path):
    app = _tab(monkeypatch, tmp_path)
    choose_report(app, "Demonstration North Facility")
    assert not app.exception
    return app


def _activity(app):
    return next(w for w in app.text_area if w.label == "Activity summary")


def _status(app):
    for markdown in app.markdown:
        if "enfra-browser-save-status" in markdown.value:
            state = re.search(r'data-save-state="([^"]+)"', markdown.value).group(1)
            timestamp = re.search(r'title="([^"]*)"', markdown.value).group(1)
            text = re.sub(r"<[^>]+>", "", markdown.value)
            return state, timestamp, text
    raise AssertionError("save status was not rendered")


def _journal():
    journal = active.load(TOKEN, RRH_CONTRACT, PROFILE_KEY, PERIOD)
    assert journal is not None
    text = next(b.text for b in journal.draft.blocks if b.key == "activity_summary")
    return journal, text


def _deliver_without_receipt(app, text):
    """Deliver widget input the way a replacement session receives it:
    the value is present, but no on_change callback ever fired for it."""
    app.session_state[_activity(app).key] = text
    app.run()
    assert not app.exception


def _assert_parked(app, delivered):
    assert any("earlier edit was interrupted" in w.value for w in app.warning), (
        "delivered input must park for an explicit choice, not vanish")
    assert any(b.label == "Apply interrupted edit" for b in app.button)
    assert any(delivered in c.value for c in app.code), (
        "the parked wording must be the delivered text")


def test_adoption_parks_delivered_edit_and_status_stays_honest(monkeypatch, tmp_path):
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    journal, text = _journal()
    assert text == "FIRST-3 wording."
    tab_a_timestamp = journal.updated_at
    assert _status(tab_a)[0] == "saved"

    # Tab 2 is a replacement session: fresh entry adopts tab 1's journal.
    tab_b = _open(monkeypatch, tmp_path)
    assert _activity(tab_b).value == "FIRST-3 wording."
    state, timestamp, _ = _status(tab_b)
    assert not (state == "saved" and timestamp == tab_a_timestamp), (
        "adopting another copy's save must not masquerade as this "
        "session's own save")

    # The operator's blur delivered SECOND-3, but its callback context
    # died with the replaced session: value present, no receipt.
    _deliver_without_receipt(tab_b, "SECOND-3 wording.")
    _assert_parked(tab_b, "SECOND-3 wording.")
    assert _activity(tab_b).value == "FIRST-3 wording."
    assert _journal()[1] == "FIRST-3 wording."
    state, timestamp, _ = _status(tab_b)
    assert not (state == "saved" and timestamp == tab_a_timestamp)

    # Applying the parked edit saves it as this session's own save.
    next(b for b in tab_b.button if b.label == "Apply interrupted edit").click().run()
    assert not tab_b.exception
    journal, text = _journal()
    assert text == "SECOND-3 wording."
    assert journal.updated_at != tab_a_timestamp
    state, timestamp, _ = _status(tab_b)
    assert state == "saved" and timestamp == journal.updated_at


def test_first_run_delivery_parks_instead_of_vanishing(monkeypatch, tmp_path):
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    tab_a_timestamp = _journal()[0].updated_at

    # The replacement session's very first editor render already carries
    # the delivered value under the editor identity it will use.
    tab_b = _tab(monkeypatch, tmp_path)
    prefix = "report_guided_" + _signature((RRH_CONTRACT, PROFILE_KEY, PERIOD.key))
    epoch = "ad09e57e57012403"
    tab_b.session_state[prefix + "_rich_text_epoch"] = epoch
    scope = _signature((prefix, epoch, "", ""))
    editor_key = prefix + "_edit_activity_summary_text_" + _signature(scope)
    tab_b.session_state[editor_key] = "SECOND-3 wording."
    tab_b.run()
    choose_report(tab_b, "Demonstration North Facility")
    assert not tab_b.exception
    _assert_parked(tab_b, "SECOND-3 wording.")
    assert _activity(tab_b).value == "FIRST-3 wording."
    state, timestamp, _ = _status(tab_b)
    assert not (state == "saved" and timestamp == tab_a_timestamp)


def test_warm_session_lost_callback_parks_then_conflicts(monkeypatch, tmp_path):
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    tab_b = _open(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    assert _journal()[1] == "FIRST-3 wording."

    # Tab 2 stays warm on its pre-save draft; its blur's callback is lost
    # (interrupted rerun), so SECOND-3 arrives with no receipt while the
    # journal has already moved under it.
    _deliver_without_receipt(tab_b, "SECOND-3 wording.")
    _assert_parked(tab_b, "SECOND-3 wording.")
    assert _journal()[1] == "FIRST-3 wording."

    # Applying the parked edit reaches the journal CAS and conflicts
    # explicitly instead of overwriting tab 1's save.
    next(b for b in tab_b.button if b.label == "Apply interrupted edit").click().run()
    assert not tab_b.exception
    assert any("new working copy has newer changes" in e.value for e in tab_b.error)
    assert _status(tab_b)[0] == "failed"
    assert _journal()[1] == "FIRST-3 wording."

def test_unreadable_journal_keeps_saved_report_usable(monkeypatch, tmp_path):
    """Codex P2 on #1424: the editor-epoch read must stay inside the
    recovery error boundary. An unreadable working.json warns once and
    the workflow still renders the saved report instead of aborting."""
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    assert _journal()[1] == "FIRST-3 wording."

    journals = list(tmp_path.rglob("working.json"))
    assert journals, "the journal file must exist to corrupt"
    for journal_path in journals:
        journal_path.write_text("{ not json", encoding="utf-8")

    tab_b = _tab(monkeypatch, tmp_path)
    choose_report(tab_b, "Demonstration North Facility")
    assert not tab_b.exception
    assert any("could not be restored" in w.value for w in tab_b.warning)
    # The workflow rendered (saved report usable), not aborted.
    assert _activity(tab_b) is not None

def test_parked_edit_survives_automatic_shared_merge(monkeypatch, tmp_path):
    """Codex P1 on #1424: an automatic shared merge must not wipe a
    parked interrupted edit; it reconciles against the merged draft."""
    from app import monthly_report_library as library
    from dataclasses import replace as _replace
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    assert _journal()[1] == "FIRST-3 wording."

    # Tab 2 parks SECOND-3 (lost callback against the moved journal).
    tab_b = _open(monkeypatch, tmp_path)
    _deliver_without_receipt(tab_b, "SECOND-3 wording.")
    _assert_parked(tab_b, "SECOND-3 wording.")

    # Another editor publishes an independently changed shared field
    # (training), so the canonical drafts combine automatically. The
    # parked edit is not in tab 2's draft and must survive adoption.
    journal, _ = _journal()
    remote = _replace(journal.draft, blocks=tuple(
        _replace(item, text="Newer training note.", source="This month")
        if item.key == "training_summary" else item
        for item in journal.draft.blocks))
    library.save_snapshot(remote, expected_revision=0,
                          entered_editor="Synthetic remote")
    tab_b.run()
    assert not tab_b.exception
    _assert_parked(tab_b, "SECOND-3 wording.")
    assert _activity(tab_b).value == "FIRST-3 wording."


def test_first_mount_blank_hydration_parks_nothing(monkeypatch, tmp_path):
    """Codex P2 on #1424: merely opening a saved report whose editor
    hydrates blank must not produce an interrupted-edit warning. The
    redraw after a blank first mount sees seeded_before already set to
    the saved wording; the hydration classification must survive it."""
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    journal, _ = _journal()
    block = next(b for b in journal.draft.blocks if b.key == "activity_summary")

    tab_b = _tab(monkeypatch, tmp_path)
    prefix = "report_guided_" + _signature((RRH_CONTRACT, PROFILE_KEY, PERIOD.key))
    epoch = "ad09e57e57012403"
    tab_b.session_state[prefix + "_rich_text_epoch"] = epoch
    scope = _signature((prefix, epoch, "", ""))
    editor_key = prefix + "_edit_activity_summary_text_" + _signature(scope)
    marker = editor_key + "_explicitly_edited"
    # State on the redraw after a blank first mount: the widget is still
    # blank, seeded_before already holds the saved wording, and the
    # hydration classification was recorded for this exact block.
    tab_b.session_state[editor_key] = ""
    tab_b.session_state[marker + "_seeded_text"] = block.text
    tab_b.session_state[marker + "_hydration_blank"] = block.fingerprint
    tab_b.run()
    choose_report(tab_b, "Demonstration North Facility")
    assert not tab_b.exception
    assert not any("earlier edit was interrupted" in w.value for w in tab_b.warning)
    assert _activity(tab_b).value == "FIRST-3 wording."

    # Without the hydration classification the same blank is a delivered
    # clear whose callback was lost, and it must still park.
    tab_c = _tab(monkeypatch, tmp_path)
    tab_c.session_state[prefix + "_rich_text_epoch"] = epoch
    tab_c.session_state[editor_key] = ""
    tab_c.session_state[marker + "_seeded_text"] = block.text
    tab_c.run()
    choose_report(tab_c, "Demonstration North Facility")
    assert not tab_c.exception
    _assert_parked(tab_c, "")

def test_acknowledged_noop_is_not_this_sessions_save(monkeypatch, tmp_path):
    """Codex P2 on #1424: an interrupted unchanged autosave acknowledged
    on the next render must not mark another tab's revision as this
    session's own save."""
    from app import monthly_report_recovery_save as recovery_save
    _visit(monkeypatch)
    tab_a = monthly(monkeypatch, tmp_path)
    _activity(tab_a).set_value("FIRST-3 wording.").run()
    journal, _ = _journal()
    tab_a_timestamp = journal.updated_at

    tab_b = _open(monkeypatch, tmp_path)
    state, timestamp, _ = _status(tab_b)
    assert state == "recovered" and timestamp == tab_a_timestamp

    # Simulate tab 2's unchanged autosave interrupted after installing
    # its pending request: the replay takes the no-op branch.
    from app.monthly_report_model import ReportDraft
    prefix = next(k[:-len("_draft")] for k, v in tab_b.session_state.filtered_state.items()
                  if k.startswith("report_guided_") and k.endswith("_draft")
                  and isinstance(v, ReportDraft))
    draft = tab_b.session_state[prefix + "_draft"]
    scope = (RRH_CONTRACT, PROFILE_KEY, PERIOD.key,
             tab_b.session_state.filtered_state.get(prefix + "_rich_text_epoch", ""), "")
    request = recovery_save.PendingSave(
        scope, TOKEN, draft, draft.fingerprint, (),
        journal.revision, journal.generation,
        journal.base_snapshot_revision, "a" * 32)
    tab_b.session_state[prefix + "_pending_browser_save"] = request
    tab_b.run()
    assert not tab_b.exception
    state, timestamp, _ = _status(tab_b)
    assert state == "recovered" and timestamp == tab_a_timestamp
    assert tab_b.session_state.filtered_state.get(prefix + "_own_save_revision") != journal.revision

def test_whole_copy_replacement_retires_old_widget_keys(monkeypatch, tmp_path):
    """Codex P1 on #1424: "Use the newer browser copy" must retire the
    discarded draft's native widget keys, so a delayed event from its
    browser tree cannot stamp stale wording with the adopted baseline."""
    from test_monthly_report_browser_conflict_ui import _two_copies, _button
    from test_monthly_report_active_recovery_ui import _value, TOKEN as BC_TOKEN
    first, _, newer = _two_copies(monkeypatch, tmp_path)
    old_key = _value(first, "Activity summary").key
    _button(first, "Compare browser copies").click().run()
    _button(first, "Use the newer browser copy").click().run()
    assert not first.exception
    assert _value(first, "Activity summary").value == "Synthetic newer recovery wording."
    new_key = _value(first, "Activity summary").key
    assert new_key != old_key, "whole-copy replacement must retire old widget keys"

    # A delayed event from the discarded tree arrives under the old key:
    # it must not apply, park as this session's edit, or reach the journal.
    first.session_state[old_key] = "Synthetic wording still on the first page."
    first.run()
    assert not first.exception
    assert _value(first, "Activity summary").value == "Synthetic newer recovery wording."
    journal = active.load(BC_TOKEN, RRH_CONTRACT, PROFILE_KEY, PERIOD)
    assert next(b.text for b in journal.draft.blocks
                if b.key == "activity_summary") == "Synthetic newer recovery wording."
