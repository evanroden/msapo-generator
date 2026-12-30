"""A failed recovery save must not unmount the editor's unsaved page."""
import pytest
import streamlit as st

from app import monthly_report_paged_editor as paged_editor
from app import monthly_report_recovery_save as recovery
from app.monthly_report_active_work import ActiveWorkConflict
from test_monthly_report_ui import monthly
from test_monthly_report_upload_ui import current_draft


def picker(app):
    return next(box for box in app.selectbox if box.key.endswith("_editor_page_select_top"))


@pytest.mark.parametrize("way", ["next", "picker"])
@pytest.mark.parametrize("failure", ["storage", "conflict"])
def test_paged_navigation_waits_for_failed_save_and_does_not_replay(monkeypatch, tmp_path, failure, way):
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
    if way == "picker":
        picker(app).set_value("water").run()
    else:
        next(button for button in app.button if button.key.endswith("_editor_page_next_top")).click().run()
    assert not app.exception
    assert app.session_state[prefix + "_editor_page"] == picker(app).value == "activity"
    assert next(field for field in app.text_area if field.label == "Activity summary").value == (
        "Synthetic unsaved wording stays visible.")
    assert next(block for block in current_draft(app).blocks if block.key == "activity_summary").text == (
        "Synthetic unsaved wording stays visible.")
    assert any("Resolve the save problem" in warning.value for warning in app.warning)
    assert prefix + "_editor_page_request" not in app.session_state.filtered_state
    assert any("data-epc-monthly-page-rejected=" in h.proto.body for h in app.get("html"))

    # A later successful save does not perform the earlier rejected Next.
    monkeypatch.setattr(recovery, "save", original_save)
    app.run()
    assert not app.exception
    assert app.session_state[prefix + "_editor_page"] == picker(app).value == "activity"
    assert not any("Still on this page" in warning.value for warning in app.warning)
    assert next(field for field in app.text_area if field.label == "Activity summary").value == (
        "Synthetic unsaved wording stays visible.")
    next(button for button in app.button if button.key.endswith("_editor_page_next_top")).click().run()
    assert not app.exception and app.session_state[prefix + "_editor_page"] != "activity"
    next(button for button in app.button if button.key.endswith("_editor_page_back_top")).click().run()
    assert not app.exception and app.session_state[prefix + "_editor_page"] == "activity"
    assert next(field for field in app.text_area if field.label == "Activity summary").value == (
        "Synthetic unsaved wording stays visible.")


def test_a_save_that_works_again_says_so_and_keeps_the_page(monkeypatch, tmp_path):
    from app import web_ui
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: "cb" * 16)
    app = monthly(monkeypatch, tmp_path)
    next(button for button in app.button if button.key == "monthly_page_jump_activity").click().run()
    save, tries = recovery.save, []

    def once_broken(*args, **kwargs):
        tries.append(1)
        if len(tries) == 1:
            raise OSError("Synthetic short interruption")
        return save(*args, **kwargs)

    monkeypatch.setattr(recovery, "save", once_broken)
    next(field for field in app.text_area if field.label == "Activity summary").set_value("Synthetic wording.")
    picker(app).set_value("water").run()
    assert not app.exception and picker(app).value == "activity"
    assert any("They are saved now." in warning.value for warning in app.warning)
    picker(app).set_value("water").run()
    assert not app.exception and picker(app).value == "water"
    assert not any("Still on this page" in warning.value for warning in app.warning)


def test_the_chosen_name_stays_while_the_page_it_leaves_is_saved(monkeypatch, tmp_path):
    """The saving run used to put the old name back into the picker (#1529)."""
    from app import web_ui
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: "cc" * 16)
    app = monthly(monkeypatch, tmp_path)
    shown, finish = [], paged_editor.finish

    def watched(draft, prefix):
        shown.append((st.session_state[prefix + "_editor_page"], st.session_state[prefix + "_editor_page_select_top"]))
        finish(draft, prefix)

    monkeypatch.setattr(paged_editor, "finish", watched)
    picker(app).set_value("water").run()
    assert shown == [("cover", "water"), ("water", "water")]
    shown.clear()
    # The buttons change the name together with the page.
    next(button for button in app.button if button.key.endswith("_editor_page_back_top")).click().run()
    assert not app.exception
    back = app.session_state[next(key for key in app.session_state.filtered_state if key.endswith("_editor_page"))]
    assert shown == [("water", "water"), (back, back)] and back not in ("water", "cover")
    # A page that is gone by the time it would open leaves the open one named.
    monkeypatch.setattr(paged_editor, "work_pages", lambda draft, pages=paged_editor.work_pages: tuple(
        key for key in pages(draft) if key != "cover"))
    app.session_state[next(key for key in app.session_state.filtered_state
                           if key.endswith("_editor_page")) + "_request"] = "cover"
    app.run()
    assert not app.exception and picker(app).value == back


def _place(block, words, at=()):
    """Where the first element with these words stands in the page."""
    for index, child in block.children.items():
        if hasattr(child, "children"):
            found = _place(child, words, (*at, index))
            if found:
                return found
        elif words in str(getattr(child, "value", "")):
            return (*at, index)
    return None


def test_every_page_stands_in_a_place_of_its_own(monkeypatch, tmp_path):
    """In one shared place the browser kept the old page's fields under the new heading (#1529)."""
    from app import web_ui
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(web_ui, "device_token", lambda cookies: "cd" * 16)
    app = monthly(monkeypatch, tmp_path)
    marks = {key: f'data-epc-pair="monthly_{key}"' for key in ("cover", "organization", "activity", "water")}
    marks |= {"sources": "Copy into Microsoft 365 Copilot", "report_review": "epc-review-attention-source"}
    places = {}
    for key in (*marks, *reversed(marks)):
        next(button for button in app.button if button.key == "monthly_page_jump_" + key).click().run()
        assert not app.exception
        found = {name: _place(app.main, words) for name, words in marks.items()}
        assert [name for name, place in found.items() if place] == [key]
        # The workspace, then the page's own place in it.
        assert places.setdefault(key, found[key][:2]) == found[key][:2]
    assert len(set(places.values())) == len(places), places
