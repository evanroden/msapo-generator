"""#1166: suppress only a proved-empty repeated source-table header.

A header-only extra table is dropped only when it is proved empty (no data
rows), its columns duplicate a table emitted populated in the same block,
and its source element is plain routine header markup. Every other case is
retained: a populated repeat, a sole header-only table, a repeat with merged
cells, a bookmark or shading, and a header-only table with different columns.
"""
from io import BytesIO

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable,
    ResolvedBlock, default_sections,
)
from app.monthly_report_native_layout import build_native_docx

HEADERS = ("Facility", "Role", "Name", "Phone", "Email")
ROW = ("Invented North", "Shift coordinator", "Synthetic Person 01",
       "555-1001", "person01@example.invalid")
OTHER_ROW = ("Invented South", "Duty manager", "Synthetic Person 02",
             "555-1002", "person02@example.invalid")


def _source(tmp_path, table_count=2, second_mutator=None):
    source = Document()
    source.add_heading("ORGANIZATIONAL CHART", 1)
    table = source.add_table(rows=2, cols=len(HEADERS))
    for index, title in enumerate(HEADERS):
        table.cell(0, index).text = title
        table.cell(1, index).text = "OTHER CLIENT: obsolete details"
    if table_count == 2:
        table2 = source.add_table(rows=1, cols=len(HEADERS))
        for index, title in enumerate(HEADERS):
            table2.cell(0, index).text = title
        if second_mutator is not None:
            second_mutator(table2)
    path = tmp_path / "synthetic-two-source.docx"
    source.save(path)
    return path


def _render(source_path, extra_tables):
    profile = ReportProfile(
        "Synthetic Contact Acceptance", "north", "Invented North",
        (Facility("north", "Invented North"),),
    )
    contacts = ResolvedBlock("contact_matrix", "This month", extra_tables=extra_tables)
    sections = tuple(s for s in default_sections() if s.key == "organization")
    draft = ReportDraft(
        profile, ReportPeriod(2026, 11), "Invented Tester",
        sections, (contacts,), synthetic=True,
    )
    return Document(BytesIO(build_native_docx(draft, source_path)))


def _contact_tables(rendered):
    return [t for t in rendered.tables
            if len(t.columns) == len(HEADERS)
            and t.cell(0, 0).text == HEADERS[0]]


def test_repeated_empty_contact_header_is_suppressed(tmp_path):
    rendered = _render(_source(tmp_path), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(HEADERS, (), "synthetic:trailing-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 1
    assert len(tables[0].rows) == 2
    assert [cell.text for cell in tables[0].rows[1].cells] == list(ROW)


def test_clone_case_repeated_empty_header_is_suppressed(tmp_path):
    # More extra tables than source tables: the repeat is a fresh clone,
    # which is simply not added.
    rendered = _render(_source(tmp_path, table_count=1), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(HEADERS, (), "synthetic:trailing-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 1
    assert len(tables[0].rows) == 2
    assert [cell.text for cell in tables[0].rows[1].cells] == list(ROW)


def test_populated_repeated_header_is_retained(tmp_path):
    rendered = _render(_source(tmp_path), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(HEADERS, (OTHER_ROW,), "synthetic:second-contacts"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 2
    assert [cell.text for cell in tables[1].rows[1].cells] == list(OTHER_ROW)


def test_sole_header_only_table_is_retained(tmp_path):
    # No populated duplicate in the block: nothing proves a repeat, so the
    # header-only table (the zero-contact case) stays.
    rendered = _render(_source(tmp_path), (
        ReportTable(HEADERS, (), "synthetic:trailing-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 1
    assert len(tables[0].rows) == 1


def test_merged_header_only_repeat_is_retained(tmp_path):
    def merge(table):
        tcPr = table.cell(0, 0)._tc.get_or_add_tcPr()
        span = OxmlElement("w:gridSpan")
        span.set(qn("w:val"), "2")
        tcPr.append(span)

    rendered = _render(_source(tmp_path, second_mutator=merge), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(HEADERS, (), "synthetic:trailing-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 2


def test_bookmarked_header_only_repeat_is_retained(tmp_path):
    def bookmark(table):
        paragraph = table.cell(0, 0).paragraphs[0]._p
        start = OxmlElement("w:bookmarkStart")
        start.set(qn("w:id"), "1")
        start.set(qn("w:name"), "contact")
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), "1")
        paragraph.insert(0, start)
        paragraph.append(end)

    rendered = _render(_source(tmp_path, second_mutator=bookmark), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(HEADERS, (), "synthetic:trailing-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 2


def test_shaded_header_only_repeat_is_retained(tmp_path):
    def shade(table):
        tcPr = table.cell(0, 0)._tc.get_or_add_tcPr()
        shd = OxmlElement("w:shd")
        shd.set(qn("w:val"), "clear")
        shd.set(qn("w:fill"), "D9D9D9")
        tcPr.append(shd)

    rendered = _render(_source(tmp_path, second_mutator=shade), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(HEADERS, (), "synthetic:trailing-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 2


def test_header_only_table_with_different_columns_is_retained(tmp_path):
    other_headers = ("Site", "Role", "Name", "Phone", "Email")
    rendered = _render(_source(tmp_path), (
        ReportTable(HEADERS, (ROW,), "synthetic:current-contacts"),
        ReportTable(other_headers, (), "synthetic:other-header-only"),
    ))
    tables = _contact_tables(rendered)
    assert len(tables) == 1
    assert len(rendered.tables) == 2
    assert [cell.text for cell in rendered.tables[1].rows[0].cells] == list(other_headers)
