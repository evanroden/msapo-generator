"""Synthetic preview observations must not expose inputs or affect work."""
from concurrent.futures import Future
from collections import defaultdict, deque
import gc
import json
from threading import Event, Thread
from time import monotonic
from weakref import ref

import pytest

from scripts import qa_preview_server_observations as observations
from scripts.qa_preview_wait_diagnostics import capture_preview_server_receipt


@pytest.fixture(autouse=True)
def reset_registry(monkeypatch):
    monkeypatch.setattr(observations, '_scopes', {})
    monkeypatch.setattr(observations, '_events', 0)
    monkeypatch.setattr(observations, '_dropped', 0)
    monkeypatch.setattr(observations, '_lost_observation', False)
    monkeypatch.setattr(observations, '_event_log', [])
    monkeypatch.setattr(observations, '_alias_serial', 0)
    monkeypatch.setattr(observations, '_sampler_started', False)
    monkeypatch.setattr(observations, '_sample_process', lambda base: None)


def _state():
    return {'owner': 'PRIVATE OWNER', 'report_identity': ('PRIVATE SITE', 'PRIVATE MONTH'),
            'wanted': {'activity': 'PRIVATE FINGERPRINT'},
            'requests': {'activity': ('PRIVATE FINGERPRINT', 'PRIVATE CONTENT')},
            'queue': {'activity': ('PRIVATE CONTENT',)},
            'visible': {'activity': True}, 'cache': {},
            'generations': {'activity': 2}, 'request_generations': {'activity': 2}}


def test_snapshot_is_bounded_redacted_and_changes_on_scope_incarnation():
    state = _state()
    first = observations.snapshot(state)
    assert first['activity_queued'] and first['activity_request_matches']
    assert first['generation_matches_request'] and first['process_queue']['available']
    assert len(first['scope_incarnation']) == 16
    assert 'PRIVATE' not in json.dumps(first)
    assert observations.snapshot(state)['scope_incarnation'] == first['scope_incarnation']
    state['report_identity'] = ('OTHER PRIVATE SITE',)
    assert observations.snapshot(state)['scope_incarnation'] != first['scope_incarnation']
    state['owner'] = 'OTHER PRIVATE OWNER'
    assert observations.snapshot(state)['scope_incarnation'] != first['scope_incarnation']


def test_session_snapshot_refuses_ambiguous_or_truncated_ownership(monkeypatch):
    first, second = _state(), _state()
    single = observations.session_snapshot({'x_ordered_previews': first})
    assert single['available'] is True
    ambiguous = observations.session_snapshot({'x_ordered_previews': first, 'y_ordered_previews': second})
    assert ambiguous == {'available': False, 'ambiguous_scope': True, 'session_scan_truncated': False}
    monkeypatch.setattr(observations, 'MAX_SESSION_KEYS', 1)
    truncated = observations.session_snapshot({'x_ordered_previews': first, 'private': 'PRIVATE'})
    assert truncated == {'available': False, 'ambiguous_scope': False, 'session_scan_truncated': True}
    assert 'PRIVATE' not in json.dumps(truncated)


def test_future_completion_is_sampled_without_another_fragment_or_payload():
    state = _state()
    future = Future()
    state['running'] = ('activity', 'PRIVATE DIGEST', future)
    observations.observe_after_advance(state)
    current = observations.snapshot(state)
    future.set_result({'ticket': 'PRIVATE TICKET', 'source': 'PRIVATE SOURCE'})
    lines = observations._event_log
    assert [line['event'] for line in lines] == ['activity_future_registered']
    assert observations.snapshot(state)['activity_future_outcome'] == 'success'
    assert all(line['scope_incarnation'] == current['scope_incarnation'] for line in lines)
    assert 'PRIVATE' not in json.dumps(lines)
    state['running'] = None
    observations.observe_after_advance(state)
    assert observations._event_log[-1]['event'] == 'activity_harvest_or_replace'


def test_independent_sampler_sees_completed_worker_when_no_fragment_reruns():
    state = _state()
    future = Future()
    state['running'] = ('activity', 'PRIVATE DIGEST', future)
    state['running_generation'] = 2
    observations.observe_after_advance(state)
    rings = defaultdict(lambda: deque(maxlen=2))
    observations._sample_once(rings)
    alias = observations.snapshot(state)['scope_incarnation']
    assert rings[alias][-1]['activity_future_done'] is False
    future.set_result({'ticket': 'PRIVATE TICKET'})
    observations._sample_once(rings)
    observations._sample_once(rings)
    assert len(rings[alias]) == 2
    assert rings[alias][-1]['activity_future_done'] is True
    assert rings[alias][-1]['running_generation_current'] is True
    assert 'PRIVATE' not in json.dumps(list(rings[alias]))


def test_sampler_marks_truncated_history_without_payload(monkeypatch):
    monkeypatch.setattr(observations, 'MAX_SAMPLES', 2)
    state = _state()
    alias = observations.snapshot(state)['scope_incarnation']
    rings = defaultdict(lambda: deque(maxlen=2))
    for _ in range(4):
        observations._sample_once(rings)
    assert len(rings[alias]) == 2 and rings[alias][-1]['history_truncated']
    assert 'PRIVATE' not in json.dumps(list(rings[alias]))


def test_scope_and_event_caps_are_explicit(monkeypatch):
    monkeypatch.setattr(observations, 'MAX_SCOPES', 1)
    first = _state()
    second = _state()
    assert observations.snapshot(first)['available']
    assert observations.snapshot(second) == {'available': False, 'scope_limit_reached': True}
    monkeypatch.setattr(observations, 'MAX_EVENTS', 1)
    scope = observations._scope(first)
    observations._emit('activity_future_registered', scope)
    observations._emit('activity_future_done', scope)
    assert len(observations._event_log) == 1
    assert observations.snapshot(first)['events_truncated'] is True


def test_retired_session_is_not_kept_alive_by_registry():
    state = _state()
    observations.snapshot(state)
    scope = state['_qa_preview_observer_scope']
    reference = ref(scope)
    del scope, state
    gc.collect()
    assert reference() is None


def test_observer_does_not_keep_harvested_future_or_ticket_alive():
    state = _state()
    future = Future()
    state['running'] = ('activity', 'PRIVATE FINGERPRINT', future)
    observations.observe_after_advance(state)
    future.set_result({'ticket': 'PRIVATE LARGE TICKET'})
    reference = ref(future)
    state['running'] = None
    del future
    gc.collect()
    assert reference() is None
    observations.observe_after_advance(state)


def test_process_queue_observation_does_not_wait_for_busy_admission_lock():
    from app.monthly_report_visible_queue import QUEUE
    locked, release = Event(), Event()
    def hold():
        with QUEUE._condition:
            locked.set()
            release.wait(5)
    thread = Thread(target=hold)
    thread.start()
    assert locked.wait(1)
    try:
        started = monotonic()
        assert observations._process_queue() == {'available': False}
        assert monotonic() - started < 1
    finally:
        release.set()
        thread.join(1)


def test_future_and_observer_snapshots_do_not_wait_for_busy_locks():
    future = Future()
    locked, release = Event(), Event()
    def hold():
        with future._condition:
            locked.set()
            release.wait(5)
    thread = Thread(target=hold)
    thread.start()
    assert locked.wait(1)
    try:
        started = monotonic()
        assert observations._future_status(future) == {'available': False}
        assert monotonic() - started < 1
    finally:
        release.set()
        thread.join(1)
    locked, release = Event(), Event()
    def hold_observer():
        with observations._lock:
            locked.set()
            release.wait(5)
    thread = Thread(target=hold_observer)
    thread.start()
    assert locked.wait(1)
    try:
        started = monotonic()
        assert observations.snapshot(_state()) == {'available': False, 'observer_busy': True}
        assert monotonic() - started < 1
    finally:
        release.set()
        thread.join(1)
    assert observations._lost_observation


def test_busy_observer_does_not_hold_or_change_original_scheduler(monkeypatch, tmp_path):
    root = tmp_path / 'qa491-synthetic'
    root.mkdir()
    monkeypatch.setattr(observations.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER', '1')
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    from app import monthly_report_section_preview_ui as preview
    calls = []
    def original(state):
        calls.append(state)
        return 'unchanged'
    monkeypatch.setattr(preview, '_advance_preview_queue', original)
    observations.install(root)
    locked, release = Event(), Event()
    def hold():
        with observations._lock:
            locked.set()
            release.wait(5)
    thread = Thread(target=hold)
    thread.start()
    assert locked.wait(1)
    state = _state()
    try:
        started = monotonic()
        assert preview._advance_preview_queue(state) == 'unchanged'
        assert monotonic() - started < 1
        assert calls == [state]
        assert observations._lost_observation
        assert '_qa_preview_observer_scope' not in state
    finally:
        release.set()
        thread.join(1)


def test_browser_failure_receipt_allowlists_server_fields():
    class Page:
        def evaluate(self, _script):
            return {'receipt': {
                'available': True, 'scope_incarnation': 'a' * 16,
                'activity_running': True, 'activity_future_done': False,
                'retry_remaining_ms': 4, 'private': 'PRIVATE INPUT',
                'process_queue': {'available': True, 'depth': 2, 'visible': 1,
                                  'truncated': False, 'owner': 'PRIVATE OWNER'},
            }, 'private': 'PRIVATE REPORT'}
    result = capture_preview_server_receipt(Page())
    assert result['scope_incarnation'] == 'a' * 16
    assert result['activity_running'] is True and result['activity_future_done'] is False
    assert result['process_queue'] == {'available': True, 'depth': 2, 'visible': 1, 'truncated': False}
    assert 'PRIVATE' not in json.dumps(result)
    class InvalidPage:
        def evaluate(self, _script):
            return {'receipt': {'available': True, 'scope_incarnation': 'PRIVATE'}}
    assert capture_preview_server_receipt(InvalidPage()) == {'available': False}
    class TruncatedPage:
        def evaluate(self, _script):
            return {'browser_scan_truncated': True, 'receipt': {'PRIVATE': 'PRIVATE'}}
    assert capture_preview_server_receipt(TruncatedPage()) == {'available': False, 'browser_scan_truncated': True}


def test_install_requires_explicit_marked_fixture(monkeypatch, tmp_path):
    root = tmp_path / 'qa491-synthetic'
    root.mkdir()
    monkeypatch.setattr(observations.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    monkeypatch.delenv('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER', raising=False)
    with pytest.raises(ValueError):
        observations.install(root)
    monkeypatch.setenv('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER', '1')
    wrong = tmp_path / 'other'
    wrong.mkdir()
    (wrong / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    monkeypatch.setenv('EPC_DATA_DIR', str(wrong))
    with pytest.raises(ValueError):
        observations.install(wrong)
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    from app import monthly_report_section_preview_ui as preview
    original = preview._advance_preview_queue
    monkeypatch.setattr(preview, '_advance_preview_queue', original)
    observations.install(root)
    assert getattr(preview._advance_preview_queue, '_qa_server_observer', False)


def test_diagnostic_failure_does_not_change_original_outcome(monkeypatch, tmp_path, capsys):
    root = tmp_path / 'qa491-synthetic'
    root.mkdir()
    monkeypatch.setattr(observations.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER', '1')
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    from app import monthly_report_section_preview_ui as preview
    calls = []
    def original(state):
        calls.append(state)
        return 'unchanged'
    monkeypatch.setattr(preview, '_advance_preview_queue', original)
    monkeypatch.setattr(observations, 'observe_after_advance', lambda state: (_ for _ in ()).throw(ValueError('PRIVATE')))
    observations.install(root)
    state = _state()
    assert preview._advance_preview_queue(state) == 'unchanged'
    assert calls == [state]
    assert 'PRIVATE' not in capsys.readouterr().out


def test_sampler_start_failure_does_not_block_workflow(monkeypatch, tmp_path):
    root = tmp_path / 'qa491-synthetic'
    root.mkdir()
    monkeypatch.setattr(observations.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER', '1')
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    from app import monthly_report_section_preview_ui as preview
    monkeypatch.setattr(preview, '_advance_preview_queue', lambda state: 'unchanged')
    class FailedThread:
        def __init__(self, **kwargs):
            pass
        def start(self):
            raise RuntimeError('PRIVATE ERROR')
    monkeypatch.setattr(observations, 'Thread', FailedThread)
    observations.install(root)
    assert preview._advance_preview_queue(_state()) == 'unchanged'
    assert observations._lost_observation and not observations._sampler_started


def test_fixture_publishes_the_same_safe_incarnation_as_the_sampler(monkeypatch, tmp_path):
    import re
    from html import unescape
    from streamlit.testing.v1 import AppTest
    root = tmp_path / 'qa491-synthetic'
    root.mkdir()
    monkeypatch.setattr(observations.tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER', '1')
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    from app import monthly_report_section_preview_ui as preview
    monkeypatch.setattr(preview, '_advance_preview_queue', preview._advance_preview_queue)
    app = AppTest.from_string('''
import os
import streamlit as st
from scripts.qa_preview_server_observations import install
from scripts.workspace_browser_observations import emit_snapshot
install(os.environ['EPC_DATA_DIR'])
st.session_state['test_ordered_previews'] = {
    'owner': 'PRIVATE OWNER', 'report_identity': ('PRIVATE SITE',),
    'wanted': {'activity': 'PRIVATE FINGERPRINT'}, 'queue': {},
    'requests': {'activity': ('PRIVATE FINGERPRINT', 'PRIVATE SOURCE')},
    'cache': {}, 'visible': {'activity': True},
}
emit_snapshot()
''').run()
    assert not app.exception
    receipts = [match.group(1) for item in app.get('html')
                if (match := re.search(r'data-enfra-workspace-observations="([^"]+)"', item.proto.body))]
    assert receipts
    receipt = json.loads(unescape(receipts[-1]))['preview_server']
    rings = defaultdict(lambda: deque(maxlen=observations.MAX_SAMPLES))
    observations._sample_once(rings)
    assert receipt['available'] and receipt['scope_incarnation'] in rings
    assert receipt['activity_request_matches']
    assert 'PRIVATE' not in json.dumps(receipt) and 'PRIVATE' not in json.dumps(list(rings[receipt['scope_incarnation']]))
