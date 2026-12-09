"""Synthetic pending-review lock and replacement safety checks."""

import builtins
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import ModuleType

import pytest

from app import monthly_report_entry_pending as pending


TOKEN = "7" * 32


def _emulate_windows_lock(monkeypatch, *, fail=False):
    """Exercise the Windows branch without changing pathlib's host platform."""
    real_os = os

    class WindowsOS:
        name = "nt"

        def __getattr__(self, name):
            return getattr(real_os, name)

    events = []
    fake = ModuleType("msvcrt")
    fake.LK_LOCK, fake.LK_UNLCK = 1, 2

    def locking(fd, mode, count):
        events.append((mode, count, real_os.lseek(fd, 0, real_os.SEEK_CUR)))
        if fail and mode == fake.LK_LOCK:
            raise OSError("Synthetic lock refusal")

    fake.locking = locking
    monkeypatch.setattr(pending, "os", WindowsOS())
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    original_import = builtins.__import__

    def no_fcntl(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "fcntl" and globals and globals.get("__name__") == pending.__name__:
            raise ModuleNotFoundError("No module named 'fcntl'")
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", no_fcntl)
    return events, fake


def test_pending_review_uses_windows_lock_protocol(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    events, fake = _emulate_windows_lock(monkeypatch)
    pending.record_rejected(TOKEN, digest="a" * 64,
                            filename="synthetic.docx", notice="Synthetic refusal")
    assert pending.read_pending(TOKEN)["filename"] == "synthetic.docx"
    assert events
    assert all(count == 1 and offset == 0 for _, count, offset in events)
    assert events[0][0] == fake.LK_LOCK
    assert events[-1][0] == fake.LK_UNLCK
    assert [mode for mode, _, _ in events].count(fake.LK_LOCK) == [
        mode for mode, _, _ in events
    ].count(fake.LK_UNLCK)


def test_failed_windows_lock_does_not_publish_a_record(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    _emulate_windows_lock(monkeypatch, fail=True)
    with pytest.raises(OSError, match="Synthetic lock refusal"):
        pending.record_rejected(TOKEN, digest="a" * 64,
                                filename="synthetic.docx", notice="Synthetic refusal")
    directory = pending.pending_directory(TOKEN)
    assert not (directory / "pending.json").exists()


def test_malformed_cleanup_keeps_a_newer_concurrent_rejection(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    directory = pending.pending_directory(TOKEN)
    directory.mkdir(parents=True)
    path = directory / "pending.json"
    path.write_text('{"version":0}', encoding="utf-8")

    original_read = Path.read_text
    before_delete = threading.Event()
    continue_delete = threading.Event()
    writer_done = threading.Event()
    errors = []
    reads = 0

    def paused_read(candidate, *args, **kwargs):
        nonlocal reads
        value = original_read(candidate, *args, **kwargs)
        if candidate == path:
            reads += 1
            if reads == 2:
                before_delete.set()
                if not continue_delete.wait(5):
                    raise AssertionError("Synthetic cleanup rendezvous timed out")
        return value

    monkeypatch.setattr(Path, "read_text", paused_read)

    def read_malformed():
        try:
            assert pending.read_pending(TOKEN) is None
        except BaseException as exc:
            errors.append(exc)

    def publish_replacement():
        try:
            pending.record_rejected(TOKEN, digest="b" * 64,
                                    filename="synthetic-new.docx", notice="Synthetic refusal")
        except BaseException as exc:
            errors.append(exc)
        finally:
            writer_done.set()

    reader = threading.Thread(target=read_malformed)
    writer = threading.Thread(target=publish_replacement)
    reader.start()
    try:
        assert before_delete.wait(5)
        writer.start()
        # On the old code this writer completes before the stale unlink; with
        # the lock it waits until cleanup finishes and then publishes safely.
        writer_done.wait(1)
    finally:
        continue_delete.set()
        reader.join(5)
        if writer.ident is not None:
            writer.join(5)
    assert not reader.is_alive() and not writer.is_alive()
    assert not errors, errors
    assert pending.read_pending(TOKEN)["filename"] == "synthetic-new.docx"


def test_child_process_must_acquire_its_own_pending_lock(tmp_path):
    """A fork must not inherit its parent's in-thread reentrancy authority."""
    directory = tmp_path / "synthetic-pending"
    ready, acquired = tmp_path / "ready", tmp_path / "acquired"
    child = None
    pid = None
    with pending._record_lock(directory):
        if hasattr(os, "fork"):
            pid = os.fork()
            if pid == 0:
                try:
                    ready.touch()
                    with pending._record_lock(directory):
                        acquired.touch()
                finally:
                    os._exit(0)
        else:
            code = (
                "from pathlib import Path; import sys; "
                "from app.monthly_report_entry_pending import _record_lock; "
                "directory, ready, acquired = map(Path, sys.argv[1:]); "
                "ready.touch(); "
                "lock = _record_lock(directory); lock.__enter__(); "
                "acquired.touch(); lock.__exit__(None, None, None)"
            )
            child = subprocess.Popen([sys.executable, "-c", code, str(directory),
                                      str(ready), str(acquired)])
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert ready.exists(), "Synthetic child did not start"
        time.sleep(0.3)
        blocked_until_release = not acquired.exists()
    if pid is not None:
        deadline = time.monotonic() + 10
        status = None
        while time.monotonic() < deadline:
            finished, candidate = os.waitpid(pid, os.WNOHANG)
            if finished:
                status = candidate
                break
            time.sleep(0.02)
        if status is None:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            pytest.fail("Synthetic child did not finish after lock release")
        assert os.waitstatus_to_exitcode(status) == 0
    else:
        assert child.wait(timeout=10) == 0
    assert blocked_until_release
    assert acquired.exists()
