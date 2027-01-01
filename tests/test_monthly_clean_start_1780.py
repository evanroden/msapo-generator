"""A clean draft for a month keeps every saved version (#1780)."""

from app import monthly_report_library as library
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import ReportPeriod
from test_monthly_report_ui import monthly
from test_monthly_report_identity_history_ui import save, widget

PERIOD = ReportPeriod(2026, 9)


def test_clean_start_opens_a_fresh_draft_and_keeps_saved_versions(monkeypatch, tmp_path):
    from app import web_ui
    token = "e" * 32
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: token)
    app = monthly(monkeypatch, tmp_path)
    widget(app, "text_input", "Prepared by").set_value("Synthetic editor").run()
    widget(app, "text_area", "Activity summary").set_value("First saved wording.").run()
    save(app)
    widget(app, "text_area", "Activity summary").set_value("Second saved wording.").run()
    save(app)
    saved = library.load_snapshot(RRH_CONTRACT, "synthetic-guided", PERIOD)
    standing = library.load_profile(RRH_CONTRACT, "synthetic-guided")
    widget(app, "text_area", "Activity summary").set_value("Unfinished wording.").run()
    assert widget(app, "button", "Start a clean draft").disabled
    assert any("Saved versions 1 to 2 stay in the shared history" in c.value for c in app.caption)
    widget(app, "checkbox", "Start a clean draft and set this browser's unfinished changes aside").check().run()
    widget(app, "button", "Start a clean draft").click().run()
    assert not app.exception
    # The month opens fresh: neither saved nor unfinished wording comes back.
    fresh = widget(app, "text_area", "Activity summary").value
    assert fresh not in ("First saved wording.", "Second saved wording.", "Unfinished wording.")
    # Nothing saved changed.
    assert library.load_snapshot(RRH_CONTRACT, "synthetic-guided", PERIOD) == saved
    assert library.load_profile(RRH_CONTRACT, "synthetic-guided") == standing
    assert [v.revision for v in library.snapshot_history(RRH_CONTRACT, "synthetic-guided", PERIOD)[0]] == [2, 1]
    # The clean draft survives a rerun and becomes the newest version on save.
    widget(app, "text_area", "Activity summary").set_value("Clean wording.").run()
    app.run()
    assert widget(app, "text_area", "Activity summary").value == "Clean wording."
    save(app)
    newest = library.load_snapshot(RRH_CONTRACT, "synthetic-guided", PERIOD)
    assert newest.revision == 3
    assert next(b for b in newest.draft.blocks if b.key == "activity_summary").text == "Clean wording."
    assert [v.revision for v in library.snapshot_history(RRH_CONTRACT, "synthetic-guided", PERIOD)[0]] == [3, 2, 1]
