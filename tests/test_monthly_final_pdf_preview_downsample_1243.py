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
