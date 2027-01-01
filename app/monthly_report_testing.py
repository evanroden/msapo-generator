"""Server-side physical namespace for synthetic Monthly Report testing.

One opaque browser identity receives its own isolated disk subtree. Production
paths never appear within that subtree; errors fail closed. Streamlit query
parameters select the test interface, not a storage namespace.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4
from hashlib import sha256
from pathlib import Path
import fcntl
import os
import re
import shutil
import time

_SCOPE: ContextVar[str | None] = ContextVar("enfra_monthly_qa_scope", default=None)
_LEASE: ContextVar[str | None] = ContextVar("enfra_monthly_qa_generation", default=None)
_COOKIE = re.compile(r"[0-9a-f]{32}\Z")
_BUCKET = "_enfra_monthly_report_qa_v1"
_SENTINEL = ".enfra-qa-namespace"
# Owner policy (#292): another browser's isolated copy idle this long may be
# reclaimed. Ordinary use refreshes the marker's time at most this often.
IDLE_SECONDS = 24 * 60 * 60
_ACTIVITY_SECONDS = 10 * 60
_MEASURE_LIMIT = 20000


# Set by the hosts themselves: Render, Azure Container Apps, Azure App Service.
_HOSTED_MARKERS = ("RENDER", "CONTAINER_APP_NAME", "WEBSITE_SITE_NAME")


def test_mode_available() -> bool:
    """Deployed sites have no test mode (#1800); local and CI runs keep it."""
    return not any(os.environ.get(name) for name in _HOSTED_MARKERS)


def scope() -> str | None:
    return _SCOPE.get()


def generation() -> str | None:
    """The current test-session lease; changes after a verified QA reset."""
    return _LEASE.get()


def capture_namespace():
    """Capture only our storage identity/lease for a later UI callback.

    A whole ``copy_context`` also captures Streamlit's render/fragment state.
    Restoring that inside a fragment can register its widgets outside the
    fragment and turn every preview request into a full editor rerun. Worker
    threads may still copy their context; UI callbacks must retain the current
    framework context and bind only these two application-owned variables.
    """
    identity, lease = scope(), generation()

    @contextmanager
    def activate():
        chosen = _SCOPE.set(identity)
        previous_generation = _LEASE.set(lease)
        try:
            yield
        finally:
            _LEASE.reset(previous_generation)
            _SCOPE.reset(chosen)

    return activate


@contextmanager
def isolated(browser_token: str):
    """Bind one server request and its copied async contexts to a QA identity."""
    if not isinstance(browser_token, str) or not _COOKIE.fullmatch(browser_token):
        raise ValueError("Isolated testing requires this browser's valid device identity.")
    identity = sha256(("monthly-qa-v1:" + browser_token).encode("ascii")).hexdigest()[:32]
    chosen = _SCOPE.set(identity)
    previous_generation = _LEASE.set(None)
    try:
        yield identity
    finally:
        _LEASE.reset(previous_generation)
        _SCOPE.reset(chosen)


def _location(base: Path, identity: str) -> Path:
    # Fail closed if the existing storage root is absent (for example, Render
    # disk mount is unavailable). Never use a live root as a fallback.
    base = Path(base)
    if not base.is_dir() or base.is_symlink():
        raise OSError("Isolated report storage is unavailable; no live data was used.")
    parent = base / _BUCKET
    target = parent / identity
    if parent.is_symlink() or target.is_symlink():
        raise OSError("Isolated report storage path cannot be a link.")
    if parent.exists() and not parent.is_dir():
        raise OSError("Isolated report storage path is invalid.")
    if target.exists() and not target.is_dir():
        raise OSError("Isolated report storage namespace is invalid.")
    if not target.resolve().is_relative_to(base.resolve()) or target.resolve() == base.resolve():
        raise OSError("Isolated report path did not pass its containment check.")
    return target


def _marker(sentinel: Path, identity: str) -> str:
    """Validate both test owner and a non-reusable namespace generation."""
    if sentinel.is_symlink() or not sentinel.is_file():
        raise OSError("Unrecognized test storage marker; live records were untouched.")
    values = sentinel.read_text(encoding="ascii").split("|")
    if (len(values) != 2 or values[0] != identity
            or not _COOKIE.fullmatch(values[1])):
        raise OSError("Isolated report ownership/generation does not match.")
    return values[1]


def data_dir(base: Path) -> Path:
    """Shared persistence boundary; old preview jobs cannot recreate a reset."""
    identity = scope()
    if identity is None:
        return Path(base)
    target = _location(base, identity)
    target.parent.mkdir(mode=0o700, exist_ok=True)
    # Namespace creation and moves share the bucket lock. Check for a pending
    # rename while holding it, so an ordinary return cannot implicitly replace
    # work that a failed admission still owes back to this browser.
    with _namespace_lock(target.parent, fcntl.LOCK_SH):
        return _data_dir_locked(base, identity)


def _data_dir_locked(base: Path, identity: str) -> Path:
    target = _location(base, identity)
    expected = _LEASE.get()
    if not target.exists():
        if expected is not None:
            raise OSError("This isolated test was reset during a running task; retry on a new test session.")
        with os.scandir(target.parent) as entries:
            for number, entry in enumerate(entries):
                if number >= _MEASURE_LIMIT:
                    raise OSError("Isolated recovery inventory needs storage review; existing files were preserved.")
                if entry.name.startswith(_SET_ASIDE + identity + "-"):
                    raise OSError("This isolated test is awaiting fixture cleanup recovery; "
                                  "its existing files were preserved. Retry after recovery settles.")
        target.mkdir(mode=0o700, exist_ok=True)
    sentinel = target / _SENTINEL
    if not sentinel.exists():
        # Existing unmarked content is never adopted, including after a crash.
        if expected is not None or any(target.iterdir()):
            raise OSError("Unrecognized test files found; existing files were preserved.")
        generation = uuid4().hex
        try:
            with sentinel.open("x", encoding="ascii") as stream:
                stream.write(identity + "|" + generation)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            pass  # Another first-use tab installed its own valid marker.
    generation = _marker(sentinel, identity)
    if expected is not None and expected != generation:
        raise OSError("The isolated test changed while this task was running; stale work was blocked.")
    _LEASE.set(generation)
    try:
        # Viewing writes nothing else, so record use on the existing marker.
        if time.time() - sentinel.stat().st_mtime > _ACTIVITY_SECONDS:
            # Idle reclaim decides and moves the namespace under this lock, so
            # a returning request either records its use first or sees the move.
            with _namespace_lock(target, fcntl.LOCK_SH):
                os.utime(sentinel)
    except FileNotFoundError as exc:
        raise OSError("This isolated test was reset during a running task; retry on a new test session.") from exc
    except OSError:
        pass  # recording activity never blocks the request
    return target


@contextmanager
def _namespace_lock(target: Path, operation: int):
    """Lock the namespace folder itself; FileNotFoundError once it has moved."""
    descriptor = os.open(target, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, operation)
        held, current = os.fstat(descriptor), os.lstat(target)
        if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
            raise FileNotFoundError("The isolated namespace moved while waiting.")
        yield
    finally:
        os.close(descriptor)


def _last_change(target: Path) -> float | None:
    """Newest change anywhere in a namespace; None when it cannot be measured safely.

    Entries are read one at a time, so the limit bounds the work even for one
    very large folder; a link or an unreadable folder also stops the scan.
    """
    try:
        newest, seen, folders = target.lstat().st_mtime, 0, [target]
        while folders:
            with os.scandir(folders.pop()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _MEASURE_LIMIT or entry.is_symlink():
                        return None
                    try:
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                    except FileNotFoundError:
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        folders.append(entry.path)
    except OSError:
        return None
    return newest


_SET_ASIDE = ".reclaimed-"
_DISCARDING = ".discarding-"
# A set-aside name records the reservation it belongs to: owner, generation, nonce.
_SET_ASIDE_NAME = re.compile(r"\.reclaimed-([0-9a-f]{32})-([0-9a-f]{32})-[0-9a-f]{32}\Z")


def _idle_since(target: Path, identity: str, generation: str, cutoff: float) -> float | None:
    """The namespace's newest change when nothing changed after ``cutoff``, else None."""
    sentinel = target / _SENTINEL
    if _marker(sentinel, identity) != generation or sentinel.lstat().st_mtime > cutoff:
        return None  # another generation, or recent use seen on the marker; no walk needed
    newest = _last_change(target)
    return newest if newest is not None and newest <= cutoff else None


def set_aside_idle(base: Path, identity: str, generation: str, *, now: float | None = None,
                   idle_seconds: float = IDLE_SECONDS) -> Path | None:
    """Rename another browser's namespace aside after a day without changes.

    Returns the set-aside path, or None when the namespace stays: this
    request's own namespace, a mismatched or invalid marker, a request
    recording use right now, any link, anything that cannot be measured, or
    any change seen while it was being checked. A namespace moved and then
    found unsafe is put back; if that fails the error is raised and the
    caller's next ``recover_set_aside`` restores it. Otherwise the caller
    calls ``discard_set_aside`` or ``restore_set_aside``; a returning
    browser's stale work fails closed meanwhile. Shared originals live
    outside this bucket and are never touched.
    """
    if identity == scope() or not _COOKIE.fullmatch(identity) or not _COOKIE.fullmatch(generation):
        return None
    cutoff = (time.time() if now is None else now) - idle_seconds
    tombstone = None
    try:
        target = _location(base, identity)
        with _namespace_lock(target.parent, fcntl.LOCK_EX | fcntl.LOCK_NB):
            with _namespace_lock(target, fcntl.LOCK_EX | fcntl.LOCK_NB):
                newest = _idle_since(target, identity, generation, cutoff)
                if newest is None:
                    return None
                tombstone = target.parent / f"{_SET_ASIDE}{identity}-{generation}-{uuid4().hex}"
                os.rename(target, tombstone)
                # Requests resolve the namespace path each time, so nothing new
                # lands in the set-aside copy; work already under way shows here.
                if _last_change(tombstone) == newest:
                    return tombstone
    except (OSError, UnicodeError):
        pass
    if tombstone is None or not os.path.lexists(tombstone):
        return None  # nothing was moved; the namespace stays
    restore_set_aside(base, tombstone)
    return None


def restore_set_aside(base: Path, tombstone: Path) -> None:
    """Restore a counted copy, never discard either generation on collision."""
    owner = _SET_ASIDE_NAME.fullmatch(tombstone.name)
    if owner is None:
        raise OSError("Unrecognized isolated recovery path; existing files were preserved.")
    identity, generation = owner.groups()
    target = _location(base, identity)
    if tombstone.parent != target.parent or tombstone.is_symlink():
        raise OSError("Unrecognized isolated recovery path; existing files were preserved.")
    with _namespace_lock(target.parent, fcntl.LOCK_EX):
        if _marker(tombstone / _SENTINEL, identity) != generation:
            raise OSError("Isolated recovery generation does not match; existing files were preserved.")
        if os.path.lexists(target):
            raise OSError("The isolated recovery path has another generation; both copies were preserved. "
                          "Storage recovery review is required before another fixture admission.")
        os.rename(tombstone, target)


def discard_set_aside(tombstone: Path) -> None:
    """Delete a set-aside namespace; it is renamed first so it is never restored half-deleted."""
    doomed = tombstone.with_name(_DISCARDING + tombstone.name[len(_SET_ASIDE):])
    try:
        os.rename(tombstone, doomed)
    except OSError:
        doomed = tombstone  # still delete it rather than leave it to be restored
    shutil.rmtree(doomed, ignore_errors=True)


def recover_set_aside(base: Path, reserved) -> None:
    """Finish what an interrupted admission left behind.

    ``reserved`` holds the (scope, generation) pairs the admission index still
    lists. A set-aside namespace still listed belongs to an admission that
    never committed and is put back; one no longer listed was released by a
    committed admission and is deleted, so it never returns uncounted.
    """
    bucket = Path(base) / _BUCKET
    if bucket.is_symlink() or not bucket.is_dir():
        return
    for leftover in bucket.iterdir():
        owner = _SET_ASIDE_NAME.fullmatch(leftover.name)
        if leftover.is_symlink() or not leftover.is_dir():
            if owner and owner.groups() in reserved:
                raise OSError("A counted isolated recovery path is invalid; existing files were preserved.")
            continue
        if owner and owner.groups() in reserved:
            # A failed restore must stop admission before generation pruning
            # can drop this still-counted copy. Never reinterpret collision or
            # I/O uncertainty as permission to delete a reserved tombstone.
            restore_set_aside(base, leftover)
        else:
            try:
                if leftover.name.startswith(_DISCARDING):
                    shutil.rmtree(leftover, ignore_errors=True)
                elif owner:
                    discard_set_aside(leftover)
            except OSError:
                continue


def reclaim_idle(base: Path, identity: str, generation: str, *, now: float | None = None,
                 idle_seconds: float = IDLE_SECONDS) -> bool:
    """Set aside and delete another browser's idle namespace in one step."""
    tombstone = set_aside_idle(base, identity, generation, now=now, idle_seconds=idle_seconds)
    if tombstone is None:
        return False
    discard_set_aside(tombstone)
    return True


# Nobody can reopen a test copy on a deployed site; the hour only covers a
# deployment rollover that still serves the previous build.
_ORPHAN_IDLE_SECONDS = 60 * 60


def reclaim_orphaned(base: Path) -> None:
    """Free the disk held by test copies on a site that has no test mode (#1800).

    Only marked namespaces inside the test bucket are removed. Live reports,
    history, uploads and shared originals are outside it. Local and CI runs,
    which still have test mode, are left alone.
    """
    bucket = Path(base) / _BUCKET
    if test_mode_available() or bucket.is_symlink() or not bucket.is_dir():
        return
    recover_set_aside(base, frozenset())
    for entry in list(bucket.iterdir()):
        if not _COOKIE.fullmatch(entry.name) or entry.is_symlink() or not entry.is_dir():
            continue
        try:
            reclaim_idle(base, entry.name, _marker(entry / _SENTINEL, entry.name),
                         idle_seconds=_ORPHAN_IDLE_SECONDS)
        except (OSError, UnicodeError):
            continue


def current_generation_matches(base: Path) -> bool:
    """Read-only lease check for an already-owned synthetic UI callback.

    Unlike data_dir(), this never creates storage or refreshes its activity
    marker. Missing, replaced or unowned namespaces fail closed.
    """
    identity, lease = scope(), generation()
    if identity is None or lease is None:
        return False
    try:
        return _marker(_location(base, identity) / _SENTINEL, identity) == lease
    except (OSError, ValueError):
        return False


def reset(base: Path) -> None:
    """Delete only this verified isolated browser namespace, never production."""
    identity = scope()
    if identity is None:
        raise ValueError("Test reset requires an active isolated test context.")
    target = _location(base, identity)
    if not target.parent.exists():
        return _reset_locked(base, identity)
    with _namespace_lock(target.parent, fcntl.LOCK_EX):
        return _reset_locked(base, identity)


def _reset_locked(base: Path, identity: str) -> None:
    target = _location(base, identity)
    if not target.exists():
        if _LEASE.get() is not None:
            raise OSError("The current QA run was already reset.")
        return
    _marker(target / _SENTINEL, identity)
    if _LEASE.get() is not None and _LEASE.get() != _marker(target / _SENTINEL, identity):
        raise OSError("An older test session may not reset another generation.")
    # Reject symlinks inside the test namespace rather than following or
    # deleting anything that may point to another directory.
    for directory, directories, files in os.walk(target, followlinks=False):
        for name in (*directories, *files):
            if (Path(directory) / name).is_symlink():
                raise OSError("Test reset refused a linked file or directory.")
    # Converter/preview tasks may remove volatile children during rmtree.
    # Treat a missing child as already cleaned, but NEVER ignore a surviving
    # namespace, symlink, missing authorization, or an earlier lease mismatch.
    def disappeared_child(_operation, path, exc):
        if isinstance(exc, FileNotFoundError) and Path(path) != target:
            return
        raise exc

    try:
        shutil.rmtree(target, onexc=disappeared_child)
    except OSError:
        # A late cleanup error can arrive *after* rmtree removed the entire
        # verified QA namespace. The former code showed "reset failed", then
        # attempted a same-generation render against that now-missing path.
        # Only treat this as complete if the EXACT isolated root is genuinely
        # absent after the exception. Every partial removal still fails closed.
        # The old lease remains invalid, and only a new isolated() request can
        # establish a new generation. No live-root path is consulted here.
        if target.exists() or target.is_symlink():
            raise
    if target.exists() or target.is_symlink():
        raise OSError("The isolated namespace could not be completely reset.")
