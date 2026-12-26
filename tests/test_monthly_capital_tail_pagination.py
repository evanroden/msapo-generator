"""Keep small Capital table tails together without changing their data."""

from dataclasses import replace
from io import BytesIO
import re

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.shared import Inches, Pt
import pymupdf
import pytest

from app import monthly_report_qa_fixture as fixture, pdf_converter
from app.monthly_report_docx import _format_table, assemble_docx
from app.monthly_report_model import ReportTable, ResolvedBlock
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_table_pagination import keep_compact_final_rows_together
from app.monthly_report_testing import isolated
from tests.conftest import requires_libreoffice


def _table(count=27):
    doc = Document()
    section = doc.sections[0]
    section.top_margin = section.bottom_margin = Inches(.7)
    doc.add_paragraph('Synthetic capital schedule')
    table = doc.add_table(rows=1, cols=3)
    table.style = 'Table Grid'
    for cell, value in zip(table.rows[0].cells, ('ID', 'Equipment', 'Status')):
        cell.text = value
    table.rows[0].height = Pt(22)
    for n in range(count):
        row = table.add_row()
        row.height = Pt(24)
        for cell, value in zip(row.cells, (f'ID-{n:02}', f'Equipment {n:02}', 'Review status')):
            cell.text = value
    _format_table(table, True)
    usable = (section.page_height - section.top_margin - section.bottom_margin) // 635
    return doc, table, usable


@requires_libreoffice
def test_compact_tail_moves_a_pair_without_losing_rows_or_headers(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    doc, table, usable = _table()
    before = tmp_path / 'before.docx'
    after = tmp_path / 'after.docx'
    doc.save(before)
    assert keep_compact_final_rows_together(table, header_rows=1, usable_height_twips=usable)
    doc.save(after)
    expected = [(f'ID-{n:02}', f'Equipment {n:02}', 'Review status') for n in range(27)]
    result = Document(after).tables[0]
    assert [tuple(cell.text for cell in row.cells) for row in result.rows[1:]] == expected
    assert all(p.paragraph_format.keep_with_next for c in result.rows[-2].cells for p in c.paragraphs)
    page_counts = []
    for path in (before, after):
        pdf_path = pdf_converter.convert_to_pdf(path)
        try:
            with pymupdf.open(pdf_path) as pdf:
                ids = [re.findall(r'ID-\d{2}', page.get_text()) for page in pdf]
                assert [item for page in ids for item in page] == [row[0] for row in expected]
                assert all('Equipment' in page.get_text() for page in pdf if 'ID-' in page.get_text())
                page_counts.append(tuple(len(page) for page in ids))
        finally:
            pdf_path.unlink(missing_ok=True)
    assert page_counts == [(26, 1), (25, 2)]


def test_wrapped_final_pair_that_fits_half_page_is_kept_together():
    """#1641: ordinary wrapped Capital recommendations must not spill lone.

    Each final row wraps to several lines in its column, yet header plus the
    pair is well under half the usable page, so the pair can move together.
    """
    _, table, usable = _table()
    for row in table.rows[-2:]:
        row.cells[1].text = 'Synthetic recommendation requiring review and scheduling. ' * 3
    _format_table(table, True)
    assert keep_compact_final_rows_together(table, header_rows=1, usable_height_twips=usable)
    assert all(p.paragraph_format.keep_with_next for c in table.rows[-2].cells for p in c.paragraphs)


@pytest.mark.parametrize('case', ('long', 'merged', 'tall', 'short-page', 'multiline'))
def test_unbounded_or_merged_tail_keeps_its_existing_page_behavior(case):
    _, table, usable = _table()
    if case == 'long':
        table.rows[-1].cells[1].text = 'Long synthetic description ' * 100
        _format_table(table, True)
    elif case == 'merged':
        table.rows[-1].cells[0].merge(table.rows[-1].cells[1])
    elif case == 'tall':
        table.rows[-1].height = Inches(6)
    elif case == 'short-page':
        usable = 600
    else:
        table.rows[-1].cells[1].text = 'First line\nSecond line'
        _format_table(table, True)
    assert not keep_compact_final_rows_together(table, header_rows=1, usable_height_twips=usable)
    assert not any(p.paragraph_format.keep_with_next for c in table.rows[-2].cells for p in c.paragraphs)


@requires_libreoffice
@pytest.mark.parametrize(('case', 'row_count'), (
    ('natural', 60), ('landscape', 64), ('landscape_lone_hosted', 60),
    ('landscape_lone_local', 57), ('merged', 60), ('long', 60),
))
def test_multipage_controls_preserve_rows_headers_and_page_geometry(tmp_path, monkeypatch, case, row_count):
    """A necessary continuation remains readable, including in other geometries."""
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    doc, table, usable = _table(row_count)
    if case.startswith('landscape'):
        section = doc.sections[0]
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = section.page_height, section.page_width
        usable = (section.page_height - section.top_margin - section.bottom_margin) // 635
    elif case == 'merged':
        table.rows[-1].cells[1].merge(table.rows[-1].cells[2])
    elif case == 'long':
        table.rows[-1].cells[1].text = 'Long synthetic description ' * 12
        _format_table(table, True)

    before = tmp_path / 'before.docx'
    after = tmp_path / 'after.docx'
    original_table = table._tbl.xml
    original_cells = [[cell.text for cell in row.cells] for row in table.rows]
    doc.save(before)
    applied = keep_compact_final_rows_together(table, header_rows=1, usable_height_twips=usable)
    assert applied is (case in ('natural', 'long') or case.startswith('landscape'))
    if not applied:
        assert table._tbl.xml == original_table
    doc.save(after)

    expected = [f'ID-{n:02}' for n in range(row_count)]
    page_ids = []
    for path in (before, after):
        word = Document(path)
        assert [[cell.text for cell in row.cells] for row in word.tables[0].rows] == original_cells
        assert [row.cells[0].text for row in word.tables[0].rows[1:]] == expected
        pdf_path = pdf_converter.convert_to_pdf(path)
        try:
            with pymupdf.open(pdf_path) as pdf:
                pages = [page.get_text() for page in pdf]
                ids = [re.findall(r'ID-\d{2}', text) for text in pages]
                assert len(pages) > 1
                assert [item for page in ids for item in page] == expected
                assert all('Equipment' in text and 'Status' in text for text in pages)
                assert all(f'Equipment {n:02}' in '\n'.join(pages) for n in range(row_count - 1))
                assert all((page.rect.width > page.rect.height) == case.startswith('landscape') for page in pdf)
                for page in pdf:
                    for x0, y0, x1, y1, *_ in page.get_text('words'):
                        assert page.rect.contains(pymupdf.Rect(x0, y0, x1, y1))
                page_ids.append(ids)
        finally:
            pdf_path.unlink(missing_ok=True)
    # The ordinary controls start with a populated continuation. The 60-row
    # landscape fixture has a lone row with the hosted renderer and the
    # 57-row fixture with the local renderer. Other versions may already fit
    # a pair; both outcomes must finish with the final pair together.
    distributions = [[len(page) for page in ids] for ids in page_ids]
    if not case.startswith('landscape_lone'):
        assert len(page_ids[0][-1]) > 1, f'before/after rows per page: {distributions}'
    assert len(page_ids[1][-1]) > 1, f'before/after rows per page: {distributions}'
    assert page_ids[1][-1][-2:] == expected[-2:], f'before/after rows per page: {distributions}'


def test_generic_capital_preview_and_word_apply_the_same_tail_rule(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    with isolated('2' * 32):
        draft = fixture.prepare('prefill')
        columns = ('Facility', 'ID', 'Unit', 'Status', 'Year', 'Work', 'Note')
        rows = tuple(('Demo North', f'SYN-{n:02}', 'Unit', 'Open', '2040', 'Review', '-')
                     for n in range(27))
        block = ResolvedBlock('end_of_life', 'This month',
                              extra_tables=(ReportTable(columns, rows, 'synthetic:capital'),))
        current = replace(draft, blocks=tuple(b for b in draft.blocks if b.key != block.key) + (block,))
        outputs = (section_preview_docx(current, 'capital'),
                   assemble_docx(current, acknowledged_fingerprint=current.fingerprint))
        for raw in outputs:
            word = Document(BytesIO(raw))
            table = next(table for table in word.tables if table.rows[0].cells[0].text == 'Facility'
                         and any('SYN-00' in cell.text for row in table.rows for cell in row.cells))
            assert [row.cells[1].text for row in table.rows[1:]] == [row[1] for row in rows]
            assert all(p.paragraph_format.keep_with_next for c in table.rows[-2].cells for p in c.paragraphs)
