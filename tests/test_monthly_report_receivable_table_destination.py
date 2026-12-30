"""Destination-specific AR table detection; shared output callers must pass the block key.

The section may show what ENFRA bills the client (#458), so an amount alone is
no reason to refuse a table there. Beside a vendor invoice it is.
"""
import pytest

from app.monthly_report_content_policy import table_has_pricing
from app.monthly_report_financial_policy import financial_output_gate


@pytest.mark.parametrize("heading", [
    "Balance", "Outstanding balance", "Open balance", "Unpaid balance",
    "Remaining balance", "Aged balance", "Current balance", "Current",
    "Total", "Grand total", "Payment", "Payments", "Credit", "Credits",
    "Aged total", "Aging total", "31-60 days", "90+",
])
@pytest.mark.parametrize("destination", ["accounts_receivable", "accounts_receivable_notes"])
def test_ar_destination_reads_numeric_financial_columns_without_invoice_heading(heading, destination):
    columns = ("Item", heading)
    for item, allowed in (("SYN-901", True), ("SYN-901, subcontractor labor", True),
                          ("Vendor invoice V-901", False), ("Vendor Acme V-901", False)):
        rows = ((item, "98765"),)
        assert table_has_pricing(columns, rows, destination=destination)
        assert financial_output_gate(
            table_pricing=table_has_pricing(columns, rows, destination=destination),
            table=(columns, rows), destination=destination).allowed is allowed


@pytest.mark.parametrize("destination", ["accounts_receivable", "accounts_receivable_notes"])
def test_ar_status_and_technical_columns_are_not_amounts(destination):
    columns = ("Invoice ID", "Status", "Issued date", "Paid count", "Balance check (psi)")
    rows = (("INV-901", "Pending", "2026-09-15", "3", "83 psi"),)
    assert not table_has_pricing(columns, rows, destination=destination)
    assert financial_output_gate(
        table_pricing=table_has_pricing(columns, rows, destination=destination),
        destination=destination).allowed
    assert not table_has_pricing(("Item", "Balance"), (("SYN-901", "Unknown"),),
                                 destination=destination)


def test_ar_destination_does_not_reclassify_ordinary_technical_columns():
    columns = ("Item", "Balance", "Current", "31-60 days")
    rows = (("SYN-901", "83", "12", "4"),)
    assert not table_has_pricing(columns, rows)
    assert not table_has_pricing(columns, rows, destination="activity_summary")
    assert table_has_pricing(columns, rows, destination="accounts_receivable")
    assert not table_has_pricing(columns, rows, destination="accounts_receivable_summary")
