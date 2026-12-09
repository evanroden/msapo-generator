"""The ordinary PO picker must carry a readable quote into its review fields."""

import json
from pathlib import Path

import pymupdf
from streamlit.testing.v1 import AppTest

import app.contracts as contracts
import app.ocr as ocr
import app.quote_analyzer as quote_analyzer
import app.web_ui as web_ui
from test_web_ui_app import _configure_smartsheet


ROOT = Path(__file__).parents[1]
CONTRACT = "Synthetic Controls Contract"
SITE = "Synthetic Willow Campus"


def _quote_pdf(vendor="Synthetic Pump Services", task="pump seal", total="$123.45"):
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text(
            (72, 72),
            f"{vendor}\n"
            "Site: Synthetic Willow Campus\n"
            f"Provide a replacement {task} and install it on site.\n"
            f"Total including tax: {total}",
        )
        return document.tobytes()


def test_pdf_quote_prefills_review_fields_and_preserves_operator_edits(monkeypatch):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(contracts, "contract_names", lambda: [CONTRACT])
    monkeypatch.setattr(contracts, "sites_for_contract", lambda _contract: [SITE])
    monkeypatch.setattr(contracts, "is_rrh", lambda _contract: False)
    monkeypatch.setattr(contracts, "is_known_contract", lambda contract: contract == CONTRACT)
    monkeypatch.setattr(contracts, "match_facility", lambda _name, _text: (CONTRACT, SITE))

    calls = []

    class Client:
        def close(self):
            pass

    def fake_response(_client, text, *, until):
        calls.append(text)
        is_replacement = "Synthetic Valve Supply" in text
        vendor = "Synthetic Valve Supply" if is_replacement else "Synthetic Pump Services"
        task = "valve actuator" if is_replacement else "pump seal"
        total = "$234.56" if is_replacement else "$123.45"
        return json.dumps({
            "vendor_name": vendor,
            "facility_name": SITE,
            "project_description": f"Install replacement {task}.",
            "scope_of_work": f"Provide and install a replacement {task} for {total}.",
            "total_amount": total,
            "work_category": "repairs",
            "purchase_route_guess": "onsite_labor",
            "request_type_guess": "PO",
            "tax_status": "included",
        })

    monkeypatch.setattr(quote_analyzer, "make_client", lambda *args, **kwargs: Client())
    monkeypatch.setattr(quote_analyzer, "_call_api_with_retry", fake_response)

    def no_vision_calls(*_args, **_kwargs):
        raise AssertionError("This native-text PDF must not call a document reader.")

    monkeypatch.setattr(ocr, "make_client", no_vision_calls)
    source = _quote_pdf()
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.file_uploader[0].upload("synthetic-quote.pdf", source, "application/pdf").run()

    assert not app.exception
    assert len(calls) == 1
    assert "Synthetic Pump Services" in calls[0]
    assert "Synthetic Willow Campus" in calls[0]
    assert app.session_state["uploaded_file_bytes"] == source
    assert next(field for field in app.selectbox if field.label == "Contract *").value == CONTRACT
    assert next(field for field in app.selectbox if field.label == "Site *").value == SITE
    assert next(field for field in app.text_input if field.label == "Vendor name *").value == "Synthetic Pump Services"
    assert next(field for field in app.text_input if field.label.startswith("PO/CO amount")).value == "$123.45"
    assert next(field for field in app.text_input if field.label == "Work category").value == "Repairs"
    assert next(field for field in app.selectbox if field.label.startswith("How will this work")).value == "onsite_labor"
    scope = next(field for field in app.text_area if field.label == "Scope of Work")
    assert "replacement pump seal" in scope.value
    assert "$123.45" not in scope.value

    next(field for field in app.text_input if field.label == "Vendor name *").set_value("").run()
    assert not app.exception
    assert next(field for field in app.text_input if field.label == "Vendor name *").value == ""
    assert len(calls) == 1

    replacement = _quote_pdf("Synthetic Valve Supply", "valve actuator", "$234.56")
    app.file_uploader[0].upload("replacement.pdf", replacement, "application/pdf").run()
    assert not app.exception
    assert len(calls) == 2
    assert app.session_state["uploaded_file_bytes"] == replacement
    assert next(field for field in app.text_input if field.label == "Vendor name *").value == "Synthetic Valve Supply"
    assert next(field for field in app.text_input if field.label.startswith("PO/CO amount")).value == "$234.56"
    replacement_scope = next(field for field in app.text_area if field.label == "Scope of Work").value
    assert "valve actuator" in replacement_scope and "pump seal" not in replacement_scope
    assert "$234.56" not in replacement_scope


def test_pdf_quote_prefills_configured_site_category_picker(monkeypatch):
    """The fixed-category account path uses a selectbox, not free text."""
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(contracts, "contract_names", lambda: [CONTRACT])
    monkeypatch.setattr(contracts, "is_rrh", lambda _contract: True)
    monkeypatch.setattr(contracts, "is_known_contract", lambda contract: contract == CONTRACT)
    monkeypatch.setattr(contracts, "match_facility", lambda _name, _text: (CONTRACT, SITE))
    monkeypatch.setattr(web_ui, "facility_key_from_name", lambda name: "synthetic" if name == SITE else None)
    monkeypatch.setattr(web_ui, "FACILITY_SHORT_NAMES", {"synthetic": SITE})
    monkeypatch.setattr(web_ui, "SITE_LABEL_TO_KEY", {SITE: "synthetic"})
    monkeypatch.setattr(web_ui, "SITE_LABELS", [SITE])
    monkeypatch.setattr(web_ui, "FACILITIES", {"synthetic": {"name": SITE, "address": ""}})
    monkeypatch.setattr(web_ui, "valid_categories_for_site", lambda _key: ("repairs",))
    monkeypatch.setattr(web_ui, "lookup_cost_code", lambda _site, _category: "SYN-COST")
    monkeypatch.setattr(web_ui, "assets_for_facility", lambda _site: [])
    monkeypatch.setattr(web_ui, "guess_asset_id", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(web_ui, "job_numbers_for_contract", lambda _contract: ("SYN-JOB",))
    monkeypatch.setattr(web_ui, "RRH_JOB_NUMBERS", ("SYN-JOB",))

    class Client:
        def close(self):
            pass

    monkeypatch.setattr(quote_analyzer, "make_client", lambda *args, **kwargs: Client())
    monkeypatch.setattr(quote_analyzer, "_call_api_with_retry", lambda *_args, **_kwargs: json.dumps({
        "vendor_name": "Synthetic Pump Services", "facility_name": SITE,
        "project_description": "Install a replacement pump seal.",
        "scope_of_work": "Provide and install a replacement pump seal.",
        "total_amount": "$123.45", "work_category": "repairs",
        "purchase_route_guess": "onsite_labor", "tax_status": "included",
    }))

    def no_vision_calls(*_args, **_kwargs):
        raise AssertionError("This native-text PDF must not call a document reader.")

    monkeypatch.setattr(ocr, "make_client", no_vision_calls)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.file_uploader[0].upload("synthetic-quote.pdf", _quote_pdf(), "application/pdf").run()
    assert not app.exception
    assert next(field for field in app.selectbox if field.label == "Site *").value == SITE
    assert next(field for field in app.selectbox if field.label == "Work category *").value == "Repairs"
    assert next(field for field in app.text_input if field.label == "Vendor name *").value == "Synthetic Pump Services"
    assert next(field for field in app.text_input if field.label.startswith("PO/CO amount")).value == "$123.45"
    assert next(field for field in app.selectbox if field.label.startswith("How will this work")).value == "onsite_labor"
    assert "pump seal" in next(field for field in app.text_area if field.label == "Scope of Work").value
