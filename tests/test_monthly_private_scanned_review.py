"""Synthetic scans require exact, explicit review before private output."""
from dataclasses import replace
from io import BytesIO

import pymupdf
import pytest
from PIL import Image, ImageDraw

from app.monthly_report_content_policy import page_allowed, page_include_overridden
from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, default_sections,
    synthetic_draft, synthetic_profiles,
)
from app.monthly_report_private_build import generate_reviewed, inspect_sources, review_prepared
from app.monthly_report_staged_private_ui import _active_draft, _review_pdf


def scanned_pdf():
    image = Image.new('RGB', (400, 260), 'white')
    ImageDraw.Draw(image).text((20, 60), 'SYNTHETIC PUMP INSPECTION', fill='black')
    png = BytesIO()
    image.save(png, format='PNG')
    with pymupdf.open() as pdf:
        pdf.new_page().insert_image(pymupdf.Rect(50, 50, 450, 310), stream=png.getvalue())
        return pdf.tobytes()


def upload(raw):
    item = BytesIO(raw)
    item.name = 'synthetic-scan.pdf'
    return item


def prepared(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    raw = scanned_pdf()
    contents, errors, _ = inspect_sources(profile, (upload(raw),))
    assert not errors and contents[0].source.needs_vision == (1,)
    source = replace(contents[0].source, facility=profile.facilities[0].key,
                     service_date='2026-09-15')
    evidence = (replace(contents[0], source=source),)
    base = replace(synthetic_draft(profile, ReportPeriod(2026, 9)), sections=default_sections())
    return base, evidence, raw


class Controls:
    def __init__(self):
        self.confirmed = False
        self.clicked = True
        self.destination = 'improvements'
        self.pages = '1'
        self.events = []

    def selectbox(self, label, options, **kwargs):
        return self.destination if label == 'Add checked pages to' else options[0]

    def text_input(self, *args, **kwargs):
        return self.pages

    def checkbox(self, label, *, key):
        self.events.append(('confirmation', label, key))
        return self.confirmed

    def caption(self, *args):
        pass

    def warning(self, *args):
        pass

    def columns(self, number):
        owner = self
        class Column:
            def __init__(self, first): self.first = first
            def button(self, label, *, disabled, **kwargs):
                owner.events.append((label, disabled))
                return self.first and owner.clicked and not disabled
        return Column(True), Column(False)


def test_private_scan_needs_explicit_scoped_review_and_retires_changed_choice(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    source = evidence[0].source
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()

    _review_pdf(st, state, base, evidence, (upload(raw),))
    assert ('Use these reviewed pages', True) in st.events
    assert not state['selections']

    st.confirmed = True
    st.events.clear()
    _review_pdf(st, state, base, evidence, (upload(raw),))
    first_key = next(event[2] for event in st.events if event[0] == 'confirmation')
    draft, routes = _active_draft(base, evidence, state['selections'], '')
    assert routes == ((source.id, 'improvements', 1),)
    assert page_allowed(draft.sources[0], 1, profile=base.profile, destination='improvements')

    # Changing destination requires a fresh confirmation and retires the
    # prior selection, even before the second action is pressed.
    st.destination = 'water_reports'
    st.confirmed = False
    st.events.clear()
    _review_pdf(st, state, base, evidence, (upload(raw),))
    second_key = next(event[2] for event in st.events if event[0] == 'confirmation')
    assert first_key != second_key
    assert not state['selections']


def test_streamlit_private_scan_controls_do_not_keep_unchecked_review(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    app = AppTest.from_string('''
import streamlit as st
from io import BytesIO
from app.monthly_report_staged_private_ui import _active_draft, _review_pdf
item = BytesIO(st.session_state['raw'])
item.name = 'synthetic-scan.pdf'
_review_pdf(st, st.session_state['private_state'], st.session_state['base'],
            st.session_state['evidence'], (item,))
draft, routes = _active_draft(st.session_state['base'], st.session_state['evidence'],
                              st.session_state['private_state']['selections'], '')
st.session_state['routes'] = routes
''', default_timeout=30)
    app.session_state['raw'] = raw
    app.session_state['base'] = base
    app.session_state['evidence'] = evidence
    app.session_state['private_state'] = {'prefix': 'synthetic', 'selections': {}}
    app.run()
    next(item for item in app.text_input if item.label == 'Checked pages').set_value('1').run()
    button = lambda: next(item for item in app.button if item.label == 'Use these reviewed pages')
    confirm = lambda: next(item for item in app.checkbox if item.label.startswith('I checked the flagged pages'))
    assert button().disabled
    confirm().check().run()
    assert not button().disabled
    button().click().run()
    assert app.session_state['routes'] == ((evidence[0].source.id, 'improvements', 1),)
    confirm().uncheck().run()
    assert not app.exception and not app.session_state['routes']


def test_private_scan_confirmation_cannot_be_reused_for_changed_reading(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, evidence, (upload(raw),))
    assert state['selections']
    changed = replace(evidence[0].source, needs_vision=())
    draft, routes = _active_draft(base, (replace(evidence[0], source=changed),), state['selections'], '')
    assert not routes and draft.sources[0].classification == 'Reference only'


def test_private_scan_legacy_or_stale_scope_does_not_grant_visual_review(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    source = evidence[0].source
    legacy = {source.id: ('improvements', (1,), ())}
    draft, routes = _active_draft(base, evidence, legacy, '')
    assert not routes and draft.sources[0].classification == 'Reference only'

    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, evidence, (upload(raw),))
    next_month = replace(base, period=ReportPeriod(2026, 10))
    draft, routes = _active_draft(next_month, evidence, state['selections'], '')
    assert not routes and draft.sources[0].classification == 'Reference only'


def test_private_scan_review_does_not_follow_changed_site_identity(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, evidence, (upload(raw),))
    facility = replace(base.profile.facilities[0], title='Different synthetic campus')
    changed = replace(base, profile=replace(base.profile, facilities=(facility,)))
    draft, routes = _active_draft(changed, evidence, state['selections'], '')
    assert not routes and draft.sources[0].classification == 'Reference only'


def test_priced_private_source_cannot_be_selected_with_a_visual_receipt(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    source = replace(evidence[0].source, page_texts=('Invoice amount: $900',))
    content = replace(evidence[0], source=source)
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, (content,), (upload(raw),))
    assert not state['selections']
    assert ('Use these reviewed pages', True) in st.events


def test_private_scan_review_retains_known_source_date_warning(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    source = replace(evidence[0].source, service_date='2026-08-15')
    evidence = (replace(evidence[0], source=source),)
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, evidence, (upload(raw),))
    draft, routes = _active_draft(base, evidence, state['selections'], '')
    assert routes
    _, checks = review_prepared(draft, (upload(raw),), page_destinations=routes)
    assert any(check.code == 'source_period' for check in checks)


def test_reviewed_private_scan_reaches_word_and_pdf_without_shared_report_writes(monkeypatch, tmp_path):
    from hashlib import sha256
    from zipfile import ZipFile
    from app import monthly_report_library as library, monthly_report_start, reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    section = SectionSpec('activity', '2', 'Activity', (BlockSpec('improvements', 'image_grid'),))
    base = ReportDraft(base.profile, base.period, 'Synthetic reviewer', (section,),
                       (ResolvedBlock('improvements', 'This month'),))
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, evidence, (upload(raw),))
    draft, routes = _active_draft(base, evidence, state['selections'], '')
    def shared_files():
        return {path.relative_to(tmp_path): sha256(path.read_bytes()).hexdigest()
                for path in tmp_path.rglob('*') if path.is_file()}
    before = shared_files()
    def forbidden(*args, **kwargs):
        pytest.fail('A private build must not publish shared report state.')
    monkeypatch.setattr(library, 'save_snapshot', forbidden)
    monkeypatch.setattr(library, 'save_import', forbidden)
    monkeypatch.setattr(monthly_report_start, 'save_design_start', forbidden)
    fingerprint, checks = review_prepared(draft, (upload(raw),), page_destinations=routes)
    assert not [check for check in checks if check.blocking]
    package = generate_reviewed(draft, (upload(raw),), page_destinations=routes,
                                expected_fingerprint=fingerprint, acknowledged_fingerprint=fingerprint)
    assert package.docx.startswith(b'PK') and package.pdf.startswith(b'%PDF-')
    # The page reaches both outputs; its automatic file-name label does not (#1780).
    with ZipFile(BytesIO(package.docx)) as word:
        assert b'synthetic-scan.pdf' not in word.read('word/document.xml')
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        assert any(page.get_image_info() for page in pdf)
        assert not any('synthetic-scan.pdf' in page.get_text() for page in pdf)
    after = shared_files()
    assert {path: after[path] for path in before} == before
    assert all(path.parts[:2] == ('monthly_reports', 'render-jobs')
               and digest == sha256(b'').hexdigest()
               for path, digest in after.items() if path not in before)


def test_private_build_rejects_changed_visual_reading_identity(monkeypatch, tmp_path):
    base, evidence, raw = prepared(monkeypatch, tmp_path)
    altered = replace(evidence[0].source, needs_vision=(), classification='Reference only')
    draft = replace(base, sources=(altered,))
    with pytest.raises(ValueError, match='differ from the reviewed'):
        review_prepared(draft, (upload(raw),))


def test_private_numeric_page_requires_deliberate_page_override(monkeypatch, tmp_path):
    from app import reference_preview
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((50, 50), '12.5   35.2   100.1')
        raw = pdf.tobytes()
    contents, errors, _ = inspect_sources(profile, (upload(raw),))
    assert not errors
    source = replace(contents[0].source, facility=profile.facilities[0].key,
                     service_date='2026-09-15')
    evidence = (replace(contents[0], source=source),)
    base = replace(synthetic_draft(profile, ReportPeriod(2026, 9)), sections=default_sections())
    state = {'prefix': 'synthetic', 'selections': {}}
    st = Controls()
    st.confirmed = True
    _review_pdf(st, state, base, evidence, (upload(raw),))
    draft, routes = _active_draft(base, evidence, state['selections'], '')
    assert routes == ((source.id, 'improvements', 1),)
    assert page_include_overridden(draft.sources[0], 1)
    assert page_allowed(draft.sources[0], 1, profile=profile, destination='improvements')
