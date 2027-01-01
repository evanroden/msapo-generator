"""Synthetic purchase quote for tests.

The hosted site has no sample-quote button (owner decision, 1 January 2027);
tests seed the same session state a reviewed upload would have.
"""
import hashlib
from uuid import uuid4

from app.quote_analyzer import AIAssumption, QuoteAnalysis
from app.workflow_state import UPLOAD_MODE


def build_analysis() -> QuoteAnalysis:
    """The synthetic quote the purchase tests load -- a test fixture only.

    Its values are chosen so the whole quick path resolves without an API key:
    the facility matches an RRH site in FACILITIES, "CH-1" resolves to a real
    registry asset, and the amounts reconcile (subtotal + tax == total) so
    po_context raises no discrepancy warning. Changing any of those breaks the
    CI test that walks the full path including the LibreOffice render.

    A DIAGNOSTIC TRAP worth knowing before reproducing an operator's report: this
    sample fills vendor representative name and email, so those fields sit inside
    the collapsed corrections panel. A real quote that leaves them undetermined
    shows them in the visible questions container instead. A repro driven from
    this sample is therefore NOT in the same UI state as most bug reports.
    """
    return QuoteAnalysis(
        vendor_name="Northeast Mechanical Services",
        project_description="Repair and recommission absorption chiller CH-1.",
        facility_name="Clifton Springs Hospital & Clinic",
        facility_address="2 Coulter Rd, Clifton Springs, NY 14432",
        scope_of_work=(
            "Isolate and drain absorption chiller CH-1. Inspect the solution "
            "pump, purge unit, and tube bundle; replace worn gaskets and the "
            "purge valve. Refill and perform a full commissioning cycle."
        ),
        inclusions=[
            "Chiller teardown and reassembly",
            "Gasket and purge valve replacement",
            "Startup and commissioning",
        ],
        exclusions=["Crane or rigging", "Work outside the quoted equipment"],
        ai_assumptions=[
            AIAssumption(
                text="Facility provides normal-hours equipment access",
                section="inclusion",
            )
        ],
        contact_name="Morgan Bell",
        contact_email="mbell@example.com",
        subtotal_amount="$23,250.00",
        tax_amount="$1,860.00",
        total_amount="$25,110.00",
        short_description="Chiller Repair",
        tax_status="included",
        tax_note="Quoted total includes the stated sales tax.",
        work_category="repairs",
        asset_reference="CH-1",
        purchase_route_guess="onsite_labor",
        request_type_guess="PO",
    )


def seed_state(state):
    """Seed the sample into a session-state mapping like a real upload."""
    analysis = build_analysis()
    quote_text = analysis.scope_of_work
    quote_bytes = quote_text.encode("utf-8")
    values = {
        "po_workspace_identity": uuid4().hex,
        "analysis": analysis,
        "analysis_token": hashlib.sha256(quote_bytes).hexdigest()[:12],
        "quote_text": quote_text,
        "quote_source": "synthetic",
        "synthetic_quote_active": True,
        "po_upload_available": False,
        "quote_input_mode": UPLOAD_MODE,
        "last_sig": hashlib.sha256(quote_bytes).hexdigest(),
        "extracted_text": quote_text,
        "uploaded_file_bytes": quote_bytes,
        "uploaded_file_name": "Sample_Quote.txt",
        "extract_hash": hashlib.sha256(quote_bytes).hexdigest(),
    }
    for key, value in values.items():
        state[key] = value
    for key in ("scope_pdf_bytes", "scope_pdf_signature", "scope_pdf_generated_on",
                "analysis_error_signature", "analysis_error_code", "analysis_error_message",
                "extraction_error_hash", "extraction_error_message"):
        if key in state:
            del state[key]


def load_synthetic_quote(app):
    """Seed the sample in an AppTest, with a fresh uploader, then rerun."""
    state = app.session_state
    seed_state(state)
    state["uploader_nonce"] = (state["uploader_nonce"] if "uploader_nonce" in state else 0) + 1
    return app.run()
