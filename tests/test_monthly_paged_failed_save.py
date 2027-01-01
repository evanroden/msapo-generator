"""A failed recovery save must not unmount the editor's unsaved page."""
import pytest

from app import monthly_report_recovery_save as recovery
from app.monthly_report_active_work import ActiveWorkConflict
from test_monthly_report_ui import monthly
from test_monthly_report_upload_ui import current_draft


@pytest.mark.parametrize("failure", ["storage", "conflict"])
def test_paged_navigation_waits_for_failed_save_and_does_not_replay(monkeypatch, tmp_path, failure):
    from app import web_ui
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: "ca" * 16)
    app = monthly(monkeypatch, tmp_path)
    jump = next(button for button in app.button if button.key == "monthly_page_jump_activity")
    jump.click().run()
    assert not app.exception
    prefix = next(key[:-len("_editor_page")] for key in app.session_state.filtered_state
                  if key.endswith("_editor_page"))
    assert app.session_state[prefix + "_editor_page"] == "activity"
    editor = next(field for field in app.text_area if field.label == "Activity summary")
    original_save = recovery.save

    def broken(*args, **kwargs):
        if failure == "conflict":
            raise ActiveWorkConflict("Synthetic competing copy")
        raise OSError("Synthetic unavailable recovery")

    monkeypatch.setattr(recovery, "save", broken)
    editor.set_value("Synthetic unsaved wording stays visible.")
    next(button for button in app.button if button.key.endswith("_editor_page_next_top")).click().run()
    assert not app.exception
    assert app.session_state[prefix + "_editor_page"] == "activity"
    assert next(field for field in app.text_area if field.label == "Activity summary").value == (
        "Synthetic unsaved wording stays visible.")
    assert next(block for block in current_draft(app).blocks if block.key == "activity_summary").text == (
        "Synthetic unsaved wording stays visible.")
    assert any("Still on this page" in warning.value for warning in app.warning)
    assert prefix + "_editor_page_request" not in app.session_state.filtered_state
    assert any("data-epc-monthly-page-rejected=" in h.proto.body for h in app.get("html"))
    # The finished render's picker names the page still open, not the
    # rejected destination, so choosing that destination again can fire.
    picker = next(field for field in app.selectbox
                  if field.key.endswith("_editor_page_select_top"))
    assert picker.value == "activity"

    # A later successful save does not perform the earlier rejected Next.
    monkeypatch.setattr(recovery, "save", original_save)
    app.run()
    assert not app.exception
    assert app.session_state[prefix + "_editor_page"] == "activity"
    assert next(field for field in app.text_area if field.label == "Activity summary").value == (
        "Synthetic unsaved wording stays visible.")
    next(button for button in app.button if button.key.endswith("_editor_page_next_top")).click().run()
    assert not app.exception and app.session_state[prefix + "_editor_page"] != "activity"
    next(button for button in app.button if button.key.endswith("_editor_page_back_top")).click().run()
    assert not app.exception and app.session_state[prefix + "_editor_page"] == "activity"
    assert next(field for field in app.text_area if field.label == "Activity summary").value == (
        "Synthetic unsaved wording stays visible.")
