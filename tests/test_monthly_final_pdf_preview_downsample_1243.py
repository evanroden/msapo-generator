"""The finished view uses the original PDF, even above the old 25 MiB cap."""
from contextlib import contextmanager
from hashlib import sha256
from types import SimpleNamespace
import os

import pymupdf as fitz
import pytest

from app import monthly_report_output_ui as output_ui
from app import reference_preview
from app.monthly_report_final_preview_store import FinalPreviewStore


@pytest.fixture(scope='module')
def large_pdf():
    with fitz.open() as document:
        for index in range(3):
            page = document.new_page(width=300 + index * 25, height=400)
            page.insert_text((20, 30), f'Synthetic page {index + 1}')
            if index == 1:
                # A real lossless image stream makes the PDF exceed the old
                # viewer limit without using a private report or its artwork.
                pix = fitz.Pixmap(fitz.csRGB, 3000, 3000, os.urandom(3000 * 3000 * 3), False)
                page.insert_image(page.rect, pixmap=pix)
            if index == 2:
                page.set_rotation(90)
        raw = document.tobytes()
    assert len(raw) > 25 * 1024 * 1024
    return raw


def test_large_final_view_passes_exact_download_bytes(monkeypatch, large_pdf):
    state, shown = {}, []
    @contextmanager
    def container(*, key):
        yield
    monkeypatch.setattr(output_ui.st, 'session_state', state)
    monkeypatch.setattr(output_ui.st, 'container', container)
    monkeypatch.setattr(output_ui.st, 'expander', lambda *a, **k: container(key='verification'))
    monkeypatch.setattr(output_ui.st, 'code', lambda *a, **k: None)
    monkeypatch.setattr(output_ui.st, 'markdown', lambda *a: None)
    monkeypatch.setattr(output_ui.st, 'caption', lambda *a: None)
    monkeypatch.setattr(reference_preview, 'render_reference', lambda **kw: shown.append(kw))
    package = SimpleNamespace(docx=b'synthetic Word', pdf=large_pdf, pdf_name='result.pdf', fingerprint='draft')
    state['monthly_package'] = package
    output_ui.render_current_session_pdf_preview(package, SimpleNamespace(fingerprint='draft'),
                                                  'monthly', session_scope='owner')
    assert len(shown) == 1
    assert shown[0]['raw'] is package.pdf and shown[0]['exact_final'] is True
    assert output_ui.final_pdf_artifact_identity(package)[2] == sha256(shown[0]['raw']).hexdigest()


def test_file_backed_view_reads_exact_large_pdf_and_isolates_owners(large_pdf):
    store = FinalPreviewStore(disk_bytes=len(large_pdf) + 1024, pdf_bytes=len(large_pdf))
    try:
        digest = sha256(large_pdf).hexdigest()
        ticket = store.put('owner-a', SimpleNamespace(pdf=large_pdf, sha256=digest))
        entry = store._files[ticket.key]
        assert entry.path.stat().st_mode & 0o777 == 0o600
        assert sha256(entry.path.read_bytes()).hexdigest() == digest
        assert ticket.pages == 3 and ticket.sizes == ((300, 400), (325, 400), (400, 350))
        assert store.pages('owner-b', ticket, (0,), dpi=96) is None
        with fitz.open(stream=large_pdf, filetype='pdf') as original:
            for index in (0, 1, 2):
                expected = original[index].get_pixmap(matrix=fitz.Matrix(96/72, 96/72),
                    colorspace=fitz.csRGB, alpha=False).tobytes('jpeg', jpg_quality=88)
                assert store.pages('owner-a', ticket, (index,), dpi=96) == ((index, expected),)
        store.discard('owner-a', ticket)
        assert not entry.path.exists()
        assert store.pages('owner-a', ticket, (0,), dpi=96) is None
    finally:
        store.close()


def test_final_view_internal_links_use_the_owned_pdf_and_rotated_geometry():
    with fitz.open() as document:
        document.new_page(width=300, height=400)
        target = document.new_page(width=200, height=500)
        target.set_rotation(90)
        first = document[0]
        first.insert_link({'kind': fitz.LINK_GOTO, 'from': fitz.Rect(20, 30, 100, 50),
                           'page': 1, 'to': fitz.Point(25, 100)})
        first.insert_link({'kind': fitz.LINK_URI, 'from': fitz.Rect(20, 80, 100, 100),
                           'uri': 'https://example.invalid/'})
        first.set_rotation(90)
        raw = document.tobytes()
    store = FinalPreviewStore(disk_bytes=len(raw) * 2)
    try:
        ticket = store.put('owner', SimpleNamespace(pdf=raw))
        assert store.links('other', ticket, (0,)) is None
        (index, links), = store.links('owner', ticket, (0,))
        assert index == 0 and len(links) == 1  # No external browser navigation.
        assert links[0]['page'] == 1
        assert links[0]['rect'] == pytest.approx((350 / 400, 20 / 300, 370 / 400, 100 / 300))
        assert links[0]['targetY'] == pytest.approx(25 / 200)
        assert store.links('owner', ticket, (1,)) == ((1, ()),)
        store.discard('owner', ticket)
        assert store.links('owner', ticket, (0,)) is None
    finally:
        store.close()


def test_failed_or_mismatched_write_is_not_available_and_does_not_consume_budget(large_pdf):
    store = FinalPreviewStore(disk_bytes=len(large_pdf) + 1, pdf_bytes=len(large_pdf))
    try:
        with pytest.raises(OSError, match='did not match'):
            store.put('owner', SimpleNamespace(pdf=large_pdf, sha256='0' * 64))
        assert store.stats()['pdf_bytes'] == 0
        assert store.stats()['pdf_entries'] == 0
        with pytest.raises(ValueError, match='budget'):
            store.put('owner', SimpleNamespace(pdf=large_pdf + b'x'))
        assert store.stats()['pdf_bytes'] == 0
    finally:
        store.close()


def test_slow_final_file_write_does_not_block_another_owner(monkeypatch):
    from threading import Event, Thread
    from app import monthly_report_final_preview_store as module
    with fitz.open() as document:
        document.new_page().insert_text((20, 40), 'Synthetic existing preview')
        raw = document.tobytes()
    store = FinalPreviewStore(disk_bytes=len(raw) * 3)
    first = store.put('one', SimpleNamespace(pdf=raw))
    started, release, page_done = Event(), Event(), Event()
    original = module._write_exact_pdf
    errors = []
    def slow_write(path, data, cancelled):
        started.set()
        assert release.wait(5)
        return original(path, data, cancelled)
    def add():
        try:
            store.put('two', SimpleNamespace(pdf=raw))
        except BaseException as exc:
            errors.append(exc)
    monkeypatch.setattr(module, '_write_exact_pdf', slow_write)
    worker = Thread(target=add)
    worker.start()
    try:
        assert started.wait(5)
        reader = Thread(target=lambda: (store.pages('one', first, (0,), dpi=96), page_done.set()))
        reader.start()
        assert page_done.wait(2), 'another owner was blocked by the slow file write'
        reader.join()
    finally:
        release.set()
        worker.join(5)
        store.close()
    assert not worker.is_alive() and not errors


def test_reset_cancels_an_inflight_private_file_without_republishing(monkeypatch):
    from threading import Event, Thread
    from app import monthly_report_final_preview_store as module
    with fitz.open() as document:
        document.new_page()
        raw = document.tobytes()
    store = FinalPreviewStore(disk_bytes=len(raw) * 2)
    started, release = Event(), Event()
    original = module._write_exact_pdf
    errors = []
    def slow_write(path, data, cancelled):
        started.set()
        assert release.wait(5)
        return original(path, data, cancelled)
    def add():
        try:
            store.put('qa:test:lease:owner', SimpleNamespace(pdf=raw))
        except OSError as exc:
            errors.append(exc)
    monkeypatch.setattr(module, '_write_exact_pdf', slow_write)
    worker = Thread(target=add)
    worker.start()
    try:
        assert started.wait(5)
        store.discard_owner_prefix('qa:test:')
    finally:
        release.set()
        worker.join(5)
    assert errors and store.stats()['pdf_entries'] == 0 and store.stats()['pdf_bytes'] == 0
    store.close()


def test_saved_version_uses_exact_large_pdf_view(monkeypatch, large_pdf):
    from app import monthly_report_private_export as private_export
    from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

    current = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    package = SimpleNamespace(docx=b'synthetic word', docx_name='saved.docx', pdf=large_pdf,
                              pdf_name='saved.pdf', fingerprint=current.fingerprint, pdf_error='')
    active = ('private', 'owner', (private_export.scope(current), 1, current.fingerprint))
    shown, downloads = [], []
    @contextmanager
    def expander(*args, **kwargs):
        yield
    st = SimpleNamespace(session_state={'_monthly_private_export_active': active, 'private_package': package},
                         expander=expander, caption=lambda *a, **k: None,
                         button=lambda *a, **k: False,
                         download_button=lambda label, data, *a, **k: downloads.append((label, data)))
    monkeypatch.setattr(private_export, 'preflight', lambda draft: ())
    monkeypatch.setattr(private_export, 'render_candidate', lambda draft: draft)
    monkeypatch.setattr(output_ui, 'render_current_session_pdf_preview',
                        lambda package, *a, **kw: shown.append((package.pdf, kw)))
    private_export.render_private_export(st, current, SimpleNamespace(draft=current, revision=1), active)
    assert ('Download private PDF', large_pdf) in downloads
    assert shown == [(large_pdf, {'session_scope': 'owner', 'heading': 'Final PDF · selected saved version'})]


def test_exact_final_viewer_accepts_a_page_beyond_source_preview_limit(monkeypatch):
    state, surfaces, views = {}, [], []
    store = FinalPreviewStore(disk_bytes=4 * 1024 * 1024)
    monkeypatch.setattr(reference_preview, 'FINAL_STORE', store)
    monkeypatch.setattr(reference_preview.st, 'session_state', state)
    monkeypatch.setattr(reference_preview.st, 'fragment', lambda fn: surfaces.append(fn) or fn)
    monkeypatch.setattr(reference_preview, 'render_view', lambda **kw: views.append(kw))
    with fitz.open() as document:
        for index in range(151):
            page = document.new_page(width=180, height=180)
            if index == 150:
                page.insert_text((20, 40), 'Synthetic final page')
        raw = document.tobytes()
    try:
        reference_preview.render_reference(key='long-final', owner_scope='private-session',
                                           title='Finished PDF', raw=raw,
                                           filename='final.pdf', exact_final=True)
        surface, first = surfaces[-1], views[-1]
        state[first['key']] = {'viewport': {'generation': first['generation'],
                               'visible': True, 'pages': [0], 'dpi': 96}}
        first['on_change']()
        surface()
        admitted = views[-1]
        assert admitted['ticket'].pages == 151
        state[admitted['key']] = {'viewport': {'generation': admitted['generation'],
                                  'visible': True, 'pages': [150], 'dpi': 96}}
        admitted['on_change']()
        surface()
        assert views[-1]['images'][0][0] == 150
    finally:
        store.close()


def test_final_preview_recovers_if_ticket_expires_after_loading_page(monkeypatch):
    state, surfaces, views, warnings = {}, [], [], []
    store = FinalPreviewStore(disk_bytes=1024 * 1024)
    monkeypatch.setattr(reference_preview, 'FINAL_STORE', store)
    monkeypatch.setattr(reference_preview.st, 'session_state', state)
    monkeypatch.setattr(reference_preview.st, 'fragment', lambda fn: surfaces.append(fn) or fn)
    monkeypatch.setattr(reference_preview.st, 'warning', lambda message: warnings.append(message))
    monkeypatch.setattr(reference_preview.st, 'button', lambda *args, **kwargs: False)
    monkeypatch.setattr(reference_preview, 'render_view', lambda **kw: views.append(kw))
    monkeypatch.setattr(store, 'links', lambda *args, **kwargs: None)
    with fitz.open() as document:
        document.new_page().insert_text((20, 40), 'Synthetic preview page')
        raw = document.tobytes()
    try:
        reference_preview.render_reference(key='expired-final', owner_scope='private-session',
                                           title='Finished PDF', raw=raw,
                                           filename='final.pdf', exact_final=True)
        surface, first = surfaces[-1], views[-1]
        state[first['key']] = {'viewport': {'generation': first['generation'],
                               'visible': True, 'pages': [0], 'dpi': 96}}
        first['on_change']()
        surface()
        assert views[-1]['ticket'] is None
        assert views[-1]['images'] == () and views[-1]['links'] == ()
        assert views[-1]['status'] == 'Preview unavailable — retry'
        assert warnings and 'expired' in warnings[-1]
    finally:
        store.close()
