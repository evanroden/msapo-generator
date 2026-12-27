"""Remittance layouts vendors print, held without holding ordinary service pages."""
from dataclasses import replace
from time import process_time

import pymupdf
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import (
    page_fingerprint, page_status, source_has_payment_instructions, table_has_payment_instructions,
    technical_source_text,
)
from app.monthly_report_docx import assemble_docx
from app.monthly_report_financial_policy import financial_output_gate
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_preview import section_preview_docx
from tests.test_monthly_vendor_payment_hold import reviewed_page

TECH = "Synthetic pump inspected at 80 psi."
ROUTING, ACCOUNT, CARD = "000000000", "0000000000", "0000 0000 0000 0000"
LABELS = ("Bank Name:", "ABA Routing:", "Account Number:", "Account Name:")
VALUES = ("Synthetic National Bank", ROUTING, ACCOUNT, "Synthetic Vendor LLC")


@pytest.mark.parametrize("block", [
    f"ABA: {ROUTING}",
    f"ABA/Routing Number: {ROUTING}",
    f"Routing/Transit Number: {ROUTING}",
    f"Routing: {ROUTING}",
    "RTN: 0000-0000-0",
    f"Bank: Synthetic National Bank\nABA: {ROUTING}\nAcct: {ACCOUNT}",
    f"Please remit payment to:\nSynthetic National Bank\nAcct: {ACCOUNT}",
    f"Payment by wire: Routing {ROUTING} Account {ACCOUNT}",
    f"Pay by ACH: Account {ACCOUNT}",
    f"Send ACH to routing number {ROUTING}.",
    f"Wire funds to account {ACCOUNT} at Synthetic National Bank.",
    f"Electronic Payments\nAccount: {ACCOUNT}",
    f"Beneficiary Account: {ACCOUNT}",
    f"Bank: Synthetic National Bank\tAccount: {ACCOUNT}",
    f"Bank account ........ {ACCOUNT}",
    "Bank account: 0000\u20130000\u201300",
    "Bank account: XXXXXX0000",
    "Checking account ending in 0000",
    f"Credit Card Number: {CARD}",
    f"Card No.: {CARD.replace(' ', '-')}",
    "Paid by Visa ending in 0000",
])
def test_printed_remittance_forms_are_held_and_leave_the_reader_text(block):
    text = f"{TECH}\n{block}\nBearing replaced."
    assert page_status(text)[0] == "pricing"
    assert not financial_output_gate(text=text, destination="activity_summary").allowed
    assert not financial_output_gate(output_captions=(block,), destination="improvements").allowed
    projected = technical_source_text(text, allow_contact=True)
    assert "0000" not in projected
    assert TECH in projected and "Bearing replaced." in projected


@pytest.mark.parametrize("text", [
    f"Customer account: {ROUTING}\nWork order: {ROUTING}\nBoiler inspected.",
    f"Account:\nSynthetic Hospital\nWork order:\n{ROUTING}\nTechnician:\nSynthetic Tech",
    f"Remit to:\nAccount:\nWork order:\nSynthetic Hospital\n{ROUTING}",
    f"Conduit routing: {ROUTING}",
    f"Pipe routing {ROUTING} verified.",
    f"Meter number: {ROUTING}\nRouting\nSuction line insulated.",
    "RTN fan VFD serial 0000000000.",
    "ACH: 000012\nAccount: Synthetic Hospital",
    f"Capacitor bank account of faults {ROUTING}",
    f"A/C no. {ROUTING} serviced.",
    f"Access card number {CARD.replace(' ', '')} replaced.",
    f"Modem SIM card no. {CARD} installed.",
    "Rebate credit ending in 2026.",
    "Swift response by the technician.",
    "SWIFT DELIVERY OF PARTS",
    "THANKS FOR THE SWIFT RESPONSE. PUMP IS RUNNING.",
    "Swift Electric replaced the breaker.",
    "TERRY SWIFT\nENGINEER",
    # The number belongs to the label just above it, not to a pipe heading.
    f"Routing\nNorth riser\nWork order\n{ROUTING}\nPipe inspected.",
    f"RTN\nNorth riser\nWork order\n{ROUTING}\nPipe inspected.",
    # The bank field says that it has no number, or shows its own value.
    f"Bank account:\nNot supplied\nWork order:\n{ROUTING}\nPump inspected at 80 psi.",
    f"Routing number\nN/A\nWork order #\n{ROUTING}",
    f"Bank account:\nOperating\nWork order:\n{ROUTING}\nDate\n2026-11-04",
    # A route through a building can be numbered too.
    f"Conduit routing number: {ROUTING} verified.",
    f"Cable routing code: {ROUTING} verified.",
    f"Cable tray A, routing {ROUTING}",
    f"Verify routing code {ROUTING} on the conduit.",
    "Bic lighters were left on site.",
])
def test_ordinary_service_wording_is_not_a_payment_field(text):
    assert not source_has_payment_instructions(text)
    assert page_status(text)[0] == "technical"


@pytest.mark.parametrize("field", [
    "BIC SYNTDEFF", "BIC: SYNTDEFF", "SWIFT SYNTDEFF", "SWIFT code SYNTDEFF", "SWIFT/BIC SYNTDEFFXXX",
    "BIC: syntdeff", "SWIFT syntdeff", "SWIFT code: syntde00xxx", "Swift: Syntdeff", "swift/bic syntdeff now", "swift syntde00",
    "SWIFT code .... SYNTDE00", "IBAN: XY00 TEST 0000 0000 00 SWIFT:\nSYNTDEFF",
    # Whatever is printed after the code.
    "SWIFT SYNTDEFF.", "SWIFT SYNTDEFFXXX. Thank you.", "Synthetic National Bank (SWIFT SYNTDEFF)", "SWIFT SYNTDEFF XXX",
    "Swift SYNTDEFF, sort 00", "SWIFT SYNTDEFF Synthetic National Bank", "SWIFT syntdeff.", "bic syntdeff now"])
def test_bank_code_is_held_in_any_spelling(field):
    text = f"{TECH}\n{field}\nBearing replaced."
    assert source_has_payment_instructions(text)
    assert technical_source_text(text).splitlines() == [TECH, "Bearing replaced."]


@pytest.mark.parametrize("beside", ["Account", "Bank name", "Account number", "IBAN"])
def test_bare_routing_heading_beside_a_bank_label_is_held(beside):
    for labels in (("Routing", beside), (beside, "Routing")):
        assert source_has_payment_instructions("\n".join((*labels, "Synthetic National Bank", ROUTING, ACCOUNT)))


@pytest.mark.parametrize("line_break", ["\r", "\r\n", "\f", "\u2028"])
def test_uploaded_text_file_is_held_whatever_its_line_breaks(monkeypatch, tmp_path, line_break):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    lines = ("Vendor service report", TECH, "Payment details:", f"Account number: {ACCOUNT}", "Bearing replaced.")
    content, _ = sources.ingest(synthetic_profiles()[0], "synthetic-vendor.txt", line_break.join(lines).encode())
    text, = content.source.page_texts
    assert ACCOUNT in text and page_status(text)[0] == "pricing"
    projected = technical_source_text(text)
    assert "0000" not in projected
    assert TECH in projected and "Bearing replaced." in projected


def test_uploaded_two_column_remittance_block_is_held(monkeypatch, tmp_path):
    # Extraction returns every label first and every value after them.
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 60), f"SERVICE REPORT\n{TECH}")
        page.insert_text((40, 140), "\n".join(LABELS))
        page.insert_text((240, 140), "\n".join(VALUES))
        image = page.get_pixmap().tobytes("png")
        raw = pdf.tobytes()
    content, _ = sources.ingest(profile, "synthetic-vendor.pdf", raw)
    extracted = content.source.page_texts[0]
    assert "\n".join(LABELS + VALUES) in extracted
    source = replace(content.source, facility=profile.facilities[0].title, selected_pages=(1,))
    receipt = (1, page_fingerprint(source, 1))
    source = replace(source, client_page_reviews=(receipt,), client_page_include_overrides=(receipt,))
    assert not financial_output_gate(source=source, page=1, profile=profile,
                                     destination="improvements").allowed
    # The value cannot be tied to its own label, so no line reaches a reader.
    assert technical_source_text(extracted) == ""
    draft, _, _ = reviewed_page(extracted)
    with pytest.raises(ValueError):
        section_preview_docx(draft, "activity", asset_loader=lambda _: image)
    with pytest.raises(ValueError):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=lambda _: image)


@pytest.mark.parametrize("fields", [
    (f"Account number: {ACCOUNT}", f"Routing number: {ROUTING}"),
    (f"Acct: {ACCOUNT}", f"ABA: {ROUTING}"),
    (f"Routing number: {ROUTING}", f"Account number: {ACCOUNT}"),
    # The second field starts behind the first; its value is on the next line.
    (f"Routing number: {ROUTING} Account number:", f"{ACCOUNT} (checking)"),
    (f"ABA: {ROUTING}, acct", "#", f"{ACCOUNT}"),
    (f"Bank account: {ACCOUNT} Savings: {ACCOUNT} Routing:", ROUTING),
])
def test_reader_never_receives_the_account_beside_a_routing_number(fields):
    text = "\n".join((TECH, *fields, "Bearing A\u20131 replaced \u2013 no fault."))
    projected = technical_source_text(text)
    assert "0000" not in projected
    # Unrelated lines keep their exact source wording and punctuation.
    assert projected.splitlines() == [TECH, "Bearing A\u20131 replaced \u2013 no fault."]


@pytest.mark.parametrize("gap", [": ", " ", " .... "])
def test_reader_never_receives_the_second_of_two_wrapped_ibans(gap):
    text = "\n".join((TECH, f"IBAN{gap}XY00 TEST 0000 0000 00", f"IBAN{gap}XY00 TEST 0000", "0000 00", "Bearing replaced."))
    assert technical_source_text(text).splitlines() == [TECH, "Bearing replaced."]


@pytest.mark.parametrize("group", ["BANK", "WIRE", "ACCT", "IBAN"])
def test_reader_never_receives_an_iban_group_that_reads_like_a_label(group):
    text = "\n".join((TECH, "IBAN: XY00 TEST 0000 0000", f"{group} 0000 0000 000", "Bearing replaced."))
    assert technical_source_text(text).splitlines() == [TECH, "Bearing replaced."]


def test_report_table_with_a_routing_or_card_column_is_held():
    for heading, value in (("ABA", ROUTING), ("Routing", ROUTING), ("Credit card", CARD)):
        assert table_has_payment_instructions(("Work", heading), (("Synthetic service", value),))
        assert source_has_payment_instructions(f"Payment method\t{ROUTING}\nWork\t{heading}: {value}")
    assert source_has_payment_instructions(f"Work\tRouting\nSynthetic service\t{ROUTING}")
    # The first cell of the next row belongs to its own column.
    assert not source_has_payment_instructions(f"Service\tRouting\n{ROUTING}\tNorth riser")


@pytest.mark.parametrize("block", [
    # Another payment field covers the start of the IBAN, not its next line.
    f"Wire funds to IBAN: XY00 TEST; account: {ACCOUNT}\n0000 0000 00AB",
    # Labels first, then values: one empty value does not clear the others.
    f"Bank account:\nRouting number:\nNot supplied\n{ROUTING}",
    f"Bank name:\nBank account number:\nNot supplied\n{ACCOUNT}",
    # The next label is not the rest of this identifier.
    "IBAN: XY00 TEST SWIFT code: SYNTDE00",
])
def test_page_stays_local_when_a_value_cannot_be_tied_to_its_lines(block):
    text = f"{TECH}\n{block}\nBearing replaced."
    assert source_has_payment_instructions(text)
    assert technical_source_text(text) == ""


def test_long_or_repeated_fields_do_not_slow_the_page_check():
    # Any of these takes minutes if a rule can divide the same blanks twice,
    # or compares every field on the page with every other.
    started = process_time()
    for label in ("bank account", "card number", "routing", "payment details:\naccount"):
        for filler in (" ", "\t", ".", "X"):
            assert not source_has_payment_instructions(label + filler * 200_000)
        assert not source_has_payment_instructions(label + " " * 200_000 + "pending")
    for word in ("routing", "number", "transit"):
        assert not source_has_payment_instructions(("ABA" + (" " * 8 + word) * 6 + ": pending\n") * 500)
    for end in ("\n", " | "):
        assert technical_source_text(f"IBAN: XY00 TEST 0000 0000 00{end}" * 8_000) == ""
        assert technical_source_text(f"Bank account: {ACCOUNT} Account{end}" * 8_000) == ""
        assert not source_has_payment_instructions(f"Conduit A routing number {ROUTING}{end}" * 8_000)
    assert not source_has_payment_instructions(f"Bank account:\nOperating\nWork order:\n{ROUTING}\n" * 8_000)
    assert process_time() - started < 30
