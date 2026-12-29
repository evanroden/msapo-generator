"""Synthetic bounded preparation, no authentic report fixtures."""
from concurrent.futures import Future
from threading import BoundedSemaphore

from app.monthly_report_preview_preparation import next_preparation, refresh_preparation
from app import monthly_report_section_preview_ui as ui


def test_only_registered_included_neighbours_next_page_first():
    order = ('cover', 'activity', 'water', 'training')
    registered = dict.fromkeys(order)
    assert next_preparation(order, {}, registered) == ()
    assert next_preparation(order, {'cover': True}, registered) == ('activity',)
    assert next_preparation(order, {'activity': True}, registered) == ('water', 'cover')
    assert next_preparation(order, {'activity': True, 'water': True}, registered) == ('training', 'cover')
    assert next_preparation(order, {'training': True}, registered) == ('water',)
    assert next_preparation(order, {'activity': True}, {'cover': 1}) == ('cover',)
    assert next_preparation(order, {'activity': True}, {'training': 1}) == ()


def state():
    return {'owner': 'synthetic-preparation', 'visible': {'activity': True},
            'preparation_order': ('activity', 'water', 'training', 'rfi'),
            'wanted': {'activity': 'a', 'water': 'w', 'training': 't', 'rfi': 'r'},
            'requests': {'activity': ('a', object(), {}, 'Activity'),
                         'water': ('w', object(), {}, 'Water'),
                         'training': ('t', object(), {}, 'Training'),
                         'rfi': ('r', object(), {}, 'RFI')},
            'queue': {}, 'cache': {'activity': {'fingerprint': 'a'}}, 'running': None, 'last_good': {}}


def test_neighbours_follow_the_open_page_and_distant_work_is_retired():
    s = state()
    refresh_preparation(s)
    assert tuple(s['queue']) == ('water',)
    s['visible'] = {'water': True}
    s['cache']['water'] = {'fingerprint': 'w'}
    s['queue'].clear()
    refresh_preparation(s)
    assert s['preparing'] == ('training', 'activity')
    assert tuple(s['queue']) == ('training',), 'The previous page is ready already.'
    # Opened with the page picker: neither neighbour was ever shown.
    s['visible'] = {'training': True}
    s['cache'] = {'training': {'fingerprint': 't'}}
    s['queue'].clear()
    refresh_preparation(s)
    assert s['preparing'] == ('rfi', 'water')
    assert tuple(s['queue']) == ('rfi', 'water'), 'The next page is prepared first.'
    s['visible'] = {'activity': True}
    s['cache'] = {'activity': {'fingerprint': 'a'}}
    refresh_preparation(s)
    assert s['preparing'] == ('water',) and tuple(s['queue']) == ('water',)
    s['visible'] = {}
    refresh_preparation(s)
    assert s['preparing'] == () and not s['queue']


def test_visible_queue_precedes_preparation_and_uses_existing_slot(monkeypatch):
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            submitted.append(args)
            return Future()
    slot = BoundedSemaphore(1)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', slot)
    s = state()
    refresh_preparation(s)  # Speculative request was queued first.
    s['cache'].clear()
    ui._enqueue_visible(s, 'activity')
    ui._advance_preview_queue(s)
    assert s['running'][0] == 'activity'
    assert not slot.acquire(False)
    assert len(submitted) == 1
    slot.release()


def test_prepared_pdf_is_not_visible_and_does_not_claim_page_readiness(monkeypatch):
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            submitted.append(args)
            return Future()
    slot = BoundedSemaphore(1)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', slot)
    s = state()
    ui._advance_preview_queue(s)
    assert s['running'][0] == 'water'
    assert not ui._pending(s, 'water')
    is_current = submitted[0][-2]
    assert is_current()
    s['wanted']['water'] = 'changed'
    assert not is_current()
    s['wanted']['water'] = 'w'
    s['visible'] = {'training': True}
    refresh_preparation(s)
    assert is_current(), 'It is the previous page now, so its work stays useful.'
    s['visible'] = {'rfi': True}
    refresh_preparation(s)
    assert not is_current()
    slot.release()


def test_preparation_does_not_publish_after_navigation_or_aba(monkeypatch):
    import pymupdf as fitz
    from app.monthly_report_preview import ReportPreview
    from app.monthly_report_preview_store import PreviewStore
    futures = []; checks = []
    class Worker:
        def submit(self, fn, *args):
            checks.append(args[-2])
            f = Future(); futures.append(f); return f
    store = PreviewStore(); slot = BoundedSemaphore(1)
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', slot)
    s = state(); s['generations'] = {'water': 1}
    try:
        ui._advance_preview_queue(s)
        assert checks[0]()
        s['generations']['water'] = 3
        assert not checks[0](), 'Same fingerprint after ABA is a different request'
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72,72), 'Synthetic old preparation')
            ticket = store.put(s['owner'], ReportPreview(pdf.tobytes(), 1, 'Synthetic', 'Synthetic'))
        s['visible'] = {'rfi': True}
        refresh_preparation(s)
        futures[0].set_result({'ticket': ticket, 'pages': 1}); slot.release()
        ui._advance_preview_queue(s)
        assert not store.available(s['owner'], ticket)
        assert 'water' not in s['cache']
    finally:
        store.close()


def test_no_preparation_while_current_pdf_missing_stale_or_failed():
    for entry in (None, {'fingerprint':'old'}, {'fingerprint':'a','error':'Synthetic failure'}):
        s = state()
        s['cache'] = {'activity': entry} if entry else {}
        refresh_preparation(s)
        assert not s['queue']


def test_visible_edit_retains_inflight_unchanged_successor_without_new_work():
    s = state()
    refresh_preparation(s)
    future = Future()
    s['running'] = ('water', 'w', future)
    s['queue'].clear()
    s['wanted']['activity'] = 'edited'
    s['cache'].pop('activity')
    refresh_preparation(s)
    assert s['preparing'] == ('water',)
    assert not s['queue']
    assert ui.eligible(s, 'water')
    s['visible'] = {'rfi': True}
    refresh_preparation(s)
    assert not ui.eligible(s, 'water')


def test_successor_pages_are_prepared_initial_page_first_without_claiming_visible_readiness(monkeypatch):
    from dataclasses import replace
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            submitted.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    current = store.put('synthetic-preparation', sample(1))
    following = store.put('synthetic-preparation', replace(sample(3), initial_page=2))
    s = state()
    s['preparing'] = ('water',)
    s['cache'] = {'activity': {'fingerprint': 'a', 'ticket': current},
                  'water': {'fingerprint': 'w', 'ticket': following}}
    s['generations'] = {'activity': 1, 'water': 2}
    order = []
    prepare = store.prepare_next_page
    def tracked(*args, **kwargs):
        result = prepare(*args, **kwargs)
        order.append(store.prepared_pages(s['owner'], following))
        return result
    monkeypatch.setattr(store, 'prepare_next_page', tracked)
    try:
        assert ui._background_preparation_pending(s, 'activity')
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        assert args[-1]()
        future.set_result(fn(*args))
        assert order == [(2,), (0, 2), (0, 1, 2)]
        assert not ui._pending(s, 'water')
        ui._advance_raster_preparation(s)
        assert not submitted
        assert not ui._background_preparation_pending(s, 'activity')
        s['wanted']['activity'] = 'edited'
        assert not args[-1](), 'Visible edits must cancel speculative work'
        s['wanted']['activity'] = 'a'
        s['visible'] = {'rfi': True}
        s['cache']['rfi'] = {'fingerprint': 'r', 'ticket': current}
        refresh_preparation(s)
        assert not args[-1](), 'Navigation must cancel the old successor'
    finally:
        store.close()


def test_successor_byte_budget_does_not_prevent_preparation_after_navigation(monkeypatch):
    from app.monthly_report_preview_store import PreviewStore, MAX_PAGE_BYTES
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            submitted.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    monkeypatch.setattr(ui, 'NEXT_RASTER_BYTES', MAX_PAGE_BYTES, raising=False)
    s = state(); s['preparing'] = ('water',)
    current = store.put(s['owner'], sample(1))
    following = store.put(s['owner'], sample(3))
    s['cache'] = {'activity': {'fingerprint': 'a', 'ticket': current},
                  'water': {'fingerprint': 'w', 'ticket': following}}
    try:
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        outcome = fn(*args)
        assert outcome == 'speculative_limit'
        future.set_result(outcome)
        ui._advance_raster_preparation(s)
        assert not submitted and not ui._background_preparation_pending(s, 'activity')
        assert store.prepared_pages(s['owner'], following) == (0,)
        s['visible'] = {'water': True}
        s['preparing'] = ()
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        future.set_result(fn(*args))
        ui._advance_raster_preparation(s)
        assert store.prepared_pages(s['owner'], following) == (0, 1, 2)
    finally:
        store.close()


def test_successor_batch_stops_between_pages_when_visible_work_arrives(monkeypatch):
    from contextlib import contextmanager
    from app import monthly_report_render_jobs as jobs
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    submitted, leases = [], []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            submitted.append((fn, args, future))
            return future
    @contextmanager
    def work_slot(**_kwargs):
        leases.append('acquire')
        try:
            yield
        finally:
            leases.append('release')
    monkeypatch.setattr(jobs, 'work_slot', work_slot)
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    s = state(); s['preparing'] = ('water',)
    current = store.put(s['owner'], sample(1))
    following = store.put(s['owner'], sample(3))
    s['cache'] = {'activity': {'fingerprint': 'a', 'ticket': current},
                  'water': {'fingerprint': 'w', 'ticket': following}}
    prepare = store.prepare_next_page
    def interrupt(*args, **kwargs):
        result = prepare(*args, **kwargs)
        s['queue']['activity'] = s['requests']['activity']
        return result
    monkeypatch.setattr(store, 'prepare_next_page', interrupt)
    try:
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        assert fn(*args) == 'obsolete'
        future.set_result('obsolete')
        assert leases == ['acquire', 'release']
        assert store.prepared_pages(s['owner'], following) == (0,)
    finally:
        store.close()


def test_successor_page_budget_stops_heartbeat_and_active_section_continues(monkeypatch):
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            submitted.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    monkeypatch.setattr(ui, 'NEXT_RASTER_PAGES', 2)
    s = state(); s['preparing'] = ('water',)
    current = store.put(s['owner'], sample(1))
    following = store.put(s['owner'], sample(3))
    s['cache'] = {'activity': {'fingerprint': 'a', 'ticket': current},
                  'water': {'fingerprint': 'w', 'ticket': following}}
    try:
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        future.set_result(fn(*args))
        ui._advance_raster_preparation(s)
        assert not submitted and not ui._background_preparation_pending(s, 'activity')
        assert store.prepared_pages(s['owner'], following) == (0, 1)
        s['visible'] = {'water': True}; s['preparing'] = ()
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        future.set_result(fn(*args))
        ui._advance_raster_preparation(s)
        assert store.prepared_pages(s['owner'], following) == (0, 1, 2)
    finally:
        store.close()


def test_global_limit_on_successor_can_retry_when_section_opens(monkeypatch):
    from app.monthly_report_preview_store import PreviewStore, MAX_PAGE_BYTES
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            submitted.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    s = state(); s['preparing'] = ('water',)
    current = store.put(s['owner'], sample(1))
    following = store.put(s['owner'], sample(2))
    s['cache'] = {'activity': {'fingerprint': 'a', 'ticket': current},
                  'water': {'fingerprint': 'w', 'ticket': following}}
    original_limit = store.disk_limit
    store.disk_limit = store.stats()['pdf_bytes'] + MAX_PAGE_BYTES - 1
    try:
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        assert fn(*args) == 'speculative_limit'
        future.set_result('speculative_limit')
        ui._advance_raster_preparation(s)
        assert not submitted and following.key not in s.get('raster_limited', ())
        store.disk_limit = original_limit
        s['visible'] = {'water': True}; s['preparing'] = ()
        ui._advance_raster_preparation(s)
        fn, args, future = submitted.pop()
        future.set_result(fn(*args))
        ui._advance_raster_preparation(s)
        assert store.prepared_pages(s['owner'], following) == (0, 1)
    finally:
        store.close()


def test_one_page_successor_is_warmed_and_visible_work_takes_priority(monkeypatch):
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample
    store = PreviewStore()
    jobs = []
    class Worker:
        def submit(self, fn, *args):
            jobs.append((fn, args))
            return Future()
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    s = state(); s['preparing'] = ('water',)
    s['cache'] = {key: {'fingerprint': fingerprint, 'ticket': store.put(s['owner'], sample(1))}
                  for key, fingerprint in (('activity', 'a'), ('water', 'w'))}
    try:
        s['queue']['activity'] = s['requests']['activity']
        ui._advance_raster_preparation(s)
        assert not jobs
        s['queue'].clear()
        ui._advance_raster_preparation(s)
        assert len(jobs) == 1 and jobs[0][1][1] == s['cache']['water']['ticket']
        assert jobs[0][1][-1]()
        s['queue']['activity'] = s['requests']['activity']
        assert not jobs[0][1][-1]()
    finally:
        store.close()


def test_page_images_of_the_next_page_are_prepared_before_the_previous_page(monkeypatch):
    from app.monthly_report_preview_store import PreviewStore
    from test_monthly_report_preview_store import sample

    store = PreviewStore()
    submitted = []
    class Worker:
        def submit(self, fn, *args):
            future = Future()
            submitted.append((fn, args, future))
            return future
    monkeypatch.setattr(ui, 'STORE', store)
    monkeypatch.setattr(ui, '_PREVIEW_WORKER', Worker())
    monkeypatch.setattr(ui, '_PREVIEW_SLOT', BoundedSemaphore(1))
    s = state()
    s['visible'] = {'water': True}
    s['cache'] = {key: {'fingerprint': fingerprint, 'ticket': store.put(s['owner'], sample(1))}
                  for key, fingerprint in (('activity', 'a'), ('water', 'w'), ('training', 't'))}
    refresh_preparation(s)
    try:
        order = []
        for _ in range(2):
            ui._advance_raster_preparation(s)
            assert len(submitted) == 1, 'One page of background work at a time.'
            fn, args, future = submitted.pop()
            order.append(next(key for key, entry in s['cache'].items() if entry['ticket'] == args[1]))
            future.set_result(fn(*args))
        assert order == ['training', 'activity']
        ui._advance_raster_preparation(s)
        assert not submitted and not ui._background_preparation_pending(s, 'water')
    finally:
        store.close()
