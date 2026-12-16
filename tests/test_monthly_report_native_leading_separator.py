"""Only a proved, renderer-generated orphan may lose its first-page break."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import pytest

from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_organization_titles import remove_orphaned_leading_separator
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_native_organization_titles import current, report_without_organization


def _case():
    document = Document()
    # The source heading is already removed; this exact object is recorded by
    # the reflow planner as the origin of its generated separator.
    origin = OxmlElement('w:p')
    separator = document.add_paragraph()._p
    ppr = separator.get_or_add_pPr()
    spacing = OxmlElement('w:spacing')
    for key, value in {'before': '0', 'after': '0', 'line': '20', 'lineRule': 'exact'}.items():
        spacing.set(qn('w:' + key), value)
    ppr.append(spacing)
    ppr.append(deepcopy(document.element.body.sectPr))
    content = document.add_paragraph('Synthetic current content')._p
    pages = SimpleNamespace(
        fresh=True, source_header_scope=None,
        reflow_boundaries={separator: (0, origin)},
        live=set(), support=set(), headings=set(),
        logical_owner={separator: 'organization'},
        owner={separator: 0, content: 1},
        regions=[SimpleNamespace(split=True, protected=False),
                 SimpleNamespace(split=True, protected=False)],
        source_word_sections=[1, 1],
    )
    return document, pages, [origin], (1,), separator


def test_matching_generated_orphan_is_removed_without_changing_next_geometry():
    from lxml import etree
    document, pages, original, removed, separator = _case()
    before = etree.tostring(document.element.body.sectPr, method='c14n', exclusive=True)
    assert remove_orphaned_leading_separator(document, pages, original, removed)
    assert separator.getparent() is None
    assert document.paragraphs[0].text == 'Synthetic current content'
    assert etree.tostring(document.element.body.sectPr, method='c14n', exclusive=True) == before


@pytest.mark.parametrize('change', [
    'old_source', 'header_scope', 'untracked_break', 'not_removed', 'different_origin',
    'live', 'support', 'heading', 'other_section', 'unsplit', 'protected',
    'different_word_section', 'first_page_content', 'extra_break_payload',
    'different_geometry', 'header', 'footer', 'first_page_settings', 'page_number',
    'odd_page', 'unknown_setting', 'document_background', 'default_border', 'default_shading',
    'default_numbering',
])
def test_ambiguous_or_source_owned_pages_are_preserved(change):
    document, pages, original, removed, separator = _case()
    before_boundary = separator.find('./' + qn('w:pPr') + '/' + qn('w:sectPr'))
    final_boundary = document.element.body.sectPr
    if change == 'old_source':
        pages.fresh = False
    elif change == 'header_scope':
        pages.source_header_scope = object()
    elif change == 'untracked_break':
        pages.reflow_boundaries.clear()
    elif change == 'not_removed':
        removed = ()
    elif change == 'different_origin':
        original = [OxmlElement('w:p')]
    elif change in ('live', 'support', 'heading'):
        getattr(pages, {'heading': 'headings'}.get(change, change)).add(separator)
    elif change == 'other_section':
        pages.logical_owner[separator] = 'activity'
    elif change == 'unsplit':
        pages.regions[0].split = False
    elif change == 'protected':
        pages.regions[0].protected = True
    elif change == 'different_word_section':
        pages.source_word_sections[1] = 2
    elif change == 'first_page_content':
        paragraph = OxmlElement('w:p')
        separator.addprevious(paragraph)
    elif change == 'extra_break_payload':
        separator.append(OxmlElement('w:bookmarkStart'))
    elif change == 'different_geometry':
        final_boundary.find(qn('w:pgMar')).set(qn('w:left'), '2000')
    elif change == 'document_background':
        document.element.insert(0, OxmlElement('w:background'))
    elif change in ('default_border', 'default_shading', 'default_numbering'):
        default = next(style for style in document.styles.element.findall(qn('w:style'))
                       if style.get(qn('w:type')) == 'paragraph'
                       and style.get(qn('w:default')) == '1')
        properties = default.find(qn('w:pPr'))
        if properties is None:
            properties = OxmlElement('w:pPr')
            default.append(properties)
        properties.append(OxmlElement('w:' + {'default_border': 'pBdr',
                                               'default_shading': 'shd',
                                               'default_numbering': 'numPr'}[change]))
    else:
        name = {'header': 'headerReference', 'footer': 'footerReference',
                'first_page_settings': 'titlePg', 'page_number': 'pgNumType',
                'odd_page': 'type', 'unknown_setting': 'bidi'}[change]
        # Even equal references/settings on both sections cannot prove that
        # removing a first page preserves its own chrome or numbering.
        for boundary in (before_boundary, final_boundary):
            node = OxmlElement('w:' + name)
            if change == 'odd_page':
                node.set(qn('w:val'), 'oddPage')
            boundary.insert(0, node)
    before = document.element.body.xml
    assert not remove_orphaned_leading_separator(document, pages, original, removed)
    assert document.element.body.xml == before


@requires_libreoffice
def test_fresh_native_word_and_pdf_do_not_begin_with_generated_blank_page(tmp_path, monkeypatch):
    import pymupdf
    from app import pdf_converter

    source = Document()
    source.add_heading('1. Organizational Chart', 1)
    source.add_paragraph('Synthetic old organization text')
    source.add_heading('2. Monthly Activity Summary', 1)
    source.add_paragraph('Synthetic old activity text')
    path = tmp_path / 'synthetic-source.docx'
    source.save(path)
    before = path.read_bytes()
    draft = report_without_organization(current('activity_summary'))
    raw = build_native_docx(draft, path, master=True)
    assert path.read_bytes() == before
    output = Document(BytesIO(raw))
    assert output.paragraphs[0].text == '2. Monthly Activity Summary'
    assert 'Synthetic current reviewed content' in [p.text for p in output.paragraphs]
    generated = tmp_path / 'synthetic-output.docx'
    generated.write_bytes(raw)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    converted = pdf_converter.convert_to_pdf(generated)
    with pymupdf.open(converted) as pdf:
        assert len(pdf) == 1
        assert 'Monthly Activity Summary' in pdf[0].get_text()
        assert 'Synthetic current reviewed content' in pdf[0].get_text()
