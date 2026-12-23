"""Synthetic review-start layout and failed-restart safeguards."""
from dataclasses import replace
import json

from app import monthly_report_inspection_review as review
from test_monthly_inspection_review_ui import app_for, button


def test_completed_start_retires_button_before_rendering_reading_actions(monkeypatch, tmp_path):
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "First reading"),
            ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Second reading"))
    app = app_for(monkeypatch, tmp_path, rows)
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert not review.saved(app.session_state["test_draft"])["decisions"]
    assert not any(item.label == "Review current inspection files" for item in app.button)
    assert button(app, "Review as separate readings")


def test_failed_start_keeps_originals_and_review_action(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,))
    before = app.session_state["test_draft"]
    def reject(*args, **kwargs):
        raise ValueError("Synthetic review conflict")
    monkeypatch.setattr(review, "save", reject)
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert app.session_state["test_draft"] == before
    assert any("Synthetic review conflict" in item.value for item in app.warning)
    assert button(app, "Review current inspection files")
    assert not any(item.label.startswith("Accept these") for item in app.button)


def test_restarting_stale_review_retains_published_table_for_review(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,))
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    draft = app.session_state["test_draft"]
    included = draft.blocks[0].extra_tables
    old_review = review.saved(draft)
    old_review["scope"] = "0" * 64
    app.session_state["test_draft"] = replace(draft, source_row_reviews=(json.dumps(old_review),))
    app.run()
    assert any("earlier review" in item.value.lower() for item in app.warning)
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert not any(item.label == "Review current inspection files" for item in app.button)
    refreshed = app.session_state["test_draft"]
    assert refreshed.blocks[0].extra_tables == included
    assert review.check_binding(refreshed)
    assert button(app, "Accept these 1 readings")
