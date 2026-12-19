"""Invented line-wrapped bank fields remain private across report paths."""
import pymupdf
import pytest

from app.monthly_report_content_policy import page_status, source_has_payment_instructions, technical_source_text
from app.monthly_report_financial_policy import financial_output_gate
from tests.test_monthly_vendor_payment_hold import reviewed_page


TECH = "Synthetic pump inspected at 80 psi."


@pytest.mark.parametrize("field", [
    "IBAN: XY00 TEST\n1234 5678 90",
    "IBAN: XY00\nTEST 1234 5678 90",
    "IBAN\nXY00 TEST\n1234 5678 90",
    "IBAN: XY00 TEST\r\n1234-5678-90",
    "IBAN: XY00 TEST 1234 5678\n90AB 1234",
    "IBAN: XY00 TEST\n1234567890",
])
def test_wrapped_iban_is_held_and_removed_from_the_reader(field):
    text = TECH + "\n" + field + "\nSynthetic maintenance complete."
    assert source_has_payment_instructions(text)
    assert page_status(text)[0] == "pricing"
    assert not financial_output_gate(text=text, destination="activity_summary").allowed
    assert not financial_output_gate(output_captions=(field,), destination="improvements").allowed
    for allow_contact in (False, True):
        projected = technical_source_text(text, allow_contact=allow_contact)
        assert TECH in projected and "Synthetic maintenance complete." in projected
        assert "XY00" not in projected and "1234" not in projected


@pytest.mark.parametrize("text", [
    "Synthetic asset XY00 TEST\n1234 5678 90 was inspected.",
    "IBAN: pending\nSynthetic maintenance complete.",
    "Unrelated identifier\tIBAN\nXY00 TEST\n1234 5678 90\tNot supplied",
])
def test_unrelated_or_unsupplied_values_are_not_banking_fields(text):
    assert not source_has_payment_instructions(text)


def test_one_line_bank_field_keeps_the_following_technical_sentence():
    text = "IBAN: XY00 TEST 1234 5678 90\nSynthetic maintenance complete."
    assert source_has_payment_instructions(text)
    assert technical_source_text(text).strip() == "Synthetic maintenance complete."


def test_wrapped_field_already_in_a_table_cell_is_not_treated_as_a_heading():
    text = "Synthetic note\tIBAN: XY00 TEST\n1234 5678 90\n" + TECH
    assert source_has_payment_instructions(text)
    assert not financial_output_gate(text=text, destination="activity_summary").allowed
    projected = technical_source_text(text)
    assert "XY00" not in projected and "1234" not in projected and TECH in projected


def test_split_iban_stays_bound_to_its_table_column():
    from app.monthly_report_content_policy import table_has_payment_instructions

    headings = ("Work", "IBAN")
    rows = (("Synthetic work", "XY00 TEST"), ("", "1234 5678 90"))
    text = "Work\tIBAN\nSynthetic work\tXY00 TEST\n\t1234 5678 90"
    assert source_has_payment_instructions(text)
    assert technical_source_text(text) == ""
    assert table_has_payment_instructions(headings, rows)
    # Matching fragments in another column never supply the IBAN column.
    other = (("XY00 TEST", "Not supplied"), ("1234 5678 90", "Not supplied"))
    assert not table_has_payment_instructions(("Unrelated identifier", "IBAN"), other)
    # A partial identifier in the explicitly labeled bank column itself is
    # still payment information, even if the continuation is ambiguous.
    assert table_has_payment_instructions(headings, (("First job", "XY00 TEST"),))


@pytest.mark.parametrize("field", ["IBAN: XY00 TEST\nunknown continuation format", "IBAN: XY00"])
def test_uncertain_partial_bank_field_holds_the_entire_reader_page(field):
    text = TECH + "\n" + field
    assert source_has_payment_instructions(text)
    assert technical_source_text(text) == ""


@pytest.mark.parametrize("extra", [False, True])
def test_split_bank_table_cannot_enter_a_client_document(extra):
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import (
        BlockSpec, ColumnSpec, ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, SectionSpec, synthetic_profiles,
    )
    from app.monthly_report_preview import section_preview_docx

    columns = (ColumnSpec("work", "Work"), ColumnSpec("bank", "IBAN"))
    rows = (("Synthetic work", "XY00 TEST"), ("", "1234 5678 90"))
    block = ResolvedBlock("activity_summary", "This month", rows=() if extra else rows,
                          extra_tables=(ReportTable(tuple(c.title for c in columns), rows),) if extra else ())
    section = SectionSpec("activity", "2", "Monthly Activity",
                          (BlockSpec("activity_summary", "table", columns=columns),))
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), "Synthetic Editor", (section,), (block,))
    assert any(check.code == "pricing" and check.blocking for check in preflight(draft))
    with pytest.raises(ValueError):
        section_preview_docx(draft, "activity")
    with pytest.raises(ValueError):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)


def test_reader_request_and_fact_acceptance_do_not_receive_the_wrapped_field():
    import json
    from app import monthly_report_ai as ai
    from app.monthly_report_model import ReportPeriod, ReportSource, synthetic_profiles

    field = "IBAN: XY00 TEST 1234 5678\n90AB 1234"
    source = ReportSource("a" * 64, "synthetic.pdf", "a" * 64, ".pdf",
                          page_texts=(TECH + "\n" + field,))
    _, parts = ai.extraction_request(source, (1,))
    sent = json.loads(parts[0]["text"].rsplit("\n", 1)[1])["pages"][0]["text"]
    assert TECH in sent and "XY00" not in sent and "90AB" not in sent
    value = {"facts": [{"page": 1, "kind": "action", "text": field, "quote": field}]}
    with pytest.raises(ValueError, match="payment instructions"):
        ai.normalize_facts(value, source, (1,), synthetic_profiles()[0], ReportPeriod(2026, 9))


def test_reviewed_wrapped_bank_page_cannot_enter_previews_or_downloads():
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import assemble_docx, generate_report
    from app.monthly_report_preview import preview_report, section_preview_docx

    draft, source, image = reviewed_page(TECH + "\nIBAN: XY00 TEST\n1234 5678 90")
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


def test_uploaded_pdf_with_wrapped_bank_field_keeps_its_original_and_is_held(tmp_path, monkeypatch):
    from app import monthly_report_sources as sources
    from app.monthly_report_model import synthetic_profiles

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for number, line in enumerate((TECH, "IBAN: XY00 TEST", "1234 5678 90")):
            page.insert_text((40, 70 + 18 * number), line)
        original = pdf.tobytes()
    content, _ = sources.ingest(profile, "synthetic-vendor.pdf", original)
    assert sources.source_bytes(profile, content.source) == original
    assert page_status(content.source.page_texts[0])[0] == "pricing"
    assert not financial_output_gate(source=content.source, page=1, profile=profile,
                                     destination="improvements").allowed
