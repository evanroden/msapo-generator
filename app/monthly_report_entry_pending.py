"""Durable pointer to one browser's unfinished first-use starting report.

The first-use picker stages its upload before contract and site choices, so
its pending review cannot key on a report identity the way the active-work
journal does. This record keeps the staged original (or the named rejection)
on disk, scoped to the browser's device token, so a lost session re-offers
the review instead of silently discarding a large upload whose staging run
never finished rendering. It is convenience recovery, not authentication,
and it never promotes anything into saved report storage.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from app import monthly_report_library as library
from app.monthly_report_active_work import enabled

_PENDING_FILE = "pending.json"
_SOURCE_FILE = "source.docx"
_VERSION = 1
_UNCONDITIONAL = object()
# Each stage owns its own subdirectory, so staging a replacement never
# writes into (or is deleted with) the stage it replaces.
_STAGED_SOURCE = re.compile(r"stage-[0-9a-f]{32}/source\.docx")


def _directory(token: str) -> Path:
    browser = hashlib.sha256(token.encode("ascii")).hexdigest()
    return library._root() / "imports" / ("entry-pending-" + browser[:32])


def pending_directory(token: str) -> Path | None:
    """The token's pending stage directory, or None when durability is off."""
    if not enabled(token):
        return None
    return _directory(token)


def stage_directory(token: str) -> Path | None:
    """A fresh directory one durable stage writes into and owns.

    None keeps session-only staging. Retiring a stage removes only its own
    directory, never a replacement staged under the same browser token.
    """
    directory = pending_directory(token)
    if directory is None:
        return None
    stage = directory / ("stage-" + uuid.uuid4().hex)
    stage.mkdir(parents=True, exist_ok=False)
    return stage


def _valid_source(source) -> bool:
    return source is None or source == _SOURCE_FILE or (
        isinstance(source, str) and _STAGED_SOURCE.fullmatch(source) is not None)


@contextmanager
def _record_lock(directory: Path):
    """Serialize record publication and retirement for one browser token.

    Two tabs of one browser share the record, so a retirement that read an
    older record must not delete a replacement published in between.
    """
    import fcntl

    directory.mkdir(parents=True, exist_ok=True)
    with open(directory / ".record.lock", "a+b") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _write_record(directory: Path, record: dict) -> None:
    # Each write owns its temporary file, so two tabs of one browser writing
    # at once never rename (or publish) each other's record.
    temporary = directory / (_PENDING_FILE + "." + uuid.uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
        os.replace(temporary, directory / _PENDING_FILE)
    finally:
        temporary.unlink(missing_ok=True)


def record_staged(token: str, *, digest: str, filename: str, source: Path) -> None:
    """Point at the staged original already written in its stage directory."""
    directory = pending_directory(token)
    if directory is None:
        return
    relative = Path(source).relative_to(directory).as_posix()
    if not _valid_source(relative) or relative == _SOURCE_FILE:
        raise ValueError("The staged original is outside its stage directory.")
    with _record_lock(directory):
        _write_record(directory, {
            "version": _VERSION, "digest": digest, "filename": filename,
            "source": relative, "notice": None,
        })


def record_rejected(token: str, *, digest: str, filename: str, notice: str,
                    source: Path | None = None, expected=_UNCONDITIONAL,
                    diagnostic: str | None = None) -> str | None:
    """Persist a named rejection so it survives the session that produced it.

    Returns the rejection's attempt id: equal bytes rejected in two tabs are
    still two records, and only the attempt's own session may retire it.
    For an inspection failure, pass the exact published stage. For a failure
    before staging, pass the record observed before the attempt (including
    None). Compare and publish under the same lock.
    """
    # A rejection leaves any earlier stage alone: this session may still be
    # reviewing it, and it is retired with the picker or the whole record.
    directory = pending_directory(token)
    if directory is None:
        return None
    attempt = uuid.uuid4().hex
    with _record_lock(directory):
        if source is not None:
            relative = Path(source).relative_to(directory).as_posix()
            if not _valid_source(relative):
                return None
            record = read_pending(token)
            if (record is None or record.get("notice") is not None
                    or record["digest"] != digest or record["source"] != relative):
                return None
        elif expected is not _UNCONDITIONAL and read_pending(token) != expected:
            return None
        _write_record(directory, {
            "version": _VERSION, "digest": digest, "filename": filename,
            "source": None, "notice": notice, "attempt": attempt,
            # Exception class/errno only (never paths or source text), so a
            # served rejection stays diagnosable after the session ends.
            "diagnostic": diagnostic,
        })
    return attempt


def read_pending(token: str) -> dict | None:
    """The validated pending record, or None; malformed records are cleared."""
    directory = pending_directory(token)
    if directory is None:
        return None
    try:
        raw = (directory / _PENDING_FILE).read_text(encoding="utf-8")
        record = json.loads(raw)
    except (OSError, ValueError):
        return None
    if (not isinstance(record, dict) or record.get("version") != _VERSION
            or not isinstance(record.get("digest"), str)
            or not isinstance(record.get("filename"), str)
            or not _valid_source(record.get("source"))
            or not (record.get("notice") is None or isinstance(record.get("notice"), str))
            or not (record.get("attempt") is None or isinstance(record.get("attempt"), str))
            or not (record.get("diagnostic") is None or isinstance(record.get("diagnostic"), str))
            or (record.get("source") is None) != bool(record.get("notice"))):
        # Drop only this malformed record; stage directories other tabs
        # still own are left alone. A record replaced since this read stays.
        try:
            if (directory / _PENDING_FILE).read_text(encoding="utf-8") == raw:
                (directory / _PENDING_FILE).unlink(missing_ok=True)
        except OSError:
            pass
        return None
    return record


def pending_source(token: str, record: dict) -> Path | None:
    """The staged original path when the record names one and it still exists."""
    source = record.get("source")
    if source is None or not _valid_source(source):
        return None
    directory = pending_directory(token)
    if directory is None:
        return None
    path = directory / source
    return path if path.is_file() else None


# A stage no live session can still hold: Streamlit sessions end with their
# connection, so a week-old unreferenced stage is an abandoned recovery copy.
_STALE_STAGE_SECONDS = 7 * 24 * 3600


def adopt_copy(token: str, record: dict) -> Path | None:
    """Copy the record's staged original into a fresh stage this session owns.

    Another tab may still be reviewing the original stage, so a recovering
    session never shares its directory: retiring either review can then
    never delete the other's bytes. The record is re-pointed at the copy
    only while it is still exactly ``record``; a newer record another tab
    published stays. Unreferenced stages older than a week are swept.
    """
    directory = pending_directory(token)
    source = pending_source(token, record)
    if directory is None or source is None:
        return None
    stage = stage_directory(token)
    copy = stage / _SOURCE_FILE
    try:
        shutil.copyfile(source, copy)
    except OSError as exc:
        import errno as _errno
        if exc.errno != _errno.ENOSPC:
            shutil.rmtree(stage, ignore_errors=True)
            raise
        reclaim_disk_space()
        try:
            shutil.copyfile(source, copy)
        except OSError:
            shutil.rmtree(stage, ignore_errors=True)
            raise
    with _record_lock(directory):
        if read_pending(token) == record:
            _write_record(directory, dict(record, source=copy.relative_to(directory).as_posix()))
        current = read_pending(token)
        keep = {stage.name}
        if current is not None and current.get("source"):
            keep.add(Path(current["source"]).parent.name)
        cutoff = time.time() - _STALE_STAGE_SECONDS
        for candidate in directory.glob("stage-*"):
            try:
                stale = candidate.is_dir() and candidate.stat().st_mtime < cutoff
            except OSError:
                continue
            if stale and candidate.name not in keep:
                shutil.rmtree(candidate, ignore_errors=True)
    return copy


def reclaim_unreferenced_stages() -> int:
    """Free disk by removing stages no pending record references.

    The hosted disk filled during heavy QA use: unreferenced stages were
    swept only after a week and only while staging a replacement, so
    repeated large uploads accumulated until staging and page comparison
    failed with ENOSPC. A stage a record still references is always kept;
    when a record cannot be read, only stages older than the usual stale
    window are removed. Returns the number of stage directories removed.
    """
    removed = 0
    try:
        imports = library._root() / "imports"
        directories = [p for p in imports.glob("entry-pending-*") if p.is_dir()]
    except OSError:
        return 0
    # Session-owned review scratch leaks when a process dies mid-review.
    try:
        hour_ago = time.time() - 3600
        for scratch in imports.glob("review-*"):
            try:
                if scratch.is_dir() and scratch.stat().st_mtime < hour_ago:
                    shutil.rmtree(scratch, ignore_errors=True)
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    cutoff = time.time() - _STALE_STAGE_SECONDS
    for directory in directories:
        keep: set[str] | None = set()
        try:
            raw = (directory / _PENDING_FILE).read_text()
            record = json.loads(raw)
            source = record.get("source") if isinstance(record, dict) else None
            if isinstance(source, str) and _STAGED_SOURCE.fullmatch(source):
                keep.add(Path(source).parent.name)
        except FileNotFoundError:
            keep = set()
        except (OSError, ValueError):
            keep = None  # unreadable record: fall back to the stale window
        try:
            candidates = list(directory.glob("stage-*"))
        except OSError:
            continue
        for candidate in candidates:
            if keep is not None and candidate.name in keep:
                continue
            if keep is None:
                try:
                    if not candidate.is_dir() or candidate.stat().st_mtime >= cutoff:
                        continue
                except OSError:
                    continue
            shutil.rmtree(candidate, ignore_errors=True)
            removed += 1
    return removed


def reclaim_disk_space() -> None:
    """Best-effort disk reclaim for ENOSPC recovery paths."""
    reclaim_unreferenced_stages()
    try:
        from app.memory import _data_dir
        from app.monthly_report_testing import reclaim_orphaned
        reclaim_orphaned(_data_dir())
    except Exception:
        pass
    try:
        from app.office_conversion_admission import prune_orphaned_profiles
        from app.monthly_report_library import _root
        prune_orphaned_profiles(_root() / "render-jobs", old_seconds=0)
    except Exception:
        pass


def pending_exists(token: str) -> bool:
    """Cheap existence check so the entry surface mounts for a recovery."""
    directory = pending_directory(token)
    return directory is not None and (directory / _PENDING_FILE).is_file()


def retire_record(token: str, digest: str | None, *, source=None,
                  attempt: str | None = None, stage: bool = False) -> None:
    """Drop the record only while it is still exactly this one.

    Two tabs of one browser share the record and the token directory, and
    may stage equal bytes, so a digest alone is not ownership. A staged
    record is owned by its stage-relative source (each stage directory is
    unique); a rejection by its attempt id. Retiring one tab's upload never
    removes another tab's record or its independently owned stage. With
    ``stage``, the retired record's own staged original goes too (used when
    it is unrecoverable).
    """
    directory = pending_directory(token)
    if directory is None or not digest:
        return
    if source is not None:
        source = Path(source)
        if source.is_absolute():
            try:
                source = source.relative_to(directory)
            except ValueError:
                return  # a session-only stage never had a durable record
        source = source.as_posix()
    if not (directory / _PENDING_FILE).is_file():
        return
    with _record_lock(directory):
        record = read_pending(token)
        if (record is None or record["digest"] != digest
                or record.get("source") != source
                or record.get("attempt") != attempt):
            return
        (directory / _PENDING_FILE).unlink(missing_ok=True)
        if stage and source:
            owned = directory / source
            if source == _SOURCE_FILE:
                owned.unlink(missing_ok=True)
            else:
                shutil.rmtree(owned.parent, ignore_errors=True)


def retire_committed(token: str, digest: str, source) -> None:
    """Drop the record once its staged source has been imported.

    Only the record for this exact stage is removed; a newer stage or
    rejection written by another tab, even of equal bytes, stays.
    """
    retire_record(token, digest, source=source)
