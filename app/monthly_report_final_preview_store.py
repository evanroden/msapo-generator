"""Bounded, disposable viewing of the exact finished PDF bytes.

This separate store avoids relaxing source and draft-preview limits. A ticket
is private to one viewer owner; no file path or shared report data is exposed.
"""
from __future__ import annotations

from hashlib import sha256
import math
import os
from pathlib import Path
import tempfile
from time import monotonic
from threading import Event
from uuid import uuid4

import pymupdf as fitz

from app.monthly_report_preview_store import PreviewStore, PreviewTicket, _ScopedPreviewStore, _Stored
from app.monthly_report_size_limits import limit_bytes

MAX_FINAL_PDF_BYTES = limit_bytes('MSAPO_MAX_FINISHED_PDF_MB', 500)
MAX_FINAL_CACHE_BYTES = limit_bytes('MSAPO_MAX_FINISHED_PREVIEW_CACHE_MB', 512)
MAX_FINAL_PAGES = 1000
MAX_LINKS_PER_PAGE = 100
_CHUNK = 1024 * 1024


def _write_exact_pdf(path, raw, cancelled):
    """Write and hash the temporary original without another full-size copy."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        view = memoryview(raw)
        for offset in range(0, len(raw), _CHUNK):
            if cancelled.is_set():
                raise OSError('The preview session changed. Retry this preview.')
            stream.write(view[offset:offset + _CHUNK])
    digest = sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(_CHUNK):
            if cancelled.is_set():
                raise OSError('The preview session changed. Retry this preview.')
            digest.update(chunk)
    return digest.hexdigest()


class FinalPreviewStore(PreviewStore):
    """Keep final PDFs on private temporary disk and rasterize only requested pages."""

    def __init__(self, *, disk_bytes=MAX_FINAL_CACHE_BYTES, pdf_bytes=MAX_FINAL_PDF_BYTES,
                 raster_bytes=8 * 1024 * 1024, max_entries=4, max_age=30 * 60):
        super().__init__(disk_bytes=disk_bytes, raster_bytes=raster_bytes,
                         max_entries=max_entries, max_age=max_age)
        if pdf_bytes <= 0:
            raise ValueError('Finished PDF limit must be positive.')
        self.pdf_limit = pdf_bytes
        self._pending = {}
        self._closing = False

    def _release_pending(self, key):
        with self._lock:
            item = self._pending.pop(key, None)
            if item is None:
                return
            owner, path, size, ticket, _ = item
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # Failed cleanup remains revoked and fully accounted.
                self._files[key] = _Stored(owner, path, size, ticket, monotonic(), retired=True)
            else:
                self._disk_bytes -= size
            if self._closing and not self._pending:
                super().close()
                self._closing = False

    def put(self, owner, preview):
        if not isinstance(owner, str) or not owner:
            raise ValueError('A private preview owner is required.')
        raw = preview.pdf
        if (type(raw) is not bytes or not raw.startswith(b'%PDF-')
                or not 0 < len(raw) <= min(self.pdf_limit, self.disk_limit)):
            raise ValueError('The finished PDF exceeds its temporary-file budget or is invalid.')
        expected = getattr(preview, 'sha256', None) or sha256(raw).hexdigest()
        key = uuid4().hex
        reserved = PreviewTicket(key, 0, ())
        cancelled = Event()
        with self._lock:
            if self._closing:
                raise OSError('The finished PDF preview cache is closing. Retry this preview.')
            self._expire()
            for old in tuple(self._files):
                if (self._disk_bytes + len(raw) <= self.disk_limit
                        and len(self._files) + len(self._pending) < self.max_entries):
                    break
                self._remove(old)
            if (self._disk_bytes + len(raw) > self.disk_limit
                    or len(self._files) + len(self._pending) >= self.max_entries):
                raise OSError('The finished PDF preview cache is full. Retry this preview.')
            if self._directory is None:
                self._directory = tempfile.TemporaryDirectory(prefix='monthly-final-preview-')
            path = Path(self._directory.name) / (key + '.pdf')
            # Pin and account the reservation while slow I/O runs without the
            # cache lock. Other users can keep reading their existing pages.
            self._pending[key] = (owner, path, len(raw), reserved, cancelled)
            self._disk_bytes += len(raw)
        committed = False
        try:
            digest = _write_exact_pdf(path, raw, cancelled)
            if path.stat().st_size != len(raw) or digest != expected:
                raise OSError('The finished PDF preview did not match the download. Retry this preview.')
            with fitz.open(path) as document:
                if document.is_encrypted or not 0 < len(document) <= MAX_FINAL_PAGES:
                    raise ValueError('The finished PDF has no safely readable pages.')
                sizes = tuple((page.rect.width, page.rect.height) for page in document)
            if any(not all(math.isfinite(value) and value > 0 for value in size) for size in sizes):
                raise ValueError('The finished PDF has invalid page dimensions.')
            ticket = PreviewTicket(key, len(sizes), sizes)
            with self._lock:
                if cancelled.is_set() or self._closing:
                    raise OSError('The preview session changed. Retry this preview.')
                self._pending.pop(key)
                self._files[key] = _Stored(owner, path, len(raw), ticket, monotonic())
                committed = True
            return ticket
        finally:
            if not committed:
                self._release_pending(key)

    def discard_owner_prefix(self, prefix):
        if (not isinstance(prefix, str) or not prefix.startswith('qa:')
                or not prefix.endswith(':') or prefix.count(':') != 2 or not prefix[3:-1]):
            raise ValueError('A complete isolated preview owner scope is required.')
        with self._lock:
            for owner, _path, _size, _ticket, cancelled in self._pending.values():
                if owner.startswith(prefix):
                    cancelled.set()
            super().discard_owner_prefix(prefix)

    def links(self, owner, ticket, indexes):
        """Read bounded internal link targets from the same private final PDF."""
        if (not isinstance(indexes, (list, tuple)) or len(indexes) > 2
                or any(type(index) is not int or index < 0 for index in indexes)):
            raise ValueError('Choose at most two existing preview pages.')
        indexes = tuple(dict.fromkeys(indexes))
        with self._lock:
            entry = self._get(owner, ticket)
            if entry is None:
                return None
            if any(index >= entry.ticket.pages for index in indexes):
                raise ValueError('Choose at most two existing preview pages.')
            result = []
            with fitz.open(entry.path) as document:
                for index in indexes:
                    page = document[index]
                    bounds = page.rect
                    page_links = []
                    for link in page.get_links():
                        destination = link.get('page')
                        rect = link.get('from')
                        point = link.get('to')
                        if (link.get('kind') != fitz.LINK_GOTO or type(destination) is not int
                                or not 0 <= destination < ticket.pages or rect is None):
                            continue  # Never turn external/remote/PDF action links into navigation.
                        try:
                            coordinates = tuple(float(value) for value in (rect.x0, rect.y0, rect.x1, rect.y1))
                            target_y = float(point.y) if point is not None else 0.0
                        except (TypeError, ValueError, AttributeError):
                            continue
                        if (not all(math.isfinite(value) for value in (*coordinates, target_y))
                                or not 0 <= coordinates[0] < coordinates[2] <= bounds.width
                                or not 0 <= coordinates[1] < coordinates[3] <= bounds.height):
                            continue
                        target_height = ticket.sizes[destination][1]
                        page_links.append({
                            'page': destination,
                            'rect': (coordinates[0] / bounds.width, coordinates[1] / bounds.height,
                                     coordinates[2] / bounds.width, coordinates[3] / bounds.height),
                            'targetY': min(1.0, max(0.0, target_y / target_height)),
                        })
                        if len(page_links) >= MAX_LINKS_PER_PAGE:
                            break
                    result.append((index, tuple(page_links)))
            return tuple(result)

    def close(self):
        with self._lock:
            self._closing = True
            for _owner, _path, _size, _ticket, cancelled in self._pending.values():
                cancelled.set()
            for key in list(self._files):
                self._remove(key)
            if not self._pending:
                super().close()
                self._closing = False


_LIVE_FINAL_STORE = FinalPreviewStore()
_QA_FINAL_STORE = FinalPreviewStore()


class _ScopedFinalPreviewStore(_ScopedPreviewStore):
    def _active(self):
        from app.monthly_report_testing import scope
        return _QA_FINAL_STORE if scope() is not None else _LIVE_FINAL_STORE

    def put(self, owner, preview):
        store = self._active()
        scoped_owner = self._scoped_owner(owner)
        ticket = store.put(scoped_owner, preview)
        try:
            # A reset or changed isolated context while the file was being
            # written must not recreate a retired namespace.
            if self._active() is not store or self._scoped_owner(owner) != scoped_owner:
                raise OSError('The preview session changed. Retry this preview.')
        except BaseException:
            store.discard(scoped_owner, ticket)
            raise
        return ticket

    def links(self, owner, ticket, indexes):
        return self._active().links(self._scoped_owner(owner), ticket, indexes)

    def reset_scope(self):
        from app.monthly_report_testing import scope
        selected = scope()
        if selected is None:
            raise ValueError('QA preview reset requires a verified isolated context.')
        _QA_FINAL_STORE.discard_owner_prefix('qa:' + selected + ':')


FINAL_STORE = _ScopedFinalPreviewStore()
