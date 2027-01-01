"""Quote analyzer failures only show allowlisted text, and keep retry input."""
from pathlib import Path

import anthropic
import httpx
import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

from app import web_ui
from app.analysis_schema import AnalysisResponseError
from app.api_retry import IncompleteResponseError, ModelUnavailableError
from app.quote_analysis_feedback import failure_code, feedback
from app.workflow_state import PASTE_MODE
from synthetic_quote import build_analysis


SENTINEL = "SPURIOUS_PAYLOAD_MARKER_NOT_FOR_DISPLAY"
ROOT = Path(__file__).resolve().parents[1]
REQUEST = httpx.Request("POST", "https://invalid.test/synthetic")


def status_exception(number):
    return anthropic.APIStatusError(SENTINEL, response=httpx.Response(number, request=REQUEST), body=SENTINEL)


@pytest.mark.parametrize(("failure", "code"), [
    (TimeoutError(SENTINEL), "Q-TIMEOUT"),
    (anthropic.APITimeoutError(REQUEST), "Q-TIMEOUT"),
    (ModelUnavailableError(SENTINEL), "Q-UNAVAILABLE"),
    (status_exception(401), "Q-UNAVAILABLE"),
    (status_exception(403), "Q-UNAVAILABLE"),
    (status_exception(404), "Q-UNAVAILABLE"),
    (status_exception(429), "Q-BUSY"),
    (status_exception(503), "Q-CONNECTION"),
    (httpx.ConnectError(SENTINEL, request=REQUEST), "Q-CONNECTION"),
    (AnalysisResponseError(SENTINEL), "Q-RESPONSE"),
    (IncompleteResponseError(SENTINEL), "Q-RESPONSE"),
    (RuntimeError(SENTINEL), "Q-ANALYSIS"),
])
def test_classifies_without_showing_provider_details(failure, code):
    assert failure_code(failure) == code
    message, detail = feedback(code, "paste")
    assert f"Reference: {code}" in detail
    assert "No need to paste it again" in detail
    assert SENTINEL not in message + detail


def test_saved_and_unknown_legacy_errors_do_not_leak_code_values():
    assert "Reference:" not in feedback("Q-SAVED", "upload")[1]
    assert feedback(SENTINEL, "upload") == feedback("Q-ANALYSIS", "upload")


@pytest.mark.parametrize("source", ["upload", "paste"])
def test_retry_keeps_the_same_source_and_redacts_failure(source, monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("EPC_FORM_PAGES", "1")
    monkeypatch.setattr(web_ui, "_render_footer", lambda *args, **kwargs: None)
    calls = []

    def analyzer(text):
        calls.append(text)
        if len(calls) == 1:
            raise status_exception(429)
        return build_analysis()

    monkeypatch.setattr(web_ui, "analyze_quote", analyzer)
    text = "Synthetic pump inspection quote for a disposable local test. This contains no customer data."
    ui = AppTest.from_file(ROOT / "run_web.py", default_timeout=40).run()
    if source == "upload":
        with pymupdf.open() as pdf:
            leaf = pdf.new_page()
            for n in range(10):
                leaf.insert_text((30, 25 + 24 * n), text)
            document = pdf.tobytes()
        ui.file_uploader[0].upload("synthetic.pdf", document, "application/pdf").run()
        assert ui.session_state["uploaded_file_bytes"] == document
    else:
        next(w for w in ui.radio if PASTE_MODE in w.options).set_value(PASTE_MODE).run()
        ui.text_area(key="pasted_quote_text").set_value(text).run()
        assert ui.text_area(key="pasted_quote_text").value == text

    assert not ui.exception
    assert len(calls) == 1 and text in calls[0]
    assert any("The quote reader is busy" in element.value for element in ui.error)
    assert any("Reference: Q-BUSY" in element.value for element in ui.caption)
    assert "quote_analysis_failed code=Q-BUSY" in caplog.text
    assert all(SENTINEL not in element.value for element in (*ui.error, *ui.caption))
    assert SENTINEL not in caplog.text and text not in caplog.text
    assert "analysis_error_message" not in ui.session_state
    assert "analysis" not in ui.session_state

    next_page = "form_page_next_purchase_top"
    page_picker = "form_page_select_purchase_top"
    assert ui.button(key=next_page).disabled
    assert ui.selectbox(key=page_picker).disabled

    # An ordinary rerun must not call the service again; only explicit Retry may.
    ui.run()
    assert len(calls) == 1
    assert any("Reference: Q-BUSY" in element.value for element in ui.caption)
    assert ui.button(key=next_page).disabled
    assert ui.selectbox(key=page_picker).disabled
    next(b for b in ui.button if b.label == "Try analyzing this quote again").click().run()
    assert not ui.exception
    assert calls == [calls[0], calls[0]]
    assert "analysis_error_code" not in ui.session_state
    assert not ui.button(key=next_page).disabled
    assert not ui.selectbox(key=page_picker).disabled
    assert not any("Reference:" in element.value for element in ui.caption)
    if source == "upload":
        assert ui.session_state["uploaded_file_bytes"] == document
    else:
        assert ui.text_area(key="pasted_quote_text").value == text
