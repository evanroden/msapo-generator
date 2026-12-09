from datetime import date
import hashlib
from io import BytesIO
from pathlib import Path
import time

from PIL import Image
from streamlit.testing.v1 import AppTest

from app import expense_saved_work, workspace_saved_work as store, web_ui, expense_ui
from app.receipt_analyzer import ReceiptAnalysis

SCOPE = "a" * 32
ENTRY = Path(__file__).resolve().parents[1] / "run_web.py"


def settle(control):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = control.queue.status()
        if not status.pending:
            assert status.error is None, status.error
            return status
        time.sleep(.01)
    raise AssertionError("Background save did not settle")


def app_for(scope=SCOPE):
    app = AppTest.from_file(ENTRY, default_timeout=30)
    app.session_state["_azure_authenticated_scope"] = scope
    return app


def setup(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EPC_AZURE_SSO_MEMORY", "1")
    monkeypatch.setattr(web_ui, "device_token", lambda _: SCOPE)
    # Once the SSO branch is integrated, main() obtains its scope through the
    # Azure identity adapter rather than the legacy cookie helper.
    try:
        from app import azure_user_identity
    except ImportError:
        pass
    else:
        monkeypatch.setattr(azure_user_identity, "azure_user_scope", lambda *_: SCOPE)
    monkeypatch.setattr(web_ui, "analyze_quote", lambda *_: (_ for _ in ()).throw(AssertionError("unexpected quote reader")))
    monkeypatch.setattr(expense_ui, "start_receipt", lambda *_: (_ for _ in ()).throw(AssertionError("unexpected receipt reader")))
    monkeypatch.setattr(expense_ui, "account_director", lambda _: ("Synthetic Director", "director@example.invalid"))
    monkeypatch.setattr(expense_ui, "director_config_problems", lambda _: [])


def test_purchase_save_continues_reopens_and_clear_preserves_other_user(tmp_path, monkeypatch):
    setup(monkeypatch, tmp_path)
    app = app_for().run()
    next(b for b in app.button if b.label == "Load synthetic quote").click().run()
    name = next(w for w in app.text_input if w.label == "Your name (Requester / Asset Manager) *")
    name.set_value("Synthetic Requester").run()
    next(b for b in app.button if b.label == "Save").click().run()
    assert not app.exception
    control = app.session_state["_workspace_save_control_purchase"]
    settle(control)
    assert store.load(SCOPE, "purchase").active
    name = next(w for w in app.text_input if w.label == "Your name (Requester / Asset Manager) *")
    name.set_value("Updated Requester").run()
    settle(control)
    other = "b" * 32
    store.save(other, "purchase", {"other": True}, {}, expected_revision=0)
    fresh = app_for().run()
    assert any(b.label == "Resume saved work" for b in fresh.button)
    next(b for b in fresh.button if b.label == "Resume saved work").click().run()
    assert not fresh.exception
    assert next(w for w in fresh.text_input if w.label == "Your name (Requester / Asset Manager) *").value == "Updated Requester"
    assert fresh.session_state["uploaded_file_bytes"] == app.session_state["uploaded_file_bytes"]
    next(b for b in fresh.button if b.label == "Clear All").click().run()
    # The clear may finish and reset session state during the confirming run.
    # Retain the in-flight control, not a newly initialized inactive control.
    fresh_control = fresh.session_state["_workspace_save_control_purchase"]
    next(b for b in fresh.button if b.label == "Confirm Clear All").click().run()
    assert settle(fresh_control).cleared
    fresh.run()
    assert not store.load(SCOPE, "purchase").active
    assert not any(b.label == "Clear All" for b in fresh.button)
    assert store.load(other, "purchase").metadata == {"other": True}
    assert not fresh.exception


def test_expense_saved_original_and_edits_resume_before_widgets(tmp_path, monkeypatch):
    setup(monkeypatch, tmp_path)
    out = BytesIO()
    Image.new("RGB", (80, 140), "white").save(out, format="PNG")
    raw = out.getvalue()
    digest = hashlib.sha256(raw).hexdigest()
    account = "Rochester Regional Health"
    account_token = hashlib.sha256(account.encode()).hexdigest()[:10]
    state = {"expense_draft_snapshot": {"expense_account": account,
             "expense_employee_name_" + account_token: "Synthetic Employee",
             "expense_amount_" + digest[:12]: "23.00"},
             "expense_receipt_files": [("receipt.png", raw, "image/png")],
             "expense_receipt_analysis_" + digest: ReceiptAnalysis(
                 merchant_name="Synthetic Merchant", transaction_date=date(2026, 8, 10), total_amount="30.00"),
             "expense_analysis_jobs": {}}
    metadata, files = expense_saved_work.capture(state)
    store.save(SCOPE, "expense", metadata, files, expected_revision=0)
    app = app_for()
    app.session_state["workflow_mode"] = expense_ui.EXPENSE_WORKFLOW
    app.run()
    assert any(b.label == "Resume saved work" for b in app.button)
    next(b for b in app.button if b.label == "Resume saved work").click().run()
    assert not app.exception
    assert next(w for w in app.text_input if w.key == "expense_amount_" + digest[:12]).value == "23.00"
    assert app.session_state["expense_receipt_files"] == [("receipt.png", raw, "image/png")]


def test_controls_do_not_appear_without_verified_sso(tmp_path, monkeypatch):
    setup(monkeypatch, tmp_path)
    monkeypatch.setenv("EPC_AZURE_SSO_MEMORY", "0")
    app = AppTest.from_file(ENTRY, default_timeout=30).run()
    assert not any(b.label in {"Save", "Clear All", "Resume saved work"} for b in app.button)


def test_first_purchase_save_survives_immediate_new_session_without_background_worker(tmp_path, monkeypatch):
    from app.workspace_save_controls import SaveQueue

    setup(monkeypatch, tmp_path)
    app = app_for().run()
    assert not any(b.label == "Clear All" for b in app.button)
    next(b for b in app.button if b.label == "Load synthetic quote").click().run()
    next(w for w in app.text_input if w.label == "Your name (Requester / Asset Manager) *").set_value("First Save Requester").run()
    assert not store.inspect_head(SCOPE, "purchase").active

    def no_worker(*args):
        raise OSError("No background worker available")

    monkeypatch.setattr(SaveQueue, "submit", no_worker)
    next(b for b in app.button if b.label == "Save").click().run()
    assert not app.exception
    assert store.inspect_head(SCOPE, "purchase").active
    fresh = app_for().run()
    next(b for b in fresh.button if b.label == "Resume saved work").click().run()
    assert not fresh.exception
    assert next(w for w in fresh.text_input if w.label == "Your name (Requester / Asset Manager) *").value == "First Save Requester"


def test_failed_first_save_keeps_edits_without_activating_recovery(tmp_path, monkeypatch):
    setup(monkeypatch, tmp_path)
    app = app_for().run()
    next(b for b in app.button if b.label == "Load synthetic quote").click().run()
    next(w for w in app.text_input if w.label == "Your name (Requester / Asset Manager) *").set_value("Preserve Requester").run()

    def refused(*args, **kwargs):
        raise OSError("Storage unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(store, "save", refused)
        next(b for b in app.button if b.label == "Save").click().run()
        assert not app.exception
        assert any("not saved" in e.value for e in app.error)
        assert not store.inspect_head(SCOPE, "purchase").active
        assert not any(b.label == "Clear All" for b in app.button)
        assert next(w for w in app.text_input if w.label == "Your name (Requester / Asset Manager) *").value == "Preserve Requester"

    next(b for b in app.button if b.label == "Save").click().run()
    assert not app.exception
    assert store.inspect_head(SCOPE, "purchase").active
