"""Recognizable current contact tables do not need another client's geometry."""
from io import BytesIO

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.oxml.ns import qn
from docx.shared import Inches
import pytest

from app.monthly_report_model import (Facility, ReportDraft, ReportPeriod, ReportProfile,
                                      ReportTable, ResolvedBlock, default_sections)
from app.monthly_report_native_layout import NativeLayoutError, build_native_docx
from tests.conftest import requires_libreoffice


def _fixture(tmp_path, tables, *, landscape=False):
    source = Document()
    if landscape:
        section = source.sections[0]
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = Inches(11), Inches(8.5)
    source.add_heading('Organizational Chart', 1)
    source.add_paragraph('Prior source placeholder.')
    if landscape:
        later = source.add_section(WD_SECTION.NEW_PAGE)
        later.orientation = WD_ORIENT.PORTRAIT
        later.page_width, later.page_height = Inches(8.5), Inches(11)
        source.add_heading('Monthly Activity Summary', 1)
    path = tmp_path / 'synthetic-contact-design.docx'
    source.save(path)
    profile = ReportProfile('Synthetic Contract', 'north', 'Synthetic North',
                            (Facility('north', 'Synthetic North'),))
    block = ResolvedBlock('contact_matrix', 'This month', extra_tables=tuple(tables))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer',
                        default_sections(), (block,), synthetic=True)
    return path, draft


def _render(path, draft):
    return build_native_docx(draft, path, section_key='organization', master=True)


def test_two_different_contact_schemas_keep_every_cell_and_repeat_headers(tmp_path):
    tables = (
        ReportTable(('Role', 'Name'), (('Technician', 'Synthetic One'),)),
        ReportTable(('Email', 'Contact name', 'Site', 'Notes'),
                    (('two@example.invalid', 'Synthetic Two', 'Synthetic North', 'After hours'),)),
    )
    path, draft = _fixture(tmp_path, tables)
    document = Document(BytesIO(_render(path, draft)))
    assert len(document.tables) == 2
    for actual, expected in zip(document.tables, tables):
        assert tuple(cell.text for cell in actual.rows[0].cells) == expected.columns
        assert tuple(cell.text for cell in actual.rows[1].cells) == expected.rows[0]
        assert actual.rows[0]._tr.find(qn('w:trPr') + '/' + qn('w:tblHeader')) is not None
        assert actual.rows[1]._tr.find(qn('w:trPr') + '/' + qn('w:cantSplit')) is not None
        assert sum(int(col.get(qn('w:w'))) for col in actual._tbl.tblGrid) > 5000


def test_ambiguous_columns_do_not_gain_contact_geometry(tmp_path):
    path, draft = _fixture(tmp_path, (ReportTable(('Facility', 'Note'), (('North', 'Example'),)),))
    with pytest.raises(NativeLayoutError, match='no native table geometry'):
        _render(path, draft)


@requires_libreoffice
def test_landscape_contact_grid_uses_its_section_and_pdf_contains_the_rows(tmp_path, monkeypatch):
    import pymupdf
    from app import pdf_converter

    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    table = ReportTable(('Role', 'Name'), (('Engineer', 'Synthetic Landscape Contact'),))
    path, draft = _fixture(tmp_path, (table,), landscape=True)
    result = _render(path, draft)
    document = Document(BytesIO(result))
    grid = document.tables[0]._tbl.tblGrid
    # Landscape body is 8.5 inches wide after the default margins; the later
    # portrait section must not determine the synthesized table's width.
    assert sum(int(col.get(qn('w:w'))) for col in grid) == 12240
    output = tmp_path / 'synthetic-contact.docx'
    output.write_bytes(result)
    with pymupdf.open(pdf_converter.convert_to_pdf(output)) as pdf:
        pages = [page for page in pdf if 'Synthetic Landscape Contact' in page.get_text()]
        assert len(pages) == 1
        page = pages[0]
        assert 'Engineer' in page.get_text()
        for rect in page.search_for('Synthetic Landscape Contact'):
            assert page.rect.contains(rect)
