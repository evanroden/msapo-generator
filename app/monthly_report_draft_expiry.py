"""Clear unfinished browser report copies left untouched for 30 days (#1642).

The owner chose automatic deletion. Only the per-browser recovery journals
under ``active_work`` are in scope. Saved report snapshots, report history,
masters and the shared picture pool are never opened for writing here.

A copy counts as touched when its content was last saved, or when the editor
last opened it (``opened.json``, refreshed at most every few hours). An age
of exactly 30 days is included. Anything that cannot be read, has a future
or malformed clock, or changed between the scan and the locked recheck is
kept. Clearing writes the same durable boundary as the Discard button, so a
stale tab cannot silently resurrect the copy.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import threading
import time

from app import monthly_report_active_work as active
from app import monthly_report_library as library

DEFAULT_DAYS = 30
OPENED = "opened.json"
_OPENED_REFRESH = timedelta(hours=6)
_FUTURE_SKEW = timedelta(minutes=10)
_SWEEP_INTERVAL = timedelta(hours=24)
_MAX_JOURNALS = 5000
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_log = logging.getLogger(__name__)
_sweep_lock = threading.Lock()


@dataclass
class SweepResult:
    cleared: int = 0
    kept_recent: int = 0
    protected: dict[str, int] = field(default_factory=dict)

    def protect(self, reason: str) -> None:
        self.protected[reason] = self.protected.get(reason, 0) + 1


def expiry_days() -> int:
    """30 unless EPC_DRAFT_EXPIRY_DAYS sets another whole number; 0 turns it off."""
    raw = os.environ.get("EPC_DRAFT_EXPIRY_DAYS", "").strip()
    if not raw:
        return DEFAULT_DAYS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_DAYS
    return value if 0 <= value <= 3650 else DEFAULT_DAYS


def _utc(value) -> datetime | None:
    if not isinstance(value, str) or not value or len(value) > 64:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def note_opened(token: str, contract: str, key: str, period, *, now: datetime | None = None) -> None:
    """Record that the editor opened this browser copy (throttled, best effort)."""
    if not active.enabled(token):
        return
    folder = active._directory(token, contract, key, period)
    path = folder / OPENED
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        if path.is_file() and not path.is_symlink():
            previous = _utc(library._read(path).get("opened_at"))
            if previous is not None and timedelta(0) <= moment - previous < _OPENED_REFRESH:
                return
    except (library.LibraryError, OSError):
        pass
    with library._locked(folder):
        library._atomic_write(path, library._store_json_bytes(
            {"schema": 1, "kind": "browser_active_work_opened_v1", "opened_at": moment.isoformat()}))


def _last_touched(folder: Path, value: dict, *, now: datetime) -> tuple[datetime | None, str]:
    """The newest trusted touch time, or None with the reason to keep the copy."""
    if "updated_at" in value:
        saved = _utc(value["updated_at"])
        if saved is None:
            return None, "clock_unreadable"
    else:
        # Journals written before timestamps were recorded: the manifest is
        # only rewritten when its content changes, so its file time is the
        # last content save.
        try:
            saved = datetime.fromtimestamp((folder / "working.json").stat().st_mtime, timezone.utc)
        except OSError:
            return None, "clock_unreadable"
    newest = saved
    opened_path = folder / OPENED
    if opened_path.exists():
        if opened_path.is_symlink():
            return None, "opened_unreadable"
        try:
            opened = _utc(library._read(opened_path).get("opened_at"))
        except (library.LibraryError, OSError):
            return None, "opened_unreadable"
        if opened is None:
            return None, "opened_unreadable"
        newest = max(newest, opened)
    if newest > now + _FUTURE_SKEW:
        return None, "future_clock"
    return newest, ""


def _journal_folders(root: Path):
    """Exactly active_work/<browser>/<contract>/<profile>/<month>, no symlinks."""
    base = root / "active_work"
    if not base.is_dir() or base.is_symlink():
        return
    for browser in sorted(base.iterdir()):
        if browser.is_symlink() or not browser.is_dir() or not _HEX.fullmatch(browser.name):
            continue
        for contract in sorted(browser.iterdir()):
            if contract.is_symlink() or not contract.is_dir():
                continue
            for profile in sorted(contract.iterdir()):
                if profile.is_symlink() or not profile.is_dir():
                    continue
                for month in sorted(profile.iterdir()):
                    if month.is_symlink() or not month.is_dir():
                        continue
                    if (month / "working.json").is_file() and not (month / "working.json").is_symlink():
                        yield month


def _observe(folder: Path, *, now: datetime, cutoff: timedelta):
    """Return (revision, generation) of an expired copy, or a keep reason."""
    try:
        value = library._read(folder / "working.json")
    except (library.LibraryError, OSError):
        return None, "journal_unreadable"
    kind = value.get("kind")
    if kind == "browser_active_work_discarded_v1":
        return None, "already_cleared"
    revision = value.get("revision")
    generation = value.get("generation", "")
    if (kind != "browser_active_work_v1" or type(revision) is not int or revision < 1
            or not isinstance(generation, str) or (generation and not active.enabled(generation))):
        return None, "journal_unrecognized"
    touched, reason = _last_touched(folder, value, now=now)
    if touched is None:
        return None, reason
    if now - touched < cutoff:
        return None, "recent"
    return (revision, generation), ""


def sweep(*, now: datetime | None = None, days: int | None = None, root: Path | None = None) -> SweepResult:
    """Clear every unfinished copy untouched for ``days`` (30 by default)."""
    result = SweepResult()
    limit = expiry_days() if days is None else days
    if limit <= 0:
        return result
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = timedelta(days=limit)
    base = root or library._root()
    for count, folder in enumerate(_journal_folders(base)):
        if count >= _MAX_JOURNALS:
            result.protect("scan_limit")
            break
        observed, reason = _observe(folder, now=moment, cutoff=cutoff)
        if observed is None:
            if reason == "recent":
                result.kept_recent += 1
            elif reason != "already_cleared":
                result.protect(reason)
            continue
        try:
            with library._locked(folder):
                # Recheck under the same lock every save and Discard uses: a
                # save or an open since the scan keeps the copy.
                again, reason = _observe(folder, now=moment, cutoff=cutoff)
                if again != observed:
                    if reason == "recent":
                        result.kept_recent += 1
                    elif reason != "already_cleared":
                        result.protect(reason or "changed_during_check")
                    continue
                active._write_tombstone(folder, observed[0])
                result.cleared += 1
        except (library.LibraryError, OSError):
            result.protect("clear_failed")
    return result


def automatic_enabled() -> bool:
    """On for the served app; off in tests, QA scopes and private builds."""
    if "PYTEST_CURRENT_TEST" in os.environ or expiry_days() <= 0:
        return False
    from app.monthly_report_private_build import current_root
    from app.monthly_report_testing import scope
    return current_root() is None and scope() is None


def _marker(root: Path) -> Path:
    return root / "maintenance" / "draft-expiry.json"


def maybe_sweep_in_background() -> bool:
    """Start at most one daily sweep, off the page's critical path."""
    if not automatic_enabled() or not _sweep_lock.acquire(blocking=False):
        return False
    try:
        root = library._root()
        marker = _marker(root)
        now = datetime.now(timezone.utc)
        try:
            last = _utc(library._read(marker).get("last_run")) if marker.is_file() else None
        except (library.LibraryError, OSError):
            last = None
        if last is not None and timedelta(0) <= now - last < _SWEEP_INTERVAL:
            _sweep_lock.release()
            return False
        library._atomic_write(marker, library._store_json_bytes(
            {"schema": 1, "kind": "draft_expiry_run_v1", "last_run": now.isoformat()}))
    except Exception:  # noqa: BLE001 - never affect the editor
        _sweep_lock.release()
        _log.exception("Draft expiry could not be scheduled.")
        return False

    def run():
        started = time.monotonic()
        try:
            outcome = sweep(root=root)
            _log.info("Draft expiry: cleared %d unfinished copies, kept %d recent, protected %s (%.1fs).",
                      outcome.cleared, outcome.kept_recent, json.dumps(outcome.protected, sort_keys=True),
                      time.monotonic() - started)
        except Exception:  # noqa: BLE001 - background maintenance only
            _log.exception("Draft expiry failed; nothing further was cleared.")
        finally:
            _sweep_lock.release()

    threading.Thread(target=run, name="draft-expiry", daemon=True).start()
    return True
