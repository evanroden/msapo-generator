"""A cleared last page loses its obsolete page break and nothing else; a page that still prints keeps its own."""
from io import BytesIO
from dataclasses import replace

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image

from app.monthly_report_import import inspect_docx
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_sections import table_without_prices
from test_monthly_native_roster_contact_pagination import fixture


def setup(tmp_path, boundary=False, following=False, bookmark=False, picture=True):
    path, draft = fixture(tmp_path)
    doc = Document(path)
    p = doc.add_paragraph('Synthetic old vendor page')
    p.paragraph_format.page_break_before = True
    if picture:
        image = BytesIO(); Image.new('RGB', (40, 40), 'navy').save(image, format='PNG')
        p.add_run().add_picture(BytesIO(image.getvalue()))
    if boundary:
        p._p.get_or_add_pPr().append(OxmlElement('w:sectPr'))
    if following:
        doc.add_table(rows=2, cols=2).cell(0, 0).text = 'Unrelated retained geometry'
    if bookmark:
        node = OxmlElement('w:bookmarkStart'); node.set(qn('w:id'), '42');node.set(qn('w:name'),'synthetic')
        p._p.append(node)
    doc.save(path)
    inspection = inspect_docx(path)
    item = next(i for i in inspection.items if i.kind == 'table')
    supplied, _ = table_without_prices(item)
    supplied = replace(supplied, reference=f'docx:{inspection.sha256}:{item.id}')
    draft = replace(draft, blocks=(replace(draft.blocks[0], extra_tables=(supplied,)),))
    return path, draft


def breaks(doc):
    return doc._element.xpath('//w:pPr/w:pageBreakBefore')


def test_cleared_roster_picture_tail_loses_break_but_preserves_sections(tmp_path):
    path, draft = setup(tmp_path)
    before = path.read_bytes()
    doc = Document(BytesIO(build_native_docx(draft, path, section_key='subcontractors')))
    assert not breaks(doc)
    assert len(doc.sections) == len(Document(path).sections)
    assert path.read_bytes() == before


@pytest.mark.parametrize('kwargs', [dict(boundary=True), dict(bookmark=True), dict(picture=False)])
def test_a_cleared_last_page_leaves_no_empty_page_behind(tmp_path, kwargs):
    path, draft = setup(tmp_path, **kwargs)
    doc = Document(BytesIO(build_native_docx(draft, path, section_key='subcontractors')))
    assert not breaks(doc)
    assert [node.tag for node in doc.element.body] == [qn('w:p'), qn('w:tbl'), qn('w:p'), qn('w:sectPr')]
    assert not doc.paragraphs[-1].text


def test_a_page_that_still_prints_keeps_its_break(tmp_path):
    path, draft = setup(tmp_path, following=True)
    doc = Document(BytesIO(build_native_docx(draft, path, section_key='subcontractors')))
    assert breaks(doc)
    assert len(doc.tables) == 2


def test_retained_current_picture_cannot_lose_its_break(tmp_path):
    from app.monthly_report_import import ImportMapping, map_items
    path, draft = setup(tmp_path)
    inspection = inspect_docx(path)
    image = next(item for item in inspection.items if item.kind == 'image')
    mapped = map_items(path, inspection, (ImportMapping(image.id, 'vendor_reports'),))
    from app.monthly_report_model import BlockSpec
    section = replace(draft.sections[0], blocks=(*draft.sections[0].blocks, BlockSpec("vendor_reports", "pdf_pages")))
    current = replace(draft, sections=(section,), blocks=(*draft.blocks, *mapped.blocks))
    raw = build_native_docx(current, path, section_key='subcontractors',
                            asset_loader=dict(mapped.assets).__getitem__)
    doc = Document(BytesIO(raw))
    assert breaks(doc)
    assert doc._element.xpath('//w:drawing')


@pytest.mark.parametrize('false_value', ['0', 'false', 'off'])
def test_explicit_false_break_override_is_preserved_against_inherited_true(tmp_path, false_value):
    from docx.enum.style import WD_STYLE_TYPE
    path, draft = setup(tmp_path)
    doc = Document(path)
    style = doc.styles.add_style('Synthetic break-before vendor style', WD_STYLE_TYPE.PARAGRAPH)
    style.paragraph_format.page_break_before = True
    paragraph = doc.paragraphs[-1]
    paragraph.style = style
    paragraph.paragraph_format.page_break_before = False
    paragraph._p.pPr.find(qn('w:pageBreakBefore')).set(qn('w:val'), false_value)
    doc.save(path)
    # Refresh exact source identity after changing the fixture's formatting.
    inspection = inspect_docx(path)
    item = next(i for i in inspection.items if i.kind == 'table')
    supplied, _ = table_without_prices(item)
    supplied = replace(supplied, reference=f'docx:{inspection.sha256}:{item.id}')
    draft = replace(draft, blocks=(replace(draft.blocks[0], extra_tables=(supplied,)),))
    output = Document(BytesIO(build_native_docx(draft, path, section_key='subcontractors')))
    # Custom style display names are neutralized in output (#296); the
    # style identity that carries formatting is the styleId.
    overrides = [p for p in output.paragraphs if p.style.style_id == style.style_id]
    assert len(overrides) == 1
    assert overrides[0].paragraph_format.page_break_before is False


def test_cleared_tail_changes_only_its_break(tmp_path):
    """#1136: the positive case keeps roster cells, section/header ownership
    and every other body element; only the obsolete break goes."""
    from lxml import etree
    from test_monthly_native_roster_contact_pagination import COLUMNS, ROWS

    (tmp_path / 'cleared').mkdir()
    (tmp_path / 'control').mkdir()
    path, draft = setup(tmp_path / 'cleared')
    doc = Document(BytesIO(build_native_docx(draft, path, section_key='subcontractors')))
    control_path, control_draft = setup(tmp_path / 'control', picture=False)
    control = Document(BytesIO(build_native_docx(control_draft, control_path,
                                                 section_key='subcontractors')))
    cells = [tuple(cell.text for cell in row.cells) for table in doc.tables for row in table.rows]
    assert cells == [tuple(COLUMNS), *map(tuple, ROWS)]
    assert ([s.header.is_linked_to_previous for s in doc.sections]
            == [s.header.is_linked_to_previous for s in control.sections])
    assert [len(s.header.paragraphs) for s in doc.sections] == [
        len(s.header.paragraphs) for s in control.sections]
    for node in control._element.xpath('//w:pPr/w:pageBreakBefore'):
        node.getparent().remove(node)
    assert not doc._element.xpath('//w:drawing')
    # The cleared picture leaves only an empty run behind; it renders nothing.
    for run in doc._element.xpath('//w:body//w:r[not(*)]'):
        run.getparent().remove(run)

    def body(document):
        return [etree.tostring(child, method='c14n') for child in document.element.body]

    assert body(doc) == body(control)
