"""Native derivative headings describe approved organization content, not source defaults."""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image
import pytest

from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock, default_sections,
)
from app.monthly_report_native_layout import build_native_docx


def report(*blocks, title=None):
    sections = tuple(s for s in default_sections() if s.key == 'organization')
    if title:
        sections = (replace(sections[0], title=title),)
    profile = ReportProfile('Synthetic contract', 'north', 'Synthetic North',
                            (Facility('north', 'Synthetic North'),))
    return ReportDraft(profile, ReportPeriod(2026, 11), 'Synthetic Reviewer', sections,
                       blocks, synthetic=True)


def source(tmp_path, *, label='1. Organizational Chart', complex=False):
    document = Document()
    heading = document.add_heading(label, 1)
    heading.runs[0].bold = True
    heading.paragraph_format.keep_with_next = True
    if complex:
        heading.add_run()._r.append(OxmlElement('w:drawing'))
    document.add_paragraph('Previous source-only content')
    path = tmp_path / 'synthetic-native.docx'
    document.save(path)
    return path


def current(key, text='Synthetic current reviewed content'):
    return ResolvedBlock(key, 'This month', text=text)


@pytest.mark.parametrize('keys,title', [
    (('business_hours_workflow',), 'Outage procedures'),
    (('after_hours_workflow',), 'Outage procedures'),
    (('business_hours_workflow', 'after_hours_workflow'), 'Outage procedures'),
    (('org_chart', 'business_hours_workflow'), 'Organization and outage procedures'),
    (('contact_matrix', 'after_hours_workflow'), 'Organization and outage procedures'),
    (('contact_matrix',), 'Organization contacts'),
])
@pytest.mark.parametrize('preview', [None, 'organization'])
def test_native_default_heading_describes_included_content(tmp_path, keys, title, preview):
    path = source(tmp_path)
    before = path.read_bytes()
    draft = report(*(current(key) for key in keys))
    original = draft.sections
    document = Document(BytesIO(build_native_docx(draft, path, section_key=preview)))
    assert document.paragraphs[0].text == '1. ' + title
    assert document.paragraphs[0].style.style_id == 'Heading1'
    assert document.paragraphs[0].runs[0].bold
    assert path.read_bytes() == before
    assert draft.sections == original


@pytest.mark.parametrize('blocks', [
    (), (current('org_chart'),),
    (replace(current('business_hours_workflow'), source='Omit'),),
    (current('org_chart'), replace(current('business_hours_workflow'), source='Omit')),
    (current('business_hours_workflow', ''),),
])
def test_empty_omitted_and_chart_only_keep_default_heading(tmp_path, blocks):
    path = source(tmp_path)
    result = Document(BytesIO(build_native_docx(report(*blocks), path)))
    assert result.paragraphs[0].text == '1. Organizational Chart'


def _picture_png(color=(200, 30, 30), size=(240, 160)):
    data = BytesIO()
    Image.new('RGB', size, color).save(data, 'PNG')
    return data.getvalue()


def picture_only_contact_source(tmp_path):
    """Source whose organization region holds only a contact picture.

    Same fixture family as the #1083 hosted picture-only contact-page
    check: an 'Organizational Chart' heading, one contact picture, no
    contact table and no org-chart content. Activity keeps a heading and
    a paragraph so the draft's activity block has a native layout anchor.
    """
    document = Document()
    heading = document.add_heading('1. Organizational Chart', 1)
    heading.runs[0].bold = True
    heading.paragraph_format.keep_with_next = True
    picture = document.add_paragraph()
    picture.add_run().add_picture(BytesIO(_picture_png()), width=Inches(3))
    document.add_paragraph('Previous source-only content')
    document.add_heading('2. Monthly Activity Summary', 1)
    document.add_paragraph('Previous source-only activity note')
    path = tmp_path / 'synthetic-picture-only-contact.docx'
    document.save(path)
    return path


def report_without_organization(*blocks):
    """Draft whose included sections do not contain 'organization'.

    The organization spec stays in the draft with included=False (a
    design-level exclusion, as from profile.excluded_sections) and the
    draft carries no omitted_sections entry, so the report-local omission
    path (apply_native_section_choices) does not apply. Inclusion state —
    not block emptiness — is what must decide the heading's fate.
    """
    sections = tuple(
        replace(s, included=False) if s.key == 'organization' else s
        for s in default_sections()
        if s.key in ('organization', 'activity')
    )
    profile = ReportProfile('Synthetic contract', 'north', 'Synthetic North',
                            (Facility('north', 'Synthetic North'),))
    return ReportDraft(profile, ReportPeriod(2026, 11), 'Synthetic Reviewer',
                       sections, blocks, synthetic=True)


def test_picture_only_contact_output_has_no_organization_heading_when_section_not_included(tmp_path):
    # #1167 S2: a picture-only contact output whose organization section is
    # NOT included must not retain the source's 'Organizational Chart'
    # heading. The included-but-empty case intentionally keeps the default
    # heading (test_empty_omitted_and_chart_only_keep_default_heading);
    # this test keys on section inclusion state, not emptiness.
    path = picture_only_contact_source(tmp_path)
    before = path.read_bytes()
    draft = report_without_organization(current('activity_summary'))
    result = Document(BytesIO(build_native_docx(draft, path)))
    assert path.read_bytes() == before
    texts = [' '.join(p.text.split()).casefold() for p in result.paragraphs]
    # The build itself must have run: the included activity section renders.
    assert any('monthly activity summary' in text for text in texts)
    assert not any('organizational chart' in text for text in texts)


def test_explicit_section_title_prevents_automatic_retitle(tmp_path):
    path = source(tmp_path)
    draft = report(current('business_hours_workflow'), title='Explicit reviewed section name')
    result = Document(BytesIO(build_native_docx(draft, path)))
    assert result.paragraphs[0].text == '1. Organizational Chart'


def test_nonplain_heading_is_not_rewritten(tmp_path):
    path = source(tmp_path, complex=True)
    result = Document(BytesIO(build_native_docx(report(current('business_hours_workflow')), path)))
    assert result.paragraphs[0].text == '1. Organizational Chart'


@pytest.mark.parametrize('label,expected', [
    ('ORGANIZATIONAL CHART', 'OUTAGE PROCEDURES'),
    ('Section 1: Organizational Chart', 'Section 1: Outage procedures'),
    ('1 Organizational Chart', '1 Outage procedures'),
])
def test_numbering_and_uppercase_are_preserved(tmp_path, label, expected):
    path = source(tmp_path, label=label)
    result = Document(BytesIO(build_native_docx(report(current('business_hours_workflow')), path)))
    assert result.paragraphs[0].text == expected


@pytest.mark.parametrize('label', ['Outage procedures', 'Organization and outage procedures', 'Organization contacts'])
def test_generated_semantic_headings_remain_importable_as_organization(label):
    from app.monthly_report_import import _heading
    assert _heading(label) == 'organization'


def test_excluded_workflow_spec_does_not_retitle_chart(tmp_path):
    path = source(tmp_path)
    draft = report(current('org_chart'), current('business_hours_workflow'))
    draft = replace(draft, sections=(replace(draft.sections[0], blocks=tuple(
        spec for spec in draft.sections[0].blocks if spec.key != 'business_hours_workflow')),))
    result = Document(BytesIO(build_native_docx(draft, path)))
    assert result.paragraphs[0].text == '1. Organizational Chart'


def test_heading_retitle_changes_only_text_nodes_and_preserves_split_run_properties():
    from copy import deepcopy
    from lxml import etree
    from app.monthly_report_organization_titles import retitle_native_organization
    doc = Document()
    p = doc.add_paragraph()
    p.add_run('  Section 1: Organ').bold = True
    p.add_run('izational Chart  ').italic = True
    p.paragraph_format.keep_with_next = True
    original = list(doc.element.body)
    before = deepcopy(p._p)
    positions = retitle_native_organization(doc, report(current('business_hours_workflow')),
                                            original, {1}, {1:'organization'}, {'organization'})
    assert positions == (1,)
    assert p.text == '  Section 1: Outage procedures  '
    assert p.paragraph_format.keep_with_next
    assert p.runs[0].bold and p.runs[1].italic
    for node in (before, p._p):
        for text in node.iter(qn('w:t')):
            text.text = ''
            text.attrib.pop(qn('xml:space'), None)
    assert etree.tostring(before, method="c14n", exclusive=True) == etree.tostring(p._p, method="c14n", exclusive=True)


@pytest.mark.parametrize('label', [
    'Current organization and outage procedures are pending review.',
    'Facility contacts', 'Contact name', 'Outage procedure pending',
])
def test_new_heading_aliases_do_not_capture_unrelated_labels_or_prose(label):
    from app.monthly_report_import import _heading
    assert _heading(label) is None


def test_contact_page_with_retained_organization_text_does_not_claim_a_chart(tmp_path):
    path = source(tmp_path)
    draft = report(current('contact_matrix'), current('org_chart', 'Facility contact page - TEST ONLY'))
    result = Document(BytesIO(build_native_docx(draft, path)))
    assert result.paragraphs[0].text == '1. Organization and contacts'


def test_contact_mixture_generated_heading_remains_importable():
    from app.monthly_report_import import _heading
    assert _heading('Organization and contacts') == 'organization'
