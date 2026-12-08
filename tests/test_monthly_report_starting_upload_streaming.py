"""The ordinary Starting Report pickers hash uploads without copying them."""
from hashlib import sha256
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_section_ui as section_ui
from app.monthly_report_model import synthetic_profiles


class StreamingUpload(BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.name = 'synthetic-starting-report.docx'
        self.size = len(data)
        self.largest_read = 0

    def getvalue(self):
        raise AssertionError('The ordinary picker must not materialize the whole upload.')

    def read(self, size=-1):
        assert 0 < size <= 1024 * 1024, 'Starting Report reads must be bounded.'
        self.largest_read = max(self.largest_read, size)
        return super().read(size)


def source_bytes(note='Invented monthly activity starts fresh.'):
    document = Document()
    document.add_heading(synthetic_profiles()[0].facilities[0].title, 0)
    document.add_paragraph('August 2026 Monthly Report')
    document.add_heading('2 Monthly Activity Summary', 1)
    document.add_paragraph(note)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


@pytest.mark.parametrize('entry_failed', [False, True], ids=['ordinary-picker', 'failed-first-picker'])
def test_starting_picker_hashes_in_chunks_and_preserves_the_existing_review(monkeypatch, tmp_path, entry_failed):
    data = source_bytes()
    upload = StreamingUpload(data)
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    original = section_ui.st.file_uploader
    monkeypatch.setattr(section_ui.st, 'file_uploader',
                        lambda label, *args, **kwargs: upload if label == 'Starting report'
                        else original(label, *args, **kwargs))
    section_ui._synthetic_streaming_upload = upload
    try:
        app = AppTest.from_string(f'''
import streamlit as st
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_ui import render_section_setup, _synthetic_streaming_upload
from app.monthly_report_ui import _field
profile = synthetic_profiles()[0]
if {entry_failed!r}:
    st.session_state['report_entry_failed_digest'] = {sha256(data).hexdigest()!r}
render_section_setup(profile.contract, ReportPeriod(2026, 9), 'Synthetic Editor', _field,
                     identity=profile, entry_active={entry_failed!r},
                     entry_upload=_synthetic_streaming_upload if {entry_failed!r} else None)
''', default_timeout=30).run()
        assert not app.exception, [exception.message for exception in app.exception]
        assert upload.largest_read and upload.largest_read <= 1024 * 1024
        if not entry_failed:
            from app.monthly_report_editor import _signature
            from app.monthly_report_model import ReportPeriod
            profile = synthetic_profiles()[0]
            key = 'report_setup_' + _signature((profile.contract, profile.key, ReportPeriod(2026, 9).key)) + '_stage'
            prior = app.session_state[key]
            assert prior[2].sha256 == sha256(data).hexdigest()
            assert any(button.label == 'Continue to this month’s updates' for button in app.button)
            app.run()
            assert not app.exception and app.session_state[key] is prior
    finally:
        del section_ui._synthetic_streaming_upload


def test_changed_upload_during_staging_cannot_replace_the_prior_review(monkeypatch, tmp_path):
    from app.monthly_report_editor import _signature
    from app.monthly_report_model import ReportPeriod

    first = source_bytes('First invented report.')
    selected = {'upload': StreamingUpload(first)}
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    original_picker = section_ui.st.file_uploader
    monkeypatch.setattr(section_ui.st, 'file_uploader',
                        lambda label, *args, **kwargs: selected['upload'] if label == 'Starting report'
                        else original_picker(label, *args, **kwargs))
    app = AppTest.from_string("""
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
profile = synthetic_profiles()[0]
render_section_setup(profile.contract, ReportPeriod(2026, 9), 'Synthetic Editor', _field, identity=profile)
""", default_timeout=30).run()
    assert not app.exception
    profile = synthetic_profiles()[0]
    key = 'report_setup_' + _signature((profile.contract, profile.key, ReportPeriod(2026, 9).key)) + '_stage'
    prior = app.session_state[key]
    assert prior[2].sha256 == sha256(first).hexdigest()

    changed = source_bytes('Changed invented report.')
    selected['upload'] = StreamingUpload(source_bytes('Replacement before change.'))
    native_stage = section_ui._stage

    def changing_stage(upload):
        upload.seek(0)
        upload.truncate()
        upload.write(changed)
        upload.size = len(changed)
        return native_stage(upload)

    monkeypatch.setattr(section_ui, '_stage', changing_stage)
    app.run()
    assert not app.exception
    assert app.session_state[key][2].sha256 == prior[2].sha256
    assert prior[1].exists()
    assert any('changed while it was being read' in warning.value for warning in app.warning)


@pytest.mark.parametrize('failure', ['oversized', 'unreadable'])
def test_unreadable_selection_keeps_prior_review_and_offers_retry(monkeypatch, tmp_path, failure):
    from app import monthly_report_entry_upload as entry
    from app.monthly_report_editor import _signature
    from app.monthly_report_model import ReportPeriod

    first = source_bytes('First invented report.')
    selected = {'upload': StreamingUpload(first)}
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    original_picker = section_ui.st.file_uploader
    monkeypatch.setattr(section_ui.st, 'file_uploader',
                        lambda label, *args, **kwargs: selected['upload'] if label == 'Starting report'
                        else original_picker(label, *args, **kwargs))
    app = AppTest.from_string("""
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
profile = synthetic_profiles()[0]
render_section_setup(profile.contract, ReportPeriod(2026, 9), 'Synthetic Editor', _field, identity=profile)
""", default_timeout=30).run()
    assert not app.exception
    profile = synthetic_profiles()[0]
    key = 'report_setup_' + _signature((profile.contract, profile.key, ReportPeriod(2026, 9).key)) + '_stage'
    prior = app.session_state[key]

    class BrokenUpload(StreamingUpload):
        def read(self, size=-1):
            raise OSError('synthetic read failure')

    if failure == 'oversized':
        monkeypatch.setattr(entry, 'MAX_DOCX_BYTES', len(first))
        rejected = StreamingUpload(first)
        rejected.size = len(first) + 1
    else:
        rejected = BrokenUpload(first)
    selected['upload'] = rejected
    app.run()
    assert not app.exception
    assert app.session_state[key][2].sha256 == prior[2].sha256 and prior[1].exists()
    assert any(button.label == 'Retry report analysis' for button in app.button)
    assert not any(button.label == 'Continue to this month’s updates' for button in app.button)
    assert any('synthetic-starting-report.docx' in warning.value for warning in app.warning)
