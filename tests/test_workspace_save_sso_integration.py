import base64
import json
from pathlib import Path
import time
from types import SimpleNamespace
import streamlit as st
from streamlit.testing.v1 import AppTest
import pytest

azure_user_scope = pytest.importorskip("app.azure_user_identity").azure_user_scope
from app import workspace_saved_work as store

TENANT = '11111111-1111-4111-8111-111111111111'
A = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
B = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'

def headers(user):
    payload = {'auth_typ': 'aad', 'claims': [{'typ': 'tid', 'val': TENANT}, {'typ': 'oid', 'val': user}]}
    return {'X-MS-CLIENT-PRINCIPAL': base64.b64encode(json.dumps(payload).encode()).decode()}

def test_sso_identity_controls_save_and_isolate_recovery(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('EPC_AZURE_SSO_MEMORY', '1')
    monkeypatch.setenv('EPC_AZURE_TENANT_ID', TENANT)
    context = SimpleNamespace(headers=headers(A), cookies={'epc_device_id': 'c' * 32}, timezone='UTC')
    monkeypatch.setattr(st, 'context', context)
    entry = Path(__file__).resolve().parents[1] / 'run_web.py'
    first = AppTest.from_file(entry, default_timeout=30).run()
    next(b for b in first.button if b.label == 'Load synthetic quote').click().run()
    next(w for w in first.text_input if w.label == 'Your name (Requester / Asset Manager) *').set_value('Alice Synthetic').run()
    next(b for b in first.button if b.label == 'Save').click().run()
    control = first.session_state['_workspace_save_control_purchase']
    deadline = time.monotonic() + 5
    while control.queue.status().pending and time.monotonic() < deadline:
        time.sleep(.01)
    assert control.queue.status().error is None
    assert store.load(azure_user_scope(headers(A), TENANT), 'purchase').active
    context.cookies = {'epc_device_id': 'd' * 32}
    second = AppTest.from_file(entry, default_timeout=30).run()
    next(b for b in second.button if b.label == 'Resume saved work').click().run()
    assert next(w for w in second.text_input if w.label == 'Your name (Requester / Asset Manager) *').value == 'Alice Synthetic'
    context.headers = headers(B)
    other = AppTest.from_file(entry, default_timeout=30).run()
    assert not any(b.label == 'Resume saved work' for b in other.button)
    assert not store.load(azure_user_scope(headers(B), TENANT), 'purchase').active
    second.run()
    assert any('signed-in account changed' in item.value for item in second.error)
