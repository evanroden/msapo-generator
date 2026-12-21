"""Only an explicit, unambiguous number from the current quote is suggested."""
import pytest

from app.quote_reference import selected_quote_reference, suggest_quote_reference


@pytest.mark.parametrize(("text", "expected"), [
    ("Quote # Q-0123", "Q-0123"),
    ("QUOTE #: 0042", "0042"),
    ("Vendor Quotation No. ABC/24-7", "ABC/24-7"),
    ("Proposal Number: 101-A", "101-A"),
    ("Estimate ID: EST_25.09", "EST_25.09"),
    ("Quote reference:\n  R-123", "R-123"),
    ("Quote # A-1\nFooter: quote no. a-1", "A-1"),
    ("Previous quote # OLD-2\nQuote # NEW-3", "NEW-3"),
    ("PO # P-111\nWork order # W-222\nInvoice # I-333", ""),
    ("Quote date: 01/02/2026\nTotal: $1,000.00", ""),
    ("Quote number: 01/02/2026", ""),
    ("Quote number: $1,200.00", ""),
    ("Quote number: 1,200.00", ""),
    ("Quote number: N/A", ""),
    ("Quote number:\nDate: 10/25/2026", ""),
    ("Quote # A-1\nQuote # B-2", ""),
    ("Previous quote # OLD-2", ""),
])
def test_only_explicit_unique_quote_number_is_suggested(text, expected):
    assert suggest_quote_reference(text) == expected


def test_reviewed_value_and_intentional_clear_override_source_suggestion():
    quote = "Quote # A-123"
    assert selected_quote_reference({}, "active", quote) == "A-123"
    assert selected_quote_reference({"quote_ref_active": "  NEW-4  "}, "active", quote) == "NEW-4"
    assert selected_quote_reference({"quote_ref_active": ""}, "active", quote) == ""
    assert selected_quote_reference({"quote_ref_other": "OTHER-5"}, "active", quote) == "A-123"
