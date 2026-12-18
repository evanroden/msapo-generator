from dataclasses import replace
from io import BytesIO

import pymupdf
from openpyxl import Workbook
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_inspection_measurements import extract, prepare, reconcile
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles


HEADERS = ("Site", "Equipment ID", "Inspection date", "Reading", "Unit", "Note")


def workbook(rows, *, columns=HEADERS, hidden=False, sheet_name="Synthetic inspections"):
    book = Workbook()
    sheet = book.active
    sheet.title = sheet_name
    sheet.append(columns)
    for row in rows:
        sheet.append(row)
    if hidden:
        book.create_sheet("Visible")
        sheet.sheet_state = "hidden"
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def pdf_table(rows, *, heading="Inspection readings"):
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((30, 30), heading, fontsize=10)
    xs = (30, 100, 185, 270, 335, 380, 555)
    height = 25
    for n, row in enumerate((HEADERS, *rows)):
        top = 55 + n * height
        for column, value in enumerate(row):
            page.draw_rect(pymupdf.Rect(xs[column], top, xs[column + 1], top + height))
            page.insert_text((xs[column] + 3, top + 15), str(value), fontsize=7)
    return document.tobytes()


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return synthetic_profiles()[0], ReportPeriod(2026, 11)


def test_exact_workbook_and_pdf_rows_keep_separate_original_locations(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    xlsx, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    pdf, _ = sources.ingest(profile, "synthetic.pdf", pdf_table((row,)))
    first, second = extract(profile, period, xlsx), extract(profile, period, pdf)
    assert len(first.rows) == len(second.rows) == 1
    assert first.rows[0].location == "'Synthetic inspections'!A2:F2"
    assert second.rows[0].location == "Page 1, table 1, row 2"
    assert first.rows[0].site == second.rows[0].site == "north"
    assert not first.rows[0].issues and not second.rows[0].issues
    assert first.rows[0].key != second.rows[0].key
    groups = reconcile((*first.rows, *second.rows))
    assert len(groups) == 1 and not groups[0].conflict
    assert len(groups[0].options[0]) == 2


def test_inspection_table_fragments_do_not_become_automatic_activity_prose(case):
    from app import monthly_report_structured_uploads as structured
    from app.monthly_report_inspection_measurements import inspection_table_page
    from app.monthly_report_model import ResolvedBlock
    profile, _ = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    document = pymupdf.open(stream=pdf_table((row,)), filetype="pdf")
    page = document.new_page()
    page.insert_text((30, 50), "Completed a synthetic pump maintenance inspection.")
    raw = document.tobytes()
    document.close()
    content, _ = sources.ingest(profile, "synthetic.pdf", raw)
    assert inspection_table_page(content.source.page_texts[0])
    assert not inspection_table_page(content.source.page_texts[1])
    original = ResolvedBlock("activity_summary", "This month", text="Keep this synthetic note.")
    result = structured.native_update((content,), "activity_summary", original)
    assert result.text.startswith(original.text)
    assert "Inspection readings" not in result.text and "Inspection date" not in result.text
    assert "synthetic pump maintenance inspection" in result.text
    assert content.source.page_texts[0].endswith("Inspected")  # Original remains available.


def test_inspection_heading_without_required_columns_is_not_held_as_a_table():
    from app.monthly_report_inspection_measurements import inspection_table_page
    assert not inspection_table_page("Inspection readings\nThe technician inspected a pump and recorded a note.")
    assert not inspection_table_page("Maintenance report\nSite\nEquipment ID\nInspection date\nReading\nUnit")


def test_same_equipment_conflicting_values_require_a_choice(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    changed = (*row[:3], "25", *row[4:])
    xlsx, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    pdf, _ = sources.ingest(profile, "synthetic.pdf", pdf_table((changed,)))
    group, = reconcile((*extract(profile, period, xlsx).rows, *extract(profile, period, pdf).rows))
    assert group.conflict and len(group.options) == 2


def test_same_source_repeated_rows_do_not_silently_become_one_observation(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    content, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row, row)))
    group, = reconcile(extract(profile, period, content).rows)
    assert group.conflict and len(group.options[0]) == 2
    assert group.options[0][0].location != group.options[0][1].location


def test_proposal_is_report_scoped_and_rejects_stale_or_duplicate_sources(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    xlsx, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    draft = replace(synthetic_draft(profile, period), sources=(xlsx.source,))
    first = prepare(draft, (xlsx,))
    assert len(first.groups) == 1 and not first.needs_review
    assert first.fingerprint == prepare(draft, (xlsx,)).fingerprint
    with pytest.raises(ValueError, match="more than once"):
        prepare(draft, (xlsx, xlsx))
    with pytest.raises(ValueError, match="duplicate source identities"):
        prepare(replace(draft, sources=(xlsx.source, xlsx.source)), (xlsx,))
    changed = replace(draft, sources=(replace(xlsx.source, facility="Other site"),))
    with pytest.raises(ValueError, match="changed or was removed"):
        prepare(changed, (xlsx,))
    later = replace(draft, period=ReportPeriod(2026, 12))
    assert prepare(later, (xlsx,)).fingerprint != first.fingerprint


@pytest.mark.parametrize("units", [("µS/cm", "S/cm"), ("mW", "MW")])
def test_units_with_distinct_scale_are_never_deduplicated(case, units):
    profile, period = case
    rows = tuple(("Demo North", "DRIVE-1", "2026-11-12", "24", unit, "Inspected") for unit in units)
    content, _ = sources.ingest(profile, "synthetic.xlsx", workbook(rows))
    group, = reconcile(extract(profile, period, content).rows)
    assert group.conflict


@pytest.mark.parametrize("row", [
    ("Other site", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected"),
    ("Demo North", "DRIVE-1", "2026-10-12", "24", "Hz", "Inspected"),
    ("Demo North", "DRIVE-1", "2026-11-12", "24", "", "Inspected"),
    ("Demo North", "DRIVE-1", "12/11/2026", "24", "Hz", "Inspected"),
    ("Demo North", "DRIVE-1", "2026-11-12", "unknown", "Hz", "Inspected"),
])
def test_incomplete_or_out_of_scope_rows_remain_for_review(case, row):
    profile, period = case
    content, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    result = extract(profile, period, content)
    assert len(result.rows) == 1 and result.rows[0].issues


def test_zero_is_a_real_reading_not_a_missing_value(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", 0, "Hz", "Inspected")
    content, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    result = extract(profile, period, content)
    assert result.rows[0].reading == "0" and not result.rows[0].issues


def test_hidden_worksheet_and_ambiguous_columns_never_become_candidates(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    hidden, _ = sources.ingest(profile, "hidden.xlsx", workbook((row,), hidden=True))
    assert not extract(profile, period, hidden).rows
    duplicate, _ = sources.ingest(profile, "duplicate.xlsx", workbook(((*row, "Demo North"),), columns=(*HEADERS, "Facility")))
    assert not extract(profile, period, duplicate).rows


def test_unrelated_lab_table_with_similar_columns_is_not_routed_as_inspection(case):
    profile, period = case
    row = ("Demo North", "TOWER-1", "2026-11-12", "24", "ppm", "Sample")
    xlsx, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,), sheet_name="Water lab"))
    pdf, _ = sources.ingest(profile, "synthetic.pdf", pdf_table((row,), heading="Water lab results"))
    assert not extract(profile, period, xlsx).rows
    assert not extract(profile, period, pdf).rows


@pytest.mark.parametrize("payment", ["Remittance: bank account 12345678",
                                     "Payment details: | Account number: 12345678"])
def test_inspection_row_on_payment_bearing_page_remains_held(case, payment):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    with pymupdf.open(stream=pdf_table((row,)), filetype="pdf") as document:
        document[0].insert_text((30, 500), payment, fontsize=10)
        raw = document.tobytes()
    content, _ = sources.ingest(profile, "synthetic.pdf", raw)
    result = extract(profile, period, content)
    assert len(result.rows) == 1
    assert "financial review" in " ".join(result.rows[0].issues)
    assert not reconcile(result.rows)


def test_a_changed_original_or_site_context_cannot_inherit_candidates(case):
    profile, period = case
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    content, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    assert extract(profile, period, content).rows[0].issues == ()
    changed = replace(content, source=replace(content.source, facility="Other site"))
    assert "outside this report" in " ".join(extract(profile, period, changed).rows[0].issues)
    path = sources._path(profile, content.source.sha256, ".xlsx")
    replacement = path.with_suffix(".damaged")
    replacement.write_bytes(b"changed")
    replacement.replace(path)
    with pytest.raises(ValueError):
        extract(profile, period, content)
