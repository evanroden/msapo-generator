import hashlib
from pathlib import Path

import pytest

from app import purchase_saved_work as codec, workspace_saved_work as store
from app.monthly_report_library import LibraryError
from app.quote_analyzer import AIAssumption, QuoteAnalysis
from app.workflow_state import PASTE_MODE, UPLOAD_MODE

SCOPE = "a" * 32
QUOTE = "Synthetic vendor quotation"
DIGEST = hashlib.sha256(QUOTE.encode()).hexdigest()
TOKEN = DIGEST[:12]


def sample(source="upload"):
    raw = b"%PDF-synthetic-quote-original"
    state = {"analysis": QuoteAnalysis(vendor_name="Synthetic Vendor", scope_of_work="Inspect pump",
                                      ai_assumptions=[AIAssumption("Verify access", "scope")]),
             "analysis_token": TOKEN, "last_sig": DIGEST, "quote_text": QUOTE, "quote_source": source,
             "po_draft": {"token": TOKEN, "values": {"quote_input_mode": UPLOAD_MODE,
                         f"requester_{TOKEN}_account": "Synthetic Requester",
                         f"scope_{TOKEN}": "Corrected scope"}},
             "routing_" + TOKEN: {"contract": "Synthetic Contract", "site": "Synthetic Site"},
             "uploaded_file_bytes": raw, "uploaded_file_name": "quote.pdf", "extracted_text": QUOTE,
             "extract_hash": hashlib.sha256(raw).hexdigest(), "po_upload_available": True}
    if source == "paste":
        state["po_draft"]["values"].update({"quote_input_mode": PASTE_MODE, "pasted_quote_text": QUOTE})
    return state


@pytest.mark.parametrize("source", ["upload", "paste"])
def test_reopen_preserves_quote_original_analysis_and_corrections(tmp_path, monkeypatch, source):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    original = sample(source)
    metadata, files = codec.capture(original)
    store.save(SCOPE, "purchase", metadata, files, expected_revision=0)
    record = store.load(SCOPE, "purchase")
    restored = codec.restore(record.metadata, record.attachments)
    assert restored["analysis"] == original["analysis"]
    assert restored["po_draft"] == original["po_draft"]
    assert restored["uploaded_file_bytes"] == original["uploaded_file_bytes"]
    assert restored["last_sig"] == DIGEST and restored["routing_" + TOKEN] == original["routing_" + TOKEN]


def test_changed_quote_or_missing_analysis_fails_before_save():
    state = sample()
    state["uploaded_file_bytes"] += b"modified"
    with pytest.raises(LibraryError, match="original"):
        codec.capture(state)
    state = sample()
    state["last_sig"] = "incorrect"
    with pytest.raises(LibraryError, match="analysis"):
        codec.capture(state)


def test_tampered_attachment_or_injected_field_fails_closed():
    metadata, files = codec.capture(sample())
    with pytest.raises(LibraryError, match="integrity"):
        codec.restore(metadata, {"quote-original": b"tampered"})
    metadata["values"]["generated_context_" + TOKEN] = "forbidden"
    with pytest.raises(LibraryError, match="not eligible"):
        codec.restore(metadata, files)


def test_unanalysed_inputs_and_original_reopen_without_automatic_reading():
    raw = b"unread synthetic quote"
    state = {"po_draft": {"token": "", "values": {"quote_input_mode": UPLOAD_MODE}},
             "po_upload_available": True, "uploaded_file_bytes": raw,
             "uploaded_file_name": "quote.pdf", "extracted_text": ""}
    metadata, files = codec.capture(state)
    restored = codec.restore(metadata, files)
    assert restored["uploaded_file_bytes"] == raw
    assert restored["extraction_error_hash"] == hashlib.sha256(raw).hexdigest()
    assert "analysis" not in restored
    state = {"po_draft": {"token": "", "values": {"quote_input_mode": PASTE_MODE,
                                                     "pasted_quote_text": "  Draft quote  "}}}
    metadata, files = codec.capture(state)
    restored = codec.restore(metadata, files)
    assert restored["po_draft"]["values"]["pasted_quote_text"] == "  Draft quote  "
    assert restored["analysis_error_signature"] == hashlib.sha256(b"Draft quote").hexdigest()


def test_real_purchase_editor_reopens_without_another_analysis(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from app import web_ui
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(web_ui, "analyze_quote", lambda *_: pytest.fail("No reader call is authorized"))
    entry = Path(__file__).resolve().parents[1] / "run_web.py"
    app = AppTest.from_file(entry, default_timeout=30).run()
    next(button for button in app.button if button.label == "Load synthetic quote").click().run()
    requester = next(item for item in app.text_input if item.label == "Your name (Requester / Asset Manager) *")
    requester.set_value("Synthetic Requester").run()
    next(item for item in app.text_input if item.label == "Vendor quote number (optional)").set_value(
        "SYN-009").run()
    assert not app.exception
    metadata, attachments = codec.capture(app.session_state.filtered_state)
    store.save(SCOPE, "purchase", metadata, attachments, expected_revision=0)
    record = store.load(SCOPE, "purchase")
    restored = codec.restore(record.metadata, record.attachments)
    fresh = AppTest.from_file(entry, default_timeout=30)
    for key, value in restored.items():
        fresh.session_state[key] = value
    fresh.run()
    assert not fresh.exception
    assert next(item for item in fresh.text_input if item.label == "Your name (Requester / Asset Manager) *").value == "Synthetic Requester"
    assert next(item for item in fresh.text_input if item.label == "Vendor quote number (optional)").value == "SYN-009"
    assert fresh.session_state["uploaded_file_bytes"] == app.session_state["uploaded_file_bytes"]
