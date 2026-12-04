"""Synthetic diagnostic: single-site Starting Report capacity emphasis."""
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

from docx import Document
from docx.shared import Inches
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_directory as directory
from app import monthly_report_library as library
from app import monthly_report_section_ui as section_ui
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import EmphasizedTable, Facility, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock
from app.monthly_report_native_layout import NativeLayoutError, _emphasize_preserved_capacity
from app.monthly_report_setup import new_month_draft
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH, build_reference_report
from tests.test_monthly_report_reference_import_t1 import _output_ready_next_month


@pytest.mark.parametrize("with_invoice", [False, True])
def test_single_site_starting_report_emphasizes_own_capacity(monkeypatch, tmp_path, with_invoice):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    directory.save_directory(
        CONTRACT,
        (directory.DirectorySite("cedar-north", NORTH), directory.DirectorySite("cedar-south", SOUTH)),
        expected_revision=0, actor="Synthetic Operator", confirmed=True)
    source = build_reference_report(tmp_path / "reference.docx")
    document = Document(source)
    next(p for p in document.paragraphs if p.text.startswith("Sites:")).text = "Sites: " + NORTH
    if with_invoice:
        for table in document.tables:
            if tuple(cell.text for cell in table.rows[0].cells) == (
                    "Facility", "Service", "Required capacity", "Available capacity", "Units"):
                table.add_column(Inches(1))
                table.cell(0, 5).text = "Vendor invoice total"
                table.cell(1, 5).text = "$123.45"
                table.cell(2, 5).text = "$678.90"
    document.save(source)

    def uploaded():
        value = BytesIO(source.read_bytes())
        value.name, value.size = source.name, source.stat().st_size
        return value

    real = section_ui.st.file_uploader
    monkeypatch.setattr(section_ui.st, "file_uploader", lambda label, *args, **kwargs:
                        uploaded() if label == "Starting report" else real(label, *args, **kwargs))
    app = AppTest.from_string('''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_ui import _field
from scripts.qa_reference_report_fixture import CONTRACT, NORTH
profile = ReportProfile(CONTRACT, "cedar-north-report", NORTH, (Facility("cedar-north", NORTH),))
render_section_setup(CONTRACT, ReportPeriod(2026, 9), "Synthetic Operator", _field, identity=profile)
''', default_timeout=45).run()
    assert not app.exception
    assert not app.error, [error.value for error in app.error]
    next(button for button in app.button if button.label == "Continue to this month’s updates").click().run()
    assert not app.exception
    assert not app.error, [error.value for error in app.error]
    draft = library.load_imported_draft(CONTRACT, "cedar-north-report")
    block = next(item for item in draft.blocks if item.key == "thermal_capacity")
    assert len(block.extra_tables) == 2
    for table in block.extra_tables:
        assert isinstance(table, EmphasizedTable)
        assert table.bold_rows == ((0, table.rows[0]),)

    october = new_month_draft(draft, ReportPeriod(2026, 10))
    snapshot = library.save_snapshot(october, expected_revision=0)
    reopened = library.load_snapshot(CONTRACT, "cedar-north-report", october.period)
    assert reopened == snapshot
    renderable = _output_ready_next_month(reopened.draft)
    output = assemble_docx(
        renderable, acknowledged_fingerprint=renderable.fingerprint,
        asset_loader=lambda ref: library.read_asset(CONTRACT, "cedar-north-report", ref))
    generated = Document(BytesIO(output))
    all_cells = "\n".join(cell.text for table in generated.tables for row in table.rows for cell in row.cells)
    assert "$123.45" not in all_cells and "$678.90" not in all_cells
    assert "Vendor invoice total" not in all_cells
    capacity_tables = [table for table in generated.tables
                       if table.rows and tuple(cell.text for cell in table.rows[0].cells[:5])
                       == ("Facility", "Service", "Required capacity", "Available capacity", "Units")]
    assert len(capacity_tables) == 2
    for table in capacity_tables:
        rows = {row.cells[0].text: row for row in table.rows[1:]}
        assert set(rows) == {NORTH, SOUTH}
        for site, expected in ((NORTH, True), (SOUTH, False)):
            runs = [run for cell in rows[site].cells[:5] for paragraph in cell.paragraphs for run in paragraph.runs]
            assert runs and all(run.bold is expected for run in runs)


def test_only_unambiguous_selected_sites_get_reference_emphasis(monkeypatch):
    profile = ReportProfile(CONTRACT, "north", NORTH, (Facility("north", NORTH),))
    facilities = (Facility("north", NORTH, ("Shared",)), Facility("south", SOUTH, ("Shared",)))
    monkeypatch.setattr(capacity, "contract_facilities", lambda _profile: facilities)
    monkeypatch.setattr(capacity, "selected_site_keys", lambda _profile: {"north"})
    reference = "docx:" + "a" * 64 + ":item-1"
    table = ReportTable(("Facility", "Service", "Available capacity"),
                        ((NORTH, "Steam", "100"), ("Shared", "Steam", "200"),
                         (SOUTH, "Steam", "300")), reference)
    block = ResolvedBlock("thermal_capacity", "Last month", extra_tables=(table,), references=(reference,))

    result = capacity.emphasize_imported_reference(profile, block, source_sha="a" * 64)
    emphasized, = result.extra_tables
    assert emphasized.rows == table.rows and emphasized.reference == reference
    assert result.references == block.references
    assert emphasized.bold_rows == ((0, table.rows[0]),)
    changed = replace(emphasized, rows=((NORTH, "Steam", "101"), *table.rows[1:]))
    assert changed.bold_rows == ()

    utility = ReportTable(("Facility", "Month", "Electricity consumption (kWh)"),
                          ((NORTH, "September", "7"),), reference)
    utility_block = replace(block, extra_tables=(utility,))
    assert capacity.emphasize_imported_reference(profile, utility_block, source_sha="a" * 64) == utility_block
    assert capacity.emphasize_imported_reference(profile, block, source_sha="b" * 64) == block


def test_merged_native_capacity_row_is_refused_without_mutating_geometry():
    document = Document()
    source = document.add_table(rows=3, cols=2)
    for row, values in zip(source.rows, (("Facility", "Service"), ("North", "Steam"), ("South", "Steam"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    source.cell(1, 0).merge(source.cell(1, 1))
    before = source._tbl.xml
    item = SimpleNamespace(rows=(("Facility", "Service"), ("North", "Steam"), ("South", "Steam")),
                           table_header_row=0, table_row_roles=("header", "data", "data"))
    table = EmphasizedTable(("Facility", "Service"), (("North", "Steam"), ("South", "Steam")),
                            bold_rows=((0, ("North", "Steam")),))
    with pytest.raises(NativeLayoutError, match="cannot safely show"):
        _emphasize_preserved_capacity(source._tbl, item, table)
    assert source._tbl.xml == before
