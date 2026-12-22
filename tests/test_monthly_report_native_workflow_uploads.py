"""Asset-manager workflow files and empty master panels in the native renderer."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from PIL import Image
import pymupdf
import pytest

from app import monthly_report_designs as designs, pdf_converter
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_layout_divider_panels import layout_only_divider_panel
from app.monthly_report_model import (ReportDraft, ReportPeriod, ResolvedBlock,
                                      default_sections, profile_sections, synthetic_profiles)
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_workflow_uploads import replace_uploaded_workflow
from tests.conftest import requires_libreoffice


def _upload(name, raw):
    return SimpleNamespace(name=name, size=len(raw), getvalue=lambda: raw)


def _artwork():
    with pymupdf.open() as doc:
        for color, size in (((.2, .3, .5), (780, 420)), ((.7, .3, .5), (680, 570))):
            page = doc.new_page(width=size[0], height=size[1])
            page.draw_rect(page.rect + (10, 10, -10, -10), fill=color)
            if page.number == 0:
                page.insert_text((40, 55), 'Location\nSynthetic Lab Room\nService Date\n11/16/2026',
                                 color=(1, 1, 1))
        pdf = doc.tobytes()
    png = BytesIO()
    Image.new('RGB', (700, 400), '#35a761').save(png, format='PNG')
    return _upload('workflow.pdf', pdf), _upload('workflow.png', png.getvalue())


def _panel(document, color, *, marked=True):
    table = document.add_table(rows=1, cols=1)
    if marked:
        caption = OxmlElement('w:tblCaption')
        caption.set(qn('w:val'), 'Monthly section divider panel')
        table._tbl.tblPr.append(caption)
    shade = OxmlElement('w:shd')
    shade.set(qn('w:fill'), color)
    table.cell(0, 0)._tc.get_or_add_tcPr().append(shade)
    height = OxmlElement('w:trHeight')
    height.set(qn('w:val'), '1200')
    table.rows[0]._tr.get_or_add_trPr().append(height)
    return table


@pytest.mark.parametrize('mutation', ['text', 'field', 'media', 'metadata', 'color', 'untagged'])
def test_explicit_empty_panel_never_exempts_source_payload(mutation):
    document = Document()
    table = _panel(document, 'D5EB45')
    assert layout_only_divider_panel(table._tbl)
    if mutation == 'text':
        table.cell(0, 0).text = 'Prior report information'
    elif mutation in ('field', 'media'):
        table.cell(0, 0).paragraphs[0]._p.append(OxmlElement('w:fldSimple' if mutation == 'field' else 'w:drawing'))
    elif mutation == 'metadata':
        table._tbl.tblPr.set(qn('w:rsidR'), 'Former client')
    elif mutation == 'color':
        table.cell(0, 0)._tc.tcPr.find(qn('w:shd')).set(qn('w:fill'), 'ABCDEF')
    else:
        table._tbl.tblPr.remove(table._tbl.tblPr.find(qn('w:tblCaption')))
    assert not layout_only_divider_panel(table._tbl)


def test_a_bad_workflow_batch_leaves_assets_and_block_unchanged():
    block = ResolvedBlock('business_hours_workflow', 'This month', asset_hashes=('old.png',))
    assets = {'old.png': b'original'}
    with pymupdf.open() as blank:
        blank.new_page()
        with pytest.raises(ValueError, match='blank'):
            replace_uploaded_workflow(block, (_artwork()[1], _upload('blank.pdf', blank.tobytes())),
                                      assets, profile=synthetic_profiles()[0])
    assert assets == {'old.png': b'original'} and block.asset_hashes == ('old.png',)


@requires_libreoffice
def test_pinned_master_keeps_chapter_numbers_panels_and_each_uploaded_workflow_part(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'store'))
    monkeypatch.setattr(pdf_converter, 'PDF_BACKEND', 'libreoffice')
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    source = tmp_path / 'synthetic-native.docx'
    doc = Document()
    doc.add_paragraph('Operations and Maintenance Monthly Review')
    doc.add_paragraph('TABLE OF CONTENTS')
    for section in default_sections():
        if section.key in ('water', 'scorecards'):
            _panel(doc, '557F7F' if section.key == 'water' else 'D5EB45')
        heading = section.title if section.appendix else f'Section {section.number}: {section.title}'
        doc.add_heading(heading, 1)
        if section.key == 'organization':
            doc.add_paragraph('Daytime Outage Procedure')
        doc.add_paragraph('Former report content is not artwork')
    doc.save(source)
    original = source.read_bytes()
    designs.install_master(source, actor='Tester', expected_revision=0)
    profile = designs.pin(synthetic_profiles()[0], latest_master=True)
    sections = tuple(replace(section, included=section.key not in ('scorecards', 'proposals'))
                     for section in profile_sections(profile))
    assets = {}
    workflow = approve_all_assets(replace_uploaded_workflow(
        ResolvedBlock('business_hours_workflow', 'This month'), _artwork(), assets, profile=profile))
    draft = ReportDraft(profile, ReportPeriod(2031, 2), 'Tester', sections, (workflow,),
                        omitted_sections=('scorecards', 'proposals'), synthetic=True)
    word = build_native_docx(draft, source, asset_loader=assets.__getitem__, master=True)
    output = Document(BytesIO(word))
    assert source.read_bytes() == original
    assert not list(output.element.iter(qn('w:tblCaption')))
    colors = {element.get(qn('w:fill')) for element in output.element.body.iter(qn('w:shd'))}
    assert '557F7F' in colors and 'D5EB45' not in colors
    assert all('Former report content' not in p.text for p in output.paragraphs)
    with ZipFile(BytesIO(word)) as z:
        embedded = {sha256(z.read(n)).hexdigest() for n in z.namelist() if n.startswith('word/media/')}
    assert embedded == {ref.split('.')[0] for ref in workflow.asset_hashes}
    word_path = tmp_path / 'built.docx'
    word_path.write_bytes(word)
    from subprocess import run
    run(['libreoffice', '-env:UserInstallation=' + (tmp_path / 'lo').as_uri(),
         '--headless', '--convert-to', 'pdf', '--outdir', str(tmp_path), str(word_path)],
        check=True, capture_output=True, timeout=45)
    with pymupdf.open(tmp_path / 'built.pdf') as pdf:
        combined = '\n'.join(page.get_text() for page in pdf)
        assert 'Former report content' not in combined
        # Labels inside an uploaded workflow stay in its artwork, not report text.
        assert 'Synthetic Lab Room' not in combined
        assert 'Section 7: Water Treatment Reports' in combined
        assert 'Section 9: Priority Capital Renewal List' in combined
        pages = [p for p in pdf if p.get_image_info()]
        assert len(pages) == 3
        # Each uploaded part has its own page, with no blank separator.
        assert [p.number for p in pages] == list(range(pages[0].number, pages[0].number + 3))
        following_page = pdf[pages[-1].number + 1]
        assert following_page.rect.width < following_page.rect.height
        boxes = []
        for p in pages:
            assert p.rect.width > p.rect.height
            [image] = p.get_image_info()
            box = pymupdf.Rect(image['bbox'])
            assert abs((box.x0 + box.x1) / 2 - p.rect.width / 2) < 2
            assert abs((box.y0 + box.y1) / 2 - p.rect.height / 2) < 2
            boxes.append(box.width / box.height)
        assert boxes == pytest.approx([780 / 420, 680 / 570, 700 / 400], abs=.02)
