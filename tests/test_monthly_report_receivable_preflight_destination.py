"""Bare AR amounts are blocked by the preflight every output route uses (Refs #458).

#1248 taught `table_has_pricing` and the text gate that bare financial
headings ("Balance", "Payments") are money inside the Accounts Receivable
destination. Preflight must pass that destination, or a currency-free AR
balance reaches Word, PDF and previews.
"""
import pytest

from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_model import (
    ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, optional_sections,
    synthetic_profiles,
)
from app.monthly_report_preview import preview_report

AR = optional_sections()[0]


def _draft(*blocks):
    profile = synthetic_profiles()[0]
    return ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", (AR,), blocks)


def _ar_notes(text):
    return ResolvedBlock("accounts_receivable_notes", "This month", text=text)


ROUTES = {
    "notes": lambda: _draft(_ar_notes("Balance: 98765.43")),
    "primary_table": lambda: _draft(ResolvedBlock(
        "accounts_receivable", "This month",
        rows=(("Synthetic North", "Unit 4", "Balance 98765.43"),))),
    "extra_table": lambda: _draft(ResolvedBlock(
        "accounts_receivable", "This month",
        extra_tables=(ReportTable(("Facility", "Balance"), (("Synthetic North", "98765.43"),)),))),
}


def _pricing(draft):
    return [c for c in preflight(draft) if c.code == "pricing" and c.blocking]


@pytest.mark.parametrize("route", ROUTES)
def test_bare_ar_amount_blocks_preflight_and_output(route):
    draft = ROUTES[route]()
    assert _pricing(draft), route
    with pytest.raises(ValueError):
        generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                        asset_loader=lambda ref: b"")
    with pytest.raises(ValueError):
        preview_report(draft, asset_loader=lambda ref: b"")


@pytest.mark.parametrize("text", [
    "Balance check: 83 psi on the north header.",
    "Status only: invoice pending.",
    "Payments were received for 4 of 5 items.",
])
def test_ar_status_and_technical_text_is_not_blocked(text):
    assert not _pricing(_draft(_ar_notes(text)))


def test_bare_balance_outside_ar_keeps_existing_behavior():
    from app.monthly_report_model import BlockSpec, SectionSpec
    section = SectionSpec("activity", "2", "Synthetic activity",
                          (BlockSpec("activity_summary", "rich_text"),))
    profile = synthetic_profiles()[0]
    draft = ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", (section,),
                        (ResolvedBlock("activity_summary", "This month",
                                       text="Water balance: 98765.43 gallons"),))
    assert not _pricing(draft)
