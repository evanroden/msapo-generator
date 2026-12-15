"""Run one office process tree to completion before its conversion lease ends."""
from __future__ import annotations

import os
import json
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence

_DIAGNOSTIC_BYTES = 16 * 1024
_CLEANUP_SECONDS = 5
# A previous conversion is still stopping when its marker is found; its
# shutdown is momentary, so wait this long for its process group to exit
# before failing the next conversion outright. Still fail closed after it.
_IDLE_GRACE_SECONDS = 10
# A conversion runs at most ~120s plus a 5s cleanup, so a marker whose group
# is still alive after this bound is a stuck converter (e.g. wedged in
# uninterruptible I/O), not a stopping one. Reap it instead of refusing
# every later conversion forever.
_STUCK_REAP_SECONDS = 600
_OFFICE_MARKER_LOCAL = threading.local()


class OfficeCleanupPending(RuntimeError):
    """A previous process still owns resources; do not admit another converter."""


def _marker() -> Path:
    from app.monthly_report_library import _coordination_root
    folder = _coordination_root() / 'render-jobs'
    folder.mkdir(parents=True, exist_ok=True)
    lane = getattr(_OFFICE_MARKER_LOCAL, 'slot', 0)
    if lane not in (0, 1):
        raise OfficeCleanupPending('Invalid office conversion lane.')
    return folder / ('.active-office.json' if lane == 0 else '.active-office-1.json')


def _boot_id() -> str:
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip() + ':' + os.readlink('/proc/self/ns/pid')
    except OSError:
        return ''


def require_idle(*, wait_seconds: float = 0) -> None:
    """Called under the cross-process lease before *any* office job is admitted.

    A caller that declared it will wait for admission (wait_seconds > 0)
    also tolerates a brief grace wait for a previous conversion that is
    still stopping; a caller that demanded immediate admission (0) keeps
    the fail-fast quarantine.
    """
    marker = _marker()
    grace = min(_IDLE_GRACE_SECONDS, max(0.0, float(wait_seconds)))
    _require_marker_idle(marker, grace_seconds=grace)
    if getattr(_OFFICE_MARKER_LOCAL, 'serial', True):
        # Legacy callers must not race an orphan from a previous two-lane run.
        _require_marker_idle(marker.parent / '.active-office-1.json', grace_seconds=grace)


def _require_marker_idle(marker: Path, *, grace_seconds: float = 0) -> None:
    try:
        with marker.open() as stream:
            raw = stream.read(1025)
        if len(raw) > 1024:
            raise ValueError('Oversized process marker')
        value = json.loads(raw)
        pid = value['pid']
        if type(pid) is not int or pid <= 1:
            raise ValueError('Invalid process marker')
        previous_boot = value.get('boot', '')
        current_boot = _boot_id()
        restarted = bool(previous_boot and current_boot and previous_boot != current_boot)
        if not restarted and _group_running(pid):
            if grace_seconds > 0:
                # A previous conversion is still stopping. Its shutdown is
                # momentary, so wait briefly for the group to exit instead
                # of failing the next conversion outright for an overlap of
                # seconds. Still fail closed if it has not died after the
                # grace period.
                deadline = time.monotonic() + grace_seconds
                while _group_running(pid):
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
            if _group_running(pid):
                if not _reap_stuck_group(pid, value, marker):
                    raise OfficeCleanupPending('The previous PDF conversion is still stopping. Your saved work is unchanged; try again shortly.')
        marker.unlink()
    except FileNotFoundError:
        pass
    except (ValueError, KeyError, TypeError, OSError) as exc:
        raise OfficeCleanupPending('PDF conversion cleanup could not be checked. Your saved work is unchanged.') from exc


def _marker_age_seconds(value, marker: Path) -> float:
    started = value.get('started')
    if type(started) in (int, float) and started > 0:
        return max(0.0, time.time() - float(started))
    try:
        return max(0.0, time.time() - marker.stat().st_mtime)
    except OSError:
        return 0.0


def _group_states(group: int) -> set:
    states = set()
    if sys.platform != 'linux':
        return states
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
            if int(fields[2]) == group:
                states.add(fields[0])
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError, IndexError):
            continue
    return states


def _reap_stuck_group(pid: int, value, marker: Path) -> bool:
    """Terminate a converter group stuck far beyond any legitimate runtime.

    Returns True when no member can still execute (gone, or only in
    uninterruptible/zombie states that consume no CPU and run no code), so
    admission may proceed. A young marker is never reaped: a genuinely
    stopping conversion keeps failing closed.
    """
    if os.name != 'posix' or _marker_age_seconds(value, marker) < _STUCK_REAP_SECONDS:
        return False
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    deadline = time.monotonic() + _CLEANUP_SECONDS
    while True:
        states = _group_states(pid)
        if not states or states <= {'D', 'Z', 'X'}:
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)


def _record(pid: int) -> None:
    marker = _marker()
    temporary = marker.with_suffix('.tmp')
    temporary.write_text(json.dumps({'pid': pid, 'boot': _boot_id(), 'started': time.time()}))
    temporary.replace(marker)


def _clear(pid: int) -> None:
    marker = _marker()
    try:
        if json.loads(marker.read_text()).get('pid') == pid:
            marker.unlink()
    except FileNotFoundError:
        pass


def _group_running(group: int) -> bool:
    # Linux keeps orphan zombies until init reaps them. They cannot execute or
    # write files and must not hold the renderer lease indefinitely.
    if sys.platform != 'linux':
        try:
            os.kill(group, 0)
            return True
        except ProcessLookupError:
            return False
    for entry in Path('/proc').iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            fields = (entry / 'stat').read_text().rsplit(')', 1)[1].split()
            if int(fields[2]) == group and fields[0] not in {'Z', 'X'}:
                return True
        except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError, IndexError):
            continue
    return False


def _stop(process: subprocess.Popen) -> None:
    if os.name == 'posix':
        deadline = time.monotonic() + _CLEANUP_SECONDS
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise OfficeCleanupPending('The previous PDF conversion is still stopping. Try again shortly.') from exc
        if sys.platform == 'linux':
            # SIGKILL delivery is asynchronous. Do not release the shared lease
            # while a descendant still has code/IO running. No pipe-drain wait:
            # the private log files below cannot be held open by an orphan pipe.
            while _group_running(process.pid):
                if time.monotonic() >= deadline:
                    raise OfficeCleanupPending('The previous PDF conversion is still stopping. Try again shortly.')
                time.sleep(.01)
    elif process.poll() is None:
        # Windows is not a production/CI renderer. Preserve process-tree cleanup
        # there without signaling the application's own console process group.
        subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=10, check=True)
        process.wait(timeout=_CLEANUP_SECONDS)


def run_office(command: Sequence[str], *, timeout: float = 120) -> subprocess.CompletedProcess:
    """Capture bounded diagnostics and clean descendants on success or failure.

    The caller owns the conversion lease and disposable output directory. A
    TimeoutExpired is raised only after the launched process tree has stopped.
    """
    from app.monthly_report_render_jobs import preview_memory_guard
    guard = preview_memory_guard()
    if guard is not None:
        guard()  # An upload may have arrived after background admission.
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        deadline = time.monotonic() + timeout if guard is not None else None
        process = subprocess.Popen(list(command), stdin=subprocess.DEVNULL,
                                   stdout=stdout, stderr=stderr,
                                   start_new_session=os.name == 'posix')
        try:
            _record(process.pid)
            if guard is None:
                process.wait(timeout=timeout)
            else:
                # Same total deadline; only background previews yield under
                # pressure. The finally block owns group cleanup before the
                # existing RenderBusy can reach the last-good/requeue UI.
                while True:
                    guard(running=True)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.wait(timeout=min(.05, remaining))
                    except subprocess.TimeoutExpired:
                        continue
                    # Never quietly accept lost counters at completion; the
                    # finished child's memory is judged like a running one's.
                    guard(running=True)
                    break
        finally:
            # If cleanup cannot finish, leave the marker. Other processes check
            # it under the shared lease instead of launching an overlapping job.
            _stop(process)
            _clear(process.pid)
        stdout.seek(0); stderr.seek(0)
        return subprocess.CompletedProcess(command, process.returncode,
            stdout.read(_DIAGNOSTIC_BYTES).decode('utf-8', 'replace'),
            stderr.read(_DIAGNOSTIC_BYTES).decode('utf-8', 'replace'))
