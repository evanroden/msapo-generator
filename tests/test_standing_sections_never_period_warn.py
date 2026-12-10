from dataclasses import replace

from app.monthly_report_checks import preflight
from test_monthly_report_period_roll import draft


def codes(text, key):
    return [c.code for c in preflight(draft(text, key=key)) if c.code == "period"]


def test_standing_lists_do_not_warn_about_their_own_dates():
    for key in ("proposals", "capital_renewal", "accounts_receivable_notes", "rfi_matrix"):
        assert codes("Pending since 08/14/2026; quote reviewed in October 2026.", key) == []


def test_dated_sections_still_check_period_references():
    assert codes("Pump serviced October 2026 and again 9/31/2026.", "equipment_issues") == ["period"]
