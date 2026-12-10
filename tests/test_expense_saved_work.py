from datetime import date
import hashlib

import pytest

from app import expense_saved_work as codec, workspace_saved_work as store
from app.monthly_report_library import LibraryError
from app.receipt_analyzer import ReceiptAnalysis, ReceiptLineItem

SCOPE = "a" * 32
RAW = b"synthetic original receipt bytes\x00"
DIGEST = hashlib.sha256(RAW).hexdigest()


def sample():
    analysis = ReceiptAnalysis(merchant_name="Synthetic merchant", transaction_date=date(2026, 11, 3),
                               total_amount="18.42", review_notes=["Review tax"],
                               line_items=(ReceiptLineItem("Parking", "18.42"),))
    return {
        "expense_draft_snapshot": {"expense_employee_name": "Synthetic Employee",
                                   "expense_report_date": date(2026, 11, 30),
                                   "expense_mileage_count_test": 2,
                                   "expense_receipt_amount_" + DIGEST[:12]: "19.42",
                                   "expense_home_bu": "00072"},
        "expense_receipt_files": [("receipt.png", RAW, "image/png")],
        "expense_receipt_analysis_" + DIGEST: analysis,
        "expense_analysis_jobs": {},
    }


def test_roundtrip_reopens_edits_analysis_and_original_without_another_read(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    state = sample()
    metadata, files = codec.capture(state)
    store.save(SCOPE, "expense", metadata, files, expected_revision=0)
    record = store.load(SCOPE, "expense")
    reopened = codec.restore(record.metadata, record.attachments)
    assert reopened["expense_draft_snapshot"] == state["expense_draft_snapshot"]
    assert reopened["expense_receipt_files"] == state["expense_receipt_files"]
    assert reopened["expense_receipt_analysis_" + DIGEST] == state["expense_receipt_analysis_" + DIGEST]
    assert "expense_analysis_jobs" not in reopened


def test_unread_and_pending_receipts_reopen_without_automatic_reader():
    state = sample()
    del state["expense_receipt_analysis_" + DIGEST]
    metadata, files = codec.capture(state)
    restored = codec.restore(metadata, files)
    assert restored["expense_receipt_files"][0][1] == RAW
    assert restored["expense_receipt_error_" + DIGEST]
    state["expense_analysis_jobs"] = {DIGEST: object()}
    metadata, files = codec.capture(state)
    assert codec.restore(metadata, files)["expense_receipt_error_" + DIGEST]


def test_failed_reader_is_preserved_without_private_error_or_retry():
    state = sample()
    del state["expense_receipt_analysis_" + DIGEST]
    state["expense_receipt_error_" + DIGEST] = "private exception"
    metadata, files = codec.capture(state)
    assert "private exception" not in str(metadata)
    restored = codec.restore(metadata, files)
    assert "expense_receipt_analysis_" + DIGEST not in restored
    assert restored["expense_receipt_error_" + DIGEST]


def test_rejects_foreign_or_tampered_files_before_returning_session():
    metadata, files = codec.capture(sample())
    key = "receipt-" + DIGEST
    with pytest.raises(LibraryError, match="integrity"):
        codec.restore(metadata, {key: b"tampered"})
    with pytest.raises(LibraryError, match="does not match"):
        codec.restore(metadata, {**files, "unexpected": b"data"})


def test_refuses_transient_state_and_unsupported_types():
    state = sample()
    state["expense_draft_snapshot"]["expense_generated_package"] = "old"
    with pytest.raises(LibraryError, match="not eligible"):
        codec.capture(state)
    state = sample()
    state["expense_draft_snapshot"]["expense_amount"] = ["not a scalar"]
    with pytest.raises(LibraryError, match="cannot be saved"):
        codec.capture(state)


def test_invalid_saved_analysis_does_not_return_partial_state():
    metadata, files = codec.capture(sample())
    metadata["receipts"][0]["analysis"]["total_amount"] = {"invalid": True}
    with pytest.raises(LibraryError, match="analysis"):
        codec.restore(metadata, files)


def test_real_expense_widgets_reopen_reviewed_receipt_after_storage(tmp_path, monkeypatch):
    from io import BytesIO
    from PIL import Image
    from streamlit.testing.v1 import AppTest
    from app import expense_ui

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(expense_ui, "start_receipt", lambda *a, **k: pytest.fail("No reader call is authorized"))
    monkeypatch.setattr(expense_ui, "account_director", lambda _: ("Synthetic Director", "director@example.invalid"))
    monkeypatch.setattr(expense_ui, "director_config_problems", lambda _: [])
    out = BytesIO()
    Image.new("RGB", (80, 140), "white").save(out, format="PNG")
    raw = out.getvalue()
    digest = hashlib.sha256(raw).hexdigest()
    script = '''
from app.expense_ui import render_expense_workflow, preserve_expense_draft_state
render_expense_workflow('a' * 32, 'UTC')
preserve_expense_draft_state()
'''
    app = AppTest.from_string(script, default_timeout=30)
    app.session_state["expense_account"] = "Rochester Regional Health"
    app.session_state["expense_receipt_files"] = [("synthetic.png", raw, "image/png")]
    app.session_state["expense_receipt_analysis_" + digest] = ReceiptAnalysis(
        merchant_name="Synthetic Merchant", transaction_date=date(2026, 8, 10), total_amount="30.00")
    app.run()
    assert not app.exception
    field = next(item for item in app.text_input if item.key == "expense_amount_" + digest[:12])
    field.set_value("23.00").run()
    assert not app.exception
    metadata, files = codec.capture(app.session_state.filtered_state)
    store.save(SCOPE, "expense", metadata, files, expected_revision=0)
    record = store.load(SCOPE, "expense")
    restored = codec.restore(record.metadata, record.attachments)
    fresh = AppTest.from_string(script, default_timeout=30)
    for key, value in restored.items():
        fresh.session_state[key] = value
    fresh.run()
    assert not fresh.exception
    assert next(item for item in fresh.text_input if item.key == "expense_amount_" + digest[:12]).value == "23.00"
    assert fresh.session_state["expense_receipt_files"] == [("synthetic.png", raw, "image/png")]
