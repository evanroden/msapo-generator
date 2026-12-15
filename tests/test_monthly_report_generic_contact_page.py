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
    assert len(doc.inline_shapes) == 1
    # No duplicate chart, arbitrary inserted photo, or fabricated attribution.
    assert sum(p.text == "Facility contacts" for p in doc.paragraphs) == 1


@pytest.mark.parametrize(("chart", "contacts"), [(False, True), (True, False)])
def test_generic_chart_or_contact_alone_does_not_add_phantom_page(chart, contacts):
    doc = Document(BytesIO(_build_docx(_draft(chart=chart, contacts=contacts))))
    assert not any(p.text == "Facility contacts" for p in doc.paragraphs)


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
    finally:
        path.unlink(missing_ok=True)
