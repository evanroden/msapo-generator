"""Synthetic native organization pages retain content while balancing layout."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image, ImageChops
import pytest

from app.monthly_report_model import (
    Facility, OrgChartNode, ReportDraft, ReportPeriod, ReportProfile, ReportTable,
    ResolvedBlock, default_sections,
)
from app.monthly_report_native_layout import build_native_docx
from tests.conftest import requires_libreoffice


def sample(tmp_path, *, rows=1, long_cell=False):
    source = Document()
    source.add_heading('ORGANIZATIONAL CHART', 1)
    picture = BytesIO()
    Image.new('RGB', (1200, 600), 'blue').save(picture, format='PNG')
    source.add_picture(BytesIO(picture.getvalue()), width=Inches(6))
    table = source.add_table(rows=2, cols=5)
    for index, value in enumerate(('Site', 'Role', 'Name', 'Telephone', 'Email')):
        table.cell(0, index).text = value
        table.cell(1, index).text = 'obsolete'
    path = tmp_path / 'synthetic-source.docx'
    source.save(path)
    profile = ReportProfile('Synthetic', 'north', 'North', (Facility('north', 'North'),))
    chart = ResolvedBlock('org_chart', 'This month', org_nodes=(
        OrgChartNode('mgr', 'Synthetic Manager', 'Manager'),
        OrgChartNode('staff', 'Synthetic Staff', 'Engineer', 'mgr')))
    contacts = ResolvedBlock('contact_matrix', 'This month', extra_tables=(ReportTable(
        ('Site', 'Role', 'Name', 'Telephone', 'Email'), tuple(
            ('North', 'Lead', 'Synthetic Person' if not long_cell else 'A' * 41,
             str(555 + index), 'x@invalid') for index in range(rows)), 'synthetic:contacts'),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Tester', default_sections(),
                        (chart, contacts), synthetic=True)
    return path, draft


def test_short_current_chart_and_contact_table_are_balanced_in_output(tmp_path):
    source, draft = sample(tmp_path)
    original = source.read_bytes()
    doc = Document(BytesIO(build_native_docx(draft, source, section_key='organization', master=True)))
    image = next(paragraph for paragraph in doc.paragraphs if paragraph._p.xpath('.//*[local-name()="blip"]'))
    assert image.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert image.paragraph_format.space_before.pt > 40
    table = next(table for table in doc.tables if 'Synthetic Person' in table.cell(1, 2).text)
    placement = table._tbl.tblPr.find(qn('w:tblpPr'))
    assert placement is not None
    assert placement.get(qn('w:tblpXSpec')) == 'center'
    assert placement.get(qn('w:tblpYSpec')) == 'center'
    assert table.cell(1, 3).text == '555'
    assert source.read_bytes() == original


def test_proved_retained_chart_is_centered_without_changing_its_pixels(tmp_path):
    from app.monthly_report_import import inspect_docx, read_import_image
    source, draft = sample(tmp_path)
    original = source.read_bytes()
    inspection = inspect_docx(source)
    item = next(item for item in inspection.items if item.kind == 'image')
    picture = read_import_image(source, item)
    reference = sha256(picture.data).hexdigest() + '.' + picture.extension
    chart = ResolvedBlock('org_chart', 'This month', asset_hashes=(reference,),
                          references=(f'docx:{inspection.sha256}:{item.id}',))
    draft = replace(draft, blocks=(chart, draft.blocks[1]))
    output = build_native_docx(draft, source, section_key='organization', master=True,
                               asset_loader={reference: picture.data}.__getitem__)
    result = Document(BytesIO(output))
    paragraph = next(p for p in result.paragraphs if p._p.xpath('.//*[local-name()="blip"]'))
    assert paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraph.paragraph_format.space_before.pt > 100
    shape = result.inline_shapes[0]
    embedded = result.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.embed]
    with Image.open(BytesIO(embedded.blob)) as actual, Image.open(BytesIO(picture.data)) as expected:
        assert actual.size == expected.size
        assert ImageChops.difference(actual.convert('RGB'), expected.convert('RGB')).getbbox() is None
    assert source.read_bytes() == original


@pytest.mark.parametrize(('rows', 'long_cell'), [(6, False), (1, True)])
def test_long_or_large_contact_tables_keep_flow_layout(tmp_path, rows, long_cell):
    source, draft = sample(tmp_path, rows=rows, long_cell=long_cell)
    doc = Document(BytesIO(build_native_docx(draft, source, section_key='organization', master=True)))
    table = next(table for table in doc.tables if table.cell(0, 0).text == 'Site')
    assert table._tbl.tblPr.find(qn('w:tblpPr')) is None
    assert len(table.rows) == rows + 1
    assert table.cell(1, 3).text == '555'


def _narrow_fixed_contact_source(tmp_path, rows=6):
    from docx.shared import Twips
    source, draft = sample(tmp_path, rows=rows)
    document = Document(source)
    table = document.tables[0]
    table.autofit = False
    for column in table.columns:
        column.width = Twips(1400)
    for row in table.rows:
        for cell in row.cells:
            cell.width = Twips(1400)
    document.save(source)
    return source, draft


def test_fitting_fixed_contact_grid_uses_body_width_without_floating_a_long_table(tmp_path):
    from docx.enum.table import WD_TABLE_ALIGNMENT
    source, draft = _narrow_fixed_contact_source(tmp_path)
    original = source.read_bytes()
    result = Document(BytesIO(build_native_docx(draft, source, section_key='organization', master=True)))
    table = next(table for table in result.tables if table.cell(0, 0).text == 'Site')
    widths = [column.width.twips for column in table.columns]
    assert table.alignment == WD_TABLE_ALIGNMENT.CENTER
    assert sum(widths) > 5 * 1400
    assert table._tbl.tblPr.find(qn('w:tblpPr')) is None
    assert len(table.rows) == 7 and table.cell(6, 3).text == '560'
    assert source.read_bytes() == original


@requires_libreoffice
def test_wider_flowing_contacts_match_section_preview_and_full_pdf(tmp_path, monkeypatch):
    import pymupdf as fitz
    from app import monthly_report_designs as designs, pdf_converter
    from app.monthly_report_preview import section_preview_docx

    source, draft = _narrow_fixed_contact_source(tmp_path)
    monkeypatch.setattr(designs, 'source_for', lambda profile: source)
    monkeypatch.setattr(designs, 'is_master', lambda profile: True)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    preview = section_preview_docx(draft, 'organization')
    full = build_native_docx(draft, source, master=True)
    locations = []
    for label, raw in (('preview', preview), ('full', full)):
        path = tmp_path / (label + '-flowing-contacts.docx')
        path.write_bytes(raw)
        with fitz.open(pdf_converter.convert_to_pdf(path)) as pdf:
            matches = [page for page in pdf if page.search_for('Synthetic')]
            assert len(matches) == 1
            page = matches[0]
            names = page.search_for('Synthetic') + page.search_for('Person')
            assert len(names) == 12
            assert all(page.search_for(str(number)) for number in range(555, 561))
            assert all(0 < box.x0 < box.x1 < page.rect.width for box in names)
            locations.append([(round(box.x0, 1), round(box.y0, 1),
                               round(box.x1, 1), round(box.y1, 1)) for box in names])
    assert locations[0] == locations[1]


@pytest.mark.parametrize('condition', ['merged', 'spacing', 'mismatched_width', 'automatic', 'border_space'])
def test_uncertain_fixed_contact_grid_is_not_rebalanced(condition):
    from types import SimpleNamespace
    from docx.oxml import OxmlElement
    from docx.shared import Twips
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    table = doc.add_table(rows=7, cols=5)
    table.autofit = False
    for column in table.columns:
        column.width = Twips(1400)
    for row in table.rows:
        for cell in row.cells:
            cell.width = Twips(1400)
            cell.text = 'Synthetic'
    if condition == 'merged':
        table.cell(1, 0).merge(table.cell(1, 1))
    elif condition == 'spacing':
        spacing = OxmlElement('w:tblCellSpacing')
        spacing.set(qn('w:type'), 'dxa')
        spacing.set(qn('w:w'), '100')
        table._tbl.tblPr.append(spacing)
    elif condition == 'mismatched_width':
        table.cell(1, 0).width = Twips(1500)
    elif condition == 'automatic':
        table.autofit = True
    else:
        borders = OxmlElement('w:tblBorders')
        top = OxmlElement('w:top')
        top.set(qn('w:space'), '2')
        borders.append(top)
        table._tbl.tblPr.append(borders)
    before = table._tbl.xml
    plan = SimpleNamespace(owner={table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    assert table._tbl.xml == before


def test_merged_or_shared_page_table_keeps_its_original_position():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    for merged in (True, False):
        doc = Document()
        separator = doc.add_paragraph()
        separator.paragraph_format.page_break_before = True
        table = doc.add_table(rows=2, cols=5)
        if merged:
            table.cell(1, 0).merge(table.cell(1, 1))
        else:
            doc.add_paragraph('An authored note shares this page.')
        plan = SimpleNamespace(owner={table._tbl: 0},
                               regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
        balance_organization(doc, plan, (), (table._tbl,))
        assert table._tbl.tblPr.find(qn('w:tblpPr')) is None


def test_contact_table_with_tall_cell_spacing_keeps_flow_layout():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=5)
    table.cell(0, 0).text = 'Site'
    table.cell(1, 0).text = 'North'
    table.cell(1, 0).paragraphs[0].paragraph_format.line_spacing = Inches(7)
    plan = SimpleNamespace(owner={table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    assert table._tbl.tblPr.find(qn('w:tblpPr')) is None


def test_contact_table_with_inherited_tall_lines_keeps_flow_layout():
    from types import SimpleNamespace
    from docx.enum.style import WD_STYLE_TYPE
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    style = doc.styles.add_style('Tall synthetic cells', WD_STYLE_TYPE.PARAGRAPH)
    style.paragraph_format.line_spacing = Inches(2)
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    table = doc.add_table(rows=6, cols=5)
    for row in table.rows:
        row.cells[0].text = 'North'
        row.cells[0].paragraphs[0].style = style
    plan = SimpleNamespace(owner={table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    assert table._tbl.tblPr.find(qn('w:tblpPr')) is None


def test_contact_table_centers_inside_asymmetric_header_margin():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.sections[0].top_margin = Inches(4.6)
    doc.sections[0].bottom_margin = Inches(1)
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=5)
    for row in table.rows:
        for cell in row.cells:
            cell.text = 'A'
            paragraph = cell.paragraphs[0]
            paragraph.paragraph_format.line_spacing = Inches(0.75)
            paragraph.paragraph_format.space_before = Inches(0)
            paragraph.paragraph_format.space_after = Inches(0)
    plan = SimpleNamespace(owner={table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    placement = table._tbl.tblPr.find(qn('w:tblpPr'))
    assert placement is not None and placement.get(qn('w:vertAnchor')) == 'margin'


def test_contact_table_centers_inside_asymmetric_side_margin():
    from types import SimpleNamespace
    from docx.shared import Twips
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.sections[0].left_margin = Inches(3)
    doc.sections[0].right_margin = Inches(0.5)
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=3)
    for column in table.columns:
        column.width = Twips(2000)
    for row in table.rows:
        for cell in row.cells:
            cell.width = Twips(2000)
            cell.text = 'A'
    plan = SimpleNamespace(owner={table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    placement = table._tbl.tblPr.find(qn('w:tblpPr'))
    assert placement is not None and placement.get(qn('w:horzAnchor')) == 'margin'


def test_diagram_with_an_authored_caption_keeps_its_original_position():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_heading('ORGANIZATIONAL CHART', 1)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    doc.add_paragraph('An authored caption shares the diagram page.')
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None


@pytest.mark.parametrize('title', ['Contact matrix', 'Facility contact matrix', 'Facility contacts', 'Organization contacts'])
def test_contact_matrix_image_with_a_proved_heading_is_centered(title):
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_heading(title, 1)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraph.paragraph_format.space_before.pt > 0


@pytest.mark.parametrize('extra_blank', [False, True])
def test_diagram_with_unmeasured_preceding_spacer_is_not_repositioned(extra_blank):
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    if extra_blank:
        doc.add_paragraph()
    doc.add_heading('ORGANIZATIONAL CHART', 1)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None


def test_diagram_with_unmeasured_trailing_spacer_is_not_repositioned():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_heading('ORGANIZATIONAL CHART', 1)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Inches(4)
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None
    assert spacer.paragraph_format.space_before.inches == 4


def test_contact_diagram_after_measured_page_break_spacer_is_centered():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_paragraph('Previous page')
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraph.paragraph_format.space_before.pt > 0


def test_contact_diagram_after_tall_page_break_spacer_is_not_pushed_off_page():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_paragraph('Previous page')
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    separator.paragraph_format.space_after = Inches(8)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None


def test_chart_uses_final_header_clearance_instead_of_stale_source_margin():
    from copy import deepcopy
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import _geometry, balance_organization

    doc = Document()
    doc.sections[0].top_margin = Inches(0.5)
    source_properties = deepcopy(doc.sections[0]._sectPr)
    doc.sections[0].top_margin = Inches(2.5)
    data = BytesIO()
    Image.new('RGB', (200, 400), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.line_spacing = 1
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(4), height=Inches(8))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=source_properties),))
    assert _geometry(plan, paragraph._p)[4] == Inches(2.5).twips
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None


def test_chart_in_vertically_centered_section_keeps_existing_layout():
    from types import SimpleNamespace
    from docx.oxml import OxmlElement
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    alignment = OxmlElement('w:vAlign')
    alignment.set(qn('w:val'), 'center')
    doc.sections[0]._sectPr.append(alignment)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None


def test_chart_centers_inside_asymmetric_side_margins():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.sections[0].left_margin = Inches(3)
    doc.sections[0].right_margin = Inches(0.5)
    data = BytesIO()
    Image.new('RGB', (400, 200), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(4))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert paragraph.paragraph_format.left_indent.inches == 0
    assert paragraph.paragraph_format.right_indent.inches == 0


def _contact_image_source(tmp_path):
    from app.monthly_report_import import inspect_docx, read_import_image

    source = Document()
    source.add_heading('1. ORGANIZATIONAL CHART', 1)
    heading = source.add_heading('Facility contact matrix', 2)
    heading.paragraph_format.page_break_before = True
    data = BytesIO()
    Image.new('RGB', (600, 300), 'blue').save(data, format='PNG')
    source.add_picture(BytesIO(data.getvalue()), width=Inches(4))
    path = tmp_path / 'contact-picture.docx'
    source.save(path)
    inspection = inspect_docx(path)
    item = next(item for item in inspection.items if item.kind == 'image')
    picture = read_import_image(path, item)
    reference = sha256(picture.data).hexdigest() + '.' + picture.extension
    profile = ReportProfile('Synthetic', 'north', 'North', (Facility('north', 'North'),))
    block = ResolvedBlock('contact_matrix', 'This month', asset_hashes=(reference,),
                          references=(f'docx:{inspection.sha256}:{item.id}',))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Tester', default_sections(), (block,), synthetic=True)
    return path, draft, {reference: picture.data}


def test_native_contact_matrix_image_centers_after_assembly_inserts_page_break(tmp_path):
    path, draft, assets = _contact_image_source(tmp_path)
    output = build_native_docx(draft, path, section_key='organization', master=True,
                               asset_loader=assets.__getitem__)
    result = Document(BytesIO(output))
    image = next(p for p in result.paragraphs if p._p.xpath('.//*[local-name()="blip"]'))
    assert image.alignment == WD_ALIGN_PARAGRAPH.CENTER
    assert image.paragraph_format.space_before.pt > 0


@requires_libreoffice
def test_contact_image_preview_matches_centered_word_export(tmp_path, monkeypatch):
    import pymupdf as fitz
    from app import monthly_report_designs as designs, pdf_converter
    from app.monthly_report_preview import section_preview_docx

    source, draft, assets = _contact_image_source(tmp_path)
    monkeypatch.setattr(designs, 'source_for', lambda profile: source)
    monkeypatch.setattr(designs, 'is_master', lambda profile: True)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    preview = section_preview_docx(draft, 'organization', asset_loader=assets.__getitem__)
    full = build_native_docx(draft, source, master=True, asset_loader=assets.__getitem__)
    bounds = []
    for label, raw in (('preview', preview), ('full', full)):
        word = tmp_path / (label + '.docx')
        word.write_bytes(raw)
        with fitz.open(pdf_converter.convert_to_pdf(word)) as pdf:
            page, box = next((page, page.get_image_info()[0]['bbox']) for page in pdf if page.get_image_info())
            x0, y0, x1, y1 = box
            assert abs((x0 + x1) / 2 - page.rect.width / 2) < 15
            assert abs((y0 + y1) / 2 - page.rect.height / 2) < 25
            bounds.append(tuple(round(value, 1) for value in box))
    assert bounds[0] == bounds[1]


def test_diagram_after_tall_heading_is_not_pushed_to_another_page():
    from types import SimpleNamespace
    from docx.enum.text import WD_LINE_SPACING
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    heading = doc.add_heading('ORGANIZATIONAL CHART', 1)
    heading.paragraph_format.line_spacing = Inches(3)
    heading.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    data = BytesIO()
    Image.new('RGB', (400, 400), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(5))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None
    assert heading.paragraph_format.line_spacing.inches == 3


def test_diagram_with_tall_picture_line_keeps_its_layout():
    from types import SimpleNamespace
    from docx.enum.text import WD_LINE_SPACING
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_heading('ORGANIZATIONAL CHART', 1)
    data = BytesIO()
    Image.new('RGB', (300, 300), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    paragraph.paragraph_format.line_spacing = Inches(7)
    paragraph.paragraph_format.line_spacing_rule = WD_LINE_SPACING.EXACTLY
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None
    assert paragraph.paragraph_format.line_spacing.inches == 7


def test_continuous_section_boundary_does_not_prove_a_new_page():
    from types import SimpleNamespace
    from docx.enum.section import WD_SECTION
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    doc.add_paragraph('Existing shared-page text.')
    doc.add_section(WD_SECTION.CONTINUOUS)
    doc.add_heading('ORGANIZATIONAL CHART', 1)
    data = BytesIO()
    Image.new('RGB', (300, 150), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[-1]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    assert paragraph.paragraph_format.space_before is None


@requires_libreoffice
def test_preview_and_full_word_render_the_same_balanced_pages(tmp_path, monkeypatch):
    import pymupdf as fitz
    from app import monthly_report_designs as designs, pdf_converter
    from app.monthly_report_preview import preview_section, section_preview_docx

    source, draft = sample(tmp_path)
    monkeypatch.setattr(designs, 'source_for', lambda profile: source)
    monkeypatch.setattr(designs, 'is_master', lambda profile: True)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    preview = section_preview_docx(draft, 'organization')
    full = build_native_docx(draft, source, master=True)
    results = []
    for label, raw in (('preview', preview), ('full', full)):
        word = tmp_path / (label + '.docx')
        word.write_bytes(raw)
        with fitz.open(pdf_converter.convert_to_pdf(word)) as pdf:
            chart = next((page, page.get_image_info()[0]['bbox']) for page in pdf if page.get_image_info())
            contacts = next(page for page in pdf if '555' in page.get_text())
            words = contacts.get_text('words')
            bounds = fitz.Rect(words[0][:4])
            for word in words[1:]:
                bounds.include_rect(word[:4])
            x0, y0, x1, y1 = chart[1]
            assert abs((x0 + x1) / 2 - chart[0].rect.width / 2) < 15
            assert abs((y0 + y1) / 2 - chart[0].rect.height / 2) < 25
            assert abs((bounds.y0 + bounds.y1) / 2 - contacts.rect.height / 2) < 30
            assert 'Synthetic' in contacts.get_text() and '555' in contacts.get_text()
            results.append((tuple(round(v, 1) for v in chart[1]), round((bounds.y0 + bounds.y1) / 2, 1)))
    assert results[0] == results[1]
    with fitz.open(stream=preview_section(draft, 'organization').pdf, filetype='pdf') as pdf:
        chart = next(page for page in pdf if page.get_image_info())
        contacts = next(page for page in pdf if '555' in page.get_text())
        words = contacts.get_text('words')
        bounds = fitz.Rect(words[0][:4])
        for word in words[1:]:
            bounds.include_rect(word[:4])
        actual = (tuple(round(v, 1) for v in chart.get_image_info()[0]['bbox']),
                  round((bounds.y0 + bounds.y1) / 2, 1))
    assert actual == results[1]


@requires_libreoffice
def test_diagram_is_centered_in_asymmetric_printable_body(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pymupdf as fitz
    from app import pdf_converter
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    section = doc.sections[0]
    section.left_margin, section.right_margin = Inches(2), Inches(0.5)
    section.top_margin, section.bottom_margin = Inches(2), Inches(0.5)
    image = BytesIO()
    Image.new('RGB', (600, 300), 'blue').save(image, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.line_spacing = 1
    paragraph.add_run().add_picture(BytesIO(image.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=section._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), ())
    path = tmp_path / 'asymmetric.docx'
    doc.save(path)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    with fitz.open(pdf_converter.convert_to_pdf(path)) as pdf:
        assert len(pdf) == 1
        page = pdf[0]
        x0, y0, x1, y1 = page.get_image_info()[0]['bbox']
        body_x = (section.left_margin.pt + page.rect.width - section.right_margin.pt) / 2
        body_y = (section.top_margin.pt + page.rect.height - section.bottom_margin.pt) / 2
        assert abs((x0 + x1) / 2 - body_x) < 2
        assert abs((y0 + y1) / 2 - body_y) < 10


def test_proved_contact_image_uses_available_body_without_changing_pixels():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    source = BytesIO()
    Image.new('RGB', (600, 300), 'blue').save(source, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.line_spacing = 1
    shape = paragraph.add_run().add_picture(BytesIO(source.getvalue()), width=Inches(3))
    original = doc.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.embed].blob
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), (), fit=(paragraph._p,))
    assert shape.width.inches > 5.5
    assert shape.width <= doc.sections[0].page_width - doc.sections[0].left_margin - doc.sections[0].right_margin
    assert shape.height.inches == pytest.approx(shape.width.inches / 2, abs=.01)
    assert doc.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.embed].blob == original


@requires_libreoffice
def test_tall_contact_image_leaves_baseline_clearance_and_remains_on_one_page(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import pymupdf as fitz
    from app import pdf_converter
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    section = doc.sections[0]
    section.top_margin = section.bottom_margin = Inches(1)
    source = BytesIO()
    Image.new('RGB', (300, 600), 'blue').save(source, format='PNG')
    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.line_spacing = 1
    paragraph.paragraph_format.space_after = Inches(0)
    shape = paragraph.add_run().add_picture(BytesIO(source.getvalue()), width=Inches(3))
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=section._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), (), fit=(paragraph._p,))
    usable = section.page_height - section.top_margin - section.bottom_margin
    assert Inches(6) < shape.height < usable - Inches(.04)
    path = tmp_path / 'tall-contact.docx'
    doc.save(path)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    with fitz.open(pdf_converter.convert_to_pdf(path)) as pdf:
        assert len(pdf) == 1
        x0, y0, x1, y1 = pdf[0].get_image_info()[0]['bbox']
        assert y0 >= section.top_margin.pt - 1
        assert y1 <= pdf[0].rect.height - section.bottom_margin.pt + 1


def test_cropped_contact_image_is_centered_but_not_enlarged():
    from types import SimpleNamespace
    from docx.oxml import OxmlElement
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    source = BytesIO()
    Image.new('RGB', (600, 300), 'blue').save(source, format='PNG')
    paragraph = doc.add_paragraph()
    shape = paragraph.add_run().add_picture(BytesIO(source.getvalue()), width=Inches(3))
    crop = OxmlElement('a:srcRect')
    crop.set('l', '10000')
    shape._inline.graphic.graphicData.pic.blipFill.append(crop)
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), (), fit=(paragraph._p,))
    assert shape.width.inches == pytest.approx(3)
    assert crop.get('l') == '10000'
    assert paragraph.alignment == WD_ALIGN_PARAGRAPH.CENTER


@pytest.mark.parametrize('kind', ['offset', 'effect_extent', 'effect'])
def test_picture_with_unbounded_visual_geometry_keeps_original_flow(kind):
    from types import SimpleNamespace
    from docx.oxml import OxmlElement
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    source = BytesIO()
    Image.new('RGB', (600, 300), 'blue').save(source, format='PNG')
    paragraph = doc.add_paragraph()
    shape = paragraph.add_run().add_picture(BytesIO(source.getvalue()), width=Inches(3))
    if kind == 'offset':
        shape._inline.graphic.graphicData.pic.spPr.xfrm.off.set('x', '1000')
    elif kind == 'effect_extent':
        effect = OxmlElement('wp:effectExtent')
        for side in ('l', 't', 'r', 'b'):
            effect.set(side, '1000' if side == 'r' else '0')
        shape._inline.insert(1, effect)
    else:
        effects = OxmlElement('a:effectLst')
        effects.append(OxmlElement('a:outerShdw'))
        shape._inline.graphic.graphicData.pic.spPr.append(effects)
    plan = SimpleNamespace(owner={paragraph._p: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), (), fit=(paragraph._p,))
    assert shape.width.inches == pytest.approx(3)
    assert paragraph.alignment is None
    assert paragraph.paragraph_format.space_before is None


def test_simple_contact_table_fills_body_with_proportional_editable_columns():
    from types import SimpleNamespace
    from docx.shared import Twips
    from app.monthly_report_native_organization_balance import balance_organization

    doc = Document()
    separator = doc.add_paragraph()
    separator.paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=3)
    for index, width in enumerate((1600, 2000, 2400)):
        table.columns[index].width = Twips(width)
        for row in table.rows:
            row.cells[index].width = Twips(width)
            row.cells[index].text = f'Column {index}'
    plan = SimpleNamespace(owner={table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    widths = [int(column.get(qn('w:w'))) for column in table._tbl.tblGrid]
    body = (doc.sections[0].page_width.twips - doc.sections[0].left_margin.twips
            - doc.sections[0].right_margin.twips)
    assert sum(widths) == body - 120
    assert widths[0] / widths[2] == pytest.approx(2/3, abs=.002)
    assert [cell.text for cell in table.rows[1].cells] == ['Column 0', 'Column 1', 'Column 2']
    assert all(int(cell._tc.tcPr.tcW.get(qn('w:w'))) == widths[index]
               for row in table.rows for index, cell in enumerate(row.cells))


def test_conflicting_contact_grid_and_cell_widths_stay_in_flow():
    from types import SimpleNamespace
    from docx.shared import Twips
    from app.monthly_report_native_organization_balance import balance_organization
    doc = Document()
    doc.add_paragraph().paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=3)
    for column in table.columns:
        column.width = Twips(2000)
    for row in table.rows:
        for cell in row.cells:
            cell.width = Twips(4000)
            cell.text = 'Synthetic'
    plan = SimpleNamespace(owner={table._tbl: 0}, regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (), (table._tbl,))
    assert table._tbl.tblPr.find(qn('w:tblpPr')) is None
    assert [int(column.get(qn('w:w'))) for column in table._tbl.tblGrid] == [2000] * 3


def test_binding_gutter_keeps_artwork_and_tables_in_original_flow():
    from types import SimpleNamespace
    from app.monthly_report_native_organization_balance import balance_organization
    doc = Document()
    doc.sections[0]._sectPr.find(qn('w:pgMar')).set(qn('w:gutter'), str(Inches(1).twips))
    source = BytesIO()
    Image.new('RGB', (400, 200), 'blue').save(source, format='PNG')
    paragraph = doc.add_paragraph()
    shape = paragraph.add_run().add_picture(BytesIO(source.getvalue()), width=Inches(3))
    doc.add_paragraph().paragraph_format.page_break_before = True
    table = doc.add_table(rows=2, cols=3)
    for row in table.rows:
        for cell in row.cells:
            cell.text = 'Synthetic'
    plan = SimpleNamespace(owner={paragraph._p: 0, table._tbl: 0},
                           regions=(SimpleNamespace(properties=doc.sections[0]._sectPr),))
    balance_organization(doc, plan, (paragraph._p,), (table._tbl,), fit=(paragraph._p,))
    assert shape.width.inches == pytest.approx(3)
    assert paragraph.alignment is None
    assert table._tbl.tblPr.find(qn('w:tblpPr')) is None
