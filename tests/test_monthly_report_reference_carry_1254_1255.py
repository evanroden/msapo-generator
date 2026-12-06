"""#1254/#1255: reference uploads carry Section 9 capital + workflow diagrams.

A reference report's capital items table and covered-asset (end-of-life)
table are identified on upload: items persist to the contract capital
master with site scope, the covered-asset table populates its standing
block, and a fresh report starts from the approved master. Appendix
outage workflow diagrams are identified by their captions and retained
under the contract workflow standards; unreviewed pictures stay
unpublished until reviewed.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from PIL import Image
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_capital_master import load_capital_master, select_capital
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_workflow_standards import apply_defaults as apply_workflow_defaults, load_standards
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH, build_reference_report


PERIOD = ReportPeriod(2026, 9)
NEXT = ReportPeriod(2026, 10)


def profile():
    return ReportProfile(
        CONTRACT, "cedar-valley-monthly-report", "Cedar Valley Monthly Report",
        (Facility("cedar-north", NORTH), Facility("cedar-south", SOUTH)),
        scope_type="multi_site",
    )


def _uploaded(path):
    upload = BytesIO(path.read_bytes())
    upload.name = path.name
    upload.size = len(upload.getvalue())
    return upload


def _start_reference(monkeypatch, tmp_path, source):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    from app import monthly_report_section_ui as section_ui
    real = section_ui.st.file_uploader

    def picker(label, *args, **kwargs):
        return _uploaded(source) if label == "Starting report" else real(label, *args, **kwargs)

    monkeypatch.setattr(section_ui.st, "file_uploader", picker)
    app = AppTest.from_string(
        '''\nfrom app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_ui import _field
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH

profile = ReportProfile(
    CONTRACT, "cedar-valley-monthly-report", "Cedar Valley Monthly Report",
    (Facility("cedar-north", NORTH), Facility("cedar-south", SOUTH)),
    scope_type="multi_site",
)
render_section_setup(profile.contract, ReportPeriod(2026, 9), "Synthetic Operator", _field,
                     identity=profile)
''',
        default_timeout=45,
    ).run()
    assert not app.exception
    assert not app.error
    return app


def _save(app):
    next(button for button in app.button
         if button.label == "Continue to this month’s updates").click().run()
    assert not app.exception
    assert not app.error
    return library.load_imported_draft(profile().contract, profile().key)


def _block(draft, key):
    return next(block for block in draft.blocks if block.key == key)


def _insert_covered_asset_table(document):
    proposals = next(paragraph for paragraph in document.paragraphs
                     if paragraph.text == "10 Pending & Declined Proposals")
    note = document.add_paragraph("ESA Exhibit D covered assets")
    proposals._p.addprevious(note._p)
    table = document.add_table(rows=3, cols=3)
    for row, values in zip(table.rows, (
        ("Facility", "Asset", "Expected replacement timing"),
        (NORTH, "CSV-101", "2027"),
        (SOUTH, "CSC-202", "2026"),
    )):
        for cell, value in zip(row.cells, values):
            cell.text = value
    proposals._p.addprevious(table._tbl)


def _png(color):
    buffer = BytesIO()
    Image.new("RGB", (400, 300), color).save(buffer, "PNG")
    return buffer.getvalue()


def _append_workflow_appendix(document):
    # The real report carries its outage diagrams only in appendix
    # material; move the fixture's organization-section diagrams there.
    for paragraph in list(document.paragraphs):
        if paragraph.text.startswith(("Business-hours outage procedure",
                                      "After-hours outage procedure")):
            paragraph._element.getparent().remove(paragraph._element)
    document.add_heading("Appendix A - CMMS Access, Workflows, and Procedures", level=1)
    document.add_paragraph("Business hours outage workflow diagram")
    document.add_picture(BytesIO(_png("red")))
    document.add_paragraph("After hours outage workflow diagram")
    document.add_picture(BytesIO(_png("blue")))


def test_reference_covered_asset_table_carries_and_capital_persists(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    document = Document(source)
    _insert_covered_asset_table(document)
    document.save(source)

    imported = _save(_start_reference(monkeypatch, tmp_path, source))

    end_of_life = _block(imported, "end_of_life")
    covered = {(row[0], row[1]) for table in end_of_life.extra_tables for row in table.rows}
    covered |= {(row[0], row[1]) for row in end_of_life.rows}
    assert covered == {(NORTH, "CSV-101"), (SOUTH, "CSC-202")}
    master = load_capital_master(CONTRACT)
    assert master.revision == 1
    assert {item.recommendation for item in master.items} == {
        "Renew synthetic steam valve", "Plan synthetic chiller controls renewal",
    }
    north = ReportProfile(CONTRACT, "north-only", "North", (Facility("cedar-north", NORTH),))
    assert [item.item.recommendation for item in select_capital(north, master, NEXT).occurrences] == [
        "Renew synthetic steam valve",
    ]


def test_fresh_report_starts_from_approved_capital_master(monkeypatch, tmp_path):
    from app.monthly_report_capital_master import apply_capital_defaults
    from app.monthly_report_model import ResolvedBlock, default_sections, ReportDraft

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    _save(_start_reference(monkeypatch, tmp_path, source))
    master = load_capital_master(CONTRACT)
    assert master.revision == 1

    fresh = ReportDraft(profile(), NEXT, "Synthetic Operator", default_sections(),
                        (ResolvedBlock("capital_renewal", "This month"),))
    filled = apply_capital_defaults(fresh)
    block = _block(filled, "capital_renewal")
    assert {(row[0], row[2]) for row in block.rows} == {
        (NORTH, "Renew synthetic steam valve"),
        (SOUTH, "Plan synthetic chiller controls renewal"),
    }
    # A populated or omitted block is the report's own choice: never replaced.
    populated = replace(fresh, blocks=(replace(block, rows=(("X", "Y", "Z"),)),))
    assert apply_capital_defaults(populated).blocks[0].rows == (("X", "Y", "Z"),)
    omitted = replace(fresh, blocks=(ResolvedBlock("capital_renewal", "Omit"),))
    assert apply_capital_defaults(omitted).blocks[0].source == "Omit"
    # Another contract sees nothing.
    foreign = replace(fresh, profile=ReportProfile("Other contract", "x", "X", (Facility("cedar-north", NORTH),)))
    assert apply_capital_defaults(foreign).blocks[0].rows == ()


def test_appendix_workflow_diagrams_identified_and_retained(monkeypatch, tmp_path):
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    document = Document(source)
    _append_workflow_appendix(document)
    document.save(source)

    imported = _save(_start_reference(monkeypatch, tmp_path, source))

    business = _block(imported, "business_hours_workflow")
    after = _block(imported, "after_hours_workflow")
    assert len(business.asset_hashes) == 1
    assert len(after.asset_hashes) == 1
    # Imported pictures await the editor's asset review; unreviewed
    # diagrams are identified in the report but never published.
    from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
    from app.monthly_report_workflow_standards import publish_reviewed_workflows
    assert pending_asset_indexes(business) and pending_asset_indexes(after)
    assert load_standards(CONTRACT).revision == 0
    # The operator reviews both diagrams in the editor and saves: the
    # reviewed diagrams are retained as this contract's standards.
    reviewed = replace(imported, blocks=tuple(
        approve_all_assets(block) if block.key in (
            "business_hours_workflow", "after_hours_workflow") else block
        for block in imported.blocks))
    assets = {ref: library.read_asset(CONTRACT, profile().key, ref)
              for block in reviewed.blocks for ref in block.asset_hashes}
    assert publish_reviewed_workflows(reviewed, assets) == (
        "business_hours_workflow", "after_hours_workflow")
    standards = load_standards(CONTRACT)
    assert {item.key for item in standards.workflows} == {
        "business_hours_workflow", "after_hours_workflow",
    }
    assert load_standards("Unrelated contract").revision == 0
    # A fresh report for this contract starts from the retained standards.
    from app.monthly_report_model import ResolvedBlock, default_sections, ReportDraft
    fresh = ReportDraft(profile(), NEXT, "Synthetic Operator", default_sections(), (
        ResolvedBlock("business_hours_workflow", "This month"),
        ResolvedBlock("after_hours_workflow", "This month"),
    ))
    assets = {}
    filled = apply_workflow_defaults(fresh, assets)
    assert _block(filled, "business_hours_workflow").asset_hashes == business.asset_hashes
    assert _block(filled, "after_hours_workflow").asset_hashes == after.asset_hashes


def test_priced_capital_table_never_enters_master(monkeypatch, tmp_path):
    """Financial-field rejection still applies beside a covered-asset table."""
    from app.monthly_report_capital_ui import persist_reference_capital
    from app.monthly_report_import import ImportMapping, imported_draft, inspect_docx, map_items

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    document = Document()
    document.add_heading("9 Priority Capital Renewal List", level=1)
    table = document.add_table(rows=2, cols=4)
    for row, values in zip(table.rows, (
        ("Facility", "Priority", "Recommendation", "Estimated cost"),
        (NORTH, "High", "Renew synthetic steam valve", "$12,500"),
    )):
        for cell, value in zip(row.cells, values):
            cell.text = value
    source = tmp_path / "priced.docx"
    document.save(source)
    inspected = inspect_docx(source)
    source_table = next(item for item in inspected.items if item.kind == "table")
    mapped = map_items(source, inspected, (ImportMapping(source_table.id, "capital_renewal"),))
    draft = imported_draft(profile(), PERIOD, "Synthetic Operator", mapped)
    with pytest.raises(ValueError):
        persist_reference_capital(draft, source_sha=inspected.sha256, expected_revision=0)
    assert load_capital_master(CONTRACT).revision == 0


def test_unreviewed_workflow_picture_is_not_published(monkeypatch, tmp_path):
    """Review state is preserved: pending pictures never enter the standards."""
    from app.monthly_report_asset_review import pending_asset_indexes
    from app.monthly_report_model import ResolvedBlock, default_sections, ReportDraft
    from app.monthly_report_workflow_standards import persist_reference_workflows

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    raw = _png("red")
    from hashlib import sha256
    ref = sha256(raw).hexdigest() + ".png"
    digest = "a" * 64
    block = ResolvedBlock(
        "business_hours_workflow", "Last month", asset_hashes=(ref,),
        references=(f"docx:{digest}:item-0001",),
        asset_provenance=((ref, (f"docx:{digest}:item-0001",)),))
    assert pending_asset_indexes(block)  # not yet reviewed
    draft = ReportDraft(profile(), PERIOD, "Synthetic Operator", default_sections(), (block,))
    assert persist_reference_workflows(draft, {ref: raw}, source_sha=digest) == ()
    assert load_standards(CONTRACT).revision == 0
