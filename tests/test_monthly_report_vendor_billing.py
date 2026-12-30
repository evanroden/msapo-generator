"""Accounts Receivable never shows what a vendor bills, however it is worded (Refs #458)."""
from time import process_time

import pytest

from app.monthly_report_financial_policy import OUTPUT_VENDOR_BLOCK, financial_output_gate
from app.monthly_report_vendor_billing import is_vendor_heading, names_vendor_billing

VENDOR = """Vendor invoice V-12 total: $1,250.00
Vendor\u2019s invoice V-12: 1,250.00
Vendor/supplier invoice V-12 $1,250.00
Vendor-invoice total: $1,250.00
Subcontractor-invoiced amount: $1,250.00
vendor_invoice_total: 1250.00
Vendor Inv #8841 $1,250.00
Subcontractors' invoices, balance due: $90
Supplier bill V-12 (1,250.00) is open
Vendor invoices\\nV-12: 1,250.00
vendor final invoice: $1,250.00
Supplier's 8841 invoice for $1,250.00 is disputed
The invoice from the vendor has a balance of 90
Vendor Acme invoice V-12 total: $1,250.00
VENDOR ACME INVOICE V-12: $1,250.00
vendor synthetic mechanical invoice v-12 1,250.00
Vendor Synthetic Mechanical, Inc. invoice V-12: 1250.00
Vendor Synthetic Mechanical, Inc.'s invoice V-12: 1250.00
Vendor - Synthetic Mechanical - invoice V-12: 1250.00
Supplier (Synthetic Filters of Ohio) bill V-12 $1,250.00
Supplier Acme and Sons bill V-12 $1,250.00
Vendor A1 Pumps & Motors invoice $1,250.00
Vendor Synthetic Mechanical, Inc. balance: 1,250.00
Vendor Acme's October invoice: $1,250.00
The vendor's October 2026 invoice for $1,250.00
Synthetic Filters (supplier) - invoice 8841 - $1,250.00
Synthetic Pumps - vendor - inv 7731 - 1,250.00
Past due: vendor Acme invoice V-12, 1,250.00
Invoice V-12 from the vendor: $1,250.00
Invoice V-12 from vendor Acme: $1,250.00
Invoice #V-12 from our supplier: $1,250.00
Invoice V-12 (dated 12/05/2026) from the subcontractor: 1,250.00
Invoice 8841 received 12/05 from Synthetic Filters, our supplier: $1,250.00
Bill V-12 issued by the subcontractor: $1,250.00
Billed by the subcontractor: $1,250.00
Invoice V-12 (vendor): $1,250.00
Invoice V-12, vendor Acme: $1,250.00
Invoice V-12 / vendor Acme / $1,250.00
Open invoices from subcontractors total $1,250.00
Invoice V-12 still due from the vendor: $1,250.00
Vendor: Acme\\nInvoice: V-12\\nTotal: $1,250.00
Vendor Acme\\nInvoice V-12\\nTotal $1,250.00
- Vendor: Acme, $1,250.00
Supplier name: Synthetic Filters. Total $1,250.00
Vendor\\tAcme\\t$1,250.00
The sub-contractor billed $1,250.00 for October.
The sub contractor invoice is $1,250.00
Subcontractor Acme has invoiced 1,250.00
Vendor Acme billed ENFRA $1,250.00
Vendor Acme billed the client $1,250.00
Vendor Acme's invoice to the client: $1,250.00
The vendor sent us an invoice for $1,250.00
Acme, our subcontractor, invoiced $1,250.00
We paid vendor Acme's invoice V-12: $1,250.00
Paid vendor Acme $1,250.00
Payable to the subcontractor: $1,250.00
We still owe subcontractor Acme $1,250.00.
Vendor Acme balance: $1,250.00
Supplier charges: $1,250.00
Subcontractor costs this month: $1,250.00
Vendor invoice V-12 is offset against ENFRA invoice E-3: $1,250.00
The client's hold covers vendor Acme's invoice V-12: $1,250.00
Vendor materials invoice V-12: $1,250.00
Supplier parts and freight invoice: $1,250.00
Vendor services bill V-12, $1,250.00
Sub invoice V-12: $1,250.00
Subs' invoices for November $1,250.00
Oct vendor bill came in at $1,250.00
Supplier has not been paid for invoice V-12, $1,250.00
Supplier refund of $300.00 for invoice V-12
Vendor 2 invoice V-12 $1,250.00
Vendor Acme charged us $1,250.00 for parts
Supplier Acme quoted $1,250.00
Vendor quote: $1,250.00
Vendor fee $1,250.00
Supplier credit: $300.00
Subcontractor retainage: $1,250.00
Vendor statement balance: $1,250.00
Vendor account balance $1,250.00
Vendor's outstanding balance: $1,250.00
Subcontractor past due amount $1,250.00
Subcontractor Acme's final payment was $1,250.00
We paid $1,250.00 to vendor Acme
ENFRA paid the vendor $1,250.00 on 12/05
Payment of $1,250.00 to the vendor
Remitted to vendor Acme: $1,250.00
ENFRA owes the supplier $1,250.00
Vendors owed: $1,250.00
Vendor payables: $1,250.00
Outstanding to vendors: $1,250.00
Total due vendors: $1,250.00
Balance due to supplier: $1,250.00
$1,250.00 is due to the vendor
Acme (vendor) V-12: $1,250.00
* Acme Chemical (supplier): $1,250.00
VENDOR ACME - $1,250.00
Vendor Acme: $1,250.00"""

ENFRAS = """Invoice INV-7 balance: $1,250.00
Our invoice INV-7 for parts from the supplier: $1,250.00
ENFRA invoice INV-7 for vendor materials, balance 1,250.00
ENFRA invoice INV-7, chiller repair, vendor Acme: $1,250.00
ENFRA's invoice INV-7 is on hold until the vendor sends its closeout papers: $1,250.00
Vendor Acme moved ENFRA invoice INV-7 ($1,250.00) to November.
Invoice INV-7 for subcontractor coordination: $1,250.00
Invoice INV-7 - Subcontractor Services - October: $1,250.00
Invoice INV-7 (Subcontractor Labor): $1,250.00
Subcontractor (labor only), invoice INV-7: $1,250.00
Subcontractor pass-through, invoice INV-7: $1,250.00
Subcontractor Services\\nInvoice INV-7: $1,250.00
Vendor materials arrived. Invoice INV-7 balance: $1,250.00
The vendor finished on Friday. Invoice INV-7 balance: $1,250.00
Waiting on vendor; invoice INV-7 balance $1,250.00
Waiting on vendor, balance $1,250.00.
Vendor delays moved invoice INV-7 ($1,250.00) to November.
Until the subcontractor's lien waiver is received, the client holds invoice INV-7 ($1,250.00).
Invoice INV-7 rejected: missing subcontractor insurance certificate, $1,250.00
Subcontractor duct cleaning billed to the client: $1,250.00
The subcontractor's October hours were billed to the client: $1,250.00
Client was billed $1,250.00 for vendor work
We billed $1,250.00 for the vendor's October visit
Client disputes $900.00 for vendor travel
Client paid $1,250.00, vendor closeout pending
Vendors: none. Invoice INV-7 balance: $1,250.00
Vendor: ENFRA\\nInvoice: INV-7\\nTotal: $1,250.00
Vendor ENFRA invoice INV-7: $1,250.00
Vendor ID 12345, invoice INV-7: $1,250.00
Vendor No. 12345, Invoice INV-7: $1,250.00
Vendor #12345 invoice INV-7: $1,250.00
Invoice INV-7 submitted through the client's vendor portal: $1,250.00
The client's supplier network shows invoice INV-7 as approved: $1,250.00
Vendor onboarding delayed invoice INV-7: $1,250.00
Client asks for vendor W-9 before paying invoice INV-7: $1,250.00
Resent invoice INV-7 to vendor.invoices@example.invalid on 12/05; $1,250.00 open.
Past due 60+ days: $1,250.00. Client's AP moved to a new vendor system.
ENFRA (vendor) balance: $1,250.00
Client was charged $1,250.00 for vendor work
Client paid $1,250.00, vendor notified
Client short-paid by $300.00 (vendor lunch charge disputed)
Payment delayed due to vendor error, $1,250.00 open
$1,250.00 – disputed – client wants the vendor's service report
Vendor portal balance: $1,250.00
Invoice INV-7 is in the client's next vendor payment run: $1,250.00
Client's vendor form signed. Balance $1,250.00.
Client's supplier code for ENFRA changed; $1,250.00 to be reissued
Supplier price increase starts in January. Invoice INV-7: $1,250.00
Client applied a $300.00 credit for vendor delays
Credit memo for vendor parts returned: $300.00
Subcontractor labor total: $1,250.00
Vendor materials: $1,250.00
Chiller tube cleaning by subcontractor, $1,250.00, billed to client 11/30
Invoice INV-7 for sub-metering: $1,250.00
Our invoice INV-7 waits on the vendor's report: $1,250.00"""

# A vendor and an invoice in one sentence: the text does not say whose it is.
UNCLEAR = """Invoice INV-7 for parts from the supplier: $1,250.00
Invoice INV-7 covers work by the subcontractor: $1,250.00
Invoice INV-7 for chiller repair by subcontractor Acme: $1,250.00
Invoice INV-7 was reviewed by the vendor: $1,250.00
The vendor finished on Friday, invoice INV-7 balance: $1,250.00
Set up as new vendor 10/12, invoice INV-7 released: $1,250.00
Supplier diversity form needed before paying invoice INV-7: $1,250.00
Waiting on the vendor - invoice INV-7: $1,250.00"""


def _texts(block):
    return [line.replace("\\n", "\n").replace("\\t", "\t") for line in block.splitlines()]


def _allowed(text):
    decisions = {financial_output_gate(destination="accounts_receivable_notes", **wording).allowed
                 for wording in ({"text": text}, {"output_captions": (text,)})}
    assert len(decisions) == 1
    return decisions.pop()


@pytest.mark.parametrize("text", _texts(VENDOR))
def test_what_a_vendor_bills_is_recognized(text):
    assert names_vendor_billing(text)
    assert not _allowed(text)


@pytest.mark.parametrize("text", _texts(ENFRAS))
def test_a_vendor_in_enfras_own_billing_is_no_reason_to_refuse(text):
    assert not names_vendor_billing(text)
    assert _allowed(text)


@pytest.mark.parametrize("text", _texts(UNCLEAR))
def test_the_message_says_how_to_keep_an_invoice_that_is_enfras(text):
    decision = financial_output_gate(text=text, destination="accounts_receivable_notes")
    assert decision.reason == OUTPUT_VENDOR_BLOCK and 'write "ENFRA invoice"' in decision.reason
    assert _allowed(text.replace("Invoice", "ENFRA invoice").replace(" invoice", " ENFRA invoice")
                    .replace("ENFRA ENFRA", "ENFRA"))


@pytest.mark.parametrize("cell", ("Vendor Acme", "Our supplier Acme", "from vendor Acme", "from the vendor",
                                  "Acme (vendor)", "Acme, our subcontractor", "VENDOR ACME, INC."))
def test_a_cell_that_only_names_a_vendor_makes_the_row_a_vendors(cell):
    for row in ((cell, "V-12", "1,250.00"), ("V-12", cell, "1,250.00")):
        assert not financial_output_gate(table=(("Item", "Detail", "Status"), (row,)), table_pricing=True,
                                         destination="accounts_receivable").allowed


@pytest.mark.parametrize("cell", ("Waiting on vendor", "Vendor notified", "Notify Vendor", "Hold - Vendor",
                                  "Vendor Documentation", "Subcontractor Labor", "Vendor ID 12345", "Vendor: none"))
def test_a_note_about_a_vendor_in_enfras_row_is_no_reason_to_refuse(cell):
    assert financial_output_gate(table=(("Item", "Detail", "Status"), (("INV-7", cell, "1,250.00"),)),
                                 table_pricing=True, destination="accounts_receivable").allowed


@pytest.mark.parametrize("text,heading", [
    ("Vendor", True), (" vendors ", True), ("Vendor name", True), ("vendor_name", True), ("Vendor / Supplier", True),
    ("Sub-contractor", True), ("Subcontractor company:", True), ("Vendor No.", False), ("Vendor ID", False),
    ("Vendor status", False), ("Facility", False), ("", False),
])
def test_a_heading_over_vendors_is_recognized(text, heading):
    assert is_vendor_heading(text) is heading


@pytest.mark.parametrize("unit", [
    "Vendor ", "x Vendor ", "Vendor A ", "vendor to ", "vendor a, (", "invoice is ", "vendor id invoice ",
    "vendor id invoice to the client ", "sub contractor ", "a-", "a.'-", "1/", "vendor\n", "no. ",
])
def test_a_very_long_text_is_read_in_one_pass(unit):
    text = "x " + unit * (200_000 // len(unit))
    started = process_time()
    names_vendor_billing(text)
    is_vendor_heading(text)
    assert process_time() - started < 10  # About 0.1 s; rereading it for every word takes minutes.
