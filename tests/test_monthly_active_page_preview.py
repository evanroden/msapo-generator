"""The paged editor prepares its preview even outside the viewport."""
from streamlit.testing.v1 import AppTest

from app import monthly_report_section_preview_ui as ui
from app.monthly_report_preview_preparation import eligible, refresh_preparation
from report_preview_test_support import immediate_worker, payload
from test_monthly_report_section_preview import fake_converter


def test_active_editor_prioritizes_its_current_preview_then_one_successor():
    state = {'visible': {'activity': False}, 'paged_active': 'activity',
             'preparation_order': ('activity', 'water', 'training'),
             'wanted': {'activity': 'a', 'water': 'w', 'training': 't'},
             'requests': {'activity': ('a', None, {}, 'Activity'),
                          'water': ('w', None, {}, 'Water'),
                          'training': ('t', None, {}, 'Training')},
             'queue': {}, 'cache': {}, 'running': None}
    refresh_preparation(state)
    assert eligible(state, 'activity') and state['preparing'] == ('water',)
    assert not state['queue'], 'The successor waits until the current PDF is ready.'
    state['cache']['activity'] = {'fingerprint': 'a'}
    refresh_preparation(state)
    assert tuple(state['queue']) == ('water',)
    state['paged_active'] = 'training'
    refresh_preparation(state)
    assert not eligible(state, 'water') and not state['queue']


def test_offscreen_active_page_builds_current_and_next_without_viewport_event(monkeypatch, tmp_path):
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
    for _ in range(4):
        app.run()  # Equivalent to bounded preview-fragment heartbeat deliveries.
    assert not app.exception
    state = app.session_state['offscreen_ordered_previews']
    assert not state['visible'].get('activity')
    assert state['paged_active'] == 'activity'
    assert set(state['cache']) == {'activity', 'water'}
    assert len(calls) == 2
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
        for _ in range(3):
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
