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
import shutil
from pathlib import Path

from app import monthly_report_library as library
from app.monthly_report_active_work import enabled

_PENDING_FILE = "pending.json"
_SOURCE_FILE = "source.docx"
_VERSION = 1


def _directory(token: str) -> Path:
    browser = hashlib.sha256(token.encode("ascii")).hexdigest()
    return library._root() / "imports" / ("entry-pending-" + browser[:32])


def pending_directory(token: str) -> Path | None:
    """The token's pending stage directory, or None when durability is off."""
    if not enabled(token):
        return None
    return _directory(token)


def stage_directory(token: str) -> Path | None:
    """Directory a durable stage writes into; None keeps session-only staging."""
    directory = pending_directory(token)
    if directory is None:
        return None
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _write_record(directory: Path, record: dict) -> None:
    temporary = directory / (_PENDING_FILE + ".tmp")
    temporary.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    os.replace(temporary, directory / _PENDING_FILE)


def record_staged(token: str, *, digest: str, filename: str) -> None:
    """Point at the staged original already written in the pending directory."""
    directory = pending_directory(token)
    if directory is None:
        return
    _write_record(directory, {
        "version": _VERSION, "digest": digest, "filename": filename,
        "source": _SOURCE_FILE, "notice": None,
    })


def record_rejected(token: str, *, digest: str, filename: str, notice: str) -> None:
    """Persist a named rejection so it survives the session that produced it."""
    directory = stage_directory(token)
    if directory is None:
        return
    (directory / _SOURCE_FILE).unlink(missing_ok=True)
    _write_record(directory, {
        "version": _VERSION, "digest": digest, "filename": filename,
        "source": None, "notice": notice,
    })


def read_pending(token: str) -> dict | None:
    """The validated pending record, or None; malformed records are cleared."""
    directory = pending_directory(token)
    if directory is None:
        return None
    try:
        record = json.loads((directory / _PENDING_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (not isinstance(record, dict) or record.get("version") != _VERSION
            or not isinstance(record.get("digest"), str)
            or not isinstance(record.get("filename"), str)
            or record.get("source") not in (_SOURCE_FILE, None)
            or not (record.get("notice") is None or isinstance(record.get("notice"), str))
            or (record.get("source") is None) != bool(record.get("notice"))):
        clear_pending(token)
        return None
    return record


def pending_source(token: str, record: dict) -> Path | None:
    """The staged original path when the record names one and it still exists."""
    if record.get("source") != _SOURCE_FILE:
        return None
    directory = pending_directory(token)
    if directory is None:
        return None
    path = directory / _SOURCE_FILE
    return path if path.is_file() else None


def pending_exists(token: str) -> bool:
    """Cheap existence check so the entry surface mounts for a recovery."""
    directory = pending_directory(token)
    return directory is not None and (directory / _PENDING_FILE).is_file()


def clear_pending(token: str) -> None:
    directory = pending_directory(token)
    if directory is None:
        return
    shutil.rmtree(directory, ignore_errors=True)
