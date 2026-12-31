"""A "no <month> items" row moves to the new report month (#1780 item 3).

The starting report's Capital Renewal table said "No October 2026 ...
recommendations are included in this report." and the November report
printed it unchanged. Synthetic data only.
"""
from dataclasses import replace

from app.monthly_report_model import ReportPeriod, ReportTable, ResolvedBlock
from app.monthly_report_period_roll import roll_block_labels, roll_none_rows

OCT, NOV = ReportPeriod(2026, 10), ReportPeriod(2026, 11)
COLUMNS = ("Equipment Description", "End of Useful Life", "Summary of deficiency")


def _block(*rows, key="capital_renewal"):
    return ResolvedBlock(key, "Last month", extra_tables=(ReportTable(COLUMNS, tuple(rows), "synthetic:capital"),))


def test_empty_month_placeholder_row_rolls_to_the_new_month():
    block = _block(("No October 2026 Priority Zero capital-renewal recommendations are included in this report.", "", ""))
    rolled = roll_block_labels(block, OCT, NOV)
    assert rolled.extra_tables[0].rows == (
        ("No November 2026 Priority Zero capital-renewal recommendations are included in this report.", "", ""),)
    assert rolled.extra_tables[0].reference == "synthetic:capital"


def test_abbreviated_month_and_year_change_roll_too():
    block = _block(("No Dec. 2026 recommendations this month.", "", ""))
    rolled = roll_none_rows(block, ReportPeriod(2026, 12), ReportPeriod(2027, 1))
    assert rolled.extra_tables[0].rows[0][0] == "No January 2027 recommendations this month."


def test_listed_items_and_other_months_are_kept():
    rows = (("Chiller CH-1 replaced in October 2026", "2041", "Done"),
            ("No September 2026 items were carried.", "", ""),
            ("No October 2026 or November 2026 items.", "", ""),
            ("Note: no October 2026 deficiencies", "See text", ""))
    block = _block(*rows)
    assert roll_none_rows(block, OCT, NOV) is block


def test_left_out_and_same_month_blocks_are_unchanged():
    row = ("No October 2026 recommendations are included in this report.", "", "")
    assert roll_none_rows(replace(_block(row), source="Omit"), OCT, NOV).extra_tables[0].rows == (row,)
    block = _block(row)
    assert roll_none_rows(block, NOV, NOV) is block
    assert roll_none_rows(block, None, NOV) is block


def test_next_month_rollover_moves_the_placeholder(monkeypatch, tmp_path):
    from app.monthly_report_model import synthetic_draft, synthetic_profiles
    from app.monthly_report_setup import new_month_draft
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft = synthetic_draft(synthetic_profiles()[0], NOV)
    row = ("No November 2026 Priority Zero capital-renewal recommendations are included in this report.", "", "")
    draft = replace(draft, blocks=tuple(b for b in draft.blocks if b.key != "capital_renewal") + (_block(row),))
    rolled = new_month_draft(draft, ReportPeriod(2026, 12))
    block = next(b for b in rolled.blocks if b.key == "capital_renewal")
    assert block.extra_tables[0].rows[0][0].startswith("No December 2026 Priority Zero")


def test_dated_findings_and_other_statements_are_not_rolled():
    from app.monthly_report_period_roll import _rolled_none_cell
    from app.monthly_report_model import ReportPeriod
    october, november = ReportPeriod(2026, 10), ReportPeriod(2026, 11)
    for text in ("No deficiencies were found on 15 October 2026.",
                 "No October 2026 recommendations were approved by the owner.",
                 "No items from October 12, 2026 are included."):
        assert _rolled_none_cell(text, october, november) is None
    assert _rolled_none_cell("No October 2026 capital items to report.", october, november) == \
        "No November 2026 capital items to report."
