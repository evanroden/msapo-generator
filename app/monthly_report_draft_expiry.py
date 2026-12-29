"""Clear unfinished browser report copies nobody has used for 30 days (#1642).

docs/UNFINISHED_COPY_RETENTION_1642.md states the policy. Clean-up is off until
EPC_DRAFT_EXPIRY_DAYS names a number of days. ``dry_run`` says what it would do
and writes nothing.

Only the per-browser copies under ``active_work`` are in scope. Saved report
versions, history, originals, masters and the shared picture pool are never
opened for writing here.

A copy was last used when its content was last saved, or when an editor last had
it open (``opened.json``). Whatever cannot be read, dated or verified is kept,
and so is everything until openings have been recorded for the whole period. A
cleared copy stays aside for 30 days, and only its own browser can bring it
back. Clearing writes the same boundary as Discard, so a stale tab cannot
silently save over it.
"""
from __future__ import annotations

from collections import Counter
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import NamedTuple
from uuid import uuid4

from app import monthly_report_active_work as active
from app import monthly_report_library as library

POLICY_DAYS = 30
HOLD = timedelta(days=30)  # How long a cleared copy can still be brought back.
OPENED = "opened.json"
SET_ASIDE = "set_aside"
_OPENED_REFRESH = timedelta(hours=6)
_FUTURE_SKEW = timedelta(minutes=10)
_SWEEP_INTERVAL = timedelta(hours=24)
_MAX_JOURNALS = 5000
_log = logging.getLogger(__name__)
_sweep_lock = threading.Lock()


class Seen(NamedTuple):
    """One unfinished copy as it was read, compared again before it is cleared."""
    keep: str  # Why it stays, or "" when nobody has used it for the whole period.
    revision: int = 0
    generation: str = ""
    last_used: datetime | None = None


class Candidate(NamedTuple):
    identity: str  # Names no site, contract or person.
    last_used: datetime
    unused_days: int


@dataclass
class DryRun:
    """What a clean-up would clear, apart from what it keeps and why."""
    candidates: list[Candidate] = field(default_factory=list)
    kept: Counter = field(default_factory=Counter)
    set_aside: int = 0
    recorded_since: datetime | None = None
    complete: bool = True


@dataclass
class SweepResult:
    cleared: int = 0
    removed: int = 0  # Copies set aside earlier whose 30 days are over.
    kept: Counter = field(default_factory=Counter)

    def counts(self) -> dict:
        return {"cleared": self.cleared, "removed": self.removed, "kept": dict(sorted(self.kept.items()))}


class SetAside(NamedTuple):
    """A cleared copy, whole and verified, that its browser can still use."""
    work: active.ActiveWork
    last_used: datetime
    until: datetime  # When it is removed for good.
    folder: Path


def expiry_days() -> int:
    """The period EPC_DRAFT_EXPIRY_DAYS sets. Anything else leaves clean-up off."""
    try:
        value = int(os.environ.get("EPC_DRAFT_EXPIRY_DAYS", "").strip())
    except ValueError:
        return 0
    return value if 0 < value <= 3650 else 0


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


def _moment(now: datetime | None) -> datetime:
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _note(path: Path, kind: str, **values) -> None:
    library._atomic_write(path, library._store_json_bytes({"schema": 1, "kind": kind, **values}))


def _recording() -> Path:
    return library._root() / "maintenance" / "draft-openings-recorded.json"


def _marker() -> Path:
    return library._root() / "maintenance" / "draft-expiry.json"


def _recorded_since() -> datetime | None:
    try:
        return _utc(library._read(_recording()).get("since"))
    except (library.LibraryError, OSError):
        return None


def note_opened(token: str, contract: str, key: str, period, *, now: datetime | None = None) -> None:
    """Record that an editor has this browser's copy open, whether or not clean-up is on."""
    if not active.enabled(token):
        return
    moment, recording = _moment(now), _recording()
    if not recording.exists():
        _note(recording, "draft_openings_recorded_v1", since=moment.isoformat())
    folder = active._directory(token, contract, key, period)
    path = folder / OPENED
    if not (folder / "working.json").is_file():
        return
    with suppress(library.LibraryError, OSError):
        if path.is_file() and not path.is_symlink():
            previous = _utc(library._read(path).get("opened_at"))
            if previous is not None and timedelta(0) <= moment - previous < _OPENED_REFRESH:
                return
    with library._locked(folder):
        _note(path, "browser_active_work_opened_v1", opened_at=moment.isoformat())


def _journal_folders():
    """Exactly active_work/<browser>/<contract>/<profile>/<month>, no symlinks."""
    def inside(parent):
        return [entry for entry in sorted(parent.iterdir()) if entry.is_dir() and not entry.is_symlink()]
    base = library._root() / "active_work"
    if not base.is_dir() or base.is_symlink():
        return
    for browser in inside(base):
        if len(browser.name) != 64 or browser.name.strip("0123456789abcdef"):
            continue
        for contract in inside(browser):
            for profile in inside(contract):
                for month in inside(profile):
                    if (month / "working.json").is_file() and not (month / "working.json").is_symlink():
                        yield month


def _saved_at(folder: Path, value: dict) -> datetime | None:
    if "updated_at" in value:
        return _utc(value["updated_at"])
    # Copies written before save times were recorded. The file is only
    # rewritten when its content changes, so its own time is the last save.
    try:
        return datetime.fromtimestamp((folder / "working.json").stat().st_mtime, timezone.utc)
    except OSError:
        return None


def _opened_at(folder: Path) -> datetime | None:
    path = folder / OPENED
    if path.is_symlink():
        raise library.LibraryError("The opening record could not be read safely.")
    if not path.exists():
        return None
    opened = _utc(library._read(path).get("opened_at"))
    if opened is None:
        raise library.LibraryError("The opening record could not be read safely.")
    return opened


def _observe(folder: Path, *, now: datetime, period: timedelta, recorded: datetime | None) -> Seen:
    try:
        value = library._read(folder / "working.json")
    except (library.LibraryError, OSError):
        return Seen("copy_unreadable")
    if value.get("kind") == "browser_active_work_discarded_v1":
        return Seen("no_copy")
    revision, generation = value.get("revision"), value.get("generation", "")
    if (value.get("kind") != "browser_active_work_v1" or type(revision) is not int or revision < 1
            or not isinstance(generation, str) or (generation and not active.enabled(generation))):
        return Seen("copy_unrecognized")
    saved = _saved_at(folder, value)
    if saved is None:
        return Seen("clock_unreadable")
    try:
        used = max(saved, _opened_at(folder) or saved)
    except (library.LibraryError, OSError):
        return Seen("opening_unreadable")
    seen = Seen("", revision, generation, used)
    if used > now + _FUTURE_SKEW:
        return seen._replace(keep="future_clock")
    if now - saved < period:
        return seen._replace(keep="saved_recently")
    if now - used < period:
        return seen._replace(keep="opened_recently")
    if recorded is None or now - recorded < period:
        return seen._replace(keep="openings_not_recorded_long_enough")
    try:
        draft, _ = active.read_copy(value)
        scope = library._contract_directory(draft.profile.contract), draft.profile.key, draft.period.key
    except (library.LibraryError, ValueError, TypeError, KeyError, AttributeError):
        scope = ()
    return seen if folder.parts[-3:] == scope else seen._replace(keep="copy_unverified")


def _set_aside_copies(folder: Path):
    """(folder, when it was cleared or None) for each copy kept aside for this report."""
    base = folder / SET_ASIDE
    if not base.is_dir() or base.is_symlink():
        return
    for held in sorted(base.iterdir()):
        if active.enabled(held.name) and held.is_dir() and not held.is_symlink():
            try:
                yield held, _utc(library._read(held / "copy.json").get("cleared_at"))
            except (library.LibraryError, OSError):
                yield held, None


def _scan():
    """Every unfinished copy's folder, up to a fixed number, then None if there are more."""
    for count, folder in enumerate(_journal_folders()):
        if count >= _MAX_JOURNALS:
            yield None
            return
        yield folder


def dry_run(*, now: datetime | None = None, days: int = POLICY_DAYS, seconds: float | None = None) -> DryRun:
    """List what a clean-up would clear at this moment. Reads only; no lock, no writes."""
    moment, period = _moment(now), timedelta(days=days)
    result = DryRun(recorded_since=_recorded_since())
    deadline = None if seconds is None else time.monotonic() + seconds
    for folder in _scan():
        if folder is None or deadline is not None and time.monotonic() > deadline:
            result.complete = False
            break
        result.set_aside += sum(1 for _ in _set_aside_copies(folder))
        seen = _observe(folder, now=moment, period=period, recorded=result.recorded_since)
        if not seen.keep:
            try:
                names = active._journal_assets(library._read(folder / "working.json"))
                for _ in active.read_pictures(folder, names):
                    pass
            except (library.LibraryError, OSError):
                seen = seen._replace(keep="copy_unverified")
        if not seen.keep:
            identity = hashlib.sha256("/".join(folder.parts[-4:]).encode()).hexdigest()[:16]
            result.candidates.append(Candidate(identity, seen.last_used, (moment - seen.last_used).days))
        elif seen.keep != "no_copy":
            result.kept[seen.keep] += 1
    return result


def sweep(*, now: datetime | None = None, days: int | None = None) -> SweepResult:
    """Set aside every copy unused for the period; remove those set aside 30 days ago."""
    result = SweepResult()
    limit = expiry_days() if days is None else days
    if limit <= 0:
        return result
    moment = _moment(now)
    when = {"now": moment, "period": timedelta(days=limit), "recorded": _recorded_since()}
    for folder in _scan():
        if folder is None:
            result.kept["not_checked"] += 1
            break
        for held, cleared in _set_aside_copies(folder):
            if cleared is None:
                result.kept["set_aside_unreadable"] += 1
            elif moment - cleared >= HOLD:
                try:
                    with library._locked(folder):
                        _remove(held)
                    result.removed += 1
                except (library.LibraryError, OSError):
                    result.kept["removal_failed"] += 1
        seen = _observe(folder, **when)
        keep = seen.keep or _clear(folder, seen, when)
        if not keep:
            result.cleared += 1
        elif keep != "no_copy":
            result.kept[keep] += 1
    return result


def _clear(folder: Path, seen: Seen, when: dict) -> str:
    """Set this copy aside unless it changed since it was read. Returns why it stays, or ""."""
    try:
        # Every save, opening and Discard takes this lock, so one that came
        # first shows up in the second reading.
        with library._locked(folder):
            again = _observe(folder, **when)
            if again != seen:
                return again.keep or "changed_during_check"
            _set_aside(folder, seen, now=when["now"])
            return ""
    except library.LibraryError:
        return "copy_unverified"
    except OSError:
        return "clearing_failed"


def _set_aside(folder: Path, seen: Seen, *, now: datetime) -> None:
    """Keep the whole verified copy beside its boundary, then write that; caller holds the lock."""
    value = library._read(folder / "working.json")
    generation = uuid4().hex
    held = folder / SET_ASIDE / generation
    try:
        _note(held / "copy.json", "browser_active_work_set_aside_v1", cleared_at=now.isoformat(),
              last_used=seen.last_used.isoformat(), copy=value)
        for name, raw in active.read_pictures(folder, active._journal_assets(value)):
            library._atomic_write(held / "assets" / name, raw)
    except (library.LibraryError, OSError):
        with suppress(OSError):
            _remove(held)
        raise
    active._write_tombstone(folder, seen.revision, generation=generation)


def _remove(held: Path) -> None:
    """Delete one set-aside copy: its manifest and picture links, nothing else."""
    pictures = held / "assets"
    if pictures.is_dir() and not pictures.is_symlink():
        for picture in pictures.iterdir():
            # An interrupted write can leave its unnamed temporary file behind.
            if ((library._ASSET.fullmatch(picture.name) or picture.name.startswith(".pending-"))
                    and picture.is_file() and not picture.is_symlink()):
                picture.unlink()
        pictures.rmdir()
    (held / "copy.json").unlink(missing_ok=True)
    held.rmdir()


def set_aside_copy(token: str, contract: str, key: str, period, *, now: datetime | None = None) -> SetAside | None:
    """This browser's cleared copy of one report, until something newer takes its place."""
    if not active.enabled(token):
        return None
    folder = active._directory(token, contract, key, period)
    if not (folder / SET_ASIDE).is_dir():
        return None
    boundary = library._read(folder / "working.json")
    generation = active._generation(boundary)
    held = folder / SET_ASIDE / generation
    if (boundary.get("kind") != "browser_active_work_discarded_v1" or not generation
            or held.is_symlink() or not (held / "copy.json").is_file()):
        return None
    value = library._read(held / "copy.json")
    copy, cleared, last_used = value.get("copy"), _utc(value.get("cleared_at")), _utc(value.get("last_used"))
    if not isinstance(copy, dict) or cleared is None or last_used is None:
        raise library.LibraryError("The cleared unfinished copy could not be read safely.")
    if _moment(now) - cleared >= HOLD:
        return None
    draft, names = active.read_copy(copy, (contract, key, period))
    work = active.ActiveWork(draft, copy["revision"], copy["base_snapshot_revision"],
                             tuple(active.read_pictures(held, names)), generation, last_used.isoformat(),
                             active._editor_epoch(copy.get("editor_epoch")))
    return SetAside(work, last_used, cleared + HOLD, held)


def bring_back(token: str, contract: str, key: str, period) -> active.ActiveWork:
    """Make the cleared copy this browser's unfinished report again, never over newer work.

    It is saved as new work after the boundary, so a tab from before the
    clean-up still cannot overwrite it. A shared version saved in the meantime
    is compared when the report opens, as for any older unfinished copy.
    """
    cleared = set_aside_copy(token, contract, key, period)
    if cleared is None:
        raise active.ActiveWorkConflict("A newer unfinished copy took this one's place. Nothing was changed.")
    work = cleared.work
    kept = active.save(token, work.draft, expected_revision=0, expected_generation=work.generation,
                       base_snapshot_revision=work.base_snapshot_revision, assets=dict(work.assets),
                       editor_epoch=work.editor_epoch)
    with suppress(library.LibraryError, OSError), library._locked(cleared.folder.parent.parent):
        _remove(cleared.folder)
    return kept


def served() -> bool:
    """True for the real app; not in tests, QA scopes or private builds."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    from app.monthly_report_private_build import current_root
    from app.monthly_report_testing import scope
    return current_root() is None and scope() is None


def note_use(state, prefix: str, token: str, contract: str, key: str, period) -> None:
    """Record an open editor at most every few hours. A failure never affects the page."""
    noted = state.get(prefix + "_use_noted")
    if noted is not None and time.monotonic() - noted < _OPENED_REFRESH.total_seconds():
        return
    try:
        if served():
            note_opened(token, contract, key, period)
            state[prefix + "_use_noted"] = time.monotonic()
    except (library.LibraryError, OSError):
        _log.warning("An open unfinished copy could not be noted.")


def last_run() -> dict:
    """When clean-up last started here, and what it counted once it finished."""
    try:
        return library._read(_marker())
    except (library.LibraryError, OSError):
        return {}


def maybe_sweep_in_background() -> bool:
    """Start at most one daily clean-up, off the page's critical path."""
    if expiry_days() <= 0 or not served() or not _sweep_lock.acquire(blocking=False):
        return False
    try:
        now = datetime.now(timezone.utc)
        last = _utc(last_run().get("last_run"))
        if last is not None and timedelta(0) <= now - last < _SWEEP_INTERVAL:
            _sweep_lock.release()
            return False
        _note(_marker(), "draft_expiry_run_v1", last_run=now.isoformat())
    except Exception:  # noqa: BLE001 - never affect the editor
        _sweep_lock.release()
        _log.exception("Draft expiry could not be scheduled.")
        return False

    def run():
        started = time.monotonic()
        try:
            counts = sweep().counts()
            _note(_marker(), "draft_expiry_run_v1", last_run=now.isoformat(), result=counts)
            _log.info("Draft expiry: %s (%.1fs).", json.dumps(counts), time.monotonic() - started)
        except Exception:  # noqa: BLE001 - background maintenance only
            _log.exception("Draft expiry failed; nothing further was cleared.")
        finally:
            _sweep_lock.release()

    threading.Thread(target=run, name="draft-expiry", daemon=True).start()
    return True
