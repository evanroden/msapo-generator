"""Bounded background saver for an already authenticated working copy.

One queue belongs to one live editor session. It serializes its own writes,
coalesces queued updates, and never resolves a conflict by overwriting a newer
head. It does not read Streamlit session state or render any controls.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import BoundedSemaphore, Lock

from app import workspace_saved_work as store
from app import monthly_report_testing as testing
from app.monthly_report_library import LibraryError

_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="workspace-save")
_ADMISSION = BoundedSemaphore(10)  # two running plus at most eight waiting sessions


@dataclass(frozen=True)
class SaveStatus:
    revision: int
    pending: bool
    cleared: bool
    error: Exception | None


class SaveQueue:
    def __init__(self, scope: str, workflow: str, revision: int):
        # Validate the exact scope/workflow before any work can be queued.
        store._folder(scope, workflow)
        # Worker threads do not inherit ContextVars. Retain the QA namespace
        # and its lease, so a delayed write cannot reach live storage or revive
        # a test namespace after it has been reset.
        self._namespace = testing.capture_namespace()
        if type(revision) is not int or revision < 0:
            raise LibraryError("The saved-work revision is invalid.")
        self._scope, self._workflow, self._revision = scope, workflow, revision
        self._lock = Lock()
        self._pending = None
        self._future = None
        self._error = None
        self._closing = False
        self._cleared = False

    def _start(self):
        # Called only while holding the lock. A worker remains responsible for
        # draining all later submissions until it explicitly goes idle.
        if self._future is None:
            admission = _ADMISSION
            if not admission.acquire(blocking=False):
                raise LibraryError("Saving is busy. Your current edits remain on this page; try again.")
            try:
                self._future = _POOL.submit(self._run, admission)
            except Exception:
                admission.release()
                raise

    def submit(self, metadata: dict, attachments: dict[str, bytes]) -> None:
        # Detach the immutable request from mutable widget state before the
        # worker sees it. File content is immutable bytes, never uploader handles.
        metadata = store._metadata(metadata)
        if (not isinstance(attachments, dict) or len(attachments) > store.MAX_FILES
                or any(not isinstance(k, str) or not store._NAME.fullmatch(k)
                       or not isinstance(v, bytes) or len(v) > store.MAX_FILE_BYTES
                       for k, v in attachments.items())
                or sum(len(v) for v in attachments.values()) > store.MAX_TOTAL_BYTES):
            raise LibraryError("An original file cannot be saved safely.")
        packet = (metadata, dict(attachments))
        with self._lock:
            if self._error is not None or self._closing or self._cleared:
                raise LibraryError("This working copy needs review before another save.")
            self._pending = ("save", packet)
            try:
                self._start()
            except Exception:
                self._pending = None
                raise

    def clear(self) -> None:
        """Queue a clear after the current write, dropping unsaved later edits."""
        with self._lock:
            if self._error is not None or self._closing or self._cleared:
                raise LibraryError("This working copy needs review before it can be cleared.")
            self._closing = True
            self._pending = ("clear", None)
            try:
                self._start()
            except Exception:
                self._closing = False
                self._pending = None
                raise

    def status(self) -> SaveStatus:
        with self._lock:
            return SaveStatus(self._revision, self._future is not None, self._cleared, self._error)

    def _run(self, admission):
        try:
            with self._namespace():
                self._drain()
        finally:
            admission.release()

    def _drain(self):
        while True:
            with self._lock:
                request = self._pending
                if request is None:
                    self._future = None
                    return
                self._pending = None
                revision = self._revision
            kind, packet = request
            try:
                if kind == "save":
                    result = store.save(self._scope, self._workflow, *packet, expected_revision=revision)
                else:
                    result = store.clear(self._scope, self._workflow, expected_revision=revision)
            except Exception as exc:  # surfaced to the session; never claim a failed save
                with self._lock:
                    self._error = exc
                    self._pending = None
                    self._future = None
                return
            with self._lock:
                self._revision = result.revision
                if kind == "clear":
                    self._cleared = True
                    self._future = None
                    return
