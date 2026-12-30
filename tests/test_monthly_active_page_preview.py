"""The paged editor prepares its preview even outside the viewport."""
from streamlit.testing.v1 import AppTest

from app import monthly_report_section_preview_ui as ui
from app.monthly_report_model import ReportDraft, ReportPeriod, synthetic_profiles
from app.monthly_report_preview_preparation import eligible, refresh_preparation
from report_preview_test_support import immediate_worker, payload
from test_monthly_report_section_preview import fake_converter


def preview_test_draft():
    # Preview preparation and the incident-source gate both consume a draft.
    # Use the real model so this test continues to exercise both contracts.
    return ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9),
                       'Synthetic reviewer', (), (), synthetic=True)


def test_active_editor_prioritizes_its_current_preview_then_its_neighbours():
    state = {'visible': {'activity': False}, 'paged_active': 'activity',
             'preparation_order': ('activity', 'water', 'training', 'rfi'),
             'wanted': {'activity': 'a', 'water': 'w', 'training': 't', 'rfi': 'r'},
             'requests': {'activity': ('a', None, {}, 'Activity'),
                          'water': ('w', None, {}, 'Water'),
                          'training': ('t', None, {}, 'Training'),
                          'rfi': ('r', None, {}, 'RFI')},
             'queue': {}, 'cache': {}, 'running': None}
    refresh_preparation(state)
    assert eligible(state, 'activity') and state['preparing'] == ('water',)
    assert not state['queue'], 'The successor waits until the current PDF is ready.'
    state['cache']['activity'] = {'fingerprint': 'a'}
    refresh_preparation(state)
    assert tuple(state['queue']) == ('water',)
    state['paged_active'] = 'training'
    refresh_preparation(state)
    assert state['preparing'] == ('rfi', 'water')
    assert not state['queue'], 'Both neighbours wait until the new page is ready.'
    state['cache']['training'] = {'fingerprint': 't'}
    refresh_preparation(state)
    assert tuple(state['queue']) == ('rfi', 'water')
    state['paged_active'] = 'rfi'
    refresh_preparation(state)
    assert not eligible(state, 'water')
    assert tuple(state['queue']) == ('rfi',), 'Only the page that was opened keeps its place.'


def test_sources_page_can_prepare_cover_and_retires_it_on_navigation():
    state = {'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover', 'activity'),
             'wanted': {'cover': 'c'}, 'requests': {'cover': ('c', None, {}, 'Cover')},
             'queue': {}, 'cache': {}, 'running': None}
    refresh_preparation(state)
    assert state['preparing'] == ('cover',) and tuple(state['queue']) == ('cover',)
    assert eligible(state, 'cover')
    state['paged_sources'] = False
    refresh_preparation(state)
    assert not eligible(state, 'cover') and not state['queue']


def test_sources_page_warms_cover_without_waiting_for_a_preview_pane(monkeypatch, tmp_path):
    immediate_worker(monkeypatch)
    calls = fake_converter(monkeypatch, tmp_path)
    app = AppTest.from_string('''
import streamlit as st
from dataclasses import replace
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_paged_editor import prepare_next
from app.monthly_report_section_preview_ui import set_paged_preview_page, render_section_preview
draft = replace(synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9)), sections=())
st.session_state.setdefault('page', 'sources')
if st.button('Open cover'):
    st.session_state['page'] = 'cover'
page = st.session_state['page']
set_paged_preview_page('sources_preview', page, enabled=True)
if page == 'cover':
    render_section_preview(draft, 'cover', {}, 'sources_preview')
prepare_next(draft, {}, 'sources_preview', page)
''', default_timeout=20).run()
    assert not app.exception
    state = app.session_state['sources_preview_ordered_previews']
    running = state.get('running')
    assert running and running[0] == 'cover' and running[2].done()
    ticket = running[2].result()['ticket']
    assert ui.STORE.prepared_pages(state['owner'], ticket, dpi=120) == (ticket.initial_page,)
    next(button for button in app.button if button.label == 'Open cover').click().run()
    assert not app.exception
    state = app.session_state['sources_preview_ordered_previews']
    assert state['cache']['cover']['ticket'] == ticket
    assert len(calls) == 1


def test_source_cover_warm_failure_keeps_pdf_and_obsolete_work_is_discarded(monkeypatch):
    from contextlib import nullcontext
    from threading import BoundedSemaphore
    from types import SimpleNamespace
    from app import monthly_report_render_jobs

    ticket = SimpleNamespace(initial_page=0, pages=1)
    current = [True]
    discarded = []
    class Store:
        def put(self, owner, preview):
            return ticket
        def prepare_next_page(self, owner, chosen, **kwargs):
            if current[0] == 'fail':
                raise OSError('Synthetic raster failure')
            current[0] = False
            return 'obsolete'
        def discard(self, owner, chosen):
            discarded.append((owner, chosen))
    monkeypatch.setattr(ui, 'STORE', Store())
    monkeypatch.setattr(ui, 'preview_section', lambda *args, **kwargs: object())
    monkeypatch.setattr(monthly_report_render_jobs, 'work_slot', lambda **kwargs: nullcontext())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    draft = preview_test_draft()
    current[0] = 'fail'
    assert ui._PREVIEW_SLOT.acquire(False)
    kept = ui._build_preview_entry(draft, 'cover', {}, 'Cover', 'owner',
                                   lambda: bool(current[0]), 'revision', True)
    assert kept['ticket'] is ticket and not discarded
    current[0] = True
    assert ui._PREVIEW_SLOT.acquire(False)
    obsolete = ui._build_preview_entry(draft, 'cover', {}, 'Cover', 'owner',
                                       lambda: bool(current[0]), 'revision', True)
    assert obsolete == {'busy': True} and discarded == [('owner', ticket)]


def test_source_edit_during_cover_conversion_prepares_latest_without_another_event(monkeypatch):
    from contextlib import nullcontext
    from threading import BoundedSemaphore
    from app import monthly_report_render_jobs
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(monthly_report_render_jobs, 'work_slot', lambda **kwargs: nullcontext())
    immediate_worker(monkeypatch)
    draft = preview_test_draft()
    state = {'owner': 'synthetic', 'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover',), 'wanted': {'cover': 'old'},
             'generations': {'cover': 1}, 'requests': {'cover': ('old', draft, {}, 'Cover')},
             'request_generations': {'cover': 1},
             'queue': {'cover': ('old', draft, {}, 'Cover')}, 'cache': {}, 'running': None}
    calls = []
    def convert(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            # Simulate an edit arriving while the first conversion is running.
            state['wanted']['cover'] = 'new'
            state['generations']['cover'] = 2
            state['requests']['cover'] = ('new', draft, {}, 'Cover')
            state['request_generations']['cover'] = 2
            state['queue']['cover'] = state['requests']['cover']
        return sample(1)
    monkeypatch.setattr(ui, 'preview_section', convert)
    try:
        ui._advance_preview_queue(state)
        running = state['running']
        assert running and running[2].done() and len(calls) == 2
        result = running[2].result()
        assert result['_prefetch_fingerprint'] == 'new'
        ticket = result['ticket']
        assert store.prepared_pages(state['owner'], ticket, dpi=120) == (ticket.initial_page,)
        ui._advance_preview_queue(state)
        assert state['cache']['cover']['ticket'] == ticket
        assert not state['queue'] and len(calls) == 2
    finally:
        store.close()


def test_repeated_source_edits_do_not_keep_a_preview_worker_forever(monkeypatch):
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    monkeypatch.setattr(ui, 'STORE', store)
    immediate_worker(monkeypatch)
    draft = preview_test_draft()
    state = {'owner': 'synthetic', 'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover',), 'wanted': {'cover': '0'},
             'generations': {'cover': 0}, 'requests': {'cover': ('0', draft, {}, 'Cover')},
             'request_generations': {'cover': 0},
             'queue': {'cover': ('0', draft, {}, 'Cover')}, 'cache': {}, 'running': None}
    calls = []
    def convert(*args, **kwargs):
        calls.append(1)
        fingerprint = str(len(calls))
        state['wanted']['cover'] = fingerprint
        state['generations']['cover'] = len(calls)
        state['requests']['cover'] = (fingerprint, draft, {}, 'Cover')
        state['request_generations']['cover'] = len(calls)
        state['queue']['cover'] = state['requests']['cover']
        return sample(1)
    monkeypatch.setattr(ui, 'preview_section', convert)
    try:
        ui._advance_preview_queue(state)
        result = state['running'][2].result()
        assert len(calls) == 3 and result['busy'] and 'ticket' not in result
        assert ui._PREVIEW_SLOT.acquire(False), 'The bounded worker slot must be released.'
        ui._PREVIEW_SLOT.release()
    finally:
        store.close()


def test_source_cover_retries_temporary_worker_capacity_without_a_ui_event(monkeypatch):
    from contextlib import nullcontext
    from app import monthly_report_render_jobs
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, 'sleep', lambda _: None)
    monkeypatch.setattr(monthly_report_render_jobs, 'work_slot', lambda **kwargs: nullcontext())
    immediate_worker(monkeypatch)
    draft = preview_test_draft()
    state = {'owner': 'synthetic', 'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover',), 'wanted': {'cover': 'current'},
             'generations': {'cover': 1}, 'request_generations': {'cover': 1},
             'requests': {'cover': ('current', draft, {}, 'Cover')},
             'queue': {'cover': ('current', draft, {}, 'Cover')}, 'cache': {}, 'running': None}
    calls = []
    def convert(*args, **kwargs):
        calls.append(1)
        if len(calls) < 3:
            raise ui.RenderBusy('Synthetic capacity')
        return sample(1)
    monkeypatch.setattr(ui, 'preview_section', convert)
    try:
        ui._advance_preview_queue(state)
        result = state['running'][2].result()
        assert len(calls) == 3 and result['_prefetch_fingerprint'] == 'current'
        assert store.prepared_pages(state['owner'], result['ticket'], dpi=120)
    finally:
        store.close()


def test_cover_waits_for_the_complete_new_request_during_an_edit(monkeypatch):
    from contextlib import nullcontext
    from threading import Timer
    from app import monthly_report_render_jobs
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(monthly_report_render_jobs, 'work_slot', lambda **kwargs: nullcontext())
    immediate_worker(monkeypatch)
    draft = preview_test_draft()
    state = {'owner': 'synthetic', 'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover',), 'wanted': {'cover': 'old'},
             'generations': {'cover': 1}, 'request_generations': {'cover': 1},
             'requests': {'cover': ('old', draft, {}, 'Cover')},
             'queue': {'cover': ('old', draft, {}, 'Cover')}, 'cache': {}, 'running': None}
    calls, timers = [], []
    def finish_registration():
        state['requests']['cover'] = ('new', draft, {}, 'Cover')
        state['request_generations']['cover'] = 2
        state['queue']['cover'] = state['requests']['cover']
    def convert(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            state['wanted']['cover'] = 'new'
            state['generations']['cover'] = 2
            timer = Timer(.25, finish_registration)
            timers.append(timer)
            timer.start()
        return sample(1)
    monkeypatch.setattr(ui, 'preview_section', convert)
    try:
        ui._advance_preview_queue(state)
        result = state['running'][2].result()
        assert len(calls) == 2 and result['_prefetch_fingerprint'] == 'new'
        assert store.prepared_pages(state['owner'], result['ticket'], dpi=120)
    finally:
        for timer in timers:
            timer.join()
        store.close()


def test_cover_does_not_reuse_an_old_request_after_an_aba_edit(monkeypatch):
    from contextlib import nullcontext
    from threading import Timer
    from dataclasses import replace
    from app import monthly_report_render_jobs
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(monthly_report_render_jobs, 'work_slot', lambda **kwargs: nullcontext())
    immediate_worker(monkeypatch)
    old = preview_test_draft()
    new = replace(old, prepared_by='A different synthetic reviewer')
    state = {'owner': 'synthetic', 'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover',), 'wanted': {'cover': 'same'},
             'generations': {'cover': 1}, 'request_generations': {'cover': 1},
             'requests': {'cover': ('same', old, {}, 'Cover')},
             'queue': {'cover': ('same', old, {}, 'Cover')}, 'cache': {}, 'running': None}
    calls, timers = [], []
    def finish_registration():
        state['requests']['cover'] = ('same', new, {}, 'Cover')
        state['request_generations']['cover'] = 3
        state['queue']['cover'] = state['requests']['cover']
    def convert(draft, *args, **kwargs):
        calls.append(draft)
        if len(calls) == 1:
            # The value returned to the old fingerprint after an intervening edit.
            state['generations']['cover'] = 3
            timer = Timer(.25, finish_registration)
            timers.append(timer)
            timer.start()
        return sample(1)
    monkeypatch.setattr(ui, 'preview_section', convert)
    try:
        ui._advance_preview_queue(state)
        result = state['running'][2].result()
        assert calls == [old, new] and result['_prefetch_generation'] == 3
        assert store.prepared_pages(state['owner'], result['ticket'], dpi=120)
    finally:
        for timer in timers:
            timer.join()
        store.close()


def test_busy_cover_retry_uses_the_new_request_after_an_aba_edit():
    from concurrent.futures import Future
    old, new = object(), object()
    future = Future()
    future.set_result({'_prefetch_fingerprint': 'same', '_prefetch_generation': 3, 'busy': True})
    state = {'owner': 'synthetic', 'visible': {}, 'paged_active': None, 'paged_sources': True,
             'preparation_order': ('cover',), 'preparing': ('cover',),
             'wanted': {'cover': 'same'}, 'generations': {'cover': 3},
             'request_generations': {'cover': 3}, 'requests': {'cover': ('same', new, {}, 'Cover')},
             'queue': {}, 'cache': {}, 'running': ('cover', 'same', future),
             'running_request': ('same', old, {}, 'Cover'), 'running_generation': 1}
    ui._advance_preview_queue(state)
    assert state['queue']['cover'][1] is new


def test_offscreen_active_page_builds_current_then_neighbours_without_viewport_event(monkeypatch, tmp_path):
    immediate_worker(monkeypatch)
    calls = fake_converter(monkeypatch, tmp_path)
    app = AppTest.from_string('''
import streamlit as st
from dataclasses import replace
from app.monthly_report_model import ReportPeriod, ResolvedBlock, synthetic_draft, synthetic_profiles, default_sections
from app.monthly_report_paged_editor import prepare_next
from app.monthly_report_section_preview_ui import set_paged_preview_page, render_section_preview
base = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
sections = tuple(s for s in default_sections() if s.key in ('activity', 'water'))
draft = replace(base, sections=sections, blocks=(ResolvedBlock('activity_summary', 'This month', text='Synthetic activity'), ResolvedBlock('water_reports', 'This month', text='Synthetic water')))
set_paged_preview_page('offscreen', 'activity', enabled=True)
render_section_preview(draft, 'activity', {}, 'offscreen')
prepare_next(draft, {}, 'offscreen', 'activity')
''', default_timeout=20).run()
    for _ in range(6):
        app.run()  # Equivalent to bounded preview-fragment heartbeat deliveries.
    assert not app.exception
    state = app.session_state['offscreen_ordered_previews']
    assert not state['visible'].get('activity')
    assert state['paged_active'] == 'activity'
    assert tuple(state['cache']) == ('activity', 'water', 'cover')
    assert len(calls) == 3
    assert payload(app)['activeForPreparation'] is True


def test_old_page_viewport_cannot_reclaim_paged_queue(monkeypatch):
    state = {'wanted': {'activity': 'a', 'water': 'w'}, 'visible': {'activity': False},
             'paged_mode': True, 'paged_active': 'water', 'queue': {}, 'owner': 'synthetic',
             'page_requests': {}, 'requests': {}, 'preparation_order': ('activity', 'water')}
    monkeypatch.setattr(ui, '_ordered_preview_state', lambda prefix: state)
    monkeypatch.setattr(ui.st, 'session_state', {'widget': {'viewport': {
        'generation': 'a', 'visible': True, 'pages': [0], 'dpi': 120}}})
    ui._viewport_changed('synthetic', 'activity', 'widget')
    assert not state['visible']['activity'] and not state['page_requests']


def test_leaving_editor_retires_queued_preview_and_single_scroll_uses_viewports(monkeypatch):
    state = {'owner': 'synthetic', 'visible': {'activity': True}, 'paged_active': 'activity',
             'paged_mode': True, 'preparation_order': ('activity', 'water'),
             'requests': {'activity': ('a', None, {}, 'Activity'), 'water': ('w', None, {}, 'Water')},
             'wanted': {'activity': 'a', 'water': 'w'}, 'queue': {'water': ('w', None, {}, 'Water')},
             'cache': {'activity': {'fingerprint': 'a'}}}
    cancelled = []
    monkeypatch.setattr(ui, '_ordered_preview_state', lambda prefix: state)
    monkeypatch.setattr(ui, 'cancel_queued_preview', lambda key: cancelled.append(key))
    ui.set_paged_preview_page('synthetic', 'sources', enabled=True)
    assert state['paged_active'] is None and not state['visible']['activity']
    assert not state['queue'] and ('synthetic', 'activity') in cancelled
    state['visible']['water'] = True
    ui.set_paged_preview_page('synthetic', None, enabled=False)
    assert state['paged_active'] is None and state['visible']['water']


def test_rerender_does_not_cancel_the_hidden_successor(monkeypatch):
    state = {'owner': 'synthetic', 'visible': {'activity': True, 'water': False},
             'paged_active': 'activity', 'paged_mode': True,
             'preparation_order': ('activity', 'water'),
             'requests': {'water': ('w', None, {}, 'Water')},
             'wanted': {'activity': 'a', 'water': 'w'},
             'queue': {'water': ('w', None, {}, 'Water')},
             'cache': {'activity': {'fingerprint': 'a'}}}
    cancelled = []
    monkeypatch.setattr(ui, '_ordered_preview_state', lambda prefix: state)
    monkeypatch.setattr(ui, 'cancel_queued_preview', lambda key: cancelled.append(key))
    ui.set_paged_preview_page('synthetic', 'activity', enabled=True)
    assert 'water' in state['queue'] and ('synthetic', 'water') not in cancelled


def test_offscreen_active_single_page_is_rasterized_in_background(monkeypatch):
    from threading import BoundedSemaphore
    from concurrent.futures import Future
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            future.set_result(fn(*args))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    ticket = store.put('synthetic', sample(1))
    state = {'owner': 'synthetic', 'visible': {'activity': False}, 'paged_active': 'activity',
             'preparation_order': ('activity',), 'wanted': {'activity': 'a'},
             'cache': {'activity': {'fingerprint': 'a', 'ticket': ticket}}, 'queue': {},
             'generations': {'activity': 1}}
    try:
        assert ui._background_preparation_pending(state, 'activity')
        ui._advance_raster_preparation(state)
        ui._advance_raster_preparation(state)
        assert store.prepared_pages('synthetic', ticket) == (0,)
        assert not ui._background_preparation_pending(state, 'activity')
    finally:
        store.close()


def test_offscreen_active_multi_page_prepares_all_pages_and_rejects_old_job(monkeypatch):
    from concurrent.futures import Future
    from threading import BoundedSemaphore
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    jobs = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            jobs.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    ticket = store.put('synthetic', sample(3))
    state = {'owner': 'synthetic', 'visible': {'activity': False}, 'paged_active': 'activity',
             'preparation_order': ('activity', 'water'), 'wanted': {'activity': 'a'},
             'cache': {'activity': {'fingerprint': 'a', 'ticket': ticket}}, 'queue': {},
             'generations': {'activity': 1}}
    try:
        ui._advance_raster_preparation(state)
        fn, args, future = jobs.pop(0)
        assert args[-1]()
        future.set_result(fn(*args))
        ui._advance_raster_preparation(state)
        assert store.prepared_pages('synthetic', ticket) == (0, 1, 2)
        assert not ui._background_preparation_pending(state, 'activity')
        state['paged_active'] = 'water'
        assert not args[-1](), 'A page change revokes the old background task.'
    finally:
        store.close()


def test_active_page_batch_stops_after_an_edit(monkeypatch):
    from concurrent.futures import Future
    from threading import BoundedSemaphore
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    jobs = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            jobs.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    ticket = store.put('synthetic', sample(3))
    state = {'owner': 'synthetic', 'visible': {'activity': True}, 'paged_active': 'activity',
             'preparation_order': ('activity',), 'wanted': {'activity': 'a'},
             'cache': {'activity': {'fingerprint': 'a', 'ticket': ticket}}, 'queue': {},
             'generations': {'activity': 1}}
    prepare = store.prepare_next_page
    def interrupt(*args, **kwargs):
        result = prepare(*args, **kwargs)
        state['wanted']['activity'] = 'edited'
        return result
    monkeypatch.setattr(store, 'prepare_next_page', interrupt)
    try:
        ui._advance_raster_preparation(state)
        fn, args, future = jobs.pop(0)
        assert fn(*args) == 'obsolete'
        future.set_result('obsolete')
        assert store.prepared_pages('synthetic', ticket) == (0,)
    finally:
        store.close()
