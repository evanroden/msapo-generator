"""B01: combined synthetic native Starting-to-final journey; no served data."""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
import pymupdf

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_model import (
    OrgChartNode, ReportPeriod, ResolvedBlock, included_sections,
)
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_start_import import report_file, save_start, start_app


# Independent expectations, not headings or values inferred from the output.
HEADINGS = (
    ("organization", "1 Organizational Chart"),
    ("activity", "2 Monthly Activity Summary"),
    ("scorecards", "3 Monthly Scorecards"),
    ("mbcx", "4 MBCx Reports"),
    ("maintenance", "5 Maintenance Schedule / In-House Maintenance"),
    ("subcontractors", "6 Sub-Contractor Status"),
    ("water", "7 Water Treatment Reports"),
    ("issues", "8 Equipment Performance Issues"),
    ("capital", "9 Priority Capital Renewal List"),
    ("accounts_receivable", "10 Accounts Receivable"),
    ("proposals", "11 Pending & Declined Proposals"),
    ("training", "12 Training Summary"),
    ("rfi", "Appendix G RFI Matrix"),
)
SITE = "Demonstration North Facility"
OLD_ACTIVITY = "September 2026 synthetic initial pump observation."
REVIEWED_ACTIVITY = "September 2026 synthetic revised pump observation."
TEXT = {
    "activity_summary": ("activity", REVIEWED_ACTIVITY),
    "utility_analysis": ("scorecards", "Synthetic utility trend reviewed."),
    "mbcx_status": ("mbcx", "Synthetic controls trend remains under observation."),
    "water_monthly_update": ("water", "Synthetic water sample review pending."),
    "equipment_issues": ("issues", "Synthetic bearing vibration remains under observation."),
    "training_summary": ("training", "Synthetic safety orientation reviewed."),
}
# Each table has a distinct visible cell canary, no prices or private data.
TABLES = {
    "scorecards": ("thermal_capacity", ("Facility", "Service", "Capacity", "Units"),
                   (SITE, "Synthetic cooling loop", "42", "tons"), "Synthetic cooling loop"),
    "maintenance": ("service_calls", ("WO #", "Finish Date", "Area", "Task Code-Description", "Tag #"),
                    ("SYNWOALPHA", "2026-09-05", "Plant", "Synthetic filter inspection", "SYNFILTER"), "SYNWOALPHA"),
    "subcontractors": ("subcontractor_matrix", ("Facility", "Discipline", "Vendor", "Contact", "Phone", "MSA"),
                      (SITE, "Mechanical", "Synthetic Vendor Alpha", "", "", "Active"), "Synthetic Vendor Alpha"),
    "capital": ("capital_renewal", ("Facility", "Priority", "Recommendation"),
                (SITE, "High", "Synthetic fan replacement"), "Synthetic fan replacement"),
    "accounts_receivable": ("accounts_receivable", ("Facility", "Item", "Status"),
                            (SITE, "SYNINVOICEALPHA", "Open"), "SYNINVOICEALPHA"),
    "proposals": ("proposals", ("Facility", "Vendor", "Scope", "Status"),
                  (SITE, "Synthetic Vendor Beta", "Synthetic damper proposal", "Declined"), "Synthetic damper proposal"),
    "rfi": ("rfi_matrix", ("Facility", "Requested item", "Status"),
            (SITE, "Synthetic drawing request", "Pending"), "Synthetic drawing request"),
}


def _block(draft, key):
    return next(b for b in draft.blocks if b.key == key)


def _edit(draft, key, **values):
    block = next((b for b in draft.blocks if b.key == key), ResolvedBlock(key, "This month"))
    edited = replace(block, **values)
    if any(b.key == key for b in draft.blocks):
        blocks = tuple(edited if b.key == key else b for b in draft.blocks)
    else:
        blocks = (*draft.blocks, edited)
    return replace(draft, blocks=blocks)


def _body_regions(word):
    """Read text and editable tables in physical XML order, not separate lists."""
    by_heading = {heading: key for key, heading in HEADINGS}
    regions = {}
    active = None
    order = []
    for element in word.element.body:
        value = " ".join(node.text or "" for node in element.iter(qn("w:t")))
        value = " ".join(value.split())
        if element.tag == qn("w:p") and value in by_heading:
            active = by_heading[value]
            assert active not in regions, value
            regions[active] = []
            order.append(active)
        elif active is not None:
            regions[active].append(value)
    assert order == [key for key, _ in HEADINGS]
    return {key: " ".join(values) for key, values in regions.items()}


@requires_libreoffice
def test_native_all_sections_start_edit_clear_reopen_word_pdf(monkeypatch, tmp_path):
    path = report_file(tmp_path, activity=(OLD_ACTIVITY,), contact=True)
    source = Document(path)
    for key, heading in HEADINGS[2:]:
        source.add_heading(heading, level=1)
        if key in TABLES:
            _, columns, row, _ = TABLES[key]
            table = source.add_table(rows=2, cols=len(columns))
            for target, values in zip(table.rows, (columns, row)):
                for cell, value in zip(target.cells, values):
                    cell.text = value
    for paragraph in source.paragraphs:
        if paragraph.style.name == "Heading 1":
            paragraph.paragraph_format.page_break_before = True
    source.save(path)
    original = path.read_bytes()

    # Ordinary Starting UI/import with synthetic upload injection, then real
    # durable snapshots and the ordinary final renderer (no mocked converter).
    imported = save_start(start_app(monkeypatch, tmp_path, path))
    assert imported.period == ReportPeriod(2026, 9)
    assert imported.profile.facilities[0].title == SITE
    # Monthly work starts fresh at import: monthly tables and activity
    # prose populate nothing. The operator enters them in the monthly
    # editors, modeled here before the journey continues.
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_model import ReportTable
    inspection = inspect_docx(path)
    monthly_tables = {"service_calls", "accounts_receivable", "proposals"}
    assert not any(b.key == "activity_summary" and b.text for b in imported.blocks)
    for section_key, (block_key, columns, row, _) in TABLES.items():
        if block_key in monthly_tables:
            # Accounts Receivable and Proposals now carry from the starting report.
            if block_key == "service_calls":
                assert not any(b.key == block_key and b.extra_tables for b in imported.blocks), block_key
            item = next(i for i in inspection.items if i.kind == "table" and i.section == section_key)
            imported = _edit(imported, block_key, extra_tables=(ReportTable(
                columns, (row,), reference=f"docx:{inspection.sha256}:{item.id}"),))
    imported = _edit(imported, "activity_summary", text=OLD_ACTIVITY)
    heading_keys = {key for key, _ in HEADINGS}
    imported = replace(imported, sections=tuple(
        replace(s, included=True) if s.key in heading_keys else s for s in imported.sections))
    assert [s.key for s in included_sections(imported.sections)] == [
        key for key, _ in HEADINGS]
    assert [s.number for s in included_sections(imported.sections)] == [
        *map(str, range(1, 13)), "G"]
    assert _block(imported, "activity_summary").text == OLD_ACTIVITY
    contacts = _block(imported, "contact_matrix")
    assert contacts.extra_tables[0].rows == (("Site lead", "Synthetic Contact"),)
    for _, (block_key, columns, row, _) in TABLES.items():
        block = _block(imported, block_key)
        assert any(table.columns == columns and row in table.rows
                   for table in block.extra_tables), block_key

    identity = (imported.profile.contract, imported.profile.key, imported.period)
    first = library.save_snapshot(imported, expected_revision=0, entered_editor="Synthetic reviewer")
    cleared = _edit(first.draft, "activity_summary", text="")
    second = library.save_snapshot(cleared, expected_revision=1, entered_editor="Synthetic reviewer")
    assert second.revision == 2
    assert library.load_snapshot(*identity) == second
    assert _block(second.draft, "activity_summary").text == ""
    assert library.load_snapshot_version(*identity, 1).draft == first.draft

    ready = second.draft
    for key, (_, value) in TEXT.items():
        ready = _edit(ready, key, text=value)
    from app.monthly_report_model import ReportTable
    ready = _edit(ready, "equipment_issues", extra_tables=(ReportTable(
        ("Equipment", "Issue"), (("Synthetic pump", "Bearing vibration reviewed"),)),))
    ready = _edit(ready, "org_chart", org_nodes=(
        OrgChartNode("lead", "Synthetic Lead", "Lead"),))
    # A status-only AR row must not authorize a monetary Activity correction.
    rejected = _edit(ready, "activity_summary", text="Synthetic invoice cost $98765.43.")
    assert any(c.blocking and c.code == "pricing" for c in preflight(rejected))
    blocking = [c for c in preflight(ready) if c.blocking]
    assert not blocking, blocking
    third = library.save_snapshot(ready, expected_revision=2, entered_editor="Synthetic reviewer")
    reopened = library.load_snapshot(*identity)
    assert reopened == third and third.revision == 3
    assert _block(reopened.draft, "contact_matrix") == contacts
    for _, (block_key, _, _, _) in TABLES.items():
        assert _block(reopened.draft, block_key) == _block(imported, block_key)
    assert library.load_snapshot_version(*identity, 2).draft == second.draft
    package = generate_report(reopened.draft, acknowledged_fingerprint=reopened.draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error

    expected = {"organization": "Synthetic Contact"}
    expected.update({section: value for section, value in TEXT.values()})
    expected.update({section: values[-1] for section, values in TABLES.items()
                     if section not in expected})
    assert set(expected) == {key for key, _ in HEADINGS}
    word = Document(BytesIO(package.docx))
    regions = _body_regions(word)
    for section, value in expected.items():
        assert regions[section].count(value) == 1, (section, regions[section])
        assert all(value not in text for key, text in regions.items() if key != section)
    for _, (_, columns, row, _) in TABLES.items():
        assert any(tuple(cell.text for cell in table.rows[0].cells) == columns
                   and any(tuple(cell.text for cell in r.cells) == row for r in table.rows[1:])
                   for table in word.tables), row
    assert OLD_ACTIVITY not in " ".join(regions.values())
    assert "98765.43" not in " ".join(regions.values())

    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        pages = [" ".join(page.get_text().split()) for page in pdf]
        starts = []
        for _, heading in HEADINGS:
            hits = [i for i, text in enumerate(pages) if heading in text]
            assert len(hits) == 1, (heading, hits)
            starts.append(hits[0])
        assert starts == sorted(set(starts))
        for i, (section, _) in enumerate(HEADINGS):
            region = " ".join(pages[starts[i]:starts[i + 1] if i + 1 < len(starts) else len(pages)])
            value = expected[section]
            # PDF extraction may split a wrapped cell canary with a space;
            # compare space-insensitively while keeping the exactly-once
            # occurrence requirement.
            assert value.replace(" ", "") in region.replace(" ", ""), (section, region)
            assert sum(text.replace(" ", "").count(value.replace(" ", "")) for text in pages) == 1
        for _, (_, _, _, value) in TABLES.items():
            assert sum(text.replace(" ", "").count(value.replace(" ", "")) for text in pages) == 1, value
        assert all(OLD_ACTIVITY not in text and "98765.43" not in text for text in pages)
        # The source uses ordinary US Letter portrait pages throughout.
        assert all(abs(page.rect.width - 612) < 1 and abs(page.rect.height - 792) < 1
                   for page in pdf)
    assert library.imported_original(*identity[:2]).read_bytes() == original
    assert path.read_bytes() == original
