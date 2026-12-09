from threading import Event
import time

import pytest

from app import workspace_save_queue as queue, workspace_saved_work as store
from app import monthly_report_testing as testing
from app.monthly_report_library import LibraryError

SCOPE = "a" * 32


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


def settled(worker):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = worker.status()
        if not status.pending:
            return status
        time.sleep(.01)
    pytest.fail("Background save did not settle")


def test_running_save_coalesces_later_edits_without_blocking_submit(monkeypatch):
    started, release = Event(), Event()
    original = store.save
    calls = []
    def blocked(*args, **kwargs):
        calls.append(args[2]["edit"])
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "save", blocked)
    worker = queue.SaveQueue(SCOPE, "expense", 0)
    worker.submit({"edit": "first"}, {"receipt": b"original"})
    assert started.wait(5)
    worker.submit({"edit": "second"}, {"receipt": b"original"})
    latest = {"edit": "third"}
    worker.submit(latest, {"receipt": b"original"})
    latest["edit"] = "changed after submission"
    release.set()
    status = settled(worker)
    assert status.error is None and status.revision == 2
    assert calls == ["first", "third"]
    assert store.load(SCOPE, "expense").metadata == {"edit": "third"}


def test_clear_follows_inflight_write_and_prevents_stale_resurrection(monkeypatch):
    started, release = Event(), Event()
    original = store.save
    def blocked(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return original(*args, **kwargs)
    monkeypatch.setattr(store, "save", blocked)
    worker = queue.SaveQueue(SCOPE, "purchase", 0)
    worker.submit({"edit": "first"}, {})
    assert started.wait(5)
    worker.submit({"edit": "later"}, {})
    worker.clear()
    with pytest.raises(LibraryError, match="review"):
        worker.submit({"edit": "after clear"}, {})
    release.set()
    status = settled(worker)
    assert status.error is None and status.cleared and status.revision == 2
    assert not store.load(SCOPE, "purchase").active
    with pytest.raises(store.SaveConflict):
        store.save(SCOPE, "purchase", {"stale": True}, {}, expected_revision=1)


def test_other_session_conflict_is_exposed_and_never_retried_automatically():
    first = queue.SaveQueue(SCOPE, "expense", 0)
    stale = queue.SaveQueue(SCOPE, "expense", 0)
    first.submit({"edit": "first session"}, {})
    assert settled(first).error is None
    stale.submit({"edit": "stale session"}, {})
    status = settled(stale)
    assert isinstance(status.error, store.SaveConflict)
    assert store.load(SCOPE, "expense").metadata == {"edit": "first session"}
    with pytest.raises(LibraryError, match="review"):
        stale.submit({"edit": "another attempt"}, {})


def test_worker_error_is_visible_and_existing_head_remains(monkeypatch):
    store.save(SCOPE, "expense", {"edit": "saved"}, {}, expected_revision=0)
    monkeypatch.setattr(store, "save", lambda *a, **k: (_ for _ in ()).throw(OSError("disk error")))
    worker = queue.SaveQueue(SCOPE, "expense", 1)
    worker.submit({"edit": "unsaved"}, {})
    assert isinstance(settled(worker).error, OSError)
    assert store.load(SCOPE, "expense").metadata == {"edit": "saved"}


def test_busy_queue_refuses_without_changing_saved_work(monkeypatch):
    class Full:
        def acquire(self, *, blocking):
            assert not blocking
            return False
    monkeypatch.setattr(queue, "_ADMISSION", Full())
    worker = queue.SaveQueue(SCOPE, "expense", 0)
    with pytest.raises(LibraryError, match="busy"):
        worker.submit({"edit": "still on page"}, {})
    assert not worker.status().pending
    assert not store.load(SCOPE, "expense").active
    with pytest.raises(LibraryError, match="busy"):
        worker.clear()
    assert not worker.status().pending


def test_background_save_retains_isolated_storage_scope():
    with testing.isolated("b" * 32):
        worker = queue.SaveQueue(SCOPE, "expense", 0)
        worker.submit({"edit": "test only"}, {})
    assert settled(worker).error is None
    assert not store.load(SCOPE, "expense").active
    with testing.isolated("b" * 32):
        assert store.load(SCOPE, "expense").metadata == {"edit": "test only"}
