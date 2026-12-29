"""Included empty Proposals prints None in generic reports (Refs #1639)."""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

from app.monthly_report_contents_pagination import anchor_for
from app.monthly_report_docx import _builtin_semantic_sections, generate_report
from app.monthly_report_model import ReportFollowUp, ReportPeriod, ReportTable, synthetic_draft, synthetic_profiles
from app.monthly_report_preview import section_preview_docx
from tests.conftest import requires_libreoffice


def report(*, text='', rows=(), follow_ups=()):
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    blocks = tuple(replace(block, text=text, rows=rows) if block.key == 'demo_proposals' else block
                   for block in draft.blocks)
    sections = tuple(replace(section, blocks=tuple(replace(spec, required=False) for spec in section.blocks))
                     if section.key == 'proposals' else section for section in draft.sections)
    return replace(draft, sections=sections, blocks=blocks, follow_ups=follow_ups)


@pytest.mark.parametrize('rows', [(), (('', '  '),)])
def test_empty_section_is_in_generic_plan_as_none(rows):
    draft = report(rows=rows)
    sections = _builtin_semantic_sections(draft)
    assert 'proposals' in [section.key for section in sections]
    assert next(section for section in sections if section.key == 'training').number == '11'


@pytest.mark.parametrize('draft', [
    report(text='No current proposal details were supplied.'),
    report(rows=(('Synthetic facility', 'Synthetic vendor'),)),
    report(follow_ups=(ReportFollowUp('p', 'proposal', 'Synthetic proposal', '2026-08'),)),
])
def test_populated_section_remains_in_the_plan(draft):
    assert 'proposals' in [section.key for section in _builtin_semantic_sections(draft)]


def test_excluded_followup_still_leaves_a_none_page():
    item = ReportFollowUp('p', 'proposal', 'Synthetic proposal', '2026-08', included=False)
    assert 'proposals' in [section.key for section in _builtin_semantic_sections(report(follow_ups=(item,)))]


@pytest.mark.parametrize('field,value', [
    ('asset_hashes', ('synthetic-approved.png',)),
    ('extra_tables', (ReportTable(('Item',), (('Synthetic proposal',),)),)),
])
def test_other_printable_content_keeps_the_section(field, value):
    draft = report()
    blocks = tuple(replace(block, **{field: value}) if block.key == 'demo_proposals' else block
                   for block in draft.blocks)
    assert 'proposals' in [section.key for section in _builtin_semantic_sections(replace(draft, blocks=blocks))]


def test_explicitly_omitted_block_still_leaves_a_none_page():
    draft = report(text='Synthetic excluded proposal')
    blocks = tuple(replace(block, source='Omit') if block.key == 'demo_proposals' else block
                   for block in draft.blocks)
    assert 'proposals' in [section.key for section in _builtin_semantic_sections(replace(draft, blocks=blocks))]


def test_template_instruction_becomes_none_not_a_shifted_preview():
    draft = report(text='Insert image here')
    assert 'proposals' in [section.key for section in _builtin_semantic_sections(draft)]
    preview = Document(BytesIO(section_preview_docx(draft, 'proposals')))
    paragraphs = [paragraph.text for paragraph in preview.paragraphs]
    assert 'None' in paragraphs and not any('Insert image' in value for value in paragraphs)
    document = Document(BytesIO(section_preview_docx(draft, 'training')))
    assert any(paragraph.text == '11. Training Summary' for paragraph in document.paragraphs)


@requires_libreoffice
@pytest.mark.parametrize('text', ['', 'No current proposal details were supplied.'])
def test_word_pdf_and_following_section_preview_agree(text, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    draft = report(text=text)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    document = Document(BytesIO(package.docx))
    headings = [paragraph.text for paragraph in document.paragraphs if paragraph.style.name == 'Heading 1']
    links = [link.get(qn('w:anchor'), '') for paragraph in document.paragraphs
             for link in paragraph._p.iter(qn('w:hyperlink'))]
    assert '10. Pending & Declined Proposals' in headings
    assert anchor_for('proposals') in links
    assert ('None' in [paragraph.text for paragraph in document.paragraphs]) == (not text)
    assert '11. Training Summary' in headings
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        assert any('Pending & Declined Proposals' in item[1] for item in pdf.get_toc())
        training = next(item for item in pdf.get_toc() if '11. Training Summary' in item[1])
        assert '11. Training Summary' in pdf[training[2] - 1].get_text()
        assert any('Pending & Declined Proposals' in page.get_text() for page in pdf)
    preview = Document(BytesIO(section_preview_docx(draft, 'training')))
    paragraphs = [paragraph.text for paragraph in preview.paragraphs]
    assert '11. Training Summary' in paragraphs
    assert not any('Pending & Declined Proposals' in value for value in paragraphs)


def test_direct_preview_of_empty_proposals_is_none():
    document = Document(BytesIO(section_preview_docx(report(), 'proposals')))
    paragraphs = [paragraph.text for paragraph in document.paragraphs]
    assert '10. Pending & Declined Proposals' in paragraphs and 'None' in paragraphs


def test_editor_preview_includes_empty_proposals_page():
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_section_preview_ui import render_ordered_section_preview
render_ordered_section_preview(st.session_state['report'], 'proposals', {}, 'synthetic')
''')
    app.session_state['report'] = report()
    app.run()
    assert not app.exception
    assert not any('no content to include' in item.value for item in app.info)
