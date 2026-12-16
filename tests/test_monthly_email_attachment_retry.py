"""Re-reading a retained email can recover a direct attachment without changing review."""
from dataclasses import replace
from email.message import EmailMessage
from hashlib import sha256

import pytest

from app import monthly_report_sources as sources
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_streamed_upload import ingest_uploaded_selection, upload_failures
from test_monthly_report_streamed_upload import MemoryUpload


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    return synthetic_profiles()[0]


def mail(name='attachment.txt', payload=b'Synthetic attached inspection.'):
    message = EmailMessage()
    message['Subject'] = 'Synthetic email'
    message.set_content('Synthetic email text.')
    message.add_attachment(payload, maintype='application', subtype='octet-stream', filename=name)
    return message.as_bytes()


def test_reselecting_email_retries_failed_direct_attachment_without_overwriting_parent(profile, monkeypatch):
    raw = mail()
    original_ingest = sources.ingest
    failing = {'active': True}
    def ingest(profile, filename, data, **kwargs):
        if filename == 'attachment.txt' and failing['active']:
            failing['active'] = False
            raise ValueError('Synthetic temporary attachment read failure.')
        return original_ingest(profile, filename, data, **kwargs)
    monkeypatch.setattr(sources, 'ingest', ingest)
    first, messages, receipts = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),))
    assert len(first) == 1 and any('attachment.txt' in message for message in messages)
    parent = replace(first[0], source=replace(first[0].source, classification='Vendor service',
                                               vendor='Synthetic reviewed vendor'))
    second, messages, receipts = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),), (parent,))
    assert len(second) == 2 and second[0] == parent
    child = second[1]
    assert child.source.filename == 'attachment.txt'
    assert child.source.attachment_parent_sha256 == sha256(raw).hexdigest()
    assert child.source.attachment_index == 1
    assert sources.source_bytes(profile, child.source) == b'Synthetic attached inspection.'
    assert receipts[0][1] == 'accepted'
    assert not upload_failures(messages, receipts)
    again, _, receipts = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),), second)
    assert again == second and receipts[0][1] == 'duplicate'


def test_reselecting_email_keeps_an_unsupported_attachment_failure_visible(profile):
    raw = mail('unsupported.bin', b'unsupported synthetic file')
    first, _, _ = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),))
    second, messages, receipts = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),), first)
    assert second == first and receipts[0][1] == 'duplicate'
    assert any('unsupported.bin' in message for message in upload_failures(messages, receipts))


def test_changed_staged_email_cannot_replay_different_attachments(profile, tmp_path):
    from app.monthly_report_streamed_upload import StagedUpload
    raw = mail()
    first, _, _ = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),))
    altered = mail('different.txt', b'Different synthetic attachment.')
    path = tmp_path / 'changed-stage'
    path.write_bytes(altered)
    staged = StagedUpload(path, len(altered), sha256(raw).hexdigest())
    result, messages = sources.ingest_batch(profile, (('message.eml', staged),), first)
    assert result == first
    assert any('attachments could not be checked' in message for message in messages)
    assert not any(item.source.filename == 'different.txt' for item in result)


def test_reselecting_email_restores_missing_child_without_losing_its_review(profile):
    raw = mail()
    first, _, _ = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),))
    parent, child = first
    reviewed = replace(child, source=replace(child.source, vendor='Synthetic reviewed vendor'))
    path = sources._path(profile, child.source.sha256, child.source.suffix)
    path.unlink()
    path.write_bytes(b'damaged synthetic copy')
    result, messages, receipts = ingest_uploaded_selection(
        profile, (MemoryUpload('message.eml', raw),), (parent, reviewed))
    assert result == (parent, reviewed)
    assert sources.source_bytes(profile, reviewed.source) == b'Synthetic attached inspection.'
    assert receipts[0][1] == 'restored'
    assert any('Saved source restored:' in message for message in messages)


def test_setup_reselecting_email_recovers_transient_attachment(profile, monkeypatch):
    import streamlit as st
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_setup_intake as intake
    from app.monthly_report_model import ReportPeriod

    raw = mail()
    original_ingest = sources.ingest
    failing = {'active': True}
    def ingest(profile, filename, data, **kwargs):
        if filename == 'attachment.txt' and failing['active']:
            failing['active'] = False
            raise ValueError('Synthetic transient attachment failure.')
        return original_ingest(profile, filename, data, **kwargs)
    monkeypatch.setattr(sources, 'ingest', ingest)
    first = MemoryUpload('message.eml', raw)
    first.file_id = 'first-selection'
    selected = {'file': first}
    monkeypatch.setattr(st, 'file_uploader', lambda *args, **kwargs: [selected['file']])
    app = AppTest.from_string('''
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
render(synthetic_profiles()[0], ReportPeriod(2026, 9))
''').run()
    assert not app.exception
    assert any('attachment.txt' in warning.value for warning in app.warning)
    key = intake._scope(profile, ReportPeriod(2026, 9)) + '_contents'
    assert len(app.session_state[key]) == 1
    next_selection = MemoryUpload('message.eml', raw)
    next_selection.file_id = 'second-selection'
    selected['file'] = next_selection
    app.run()
    assert not app.exception
    assert [item.source.filename for item in app.session_state[key]] == ['message.eml', 'attachment.txt']
    assert not any('attachment.txt' in warning.value for warning in app.warning)


def test_reselecting_email_remains_scoped_to_the_current_contract(profile):
    raw = mail()
    other = replace(profile, contract='Other synthetic contract', key='other')
    first, _, _ = ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),))
    second, _, _ = ingest_uploaded_selection(other, (MemoryUpload('message.eml', raw),))
    assert [item.source.sha256 for item in first] == [item.source.sha256 for item in second]
    for item in first:
        assert sources.source_bytes(profile, item.source)
    for item in second:
        assert sources.source_bytes(other, item.source)
    assert sources._path(profile, first[0].source.sha256, '.eml') != sources._path(
        other, second[0].source.sha256, '.eml')


def test_rechecking_attached_email_never_imports_its_nested_attachment(profile):
    inner = EmailMessage()
    inner['Subject'] = 'Synthetic attached email'
    inner.set_content('Synthetic nested content.')
    inner.add_attachment(b'Synthetic deep attachment.', maintype='text', subtype='plain', filename='deep.txt')
    outer = EmailMessage()
    outer['Subject'] = 'Synthetic outer email'
    outer.set_content('Synthetic outer content.')
    outer.add_attachment(inner.as_bytes(), maintype='application', subtype='octet-stream', filename='inner.eml')
    raw = outer.as_bytes()
    first, messages, _ = ingest_uploaded_selection(profile, (MemoryUpload('outer.eml', raw),))
    assert {item.source.filename for item in first} == {'outer.eml', 'inner.eml'}
    assert any('deep.txt' in message and 'Not read:' in message for message in messages)
    second, messages, _ = ingest_uploaded_selection(profile, (MemoryUpload('outer.eml', raw),), first)
    assert second == first
    assert any('deep.txt' in message and 'Not read:' in message for message in messages)
    assert not any(item.source.filename == 'deep.txt' for item in second)


def test_existing_equal_file_does_not_approve_nested_occurrence(profile):
    payload = b'Synthetic same bytes.'
    inner = EmailMessage()
    inner.set_content('Synthetic nested content.')
    inner.add_attachment(payload, maintype='text', subtype='plain', filename='deep.txt')
    outer = EmailMessage()
    outer.set_content('Synthetic outer content.')
    outer.add_attachment(inner.as_bytes(), maintype='application', subtype='octet-stream', filename='inner.eml')
    standalone, _, _ = ingest_uploaded_selection(profile, (MemoryUpload('separate.txt', payload),))
    first, messages, _ = ingest_uploaded_selection(profile, (MemoryUpload('outer.eml', outer.as_bytes()),), standalone)
    assert any('deep.txt' in message and 'Not read:' in message for message in messages)
    separately_added = next(item for item in first if item.source.filename == 'separate.txt')
    assert separately_added.source.attachment_parent_sha256 == ''
    second, messages, _ = ingest_uploaded_selection(profile, (MemoryUpload('outer.eml', outer.as_bytes()),), first)
    assert second == first
    assert any('deep.txt' in message and 'Not read:' in message for message in messages)


def test_interrupted_attachment_keeps_prior_sources_and_retry_recovers_remaining(profile, monkeypatch):
    message = EmailMessage()
    message.set_content('Synthetic parent message.')
    message.add_attachment(b'First synthetic attachment.', maintype='text', subtype='plain', filename='first.txt')
    message.add_attachment(b'Second synthetic attachment.', maintype='text', subtype='plain', filename='second.txt')
    raw = message.as_bytes()
    real_ingest = sources.ingest
    class InterruptedRead(BaseException):
        pass
    interrupt = {'active': True}
    def ingest(profile, filename, data, **kwargs):
        if filename == 'second.txt' and interrupt['active']:
            raise InterruptedRead('Synthetic interrupted child read')
        return real_ingest(profile, filename, data, **kwargs)
    monkeypatch.setattr(sources, 'ingest', ingest)
    checkpoints = []
    with pytest.raises(InterruptedRead):
        ingest_uploaded_selection(profile, (MemoryUpload('message.eml', raw),),
                                  on_checkpoint=lambda accepted: checkpoints.append(accepted))
    assert checkpoints
    saved = checkpoints[-1]
    assert [item.source.filename for item in saved] == ['message.eml', 'first.txt']
    assert sources.source_bytes(profile, saved[0].source) == raw
    assert sources.source_bytes(profile, saved[1].source) == b'First synthetic attachment.'
    interrupt['active'] = False
    result, messages, receipts = ingest_uploaded_selection(
        profile, (MemoryUpload('message.eml', raw),), saved)
    assert [item.source.filename for item in result] == ['message.eml', 'first.txt', 'second.txt']
    assert result[:2] == saved and receipts[0][1] == 'accepted'
    assert not upload_failures(messages, receipts)
