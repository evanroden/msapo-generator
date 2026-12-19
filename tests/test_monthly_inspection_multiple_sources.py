"""Synthetic multi-sheet and multi-page inspection review through both outputs."""
from dataclasses import asdict, replace
from io import BytesIO
from shutil import which

from docx import Document
from openpyxl import Workbook
import pymupdf
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app import monthly_report_inspection_review as review
from app.monthly_report_inspection_measurements import extract, prepare
from app.monthly_report_model import ReportPeriod, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles
from test_monthly_inspection_measurements import HEADERS, pdf_table
from test_monthly_inspection_review import row_values


def test_two_pdf_tables_on_one_page_keep_distinct_original_coordinates(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((30, 30), "Inspection readings", fontsize=10)
        xs = (30, 100, 185, 270, 335, 380, 555)
        for top, equipment in ((55, "SYNTH-A"), (160, "SYNTH-B")):
            values = ("Demo North", equipment, "2026-11-12", "24", "Hz", "Inspected")
            for index, row in enumerate((HEADERS, values)):
                y = top + 25 * index
                for col, value in enumerate(row):
                    page.draw_rect(pymupdf.Rect(xs[col], y, xs[col + 1], y + 25))
                    page.insert_text((xs[col] + 3, y + 15), str(value), fontsize=7)
        raw = document.tobytes()
    content, _ = sources.ingest(profile, "synthetic-inspections.pdf", raw)
    found = extract(profile, period, content)
    assert not found.notices
    assert {(row.equipment, row.location) for row in found.rows} == {
        ("SYNTH-A", "Page 1, table 1, row 2"),
        ("SYNTH-B", "Page 1, table 2, row 2"),
    }
    assert all(not row.issues for row in found.rows)


def test_scope_analysis_is_shared_only_within_the_same_table_and_site(tmp_path, monkeypatch):
    from app import monthly_report_inspection_measurements as measurements

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[1], ReportPeriod(2026, 11)
    book = Workbook()
    first = book.active
    first.title = "Inspection A"
    second = book.create_sheet("Inspection B")
    for sheet in (first, second):
        sheet.append(HEADERS)
        for number, site in enumerate(("Demo North", "Demo North", "Demo South")):
            sheet.append((site, f"SYNTH-{number}", "2026-11-12", "24", "Hz", "Inspected"))
    buffer = BytesIO()
    book.save(buffer)
    content, _ = sources.ingest(profile, "synthetic-inspections.xlsx", buffer.getvalue())
    content = replace(content, source=replace(content.source, facility="", scope_review=""))
    calls = []
    actual = measurements._site_scope_issues

    def observed(profile, source, page, site):
        calls.append((page, site, source.facility))
        return actual(profile, source, page, site)

    monkeypatch.setattr(measurements, "_site_scope_issues", observed)
    first_pass = extract(profile, period, content)
    assert len(first_pass.rows) == 6 and all(not row.issues for row in first_pass.rows)
    assert {row.source_fingerprint for row in first_pass.rows} == {content.source.fingerprint}
    assert {(page, site) for page, site, _ in calls} == {
        (1, "north"), (1, "south"), (2, "north"), (2, "south")}
    assert len(calls) == 4

    # A later source correction starts a fresh analysis; it cannot reuse the
    # earlier table's approval for a now-contradictory site.
    corrected = replace(content, source=replace(content.source, facility="Demonstration North Facility"))
    second_pass = extract(profile, period, corrected)
    assert len(calls) == 8
    assert all(bool(row.issues) == (row.site == "south") for row in second_pass.rows)
    assert {row.source_fingerprint for row in second_pass.rows} == {corrected.source.fingerprint}
    assert corrected.source.fingerprint != content.source.fingerprint


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_multi_sheet_and_pdf_pages_require_one_choice_and_export_once(tmp_path, monkeypatch):
    from app.monthly_report_docx import generate_report

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    rows = (("Demo North", "SYNTH-A", "2026-11-12", "24", "Hz", "First inspection"),
            ("Demo North", "SYNTH-B", "2026-11-12", "25", "Hz", "Chosen inspection"))
    book = Workbook()
    first = book.active
    first.title = "Inspection A"
    second = book.create_sheet("Inspection B")
    for sheet, row in zip((first, second), rows):
        sheet.append(HEADERS)
        sheet.append(row)
    unrelated = book.create_sheet("Training")
    unrelated.append(HEADERS)
    unrelated.append(("Demo North", "NOT-AN-INSPECTION", "2026-11-12", "9", "Hz", "Ignore"))
    buffer = BytesIO()
    book.save(buffer)
    workbook, _ = sources.ingest(profile, "synthetic-inspections.xlsx", buffer.getvalue())

    pdf_rows = (rows[0], (*rows[1][:3], "99", rows[1][4], "Unchosen inspection"))
    with pymupdf.open() as assembled:
        for row in pdf_rows:
            with pymupdf.open(stream=pdf_table((row,)), filetype="pdf") as page:
                assembled.insert_pdf(page)
        pdf_bytes = assembled.tobytes()
    pdf, _ = sources.ingest(profile, "synthetic-inspections.pdf", pdf_bytes)
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(synthetic_draft(profile, period), sources=(workbook.source, pdf.source),
                    sections=sections, synthetic=False,
                    blocks=(ResolvedBlock("activity_summary", "This month", text="Synthetic activity."),))
    contents = (workbook, pdf)
    proposal = prepare(draft, contents)
    assert not proposal.needs_review
    groups = {group.identity[1]: group for group in proposal.groups}
    assert set(groups) == {"SYNTH-A", "SYNTH-B"}
    assert not groups["SYNTH-A"].conflict and groups["SYNTH-B"].conflict

    decision = review.begin(draft, contents)
    for equipment, preferred in (("SYNTH-A", pdf.source.id), ("SYNTH-B", workbook.source.id)):
        group = groups[equipment]
        row = next(item for option in group.options for item in option if item.source_id == preferred)
        decision = review.decide(draft, contents, decision, group=review.group_key(group),
                                 choice=row.key, included=True, values=row_values(row), confirmed=True)
    draft = review.save(draft, contents, decision)
    published = review.publish(draft, contents, decision, expected_revision=review.revision(decision),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    published = library.draft_from_dict(asdict(published))
    assert review.check_binding(published) is None
    assert len(published.blocks[0].extra_tables) == 2

    package = generate_report(published, acknowledged_fingerprint=published.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    word = Document(BytesIO(package.docx))
    table_rows = [tuple(cell.text for cell in row.cells) for table in word.tables for row in table.rows]
    assert sum("SYNTH-A" in row for row in table_rows) == 1
    selected_b, = [row for row in table_rows if "SYNTH-B" in row]
    assert "25" in selected_b and "99" not in selected_b
    with pymupdf.open(stream=package.pdf, filetype="pdf") as output:
        page_texts = [" ".join(page.get_text().split()) for page in output]
    text = " ".join(page_texts)
    assert text.count("SYNTH-A") == text.count("SYNTH-B") == 1
    assert any("SYNTH-A" in page and "SYNTH-B" in page for page in page_texts)
    assert "Chosen inspection" in text and "Unchosen inspection" not in text
    assert "NOT-AN-INSPECTION" not in text

    # A separate synthetic retained-design route has no inspection-table
    # prototype. Both approved tables must still survive without altering it.
    from app import pdf_converter
    from app.monthly_report_native_layout import build_native_docx
    design = Document()
    design.add_paragraph("Synthetic old site")
    design.add_heading("MONTHLY ACTIVITY SUMMARY", 1)
    design.add_paragraph("Old synthetic activity placeholder")
    design.add_heading("TRAINING SUMMARY", 1)
    design.add_paragraph("Old synthetic training placeholder")
    design_path = tmp_path / "synthetic-design.docx"
    design.save(design_path)
    original = design_path.read_bytes()
    native = build_native_docx(published, design_path)
    native_word = Document(BytesIO(native))
    native_rows = [tuple(cell.text for cell in row.cells) for table in native_word.tables for row in table.rows]
    assert sum("SYNTH-A" in row for row in native_rows) == 1
    native_b, = [row for row in native_rows if "SYNTH-B" in row]
    assert "25" in native_b and "99" not in native_b
    output_path = tmp_path / "synthetic-native.docx"
    output_path.write_bytes(native)
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    with pymupdf.open(pdf_converter.convert_to_pdf(output_path)) as native_pdf:
        pages = [" ".join(page.get_text().split()) for page in native_pdf]
    native_text = " ".join(pages)
    assert native_text.count("SYNTH-A") == native_text.count("SYNTH-B") == 1
    assert any("SYNTH-A" in page and "SYNTH-B" in page for page in pages)
    assert "Chosen inspection" in native_text and "Unchosen inspection" not in native_text
    assert design_path.read_bytes() == original
