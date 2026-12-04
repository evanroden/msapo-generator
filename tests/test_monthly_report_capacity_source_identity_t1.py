"""Synthetic source-table scope regressions for the T1 reference import."""
from collections import Counter
from dataclasses import replace

from docx import Document
import pytest

from app import monthly_report_capacity as capacity
from app.monthly_report_import import ImportMapping, imported_draft, inspect_docx, map_items
from app.monthly_report_model import ReportPeriod, ReportTable
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH, build_reference_report
from tests.test_monthly_report_reference_import_t1 import _save, _start_reference, profile


def test_second_plant_with_same_site_and_schema_is_not_mistaken_for_approved_first(
        monkeypatch, tmp_path):
    """Two plant headings identify distinct tables from the same exact DOCX."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "synthetic-two-plants.docx")
    document = Document(source)
    first = next(table for table in document.tables
                 if table.cell(0, 0).text == "Facility"
                 and table.cell(0, 1).text == "Service")
    heading_a = document.add_paragraph("Synthetic Steam Plant A")
    first._tbl.addprevious(heading_a._p)
    heading_b = document.add_paragraph("Synthetic Steam Plant B")
    first._tbl.addnext(heading_b._p)
    second = document.add_table(rows=3, cols=5)
    for row, values in zip(second.rows, (
        ("Facility", "Service", "Required capacity", "Available capacity", "Units"),
        (NORTH, "Steam", "220", "250", "klb/hr"),
        (SOUTH, "Steam", "185", "210", "klb/hr"),
    )):
        for cell, value in zip(row.cells, values):
            cell.text = value
    heading_b._p.addnext(second._tbl)
    document.save(source)

    inspected = capacity.inspect_capacity(profile(), source.name, source.read_bytes())
    plants = [table for table in inspected.tables if "Synthetic Steam Plant" in table.title]
    assert len(plants) == 2
    first_plant = next(table for table in plants if "Plant A" in table.title)
    approved = capacity.save_capacity(
        profile(), (first_plant,), expected_revision=0, actor="Synthetic Operator",
        reviewed_fingerprint=capacity.review_fingerprint((first_plant,)),
    )
    assert approved.revision == 1

    _save(_start_reference(monkeypatch, tmp_path, source))
    shared = capacity.load_capacity(CONTRACT)
    assert shared is not None
    steam = [table for table in shared.tables if any("Steam" in row for row in table.rows)]
    assert len(steam) == 2
    assert any("Plant A" in table.title for table in steam)
    assert any("Plant B" in table.title for table in steam)
    assert Counter(row[2] for table in steam for row in table.rows) == Counter({
        "120": 1, "85": 1, "220": 1, "185": 1,
    })


def test_reference_promotion_requires_an_actual_table_in_the_verified_source(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "synthetic-reference.docx")
    inspection = inspect_docx(source)
    table = next(item for item in inspection.items
                 if item.kind == "table" and item.section == "scorecards")
    text = next(item for item in inspection.items if item.kind == "text")
    mapped = map_items(source, inspection, (ImportMapping(table.id, "thermal_capacity"),))
    draft = imported_draft(profile(), ReportPeriod(2026, 9), "Synthetic Operator", mapped)
    forged = f"docx:{inspection.sha256}:{text.id}"
    altered = replace(draft, blocks=tuple(
        replace(block, references=(forged,), extra_tables=(ReportTable(
            table.rows[0], table.rows[1:], forged),))
        if block.key == "thermal_capacity" else block for block in draft.blocks))
    with pytest.raises(ValueError, match="verified native source table"):
        capacity.persist_reference_capacity(
            altered, source_path=source, source_sha=inspection.sha256,
            source_filename=source.name, expected_revision=0)
    assert capacity.load_capacity(CONTRACT) is None


def test_duplicate_source_table_identity_cannot_be_assigned_a_guessed_scope(tmp_path):
    source = build_reference_report(tmp_path / "synthetic-reference.docx")
    inspection = inspect_docx(source)
    table = next(item for item in inspection.items
                 if item.kind == "table" and item.section == "scorecards")
    ambiguous = replace(inspection, items=(table, table))
    with pytest.raises(ValueError, match="table identity"):
        capacity.native_table_scopes(ambiguous)
