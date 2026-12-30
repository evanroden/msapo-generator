"""Purchase order and Expense forms, one section per page (Evan, Dec 11)."""
from pathlib import Path

import streamlit as st
from streamlit.testing.v1 import AppTest

import app.web_ui as web_ui
from app import form_pages
from app import workspace_save_controls as save_controls
from tests.test_web_ui_app import _configure_smartsheet

ROOT = Path(__file__).parents[1]


def _button(app, label, where="top"):
    return next(b for b in app.button if b.label == label
                and (where is None or b.key.endswith("_" + where)))


def _hidden_css(app):
    return " ".join(m.value for m in app.markdown if "display:none" in m.value)


def test_purchase_order_scope_opens_only_after_quote_is_ready(monkeypatch):
    monkeypatch.setenv(form_pages.ENV, "1")
    _configure_smartsheet(monkeypatch)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    assert not app.exception
    assert _button(app, "Back").disabled
    assert _button(app, "Next").disabled
    assert app.selectbox(key="form_page_select_purchase_top").disabled
    assert "form_page_purchase_scope" in _hidden_css(app)
    assert "form_page_purchase_quote" not in _hidden_css(app)
    assert any("Add a quote to turn on Next." in item.value for item in app.info)

    # AppTest can deliver an event for a disabled control. The server must
    # ignore it rather than open a placeholder based on an older ready view.
    _button(app, "Next").click().run()
    assert app.session_state["form_page_purchase"] == "quote"

    _button(app, "Load synthetic quote", where=None).click().run()
    assert not _button(app, "Next").disabled
    assert not app.selectbox(key="form_page_select_purchase_top").disabled
    assert any("Quote ready." in item.value for item in app.success)
    _button(app, "Next").click().run()
    assert not app.exception
    assert app.session_state["form_page_purchase"] == "scope"
    css = _hidden_css(app)
    assert "form_page_purchase_quote" in css and "form_page_purchase_scope" not in css
    assert any(field.label == "Scope of Work" for field in app.text_area)


def test_purchase_order_edits_survive_moving_between_pages(monkeypatch):
    monkeypatch.setenv(form_pages.ENV, "1")
    _configure_smartsheet(monkeypatch)
    captured = {}

    def fake_msapo_pdf(**kwargs):
        captured.update(kwargs)
        return b"%PDF-1.7\nsynthetic paged scope"

    monkeypatch.setattr(web_ui, "build_msapo_pdf", fake_msapo_pdf)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    _button(app, "Load synthetic quote", where=None).click().run()
    assert not app.exception
    _button(app, "Next").click().run()
    assert app.session_state["form_page_purchase"] == "scope"
    scope = next(f for f in app.text_area if f.label == "Scope of Work")
    scope.set_value("Paged scope: replace the failed component.").run()
    _button(app, "Next").click().run()
    assert app.session_state["form_page_purchase"] == "details"
    next(f for f in app.text_input if f.label == "Your name (Requester / Asset Manager) *"
         ).set_value("Synthetic Asset Manager").run()
    next(f for f in app.text_input if f.label == "Vendor name *").set_value("Paged Vendor LLC").run()
    _button(app, "Next").click().run()
    assert app.session_state["form_page_purchase"] == "generate"
    assert _button(app, "Next").disabled
    generate = next(b for b in app.button if b.label == "Generate both files and Smartsheet link")
    assert not generate.disabled
    generate.click().run()
    assert not app.exception
    assert captured["scope"].startswith("Paged scope:")
    assert captured["vendor_display"] == "Paged Vendor LLC"
    _button(app, "Back").click().run()
    assert app.session_state["form_page_purchase"] == "details"
    assert next(f for f in app.text_input if f.label == "Vendor name *").value == "Paged Vendor LLC"


def test_expense_details_survive_moving_between_pages(monkeypatch):
    monkeypatch.setenv(form_pages.ENV, "1")
    _configure_smartsheet(monkeypatch)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    assert not app.exception
    assert app.session_state["form_page_expense"] == "receipts"
    _button(app, "Next").click().run()
    assert app.session_state["form_page_expense"] == "details"
    next(f for f in app.text_input if f.label == "Employee name *").set_value("Paged Employee").run()
    _button(app, "Next", where="bottom").click().run()
    assert app.session_state["form_page_expense"] == "review"
    assert "form_page_expense_details" in _hidden_css(app)
    _button(app, "Back").click().run()
    assert app.session_state["form_page_expense"] == "details"
    assert next(f for f in app.text_input if f.label == "Employee name *").value == "Paged Employee"


def test_the_chosen_name_stays_while_the_page_it_leaves_is_saved(monkeypatch):
    """The saving run used to put the old name back into the picker (#1529)."""
    monkeypatch.setenv(form_pages.ENV, "1")
    _configure_smartsheet(monkeypatch)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    shown, finish = [], form_pages.finish

    def watched(workflow):
        shown.append([st.session_state[key] for key in (
            "form_page_expense", "form_page_select_expense_top", "form_page_select_expense_bottom")])
        finish(workflow)

    monkeypatch.setattr(form_pages, "finish", watched)
    app.selectbox(key="form_page_select_expense_top").set_value("review").run()
    assert not app.exception
    assert shown == [["receipts", "review", "receipts"], ["review"] * 3]
    shown.clear()
    _button(app, "Back").click().run()
    assert shown == [["review"] * 3, ["details"] * 3]


def test_paging_is_off_unless_chosen_on_github_runners(monkeypatch):
    monkeypatch.delenv(form_pages.ENV, raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert not form_pages.available()
    monkeypatch.setenv(form_pages.ENV, "1")
    assert form_pages.available()
    monkeypatch.delenv("GITHUB_ACTIONS")
    monkeypatch.delenv(form_pages.ENV)
    assert form_pages.available()


def test_leaving_a_page_saves_but_never_over_an_unresumed_copy():
    head = save_controls.store.SavedHead(3, True)
    control = save_controls.Controls("scope", "expense", head)
    save_controls.save_on_leave(control, True)
    assert not control.request_save
    control.active = True
    save_controls.save_on_leave(control, False)
    assert not control.request_save
    save_controls.save_on_leave(control, True)
    assert control.request_save
    save_controls.save_on_leave(None, True)
