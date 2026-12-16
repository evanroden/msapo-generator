"""Generic no-master Word fallback: chart page must not crowd contact rows.

Only invented records are used. The native ENFRA master layout and genuine
owner originals require their own per-page Word/PDF review and are not fixed
or certified by these tests.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
import pytest

from app.monthly_report_docx import _build_docx
from app.monthly_report_model import (
    OrgChartNode, ReportPeriod, ResolvedBlock, default_sections,
    synthetic_draft, synthetic_profiles,
)
from tests.conftest import requires_libreoffice


def _draft(*, chart=True, contacts=True):
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    section = next(s for s in default_sections() if s.key == "organization")
    section = replace(section, blocks=tuple(
        b for b in section.blocks if b.key in {"org_chart", "contact_matrix"}))
    blocks = (
        ResolvedBlock("org_chart", "This month", org_nodes=(
            OrgChartNode("synthetic-lead", "Synthetic Site Lead", "Site Lead"),
            OrgChartNode("synthetic-tech", "Synthetic Technician", "Technician",
                         reports_to="synthetic-lead"),
        )) if chart else ResolvedBlock("org_chart", "Omit"),
        ResolvedBlock("contact_matrix", "This month", rows=(
            ("Synthetic North", "Technician", "Synthetic Contact North", "555-0100", ""),
            ("Synthetic South", "Engineer", "Synthetic Contact South", "555-0200", ""),
        )) if contacts else ResolvedBlock("contact_matrix", "Omit"),
    )
    return replace(draft, sections=(section,), blocks=blocks)


def test_generic_chart_and_contacts_have_explicit_page_boundary_and_heading():
    doc = Document(BytesIO(_build_docx(_draft())))
    heading = next(p for p in doc.paragraphs if p.text == "Facility contacts")
    assert heading.style.name == "Heading 2"
    assert heading.paragraph_format.page_break_before is True
    assert any("Synthetic Contact North" in cell.text
               for table in doc.tables for row in table.rows for cell in row.cells)
    table = doc.tables[0]
    assert tuple(c.text for c in table.rows[0].cells) == ("Facility", "Role", "Name", "Phone", "Email")
    assert len(table.rows) == 3
    assert table.rows[0]._tr.xpath("./w:trPr/w:tblHeader")
    assert table.rows[1].cells[2].text == "Synthetic Contact North"
    assert table.rows[2].cells[2].text == "Synthetic Contact South"
    assert not table.rows[1]._tr.xpath("./w:trPr/w:tblHeader")
    assert all(run.bold is not True for run in table.rows[1].cells[2].paragraphs[0].runs)
    placement = table._tbl.tblPr.find(qn("w:tblpPr"))
    assert placement is not None
    assert placement.get(qn("w:horzAnchor")) == "margin"
    assert placement.get(qn("w:vertAnchor")) == "margin"
    assert placement.get(qn("w:tblpXSpec")) == "center"
    assert placement.get(qn("w:tblpYSpec")) == "center"
    assert len(doc.inline_shapes) == 1
    # No duplicate chart, arbitrary inserted photo, or fabricated attribution.
    assert sum(p.text == "Facility contacts" for p in doc.paragraphs) == 1


@pytest.mark.parametrize(("chart", "contacts"), [(False, True), (True, False)])
def test_generic_chart_or_contact_alone_does_not_add_phantom_page(chart, contacts):
    doc = Document(BytesIO(_build_docx(_draft(chart=chart, contacts=contacts))))
    assert not any(p.text == "Facility contacts" for p in doc.paragraphs)
    if contacts:
        placement = doc.tables[0]._tbl.tblPr.find(qn("w:tblpPr"))
        assert placement is not None
        assert placement.get(qn("w:tblpYSpec")) == "center"


@pytest.mark.parametrize("case", ["long_cell", "many_rows", "notes", "multiple_tables"])
def test_complex_or_shared_contact_page_keeps_normal_table_flow(case):
    from app.monthly_report_model import ReportTable
    draft = _draft()
    contact = next(block for block in draft.blocks if block.key == "contact_matrix")
    if case == "long_cell":
        contact = replace(contact, rows=(("Synthetic North", "Technician", "Long " * 30, "555-0100", ""),))
    elif case == "many_rows":
        contact = replace(contact, rows=contact.rows * 4)
    elif case == "notes":
        contact = replace(contact, text="A separate authored note belongs on this page.")
    else:
        contact = replace(contact, extra_tables=(ReportTable(
            ("Facility", "Role", "Name"), (("North", "Lead", "Synthetic Person"),),
            "synthetic:second-contact-table"),))
    draft = replace(draft, blocks=tuple(contact if block.key == "contact_matrix" else block
                                       for block in draft.blocks))
    doc = Document(BytesIO(_build_docx(draft)))
    assert all(table._tbl.tblPr.find(qn("w:tblpPr")) is None for table in doc.tables)


def test_isolated_contact_page_remains_centered_before_next_section():
    draft = _draft()
    following = next(section for section in default_sections() if section.key == "activity")
    doc = Document(BytesIO(_build_docx(replace(draft, sections=(*draft.sections, following)))))
    assert doc.tables[0]._tbl.tblPr.find(qn("w:tblpPr")) is not None


@pytest.mark.parametrize("unsafe_style", ["vertical_text", "large_line_spacing"])
def test_unmeasured_table_style_keeps_normal_flow(unsafe_style):
    from docx.oxml import OxmlElement
    from docx.text.paragraph import Paragraph
    from app.monthly_report_generic_contact_balance import center_contact_table

    doc = Document(BytesIO(_build_docx(_draft())))
    table = doc.tables[0]
    placement = table._tbl.tblPr.find(qn("w:tblpPr"))
    table._tbl.tblPr.remove(placement)
    if unsafe_style == "vertical_text":
        cell_style = next(table.style.element.iter(qn("w:tcPr")))
        direction = OxmlElement("w:textDirection")
        direction.set(qn("w:val"), "tbRl")
        cell_style.append(direction)
    else:
        spacing = next(table.style.element.iter(qn("w:spacing")))
        spacing.set(qn("w:line"), "480")
    heading = Paragraph(table._tbl.getprevious(), doc._body)
    center_contact_table(doc, heading, table)
    assert table._tbl.tblPr.find(qn("w:tblpPr")) is None


@requires_libreoffice
def test_centered_contact_page_does_not_overlap_the_next_section(tmp_path, monkeypatch):
    import pymupdf as fitz
    from app import pdf_converter

    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    draft = _draft()
    following = next(section for section in default_sections() if section.key == "activity")
    activity = ResolvedBlock("activity_summary", "This month", text="Synthetic activity in the next section.")
    draft = replace(draft, sections=(*draft.sections, following), blocks=(*draft.blocks, activity))
    source = tmp_path / "contacts-then-activity.docx"
    source.write_bytes(_build_docx(draft))
    path = pdf_converter.convert_to_pdf(source)
    try:
        with fitz.open(path) as pdf:
            texts = [page.get_text() for page in pdf]
        contacts = next(index for index, text in enumerate(texts) if "555-0100" in text)
        following_page = next(index for index, text in enumerate(texts)
                              if "Synthetic activity in the next section" in text)
        assert following_page == contacts + 1
        assert "555-0200" in texts[contacts]
        assert "Synthetic activity in the next section" not in texts[contacts]
    finally:
        path.unlink(missing_ok=True)


@requires_libreoffice
@pytest.mark.parametrize("chart", [True, False])
def test_contact_table_position_matches_section_preview_and_final_pdf(tmp_path, monkeypatch, chart):
    import pymupdf as fitz
    from app import pdf_converter
    from app.monthly_report_preview import section_preview_docx

    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    draft = _draft(chart=chart)
    rectangles = []
    for name, raw in (("final", _build_docx(draft)),
                      ("section", section_preview_docx(draft, "organization"))):
        source = tmp_path / f"{name}.docx"
        source.write_bytes(raw)
        path = pdf_converter.convert_to_pdf(source)
        try:
            with fitz.open(path) as pdf:
                pages = [page for page in pdf if "555-0100" in page.get_text()]
                assert len(pages) == 1
                assert "555-0200" in pages[0].get_text()
                tables = pages[0].find_tables().tables
                assert tables
                rectangles.append(tables[0].bbox)
        finally:
            path.unlink(missing_ok=True)
    assert all(abs(a - b) < 1 for a, b in zip(*rectangles))


@requires_libreoffice
def test_real_generic_pdf_keeps_contact_table_off_chart_page(tmp_path, monkeypatch):
    import pymupdf as fitz
    from app import pdf_converter

    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    source = tmp_path / "synthetic-chart-and-contacts.docx"
    source.write_bytes(_build_docx(_draft()))
    path = pdf_converter.convert_to_pdf(source)
    try:
        with fitz.open(path) as pdf:
            # The generic contents may omit a divider, so the chart does not
            # have a fixed page number. Check painted image occurrences;
            # inherited PDF image resources alone do not prove a page shows it.
            chart_pages = [index for index, page in enumerate(pdf) if page.get_image_info()]
            # Long table cells legitimately wrap names over multiple lines in
            # the PDF text layer. Locate rows by their synthetic phone fields,
            # then prove both entries and the chart remain on separate pages.
            contacts = [index for index, page in enumerate(pdf)
                        if "555-0100" in page.get_text()]
            assert len(chart_pages) == 1, "Actual chart illustration was omitted or duplicated."
            assert contacts, "Actual contact row was omitted from PDF."
            assert contacts[0] > chart_pages[0], "Facility contacts were squeezed beneath the chart."
            assert "Facility contacts" in pdf[contacts[0]].get_text()
            for label in ("Facility", "Role", "Name", "Phone", "Email"):
                assert label in pdf[contacts[0]].get_text()
            assert "555-0100" not in pdf[chart_pages[0]].get_text()
            assert "555-0200" in pdf[contacts[0]].get_text()
            page = pdf[contacts[0]]
            heading = page.search_for("Facility contacts")[0]
            words = [word for word in page.get_text("words")
                     if word[4] in {"Facility", "Role", "Name", "Phone", "Email", "555-0100", "555-0200"}
                     and word[1] > heading.y1]
            top, bottom = min(word[1] for word in words), max(word[3] for word in words)
            assert heading.y1 < top
            assert abs((top + bottom) / 2 - page.rect.height / 2) < 32
            grids = page.find_tables().tables
            assert grids
            left, _, right, _ = grids[0].bbox
            assert abs((left + right) / 2 - page.rect.width / 2) < 5
            assert left >= 48 and right <= page.rect.width - 48
    finally:
        path.unlink(missing_ok=True)
