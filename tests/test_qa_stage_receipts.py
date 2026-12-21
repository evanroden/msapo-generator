import json
import os
import subprocess
import sys

from scripts import qa_stage_receipts as receipts


def test_opt_in_loopback_and_allowlisted_receipt(monkeypatch, tmp_path, capsys):
    path = tmp_path / 'stages.jsonl'
    monkeypatch.delenv('MSAPO_CI_STAGE_RECEIPTS', raising=False)
    receipts.journal('cover_browser', url='http://127.0.0.1:8556', path=path)('click_begin')
    assert not path.exists()
    monkeypatch.setenv('MSAPO_CI_STAGE_RECEIPTS', '1')
    for url in ('https://127.0.0.1/', 'http://example.invalid/', 'http://user@127.0.0.1/'):
        receipts.journal('cover_browser', url=url, path=path)('click_begin')
    assert not path.exists()
    emit = receipts.journal('preview_capped', url='http://127.0.0.1:8534', path=path)
    emit('unknown', 'begin')
    emit('health', 'begin', engine='unknown')
    assert not path.exists()
    emit('health', 'begin')
    row = json.loads(path.read_text())
    assert set(row) == {'schema', 'lane', 'sha', 'elapsed_ms', 'stage', 'edge', 'seq'}
    assert row['lane'] == 'preview_capped' and row['seq'] == 1
    receipts.journal('cover_browser', url='http://127.0.0.1:8556', path=tmp_path/'missing'/'receipts')('click_begin')
    assert not capsys.readouterr().out


def test_begin_receipts_survive_sigkill(tmp_path):
    child = '''
import sys,time
from pathlib import Path
from scripts.qa_stage_receipts import journal
out=Path(sys.argv[1]);url='http://127.0.0.1:8534'
journal('preview_capped',url=url,path=out/'preview-capped-stages.jsonl')('bootstrap','begin',engine='chromium',sample=0)
journal('cover_browser',url=url,path=out/'cover-browser-stages.jsonl')('click_begin')
journal('cover_service')('dispatch_begin')
time.sleep(30)
'''
    stdout = tmp_path / 'server.log'
    with stdout.open('w') as log:
        proc = subprocess.Popen([sys.executable, '-c', child, str(tmp_path)], stdout=log,
                                env={**os.environ, 'MSAPO_CI_STAGE_RECEIPTS': '1'})
        try:
            import time
            end = time.monotonic() + 5
            while not stdout.stat().st_size and time.monotonic() < end and proc.poll() is None:
                time.sleep(.01)
            assert stdout.stat().st_size
        finally:
            proc.kill()
            proc.wait(timeout=5)
    assert proc.returncode == -9
    assert json.loads((tmp_path/'cover-browser-stages.jsonl').read_text())['stage'] == 'click_begin'
    preview = json.loads((tmp_path/'preview-capped-stages.jsonl').read_text())
    assert (preview['stage'], preview['edge'], preview['engine'], preview['sample']) == ('bootstrap','begin','chromium',0)
    assert json.loads(stdout.read_text().removeprefix('MSAPO_STAGE '))['stage'] == 'dispatch_begin'
    assert not (tmp_path/'preview-larger-stages.jsonl').exists()


def test_fixture_observes_one_export_without_altering_call_result(monkeypatch, capsys):
    import streamlit as st
    from app import monthly_report_docx as docx
    from app import monthly_report_testing_ui as qa_ui
    from scripts import workspace_cover_memory_phases as phases

    state = {}
    marker = object()
    calls = []
    monkeypatch.setenv('MSAPO_CI_STAGE_RECEIPTS', '1')
    monkeypatch.setattr(st, 'session_state', state)
    def queue(request):
        state.setdefault('monthly_qa_generate_queued', request)
    def finish(request, status):
        state.pop('monthly_qa_generate_queued', None)
        calls.append(status)
    monkeypatch.setattr(qa_ui, '_queue_generation_request', queue)
    monkeypatch.setattr(qa_ui, '_finish_generation', finish)
    monkeypatch.setattr(docx, 'generate_report', lambda: docx._generate_report())
    monkeypatch.setattr(docx, '_generate_report', lambda: docx._convert_report_pdf())
    monkeypatch.setattr(docx, '_convert_report_pdf', lambda: marker)
    phases._install_export_observations()
    off_request = {}
    qa_ui._queue_generation_request(off_request)
    assert docx.generate_report() is marker
    qa_ui._finish_generation(off_request, 'completed')
    assert not capsys.readouterr().out
    # Model the fixture's validated session and its separate callback context.
    state[phases._EXPORT_OBSERVED] = True
    request = {'id': 'not-a-receipt-field', 'revision': 2}
    qa_ui._queue_generation_request(request)
    qa_ui._queue_generation_request(request)
    token = phases._ACTIVE.set(marker)
    try:
        assert docx.generate_report() is marker
        qa_ui._finish_generation(request, 'completed')
    finally:
        phases._ACTIVE.reset(token)
    raw = capsys.readouterr().out
    assert 'not-a-receipt-field' not in raw
    got = [json.loads(line.removeprefix('MSAPO_STAGE '))['stage'] for line in raw.splitlines()]
    assert got == ['accepted', 'dispatch_begin', 'slot_entered', 'pdf_begin', 'pdf_returned',
                   'dispatch_returned', 'completed']
    assert calls == ['completed', 'completed']


def test_marked_fixture_arms_server_journal_and_preserves_rejection(tmp_path):
    (tmp_path/'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    script = '''
from streamlit.testing.v1 import AppTest
from app import monthly_report_docx as docx
from app import monthly_report_section_preview_ui as preview
preview.render_section_preview = lambda *a, **kw: None
def reject(*a, **kw):
    raise ValueError('deliberate synthetic renderer rejection')
docx._generate_report = reject
app=AppTest.from_file('tests/fixtures/workspaces/monthly_app.py',default_timeout=25)
app.session_state['_monthly_dom_app_test_token']='d'*32
app.run()
next(b for b in app.button if b.label=='Load known-value report').click().run()
assert not app.exception,[x.message for x in app.exception]
next(b for b in app.button if b.label=='Generate QA Word and PDF').click().run()
assert not app.exception,[x.message for x in app.exception]
assert app.session_state['monthly_qa_generation_receipt']['status']=='rejected'
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=45,
        env={**os.environ, 'EPC_DATA_DIR': str(tmp_path), 'EPC_MONTHLY_DOM_FIXTURE': '1',
             'EPC_MONTHLY_COVER_SERVICE_TASK': '1', 'EPC_MONTHLY_DOM_APPTEST': '1',
             'MSAPO_CI_STAGE_RECEIPTS': '1', 'ANTHROPIC_API_KEY': '', 'SMARTSHEET_API_MODE': 'disabled'})
    assert result.returncode == 0, result.stdout + result.stderr[-4000:]
    got = [json.loads(line.removeprefix('MSAPO_STAGE '))['stage'] for line in result.stdout.splitlines()
           if line.startswith('MSAPO_STAGE ')]
    assert got == ['accepted', 'dispatch_begin', 'slot_entered', 'rejected_generation']
    assert 'deliberate synthetic renderer rejection' not in result.stdout


def test_preview_run_trace_only_logs_safe_boundaries(capsys):
    from enum import Enum
    from scripts.qa_monthly_preview_run_trace import install

    class Event(Enum):
        SCRIPT_STARTED = 1
        FRAGMENT_STOPPED_WITH_SUCCESS = 2
        ENQUEUE_FORWARD_MSG = 3

    class Session:
        _scriptrunner = None

        def _handle_rerun_script_request(self, state=None):
            return state

        def _on_scriptrunner_event(self, sender, event, *args, **kwargs):
            return self._handle_scriptrunner_event_on_event_loop(sender, event, *args, **kwargs)

        def _handle_scriptrunner_event_on_event_loop(self, sender, event, *args, **kwargs):
            return event

    install(Session)
    s = Session()
    for event in Event:
        assert s._on_scriptrunner_event("private-session-id", event,
                                       fragment_ids_this_run=["private-fragment-id"]) is event
    assert s._on_scriptrunner_event(None, Event.SCRIPT_STARTED) is Event.SCRIPT_STARTED
    from streamlit.proto.ClientState_pb2 import ClientState
    state = ClientState(is_auto_rerun=False)
    state.widget_states.widgets.add(id="private-widget_source_manager_True", trigger_value=True)
    assert s._handle_rerun_script_request(state) is state
    content = capsys.readouterr().out
    assert 'private-' not in content
    rows = [json.loads(line.removeprefix('MSAPO_PREVIEW_RUN ')) for line in content.splitlines()]
    assert [row['seq'] for row in rows] == list(range(1, 8))
    assert [row['stage'] for row in rows] == ['runner', 'event_loop'] * 3 + ['client']
    assert [row.get('run') for row in rows] == ['fragment'] * 2 + [None] * 2 + ['full'] * 3
    assert rows[-1]['done_button'] is True and rows[-1]['auto'] is False
    assert [r['current_runner'] for r in rows if r['stage'] == 'event_loop'] == [False, False, True]
    assert len({row['session_number'] for row in rows}) == 1
    assert [row['monotonic_ns'] for row in rows] == sorted(row['monotonic_ns'] for row in rows)


def test_preview_browser_receipt_can_correlate_with_container_clock(monkeypatch, tmp_path):
    monkeypatch.setenv('MSAPO_CI_STAGE_RECEIPTS', '1')
    path = tmp_path / 'stages.jsonl'
    emit = receipts.journal('preview_capped', url='http://127.0.0.1:8534', path=path, shared_clock=True)
    emit('gallery_guard', 'begin', engine='chromium', sample=1)
    row = json.loads(path.read_text())
    assert (row['stage'], row['edge'], row['sample']) == ('gallery_guard', 'begin', 1)
    assert type(row['monotonic_ns']) is int and row['monotonic_ns'] > 0
