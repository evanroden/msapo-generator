"""Dedicated formatted XLSX first-fill, correction and durable output (Refs #286)."""
from dataclasses import replace
from datetime import date
from hashlib import sha256
from io import BytesIO

from docx import Document
from openpyxl import Workbook
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity, monthly_report_capacity_ui as ui
from app import monthly_report_library as library
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import default_sections
from test_monthly_capacity_one_pass_card import _complete_export_draft
from test_monthly_report_capacity import draft, profile
from test_monthly_report_capacity_scope_task import TASK_APP


def test_formatted_xlsx_first_fill_edit_snapshot_and_word_preserve_cells(profile, monkeypatch):
    book = Workbook()
    sheet = book.active
    sheet.title = "Capacity"
    columns = ("Facility", "Service", "Required capacity", "Available capacity",
               "Utilization", "Last tested")
    sheet.append(columns)
    sheet.append(["NH", "Chilled water", 1200, 0, 0.75, date(2026, 9, 17)])
    for cell, fmt in (("C2", '#,##0 "tons"'), ("D2", '#,##0 "tons"'),
                      ("E2", "0%"), ("F2", "mmmm d, yyyy")):
        sheet[cell].number_format = fmt
    upload = BytesIO()
    book.save(upload)
    upload.seek(0)
    upload.name = "synthetic-formatted-capacity.xlsx"
    raw = upload.getvalue()
    expected = ("NH", "Chilled water", "1,200 tons", "0 tons", "75%", "2026-09-17")

    native = ui.st.file_uploader
    def selected(label, *args, **kwargs):
        result = native(label, *args, **kwargs)
        return upload if label == "Thermal capacity file" else result

    monkeypatch.setattr(ui.st, "file_uploader", selected)
    app = AppTest.from_string(TASK_APP)
    app.session_state["test_draft"] = draft(profile)
    app.run()
    assert not app.exception
    state = capacity.load_capacity(profile.contract)
    assert state.revision == 1
    table, = state.tables
    assert table.title == "Capacity"
    assert table.columns == columns
    assert table.rows == (expected,)
    assert table.site_keys == ("north",)
    assert table.source_sha256 == sha256(raw).hexdigest()
    original = capacity._root(profile.contract) / "sources" / (table.source_sha256 + ".xlsx")
    assert original.read_bytes() == raw

    grid, = [w for w in app.dataframe if w.key.startswith("test_edit_thermal_capacity_")]
    # A named worksheet is retained as an explicit report column, while the
    # standing table above keeps the original native spreadsheet schema.
    report_columns = ("Source table", *columns)
    report_expected = ("Capacity", *expected)
    assert tuple(grid.value.columns) == report_columns
    assert tuple(grid.value.iloc[0]) == report_expected
    block, = app.session_state["test_draft"].blocks
    report_table, = block.extra_tables
    assert report_table.columns == report_columns
    assert report_table.rows == (report_expected,)

    # A report-only correction must not overwrite the reusable original.
    app.session_state[grid.key] = {
        "edited_rows": {0: {"Available capacity": "NR"}},
        "added_rows": [], "deleted_rows": [],
    }
    app.run()
    assert not app.exception
    current = app.session_state["test_draft"]
    corrected = (*expected[:3], "NR", *expected[4:])
    corrected_report_row = ("Capacity", *corrected)
    report_table, = current.blocks[0].extra_tables
    assert report_table.columns == report_columns
    assert report_table.rows == (corrected_report_row,)
    assert capacity.load_capacity(profile.contract) == state
    assert original.read_bytes() == raw

    current = _complete_export_draft(replace(current, sections=default_sections()))
    library.save_snapshot(current, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, current.period).draft
    assert reopened.blocks == current.blocks
    word = assemble_docx(reopened, acknowledged_fingerprint=reopened.fingerprint)
    document = Document(BytesIO(word))
    matching = [[tuple(cell.text for cell in row.cells) for row in t.rows]
                for t in document.tables
                if tuple(cell.text for cell in t.rows[0].cells) == report_columns]
    assert matching == [[report_columns, corrected_report_row]]
    assert capacity.load_capacity(profile.contract) == state
    assert original.read_bytes() == raw
