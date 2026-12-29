"""Private carry-forward keeps its exact original in disposable storage."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest

from app import monthly_report_library as library
from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_followups import carry_over_proposals, confirmation
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_private_build import (builtin_plans, generate_reviewed,
    read_reviewed_intake, review_prepared, starting_draft)
from app.monthly_report_private_starting_reference import starting_reference
from app.monthly_report_sections import section_reviews
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_start_proposals import _source
from tests.test_monthly_report_start_import import start_app


def _files(root):
    return {str(path.relative_to(root)): sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def prepared(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'shared'))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    path = _source(tmp_path, profile)
    inspection = inspect_docx(path)
    period = ReportPeriod(2026, 9)
    analysis = analyze_starting_report(inspection, profile, period)
    plans = automatic_section_plans(inspection, analysis)
    plans = builtin_plans(section_reviews(inspection), plans, inspection, analysis.site_relation)
    assert plans is not None
    draft, assets = starting_draft(path, inspection, profile, period, 'Synthetic reviewer', plans,
        source_period=ReportPeriod(*analysis.source_period), proposal_analysis=analysis,
        source_filename=path.name)
    assert len(draft.follow_ups) == 2
    reference = starting_reference(path, draft, inspection.sha256)
    return draft, assets, reference, path


def _confirm(draft):
    draft = carry_over_proposals(draft)
    return replace(draft, follow_ups=tuple(replace(item,
        reviewed_fingerprint=confirmation(item, draft.period)) for item in draft.follow_ups))


@requires_libreoffice
def test_private_starting_proposals_generate_without_shared_report_writes(prepared):
    draft, assets, reference, path = prepared
    before = _files(library._root())
    original = path.read_bytes()
    _, checks = review_prepared(draft, (), reference_assets=assets, starting_reference=reference)
    assert not [check for check in checks if check.code == 'follow_up' and check.blocking]
    _, checks = review_prepared(carry_over_proposals(draft), (),
                                reference_assets=assets, starting_reference=reference)
    assert sum(check.code == 'follow_up' and check.blocking for check in checks) >= 2
    draft = _confirm(draft)
    identity, checks = review_prepared(draft, (), reference_assets=assets, starting_reference=reference)
    assert not [check for check in checks if check.blocking]
    package = generate_reviewed(draft, (), reference_assets=assets, starting_reference=reference,
                                expected_fingerprint=identity, acknowledged_fingerprint=identity)
    assert package.pdf and package.pdf.startswith(b'%PDF-')
    document = Document(BytesIO(package.docx))
    text = '\n'.join(paragraph.text for paragraph in document.paragraphs)
    assert 'Replace synthetic valve' in text and 'Inspect synthetic fan' in text
    assert '$1200' not in text and '$2500' not in text
    with ZipFile(BytesIO(package.docx)) as output:
        xml = b'\n'.join(output.read(name) for name in output.namelist() if name.endswith(('.xml', '.rels')))
    assert b'$1200' not in xml and b'$2500' not in xml
    after = _files(library._root())
    assert {name: after[name] for name in before} == before
    assert all(name.startswith('render-jobs/') and digest == sha256(b'').hexdigest()
               for name, digest in after.items() if name not in before)
    assert path.read_bytes() == original


def test_private_reference_refuses_changed_original_scope_or_metadata(prepared):
    draft, assets, reference, path = prepared
    with pytest.raises(ValueError, match='source files differ'):
        review_prepared(draft, (), reference_assets=assets)
    foreign = replace(draft, profile=replace(draft.profile, contract='Other synthetic contract'))
    with pytest.raises(ValueError, match='sites, month or design changed'):
        review_prepared(foreign, (), reference_assets=assets, starting_reference=reference)
    changed = replace(draft, sources=(replace(draft.sources[0], page_texts=('Different evidence',)),))
    with pytest.raises(ValueError, match='evidence changed'):
        review_prepared(changed, (), reference_assets=assets, starting_reference=reference)
    path.write_bytes(path.read_bytes() + b' changed')
    with pytest.raises(ValueError, match='starting report changed'):
        review_prepared(draft, (), reference_assets=assets, starting_reference=reference)


def test_private_start_rejects_a_different_confirmed_source_month(prepared):
    draft, _, _, path = prepared
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, draft.profile, draft.period)
    plans = automatic_section_plans(inspection, analysis)
    plans = builtin_plans(section_reviews(inspection), plans, inspection, analysis.site_relation)
    with pytest.raises(ValueError, match='month changed'):
        starting_draft(path, inspection, draft.profile, draft.period, 'Synthetic reviewer', plans,
                       source_period=ReportPeriod(2026, 7), proposal_analysis=analysis, source_filename=path.name)


def test_private_export_rechecks_original_after_review(prepared):
    draft, assets, reference, path = prepared
    draft = _confirm(draft)
    identity, checks = review_prepared(draft, (), reference_assets=assets, starting_reference=reference)
    assert not [check for check in checks if check.blocking]
    path.write_bytes(path.read_bytes() + b' changed')
    with pytest.raises(ValueError, match='starting report changed'):
        generate_reviewed(draft, (), reference_assets=assets, starting_reference=reference,
                          expected_fingerprint=identity, acknowledged_fingerprint=identity)


def test_private_export_refuses_original_changed_during_generation(prepared, monkeypatch):
    from app import monthly_report_docx
    draft, assets, reference, path = prepared
    draft = _confirm(draft)
    identity, checks = review_prepared(draft, (), reference_assets=assets, starting_reference=reference)
    assert not [check for check in checks if check.blocking]
    def changed_during_render(*args, **kwargs):
        path.write_bytes(path.read_bytes() + b' changed during generation')
        return object()
    monkeypatch.setattr(monthly_report_docx, 'generate_report', changed_during_render)
    with pytest.raises(ValueError, match='starting report changed'):
        generate_reviewed(draft, (), reference_assets=assets, starting_reference=reference,
                          expected_fingerprint=identity, acknowledged_fingerprint=identity)


def test_duplicate_previous_report_upload_is_not_new_evidence(prepared):
    draft, assets, reference, path = prepared
    upload = BytesIO(path.read_bytes())
    upload.name = 'same-original.docx'
    intake = read_reviewed_intake(draft.profile, (upload,))
    _, checks = review_prepared(carry_over_proposals(draft), (upload,),
                                reference_assets=assets, intake=intake,
                                starting_reference=reference)
    assert any(check.code == 'follow_up' for check in checks)
    with pytest.raises(ValueError, match='reference evidence'):
        review_prepared(draft, (upload,), reference_assets=assets, intake=intake,
                        starting_reference=reference,
                        page_destinations=((reference.source_id, 'proposals', 1),))


@requires_libreoffice
def test_private_interface_confirms_carried_proposals_before_download(prepared):
    from streamlit.testing.v1 import AppTest
    draft, assets, reference, _ = prepared
    before = _files(library._root())

    def app():
        import streamlit as st
        from app.monthly_report_staged_private_ui import render
        def seed(chart, design):
            return st.session_state['input_draft'], st.session_state['assets'], st.session_state['reference']
        render(st, 'synthetic-proposals', seed, container_key='private-proposals',
               design_options=(('generic', 'Generic built-in design'),))

    at = AppTest.from_function(app, default_timeout=30)
    at.session_state['input_draft'], at.session_state['assets'], at.session_state['reference'] = draft, assets, reference
    at.run()
    next(button for button in at.button if button.label == 'Start a private copy').click().run()
    assert any(item.value.strip() == 'None' for item in at.markdown)
    next(button for button in at.button
         if button.label == 'Carry over proposals from the previous report').click().run()
    at.run()
    assert not at.exception and len([b for b in at.button if b.label == 'Confirm unchanged']) == 2
    next(button for button in at.button if button.label == 'Update proposal').click().run()
    evidence = next(control for control in at.multiselect if control.label == 'Supporting source pages (optional)')
    assert any(' · item ' in option for option in evidence.options)
    next(button for button in at.button if button.label == 'Confirm update').click().run()
    [button for button in at.button if button.label == 'Confirm unchanged'][1].click().run()
    next(button for button in at.button if button.label == 'Check this private copy').click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    for control in at.checkbox:
        if control.label == 'I checked these warnings':
            control.check().run()
            break
    create = next(button for button in at.button if button.label == 'Create private Word and PDF')
    assert not create.disabled
    create.click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    state = at.session_state['_monthly_staged_private_active']
    package = at.session_state[state['prefix'] + '_package']
    assert package.pdf.startswith(b'%PDF-') and package.docx.startswith(b'PK')
    assert len(at.get('download_button')) == 2
    after = _files(library._root())
    assert {name: after[name] for name in before} == before
    assert all(name.startswith('render-jobs/') and digest == sha256(b'').hexdigest()
               for name, digest in after.items() if name not in before)


@requires_libreoffice
def test_actual_starting_review_offers_private_proposals_without_saving(tmp_path, monkeypatch):
    profile = synthetic_profiles()[0]
    path = _source(tmp_path, profile)
    original = path.read_bytes()
    at = start_app(monkeypatch, tmp_path, path)
    before = _files(library._root())
    next(button for button in at.button if button.label == 'Start a private copy').click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    assert any(item.value.strip() == 'None' for item in at.markdown)
    next(button for button in at.button
         if button.label == 'Carry over proposals from the previous report').click().run()
    at.run()
    assert len([button for button in at.button if button.label == 'Confirm unchanged']) == 2
    next(button for button in at.button if button.label == 'Confirm unchanged').click().run()
    [button for button in at.button if button.label == 'Confirm unchanged'][1].click().run()
    next(button for button in at.button if button.label == 'Check this private copy').click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    for control in at.checkbox:
        if control.label == 'I checked these warnings':
            control.check().run()
            break
    create = next(button for button in at.button if button.label == 'Create private Word and PDF')
    assert not create.disabled
    create.click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    state = at.session_state['_monthly_staged_private_active']
    package = at.session_state[state['prefix'] + '_package']
    assert package.pdf.startswith(b'%PDF-') and package.docx.startswith(b'PK')
    assert not (library._profile_path(profile.contract, profile.key) / 'manifest.json').exists()
    after = _files(library._root())
    assert {name: after[name] for name in before} == before
    assert all(name.startswith('render-jobs/') and digest == sha256(b'').hexdigest()
               for name, digest in after.items() if name not in before)
    assert path.read_bytes() == original
