"""A failed Starting Report identifies the selected file and keeps recovery intact."""
from hashlib import sha256
from io import BytesIO

from docx import Document
from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_upload as entry


class Upload(BytesIO):
    def __init__(self, name, content):
        super().__init__(content)
        self.name = name
        self.size = len(content)


def source(text):
    document = Document()
    document.add_heading('Synthetic Monthly Report', 0)
    document.add_heading('Activity Summary', 1)
    document.add_paragraph(text)
    output = BytesIO()
    document.save(output)
    return output.getvalue()


def test_failed_first_upload_names_file_and_retry_preserves_existing_review(monkeypatch, tmp_path):
    first = source('Synthetic original activity.')
    replacement = source('Synthetic replacement activity.')
    selected = {'upload': Upload('synthetic-original.docx', first)}
    calls = []
    real_stage = entry._stage

    def stage(upload):
        calls.append(upload.name)
        return real_stage(upload)

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(entry.st, 'file_uploader', lambda *args, **kwargs: selected['upload'])
    monkeypatch.setattr(entry, 'inferred_contracts', lambda inspection, contracts: ())
    monkeypatch.setattr(entry, '_stage', stage)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_entry_upload import render_first_upload
upload, stage, contracts = render_first_upload(lambda key, value: key, ())
st.session_state['visible_digest'] = stage[2].sha256 if stage else ''
''', default_timeout=30).run()
    assert not app.exception
    prior = app.session_state[entry.ENTRY_STAGE]
    app.session_state['synthetic_manual_edit'] = 'Keep this edit.'

    selected['upload'] = Upload(r'C:\synthetic\synthetic-replacement.docx', b'not a Word document')
    app.run()
    assert not app.exception
    assert any('synthetic-replacement.docx' in notice.value for notice in app.warning)
    assert all('C:\\synthetic\\' not in notice.value for notice in app.warning)
    assert app.session_state['visible_digest'] == ''
    assert app.session_state[entry.ENTRY_STAGE][1] == prior[1] and prior[1].exists()
    assert app.session_state['synthetic_manual_edit'] == 'Keep this edit.'

    next(button for button in app.button if button.label == 'Retry report analysis').click().run()
    assert len(calls) == 3
    assert any('synthetic-replacement.docx' in notice.value for notice in app.warning)
    assert app.session_state[entry.ENTRY_STAGE][1] == prior[1] and prior[1].exists()
    assert app.session_state['synthetic_manual_edit'] == 'Keep this edit.'

    selected['upload'] = Upload('synthetic-valid.docx', replacement)
    app.run()
    assert not app.exception
    assert len(calls) == 4 and app.session_state['visible_digest'] == sha256(replacement).hexdigest()
    assert app.session_state['synthetic_manual_edit'] == 'Keep this edit.'
