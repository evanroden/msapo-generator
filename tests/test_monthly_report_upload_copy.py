"""Copy-only monthly evidence controls remain usable with help collapsed."""

from streamlit.testing.v1 import AppTest


SOURCE_APP = """
import streamlit as st
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_upload_ui import render_uploads

def field(key, default):
    st.session_state.setdefault(key, default)
    return key

render_uploads(synthetic_profiles()[0], ReportPeriod(2026, 9), "copy_test", field)
"""

PHOTO_APP = """
import streamlit as st
from app.monthly_report_model import ReportPeriod, synthetic_profiles, synthetic_draft, ResolvedBlock
from app.monthly_report_visual_ui import edit_photos

def field(key, default):
    st.session_state.setdefault(key, default)
    return key

profile = synthetic_profiles()[0]
draft = synthetic_draft(profile, ReportPeriod(2026, 9))
block = ResolvedBlock("improvements", "This month")
edit_photos(draft, block, "copy_test", {}, field, show_preview=False)
"""


def test_optional_source_workspace_keeps_upload_and_limit_details(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    app = AppTest.from_string(SOURCE_APP, default_timeout=20).run()
    assert not app.exception
    assert any(w.label == "Monthly source files" for w in app.get("file_uploader"))
    assert any(w.label == "File formats and limits" for w in app.expander)
    assert any(w.label == "Synthetic CMMS column example" for w in app.expander)
    assert any("PDF, Word, Excel, photos and email files" in w.value
               for w in app.get("caption"))
    assert not any("Files are stored with this profile on the persistent disk"
                   in w.value for w in app.get("caption"))


def test_empty_photo_workspace_has_one_visible_label_and_no_reassurance(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    app = AppTest.from_string(PHOTO_APP, default_timeout=20).run()
    assert not app.exception
    assert sum(w.label == "Add photos" for w in app.expander) == 1
    # Empty intake is directly available; the single label and quiet copy stay.
    assert next(w for w in app.expander if w.label == "Add photos").proto.expanded is True
    assert any(w.label == "Progress photos" for w in app.get("file_uploader"))
    assert not any("Add photos when you have them" in w.value for w in app.info)


def test_source_batch_reports_partial_email_instead_of_finished_success(monkeypatch, tmp_path):
    from email.message import EmailMessage
    from io import BytesIO
    from app import monthly_report_upload_ui as ui

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    email = EmailMessage()
    email['Subject'] = 'Synthetic inspection'
    email.set_content('Synthetic source message')
    email.add_attachment(b'unsupported attachment', maintype='application', subtype='octet-stream',
                         filename='attachment.bin')
    raw = email.as_bytes()
    picked = BytesIO(raw)
    picked.name, picked.size = 'synthetic.eml', len(raw)
    monkeypatch.setattr(ui.st, 'file_uploader', lambda label, *args, **kwargs:
                        [picked] if label == 'Monthly source files' else [])
    app = AppTest.from_string(SOURCE_APP, default_timeout=30).run()
    next(button for button in app.button if button.label == 'Read monthly files').click().run()
    assert not app.exception
    assert any('attachment.bin' in warning.value and 'separate file' in warning.value
               for warning in app.warning)
    assert any(item.label == 'Some items need attention.' for item in app.get('status'))
    assert not any(item.label.startswith('Finished processing') for item in app.get('status'))


def test_source_batch_marks_unread_forwarded_email_as_needing_attention(monkeypatch, tmp_path):
    from email.message import EmailMessage
    from io import BytesIO
    from app import monthly_report_upload_ui as ui

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    inner = EmailMessage()
    inner['Subject'] = 'Synthetic forwarded message'
    inner.set_content('Synthetic forwarded text')
    email = EmailMessage()
    email['Subject'] = 'Synthetic outer message'
    email.set_content('Synthetic outer text')
    email.add_attachment(inner, subtype='rfc822', filename='forwarded.eml')
    raw = email.as_bytes()
    picked = BytesIO(raw)
    picked.name, picked.size = 'outer.eml', len(raw)
    monkeypatch.setattr(ui.st, 'file_uploader', lambda label, *args, **kwargs:
                        [picked] if label == 'Monthly source files' else [])
    app = AppTest.from_string(SOURCE_APP, default_timeout=30).run()
    next(button for button in app.button if button.label == 'Read monthly files').click().run()
    assert not app.exception
    assert any('Nested email retained' in warning.value for warning in app.warning)
    assert any(item.label == 'Some items need attention.' for item in app.get('status'))
