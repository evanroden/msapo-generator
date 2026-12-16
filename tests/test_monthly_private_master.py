"""Private builds use a proved installed master without changing shared files."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_designs as designs, monthly_report_library as library
from app.monthly_report_model import (ReportDraft, ReportPeriod, ResolvedBlock,
                                      default_sections, synthetic_profiles)
from app.monthly_report_private_build import generate_reviewed, review_prepared, temporary_library
from app.monthly_report_private_master import freeze_master
from test_monthly_report_designs import master_reference
from test_monthly_report_master_install_compat import alternate, edit_package
from tests.conftest import requires_libreoffice


def _shared_files(root):
    return {str(path.relative_to(root)): sha256(path.read_bytes()).hexdigest()
            for path in root.rglob('*') if path.is_file()}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'shared'))
    original = master_reference(tmp_path)
    edit_package(original, lambda root, parts: alternate(root))
    pin = designs.install_master(original, actor='Synthetic reviewer', expected_revision=0)
    profile = designs.pin(synthetic_profiles()[0], latest_master=True)
    assert profile.template == designs.MASTER_PREFIX + pin
    return profile


def _draft(profile):
    section = next(section for section in default_sections() if section.key == 'activity')
    return ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer', (section,),
                       (ResolvedBlock('activity_summary', 'This month',
                                      text='Synthetic current inspection.'),), synthetic=True)


def test_private_master_stages_exact_recorded_bytes_and_leaves_shared_state(installed):
    profile = installed
    root = library._root()
    before = _shared_files(root)
    original = designs.source_for(profile).read_bytes()
    prepared = designs.render_source_for(profile).read_bytes()
    assert original != prepared
    frozen = freeze_master(profile)
    with temporary_library(prepare=frozen.stage):
        assert library._root() != root
        assert designs.source_for(profile).read_bytes() == original
        assert designs.render_source_for(profile).read_bytes() == prepared
        private_root = library._root()
    frozen.verify_current()
    assert not private_root.exists()
    assert _shared_files(root) == before


def test_private_master_refuses_missing_or_changed_preparation(installed):
    profile = installed
    frozen = freeze_master(profile)
    working = designs.render_source_for(profile)
    working.unlink()
    with pytest.raises(ValueError, match='working copy|unavailable'):
        freeze_master(profile)
    with pytest.raises(ValueError, match='unavailable|changed'):
        frozen.verify_current()


@requires_libreoffice
def test_private_master_build_uses_exact_review_and_creates_real_outputs(installed):
    profile = installed
    draft = _draft(profile)
    shared = library._root()
    before = _shared_files(shared)
    reviewed, checks = review_prepared(draft, ())
    assert reviewed != draft.fingerprint
    assert not [check for check in checks if check.blocking]
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(draft, (), expected_fingerprint='0' * 64)
    package = generate_reviewed(draft, (), expected_fingerprint=reviewed,
                                acknowledged_fingerprint=reviewed)
    assert package.pdf and package.pdf.startswith(b'%PDF-')
    document = Document(BytesIO(package.docx))
    assert any('Synthetic current inspection.' in paragraph.text for paragraph in document.paragraphs)
    after = _shared_files(shared)
    assert {path: after[path] for path in before} == before
    assert all(path.startswith('render-jobs/') and digest == sha256(b'').hexdigest()
               for path, digest in after.items() if path not in before)


def test_private_review_invalidates_if_master_metadata_changes(installed):
    draft = _draft(installed)
    reviewed, _ = review_prepared(draft, ())
    pin = designs.fingerprint(installed)
    metadata_path = library._root() / 'designs' / 'master' / 'metadata' / (pin + '.json')
    metadata = library._read(metadata_path)
    library._atomic_write(metadata_path, library._store_json_bytes({**metadata, 'synthetic_marker': 'changed'}))
    with pytest.raises(ValueError, match='changed after review'):
        generate_reviewed(draft, (), expected_fingerprint=reviewed,
                          acknowledged_fingerprint=reviewed)


def test_private_design_choices_never_replace_or_guess_a_master_pin(installed):
    from app.monthly_report_private_build import starting_design_options, starting_design_profile

    assert starting_design_options(installed) == (
        ('master', 'Installed company master'), ('generic', 'Generic built-in design'))
    assert starting_design_profile(installed, 'master') == installed
    generic = starting_design_profile(installed, 'generic')
    assert generic.template == designs.BUILTIN_PREFIX + 'standard'
    assert not generic.imported_from
    unpinned = synthetic_profiles()[0]
    assert starting_design_options(unpinned) == (('generic', 'Generic built-in design'),)
    with pytest.raises(ValueError, match='no longer available'):
        starting_design_profile(unpinned, 'master')


def _starting_ui(profile, tmp_path, *, standard_contacts=False):
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_model import ReportPeriod
    from app.monthly_report_sections import section_reviews
    from app.monthly_report_private_build import builtin_plans
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
    from test_monthly_report_start_import import report_file

    path = report_file(tmp_path, month='August 2026', activity=('Old synthetic work.',))
    if standard_contacts:
        from docx.shared import Inches
        source = Document(path)
        table = source.tables[0]
        for _ in range(3):
            table.add_column(Inches(1))
        for row, values in zip(table.rows, (
                ('Facility', 'Role', 'Name', 'Phone', 'Email'),
                ('Demo North', 'Engineer', 'Synthetic Contact', '202-555-0100', 'test@example.invalid'))):
            for cell, value in zip(row.cells, values):
                cell.text = value
        source.save(path)
    inspection = inspect_docx(path)
    target = ReportPeriod(2026, 9)
    analysis = analyze_starting_report(inspection, profile, target)
    plans = automatic_section_plans(inspection, analysis)
    plans = builtin_plans(section_reviews(inspection), plans, inspection, analysis.site_relation)
    assert plans is not None

    def app():
        import streamlit as st
        from app.monthly_report_private_build import (starting_design_options,
            starting_design_profile, starting_draft)
        from app.monthly_report_staged_private_ui import render

        profile = st.session_state['input_profile']
        def seed(chart_choice, design_choice):
            return starting_draft(st.session_state['input_path'], st.session_state['inspection'],
                starting_design_profile(profile, design_choice), st.session_state['period'],
                'Synthetic reviewer', st.session_state['plans'],
                source_period=st.session_state['source_period'])
        render(st, 'synthetic-scope', seed, container_key='private-test',
               design_options=starting_design_options(profile))

    at = AppTest.from_function(app, default_timeout=20)
    at.session_state['input_profile'] = profile
    at.session_state['input_path'] = path
    at.session_state['inspection'] = inspection
    at.session_state['period'] = target
    at.session_state['source_period'] = ReportPeriod(*analysis.source_period)
    at.session_state['plans'] = plans
    return at, path


def test_staged_private_ui_uses_explicit_master_and_generic_choices(installed, tmp_path):
    at, path = _starting_ui(installed, tmp_path)
    before = _shared_files(library._root())
    original = path.read_bytes()
    at.run()
    assert not at.exception
    assert at.radio[0].value == 'master'
    next(b for b in at.button if b.label == 'Start a private copy').click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    state = at.session_state['_monthly_staged_private_active']
    assert state['draft'].profile == installed
    assert state['design_label'] == 'Installed company master'
    assert any(b.key == 'contact_matrix' for b in state['draft'].blocks)
    next(b for b in at.button if b.label == 'Close this private copy').click().run()
    at.run()  # Closing retires the current copy; the next paint offers a new one.
    at.radio[0].set_value('generic').run()
    next(b for b in at.button if b.label == 'Start a private copy').click().run()
    assert not at.exception and not at.error
    state = at.session_state['_monthly_staged_private_active']
    assert state['draft'].profile.template == designs.BUILTIN_PREFIX + 'standard'
    assert state['design_label'] == 'Generic built-in design'
    assert _shared_files(library._root()) == before and path.read_bytes() == original


def test_missing_master_fails_closed_and_generic_requires_explicit_choice(installed, tmp_path):
    at, _ = _starting_ui(installed, tmp_path)
    designs.render_source_for(installed).unlink()
    before = _shared_files(library._root())
    at.run()
    next(b for b in at.button if b.label == 'Start a private copy').click().run()
    assert not at.exception
    assert any('working copy' in item.value or 'unavailable' in item.value for item in at.error)
    assert '_monthly_staged_private_active' not in at.session_state
    at.radio[0].set_value('generic').run()
    next(b for b in at.button if b.label == 'Start a private copy').click().run()
    assert not at.exception and not at.error
    assert at.session_state['_monthly_staged_private_active']['design_label'] == 'Generic built-in design'
    assert _shared_files(library._root()) == before


@requires_libreoffice
def test_staged_master_ui_produces_real_downloads_without_shared_report_changes(installed, tmp_path):
    at, path = _starting_ui(installed, tmp_path, standard_contacts=True)
    before = _shared_files(library._root())
    original = path.read_bytes()
    at.run()
    next(b for b in at.button if b.label == 'Start a private copy').click().run()
    next(t for t in at.text_area if t.label.startswith('Reviewed notes')).set_value(
        'Synthetic current inspection.').run()
    next(b for b in at.button if b.label == 'Check this private copy').click().run()
    assert not at.exception and not at.error
    for control in at.checkbox:
        if control.label == 'I checked these warnings':
            control.check().run()
            break
    create = next(b for b in at.button if b.label == 'Create private Word and PDF')
    assert not create.disabled
    create.click().run()
    assert not at.exception and not at.error, [item.value for item in at.error]
    state = at.session_state['_monthly_staged_private_active']
    package = at.session_state[state['prefix'] + '_package']
    assert package.pdf.startswith(b'%PDF-') and package.docx.startswith(b'PK')
    document = Document(BytesIO(package.docx))
    assert any('Synthetic current inspection.' in p.text for p in document.paragraphs)
    assert any('Synthetic Contact' in cell.text for table in document.tables
               for row in table.rows for cell in row.cells)
    assert len(at.get('download_button')) == 2
    after = _shared_files(library._root())
    assert {name: after[name] for name in before} == before
    assert all(name.startswith('render-jobs/') and digest == sha256(b'').hexdigest()
               for name, digest in after.items() if name not in before)
    assert path.read_bytes() == original
