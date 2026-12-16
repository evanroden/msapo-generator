"""A private output cannot stay current after its reviewed source changes."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

import pymupdf
from streamlit.testing.v1 import AppTest

from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles,
)


class MutableUpload(BytesIO):
    name = 'synthetic-source.pdf'
    file_id = 'synthetic-stable-upload-id'

    def __init__(self, raw):
        super().__init__(raw)
        self.size = len(raw)

    def replace_same_size(self, raw):
        assert len(raw) == self.size
        self.seek(0)
        self.write(raw)
        self.truncate()
        self.seek(0)


def test_changed_same_metadata_source_retires_private_download_and_can_be_reread(monkeypatch, tmp_path):
    import streamlit as st
    from app import monthly_report_output_ui, monthly_report_staged_private_ui, reference_preview
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    monkeypatch.setattr(monthly_report_output_ui, 'render_current_session_pdf_preview', lambda *args, **kwargs: None)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 50), 'Synthetic technical source: pump checked.')
        original = pdf.tobytes() + b'\nA'
    changed = original[:-1] + b'B'
    item = MutableUpload(original)
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [item])
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    section = SectionSpec('activity', '2', 'Activity', (BlockSpec('activity_summary', 'rich_text'),))
    base = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer', (section,),
                       (ResolvedBlock('activity_summary', 'This month', text='Reviewed synthetic activity.'),))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_staged_private_ui import render
render(st, 'synthetic-scope', lambda: (st.session_state['base'], ()),
       container_key='synthetic_private_stage')
''', default_timeout=30)
    app.session_state['base'] = base
    app.run()
    def button(label):
        return next(value for value in app.button if value.label == label)
    button('Start a private copy').click().run()
    button('Read the current files').click().run()
    button('Check this private copy').click().run()
    if any(value.label == 'I checked these warnings' for value in app.checkbox):
        next(value for value in app.checkbox if value.label == 'I checked these warnings').check().run()
    button('Create private Word and PDF').click().run()
    assert not app.exception and len(app.get('download_button')) == 2
    state = app.session_state['_monthly_staged_private_active']
    prefix = state['prefix']
    source = state['intake'].contents[0].source
    state['selections'][source.id] = 'reference'
    original_upload_identity = state['upload_key']
    assert prefix + '_package' in app.session_state

    item.replace_same_size(changed)
    app.run()
    state = app.session_state['_monthly_staged_private_active']
    assert state['upload_key'] == original_upload_identity
    assert not app.exception and len(app.get('download_button')) == 0
    assert prefix + '_package' not in app.session_state
    assert not state['selections'] and 'checked' not in state
    assert button('Read the current files again')

    original_read = monthly_report_staged_private_ui.read_reviewed_intake
    def interrupted(*args, **kwargs):
        raise OSError('Synthetic interrupted read')
    monkeypatch.setattr(monthly_report_staged_private_ui, 'read_reviewed_intake', interrupted)
    button('Read the current files again').click().run()
    assert any('Synthetic interrupted read' in error.value for error in app.error)
    assert len(app.get('download_button')) == 0 and button('Read the current files again')
    monkeypatch.setattr(monthly_report_staged_private_ui, 'read_reviewed_intake', original_read)
    button('Read the current files again').click().run()
    state = app.session_state['_monthly_staged_private_active']
    assert not app.exception and state['intake'].contents[0].source.sha256 == sha256(changed).hexdigest()
    assert len(app.get('download_button')) == 0


def test_rereading_changed_source_preserves_unchanged_sibling_decision(monkeypatch, tmp_path):
    import streamlit as st
    from app import reference_preview
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kwargs: None)
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 50), 'Synthetic source for two-file intake.')
        original = pdf.tobytes() + b'\nA'
    changed = original[:-1] + b'B'
    first, second = MutableUpload(original), MutableUpload(original[:-1] + b'C')
    second.name = 'synthetic-sibling.pdf'
    second.file_id = 'synthetic-other-upload-id'
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [first, second])
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    section = SectionSpec('activity', '2', 'Activity', (BlockSpec('activity_summary', 'rich_text'),))
    base = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer', (section,),
                       (ResolvedBlock('activity_summary', 'This month', text='Reviewed synthetic activity.'),))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_staged_private_ui import render
render(st, 'synthetic-scope', lambda: (st.session_state['base'], ()),
       container_key='synthetic_private_stage')
''', default_timeout=30)
    app.session_state['base'] = base
    app.run()
    button = lambda label: next(value for value in app.button if value.label == label)
    button('Start a private copy').click().run()
    button('Read the current files').click().run()
    state = app.session_state['_monthly_staged_private_active']
    by_name = {content.source.filename: content.source for content in state['intake'].contents}
    first_source, sibling = by_name[first.name], by_name[second.name]
    state['selections'][first_source.id] = 'reference'
    state['selections'][sibling.id] = 'reference'
    next(box for box in app.selectbox if box.label == 'PDF pages to review').set_value(first_source.id).run()
    first.replace_same_size(changed)
    app.run()
    state = app.session_state['_monthly_staged_private_active']
    assert state['selections'] == {sibling.id: 'reference'}
    button('Read the current files again').click().run()
    state = app.session_state['_monthly_staged_private_active']
    assert not app.exception and state['selections'] == {sibling.id: 'reference'}
    assert {content.source.sha256 for content in state['intake'].contents} == {
        sha256(changed).hexdigest(), sha256(second.getvalue()).hexdigest()}
