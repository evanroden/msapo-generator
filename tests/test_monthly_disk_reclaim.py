import errno
import os
import time

import pytest

from app import monthly_report_entry_pending as pending
from app import monthly_report_library as library
from app import monthly_report_testing as testing

IDENTITY, GENERATION = "a" * 32, "b" * 32


def _copy(base, age):
    target = base / testing._BUCKET / IDENTITY
    target.mkdir(parents=True)
    (target / testing._SENTINEL).write_text(IDENTITY + "|" + GENERATION, encoding="ascii")
    (target / "upload.bin").write_bytes(b"x" * 1024)
    then = time.time() - age
    for path in (target / "upload.bin", target / testing._SENTINEL, target):
        os.utime(path, (then, then))
    return target


def test_hosted_site_removes_idle_test_copies_only(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    old = _copy(tmp_path, 2 * 60 * 60)
    live = tmp_path / "monthly_reports" / "snapshots"
    live.mkdir(parents=True)
    (live / "keep.json").write_text("{}")
    testing.reclaim_orphaned(tmp_path)
    assert not old.exists()
    assert (live / "keep.json").read_text() == "{}"


@pytest.mark.parametrize("hosted,age", [(False, 2 * 60 * 60), (True, 0)])
def test_local_or_recent_test_copies_stay(tmp_path, monkeypatch, hosted, age):
    for name in testing._HOSTED_MARKERS:
        monkeypatch.delenv(name, raising=False)
    if hosted:
        monkeypatch.setenv("RENDER", "true")
    target = _copy(tmp_path, age)
    testing.reclaim_orphaned(tmp_path)
    assert target.exists()


@pytest.mark.parametrize("code,calls", [(errno.ENOSPC, 2), (errno.EACCES, 1)])
def test_shared_save_retries_once_after_a_full_disk(monkeypatch, code, calls):
    attempts, reclaimed = [], []

    def save(draft, **details):
        attempts.append(details)
        if len(attempts) == 1:
            raise OSError(code, os.strerror(code))
        return "saved"

    monkeypatch.setattr(library, "_save_snapshot", save)
    monkeypatch.setattr(pending, "reclaim_disk_space", lambda: reclaimed.append(True))
    if code == errno.ENOSPC:
        assert library.save_snapshot(object(), expected_revision=0) == "saved"
    else:
        with pytest.raises(OSError):
            library.save_snapshot(object(), expected_revision=0)
    assert len(attempts) == calls
    assert len(reclaimed) == calls - 1
