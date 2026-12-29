"""Selected built-in design numbers are independent of monthly omissions."""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
from PIL import Image
import pymupdf
import pytest

from app import monthly_report_docx as renderer, pdf_converter
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_contents_pagination import anchor_for
from app.monthly_report_model import (
    ReportDraft, ReportPeriod, ResolvedBlock, default_sections, display_sections, included_sections,
    profile_sections, synthetic_profiles,
)
from app.monthly_report_preview import section_preview_docx, section_preview_fingerprint
from app.monthly_report_receivable_ui import receivable_section_heading
from app.monthly_report_section_control import visible_outline
from tests.conftest import requires_libreoffice


def _draft(omitted, *, alternate=False, attachment_pages=0):
    profile = replace(synthetic_profiles()[0], template='enfra_builtin:monthly_review_v1')
    if alternate:
        order = [section.key for section in default_sections() if not section.appendix]
        order.remove('water')
        order.insert(3, 'water')
        order.insert(5, 'accounts_receivable')
        profile = replace(profile, section_order=tuple(order))
    sections = tuple(replace(section, included=section.key not in omitted,
                             blocks=tuple(replace(block, required=False) for block in section.blocks))
                     for section in profile_sections(profile))
    blocks = (
        ResolvedBlock('activity_summary', 'This month', text='Inspected the operating equipment.'),
        ResolvedBlock('water_monthly_update', 'This month', text='Reviewed synthetic pump results.'),
        ResolvedBlock('capital_renewal', 'This month', rows=(('Synthetic Facility', 'High', 'Check seals'),)),
        ResolvedBlock('accounts_receivable_notes', 'This month', text='Synthetic invoice status pending.'),
        approve_all_assets(ResolvedBlock('water_reports', 'This month', asset_hashes=tuple(
            f'attachment-{n}.png' for n in range(attachment_pages)))),
        approve_all_assets(ResolvedBlock('divider_water', 'This month', asset_hashes=('water-divider.png',))),
    )
    return ReportDraft(profile, ReportPeriod(2026, 11), 'Synthetic Editor', sections, blocks,
                       omitted_sections=tuple(omitted), synthetic=True)


def _image(_):
    result = BytesIO()
    Image.new('RGB', (540, 680), '#15382c').save(result, format='PNG')
    return result.getvalue()


def _contents(doc):
    return {node.get(qn('w:anchor')): ''.join(t.text or '' for t in node.iter(qn('w:t')))
            for node in doc.element.iter(qn('w:hyperlink')) if node.get(qn('w:anchor'))}


@pytest.mark.parametrize('alternate,water,capital,ar', [(False, 7, 9, None), (True, 4, 10, 6)])
def test_design_labels_are_fixed_across_monthly_omissions_and_section_preview(tmp_path, monkeypatch,
                                                                        alternate, water, capital, ar):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    expected = {'water': f'{water}. Water Treatment Reports',
                'capital': f'{capital}. Priority Capital Renewal List'}
    if ar:
        expected['accounts_receivable'] = f'{ar}. Accounts Receivable'
    fingerprints = []
    for omitted in [('scorecards', 'mbcx'), ('organization', 'maintenance', 'subcontractors')]:
        draft = _draft(omitted, alternate=alternate)
        original_sections = draft.sections
        word = renderer.assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=_image)
        doc = Document(BytesIO(word))
        contents = _contents(doc)
        headings = [p.text for p in doc.paragraphs if p.style.name == 'Heading 1']
        assert list(contents.values()) == headings
        for key, label in expected.items():
            assert contents[anchor_for(key)] == label
            target = next(node for node in doc.element.iter(qn('w:bookmarkStart'))
                          if node.get(qn('w:name')) == anchor_for(key))
            assert ''.join(t.text or '' for t in target.getparent().iter(qn('w:t'))) == label
        assert all(anchor_for(key) not in contents for key in omitted)
        assert anchor_for('proposals') in contents  # included empty Proposals prints None
        assert [p.text for p in doc.paragraphs].count(f'Section {water}') == 1
        assert (anchor_for('accounts_receivable') in contents) is bool(ar)
        labels = {key: f'{number}. {title}' for key, number, title in visible_outline(draft)}
        assert expected.items() <= labels.items()
        if ar:
            assert receivable_section_heading(draft) == f'Section {ar} — Accounts Receivable'
        preview = Document(BytesIO(section_preview_docx(draft, 'water', asset_loader=_image)))
        assert expected['water'] in [p.text for p in preview.paragraphs]
        assert f'Section {water}' in [p.text for p in preview.paragraphs]
        assert draft.sections == original_sections
        fingerprints.append(section_preview_fingerprint(draft, 'water'))
    assert fingerprints[0] == fingerprints[1]


@requires_libreoffice
@pytest.mark.parametrize('alternate,number', [(False, 9), (True, 10)])
def test_pdf_contents_keeps_design_labels_but_links_follow_added_pages(tmp_path, monkeypatch, alternate, number):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setattr(pdf_converter, 'PDF_BACKEND', 'libreoffice')
    capital_destinations = []
    for attachment_pages in (0, 2):
        draft = _draft(('organization', 'scorecards', 'mbcx', 'maintenance', 'subcontractors',
                        'issues', 'training', 'rfi') if not alternate else
                       ('organization', 'scorecards', 'mbcx', 'maintenance', 'subcontractors', 'issues', 'training'),
                       alternate=alternate, attachment_pages=attachment_pages)
        package = renderer.generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=_image)
        assert package.pdf, package.pdf_error
        word = Document(BytesIO(package.docx))
        label = f'{number}. Priority Capital Renewal List'
        with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
            outline = {entry[1]: entry[2] for entry in pdf.get_toc()}
            assert list(outline) == list(_contents(word).values())
            for title, page in outline.items():
                assert title in ' '.join(pdf[page - 1].get_text().split())
                assert any(link.get('page') == page - 1 for link in pdf[1].get_links())
            assert label in outline
            assert f'{4 if alternate else 7}. Water Treatment Reports' in outline
            assert ('6. Accounts Receivable' in outline) is alternate
            capital_destinations.append(outline[label])
    assert capital_destinations[1] > capital_destinations[0]


def test_unproven_custom_structure_and_unpinned_layout_keep_legacy_numbers():
    pinned = _draft(('scorecards', 'mbcx'))
    legacy = replace(pinned, profile=replace(pinned.profile, template='monthly_review_v1'))
    unknown_builtin = replace(pinned, profile=replace(pinned.profile, template='enfra_builtin:unknown'))
    reordered = replace(pinned, sections=(*pinned.sections[1:3], pinned.sections[0], *pinned.sections[3:]))
    for draft in (legacy, unknown_builtin, reordered):
        assert display_sections(draft) == included_sections(draft.sections)


def test_legacy_preview_renumbers_and_invalidates_after_an_earlier_omission():
    before = _draft(())
    after = _draft(("subcontractors",))
    before = replace(before, profile=replace(before.profile, template="monthly_review_v1"))
    after = replace(after, profile=replace(after.profile, template="monthly_review_v1"))
    first = Document(BytesIO(section_preview_docx(before, "water", asset_loader=_image)))
    second = Document(BytesIO(section_preview_docx(after, "water", asset_loader=_image)))
    assert "7. Water Treatment Reports" in [p.text for p in first.paragraphs]
    assert "6. Water Treatment Reports" in [p.text for p in second.paragraphs]
    assert section_preview_fingerprint(before, "water") != section_preview_fingerprint(after, "water")


@requires_libreoffice
@pytest.mark.parametrize('alternate', [False, True])
def test_private_generic_design_retains_numbers_across_omissions_in_actual_outputs(tmp_path, monkeypatch,
                                                                                  alternate):
    from app import monthly_report_library as library
    from app.monthly_report_private_build import starting_design_profile

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setattr(pdf_converter, 'PDF_BACKEND', 'libreoffice')
    for omitted in [('scorecards', 'mbcx'), ('organization', 'maintenance', 'subcontractors')]:
        draft = _draft(omitted, alternate=alternate, attachment_pages=2)
        # This is the actual private-intake selection, not a synthetic alias.
        draft = replace(draft, profile=starting_design_profile(draft.profile, 'generic'))
        assert draft.profile.template == 'enfra_builtin:standard'
        draft = library.draft_from_dict(library.shared_draft_dict(draft))
        expected = {'water': f'{4 if alternate else 7}. Water Treatment Reports',
                    'capital': f'{10 if alternate else 9}. Priority Capital Renewal List'}
        if alternate:
            expected['accounts_receivable'] = '6. Accounts Receivable'
        labels = {key: f'{number}. {title}' for key, number, title in visible_outline(draft)}
        assert expected.items() <= labels.items()
        preview = Document(BytesIO(section_preview_docx(draft, 'water', asset_loader=_image)))
        assert expected['water'] in [p.text for p in preview.paragraphs]
        package = renderer.generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                                           asset_loader=_image)
        assert package.docx and package.pdf, package.pdf_error
        word = Document(BytesIO(package.docx))
        contents = _contents(word)
        for key, label in expected.items():
            assert contents[anchor_for(key)] == label
        assert all(anchor_for(key) not in contents for key in omitted)
        with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
            outline = {entry[1]: entry[2] for entry in pdf.get_toc()}
            for label in expected.values():
                assert label in outline
                page = outline[label] - 1
                assert label in ' '.join(pdf[page].get_text().split())
                assert any(link.get('page') == page for link in pdf[1].get_links())


@requires_libreoffice
def test_resolved_vendor_activity_and_in_house_maintenance_keep_distinct_design_numbers(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'runtime'))
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setattr(pdf_converter, 'PDF_BACKEND', 'libreoffice')
    omitted = tuple(section.key for section in default_sections()
                    if section.key not in ('activity', 'maintenance'))
    draft = _draft(omitted)
    vendor = 'Synthetic vendor inspected the chilled water pump.'
    draft = replace(draft, blocks=(
        ResolvedBlock('activity_summary', 'This month', text=vendor),
        ResolvedBlock('service_calls', 'This month', rows=(
            ('WO-SYN-01', '2026-11-10', 'Plant', 'In-house filter service', 'TAG-SYN-01'),)),
    ))
    package = renderer.generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    labels = list(_contents(Document(BytesIO(package.docx))).values())
    assert labels == ['2. Monthly Activity Summary', '5. Maintenance Schedule / In-House Maintenance']
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        activity, maintenance = [entry[2] for entry in pdf.get_toc()]
        assert activity < maintenance
        assert vendor in pdf[activity - 1].get_text()
        assert 'WO-SYN-01' not in pdf[activity - 1].get_text()
        assert 'WO-SYN-01' in pdf[maintenance - 1].get_text()
        assert vendor not in pdf[maintenance - 1].get_text()
