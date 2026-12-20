"""Synthetic international bank identifiers cannot reach client output or a reader."""
from dataclasses import replace

import pymupdf
import pytest

from app.monthly_report_content_policy import (
    page_fingerprint, page_status, source_has_payment_instructions, technical_source_text,
)
from app.monthly_report_financial_policy import financial_output_gate
from app.monthly_report_model import synthetic_profiles
from tests.test_monthly_vendor_payment_hold import reviewed_page


TECH = "Synthetic pump inspected at 80 psi."
IBAN = "XY00 TEST 1234 5678 90"
BIC = "ABCDXY12XXX"


@pytest.mark.parametrize("field, secret", [
    ("IBAN: " + IBAN, IBAN),
    ("International Bank Account Number (IBAN): " + IBAN, IBAN),
    ("IBAN\n" + IBAN, IBAN),
    ("IBAN:\t\n" + IBAN, IBAN),
    ("SWIFT code: " + BIC, BIC),
    ("SWIFT/BIC: " + BIC, BIC),
    ("BIC:\n" + BIC, BIC),
    ("SWIFT/BIC:\t\n" + BIC, BIC),
])
def test_labeled_bank_identifiers_are_held_from_output_and_reader(field, secret):
    text = TECH + "\n" + field
    assert source_has_payment_instructions(text)
    assert page_status(text)[0] == "pricing"
    assert not financial_output_gate(text=text, destination="activity_summary").allowed
    assert not financial_output_gate(output_captions=(field,), destination="improvements").allowed
    for allow_contact in (False, True):
        projected = technical_source_text(text, allow_contact=allow_contact)
        assert TECH in projected and secret not in projected


@pytest.mark.parametrize("heading, secret", [("IBAN", IBAN), ("SWIFT/BIC", BIC)])
def test_banking_table_is_held_by_its_own_column(heading, secret):
    text = "Work\t" + heading + "\n" + TECH + "\t" + secret
    assert source_has_payment_instructions(text)
    assert page_status(text)[0] == "pricing"
    assert technical_source_text(text) == ""


@pytest.mark.parametrize("heading, unrelated", [("IBAN", IBAN), ("SWIFT/BIC", BIC)])
def test_a_different_table_column_does_not_supply_the_bank_field(heading, unrelated):
    text = "Unrelated identifier\t" + heading + "\n" + unrelated + "\tNot supplied"
    assert not source_has_payment_instructions(text)


@pytest.mark.parametrize("field, secret", [("IBAN: " + IBAN, IBAN), ("SWIFT/BIC: " + BIC, BIC)])
def test_optional_reader_receives_only_the_safe_technical_line(field, secret):
    import json
    from app import monthly_report_ai as ai
    from app.monthly_report_activity_notes_draft import draft_request
    from app.monthly_report_model import ReportSource

    source = ReportSource("a" * 64, "synthetic-vendor.pdf", "a" * 64, ".pdf",
                          page_texts=(TECH + "\n" + field,))
    _, parts = ai.extraction_request(source, (1,))
    sent = json.loads(parts[0]["text"].rsplit("\n", 1)[1])["pages"][0]["text"]
    assert TECH in sent and secret not in sent
    notes, notices, safe = draft_request(source.page_texts[0])
    assert TECH in safe and secret not in str(notes)
    assert any("Payment" in notice for notice in notices)


@pytest.mark.parametrize("field", ["IBAN: " + IBAN, "SWIFT/BIC: " + BIC])
def test_bank_fields_cannot_be_accepted_or_reused_as_reader_facts(field):
    from app import monthly_report_ai as ai
    from app.monthly_report_model import EvidenceFact, ReportPeriod, ReportSource

    source = ReportSource("a" * 64, "synthetic-vendor.pdf", "a" * 64, ".pdf",
                          page_texts=(TECH + "\n" + field,))
    period = ReportPeriod(2026, 9)
    value = {"facts": [{"page": 1, "kind": "action", "text": field, "quote": field}]}
    with pytest.raises(ValueError, match="payment instructions"):
        ai.normalize_facts(value, source, (1,), synthetic_profiles()[0], period)
    safe = EvidenceFact("safe", source.id, 1, "action", TECH, TECH)
    blocked = EvidenceFact("blocked", source.id, 1, "action", field, field)
    saved = replace(source, facts=(safe, blocked))
    _, parts, facts = ai.drafting_request("activity_summary", (saved,), period)
    assert facts == (safe,) and field not in str(parts)
    with pytest.raises(ValueError, match="pricing and private contacts"):
        ai.drafting_request("activity_summary", (saved,), period, instruction=field)


def test_other_account_fields_next_to_iban_do_not_reach_reader():
    text = "IBAN: " + IBAN + "\nAccount #: 123456789\n" + TECH
    safe = technical_source_text(text)
    assert IBAN not in safe and "123456789" not in safe and TECH in safe


@pytest.mark.parametrize("text", [
    "SWIFT service was completed. Pump pressure was 80 psi.",
    "SWIFT code: not supplied. Pump pressure was 80 psi.",
    "BIC: pending. Pump pressure was 80 psi.",
    "Utility account: 123456789. Pump pressure was 80 psi.",
    "Asset label XY00 TEST 1234 5678 90 was inspected.",
])
def test_ordinary_technical_text_is_not_treated_as_a_bank_identifier(text):
    assert not source_has_payment_instructions(text)
    assert page_status(text)[0] == "technical"


@pytest.mark.parametrize("field", ["IBAN: " + IBAN, "SWIFT/BIC: " + BIC])
def test_explicitly_reviewed_page_still_cannot_enter_word_or_pdf(field):
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import assemble_docx, generate_report
    from app.monthly_report_preview import preview_report, section_preview_docx

    draft, source, image = reviewed_page(TECH + "\n" + field)
    assert not financial_output_gate(source=source, page=1, profile=draft.profile,
                                     destination="improvements").allowed
    assert any(check.code == "pricing" and check.blocking for check in preflight(draft))
    loader = lambda reference: image
    with pytest.raises(ValueError):
        section_preview_docx(draft, "activity", asset_loader=loader)
    with pytest.raises(ValueError):
        preview_report(draft, asset_loader=loader)
    with pytest.raises(ValueError):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
    with pytest.raises(ValueError):
        generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)


@pytest.mark.parametrize("heading, secret", [("IBAN", IBAN), ("SWIFT/BIC", BIC)])
@pytest.mark.parametrize("extra", [False, True])
def test_labeled_bank_table_cannot_enter_client_word_or_preview(heading, secret, extra):
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import (
        BlockSpec, ColumnSpec, ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, SectionSpec,
    )
    from app.monthly_report_preview import section_preview_docx

    columns = (ColumnSpec("work", "Work"), ColumnSpec("bank", heading))
    row = (TECH, secret)
    block = ResolvedBlock("activity_summary", "This month", rows=() if extra else (row,),
                          extra_tables=(ReportTable(tuple(c.title for c in columns), (row,)),) if extra else ())
    section = SectionSpec("activity", "2", "Monthly Activity",
                          (BlockSpec("activity_summary", "table", columns=columns),))
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), "Synthetic Editor",
                        (section,), (block,))
    assert any(check.code == "pricing" and check.blocking for check in preflight(draft))
    with pytest.raises(ValueError):
        section_preview_docx(draft, "activity")
    with pytest.raises(ValueError):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)


def test_uploaded_pdf_keeps_original_and_cannot_override_iban_hold(monkeypatch, tmp_path):
    from app import monthly_report_sources as sources

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for number, line in enumerate((TECH, "IBAN", IBAN)):
            page.insert_text((40, 70 + 18 * number), line)
        original = pdf.tobytes()
    content, _ = sources.ingest(profile, "synthetic-vendor.pdf", original)
    source = replace(content.source, facility=profile.facilities[0].title, selected_pages=(1,))
    fingerprint = page_fingerprint(source, 1)
    source = replace(source, client_page_reviews=((1, fingerprint),),
                     client_page_include_overrides=((1, fingerprint),))
    assert sources.source_bytes(profile, source) == original
    assert page_status(source.page_texts[0])[0] == "pricing"
    assert not financial_output_gate(source=source, page=1, profile=profile,
                                     destination="improvements").allowed
