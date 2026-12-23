"""A large tracker workbook keeps its reviewable sheets. Synthetic data only."""
from io import BytesIO

import pytest
from openpyxl import Workbook
from openpyxl.styles import Font

from app import monthly_report_sources as sources


def _workbook(big_rows=0, styled_to=0):
    book = Workbook()
    summary = book.active
    summary.title = "Focus view"
    summary.append(("Asset", "Status"))
    summary.append(("Synthetic pump 1", "Repair planned"))
    if styled_to:
        summary.cell(row=styled_to, column=1).font = Font(bold=True)  # formatting only
    if big_rows:
        big = book.create_sheet("Inventory")
        big.append(("Tag", "Location"))
        for number in range(big_rows):
            big.append((f"T-{number}", "Synthetic building"))
    raw = BytesIO()
    book.save(raw)
    return raw.getvalue()


@pytest.fixture
def small_budget(monkeypatch):
    monkeypatch.setattr(sources, "MAX_TABLE_ROWS", 50)


def test_oversized_sheet_is_named_and_the_rest_are_read(small_budget):
    skipped = []
    token = sources._OVERSIZED_SHEETS.set(skipped)
    try:
        tables = sources._spreadsheet(_workbook(big_rows=60), ".xlsx")
    finally:
        sources._OVERSIZED_SHEETS.reset(token)
    assert [table.name for table in tables] == ["Focus view"]
    assert skipped == ["Inventory"]


def test_formatting_past_the_data_does_not_count(small_budget):
    tables = sources._spreadsheet(_workbook(styled_to=500), ".xlsx")
    assert [table.name for table in tables] == ["Focus view"]
    assert tables[0].rows == (("Synthetic pump 1", "Repair planned"),)


def test_a_workbook_with_only_an_oversized_sheet_is_still_refused(small_budget):
    book = Workbook()
    sheet = book.active
    sheet.append(("Tag",))
    for number in range(60):
        sheet.append((f"T-{number}",))
    raw = BytesIO()
    book.save(raw)
    with pytest.raises(ValueError, match="review budget"):
        sources._spreadsheet(raw.getvalue(), ".xlsx")


def test_upload_tells_the_writer_which_sheet_was_not_read(small_budget, tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import synthetic_profiles
    content, _ = sources.ingest(synthetic_profiles()[0], "tracker.xlsx", _workbook(big_rows=60))
    assert [table.name for table in content.tables] == ["Focus view"]
    assert any("Inventory" in notice and "not read" in notice for notice in content.source.notices)
