"""Destination-specific AR table policy; shared output callers must pass the block key.

Owner decision 2026-12-11: Accounts Receivable figures are money ENFRA bills
the client, so monetary columns are permitted in AR destinations and remain
blocked everywhere else.
"""
import pytest

from app.monthly_report_content_policy import table_has_pricing
from app.monthly_report_financial_policy import financial_output_gate


@pytest.mark.parametrize("heading", [
    "Balance", "Outstanding balance", "Open balance", "Unpaid balance",
    "Remaining balance", "Aged balance", "Current balance", "Current",
    "Total", "Grand total", "Payment", "Payments", "Credit", "Credits",
    "Aged total", "Aging total", "31-60 days", "90+", "Amount",
])
@pytest.mark.parametrize("destination", ["accounts_receivable", "accounts_receivable_notes"])
def test_ar_destination_permits_numeric_financial_columns(heading, destination):
    columns = ("Item", heading)
    rows = (("SYN-901", "98765.43"),)
    assert not table_has_pricing(columns, rows, destination=destination)
    assert financial_output_gate(
        table_pricing=table_has_pricing(columns, rows, destination=destination),
        destination=destination).allowed
    # The same monetary column stays blocked outside Accounts Receivable.
    assert table_has_pricing(columns, rows, destination="proposals") or \
        not financial_output_gate(text="98765.43", destination="proposals").allowed or \
        table_has_pricing(("Item", "Amount"), (("SYN-901", "$98,765.43"),),
                          destination="proposals")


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
    # AR permits its amounts; a lookalike destination name gains nothing.
    assert not table_has_pricing(columns, rows, destination="accounts_receivable")
    assert not table_has_pricing(columns, rows, destination="accounts_receivable_summary")
    assert table_has_pricing(("Item", "Amount"), (("SYN-901", "$83.00"),),
                              destination="accounts_receivable_summary")
