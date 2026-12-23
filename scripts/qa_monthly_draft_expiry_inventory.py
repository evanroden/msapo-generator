"""Read-only, marked synthetic-store experiment; never use for live inventory.

Invented evidence is not an authoritative inactivity or reference check. The
result is a policy experiment, not a cleanup plan or deletion authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile

from app import monthly_report_active_work as active
from app import monthly_report_library as library
from scripts.qa_monthly_draft_expiry_policy import SyntheticObservation, assess

_MARKER = 'synthetic-expiry-inventory-v1'
_MAX_JOURNAL_BYTES = 2 * 1024 * 1024
_MAX_DIRECTORY_ENTRIES = 4096


@dataclass(frozen=True)
class InventedEvidence:
    """Synthetic test assumptions only, never factual application evidence."""
    kind: str | None = None
    open_editor: bool | None = None
    active_write: bool | None = None
    shared_reference: bool | None = None


@dataclass(frozen=True)
class Inventory:
    decisions: tuple
    unknown_entries: int
    truncated: bool = False


def _read_regular(path: Path, maximum: int) -> bytes:
    if not hasattr(os, 'O_NOFOLLOW'):
        raise ValueError('No safe synthetic file-read primitive')
    flags = os.O_RDONLY | os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise ValueError('Not a regular synthetic file')
        with os.fdopen(descriptor, 'rb', closefd=False) as source:
            data = source.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError('Synthetic input exceeds its limit')
        return data
    finally:
        os.close(descriptor)


def _root(root: Path) -> Path:
    root = Path(root)
    # A sandbox-shaped directory and explicit marker are both mandatory. This
    # tool is a test seam, not a way to inspect an existing service data root.
    if (os.environ.get('EPC_MONTHLY_EXPIRY_SYNTHETIC') != '1'
            or root.is_symlink() or not root.is_dir()
            or root.resolve().parent != Path(tempfile.gettempdir()).resolve()
            or not root.name.startswith('qa-expiry-')
            or Path(os.environ.get('EPC_DATA_DIR', '')).resolve() != root.resolve()):
        raise ValueError('Requires an explicitly marked synthetic temporary root')
    root = root.resolve()
    try:
        if _read_regular(root / 'expiry-synthetic-only.marker', 80) != _MARKER.encode():
            raise ValueError('Synthetic marker is invalid')
    except OSError as exc:
        raise ValueError('Synthetic marker is unavailable') from exc
    return root


def _journal_paths(root):
    """Only exact journal depth; symlinks and unusual entries are unknown."""
    monthly = root / 'monthly_reports'
    if monthly.is_symlink() or (monthly.exists() and not monthly.is_dir()):
        return (), 1, False
    top = monthly / 'active_work'
    if not top.exists() and not top.is_symlink():
        return (), 0, False
    if top.is_symlink() or not top.is_dir():
        return (), 1, False
    current = (top,)
    unknown = 0
    visited = 0
    for _ in range(4):  # browser, contract, site profile, reporting period
        next_level = []
        for parent in current:
            try:
                with os.scandir(parent) as entries:
                    for entry in entries:
                        visited += 1
                        if visited > _MAX_DIRECTORY_ENTRIES:
                            return (), unknown + 1, True
                        if entry.is_symlink():
                            unknown += 1
                        elif entry.is_dir(follow_symlinks=False):
                            next_level.append(Path(entry.path))
                        elif entry.name != '.write-lock':
                            unknown += 1
            except OSError:
                unknown += 1
        current = tuple(next_level)
    paths = []
    for folder in current:
        path = folder / 'working.json'
        if path.exists() or path.is_symlink():
            paths.append(path)
        else:
            unknown += 1
    return tuple(sorted(paths)), unknown, False


def inventory(root, *, now: datetime, evidence: dict[str, InventedEvidence] | None = None):
    """Read only fixture journals; default every unproved condition to protected.

    The evidence mapping is deliberately fabricated by the test. Classification,
    inactivity and reference assumptions are not read from the journal. A real
    inventory needs authoritative evidence and atomic rechecks under the same
    coordination used by writers. This routine does not acquire a writer lock.
    """
    root = _root(root)
    paths, unknown, truncated = _journal_paths(root)
    evidence = evidence or {}
    if any(not isinstance(v, InventedEvidence) for v in evidence.values()):
        raise ValueError('Only invented synthetic evidence is supported')
    decisions = []
    for path in paths:
        alias = 'synthetic-' + hashlib.sha256(str(path.relative_to(root)).encode()).hexdigest()
        proof = evidence.get(alias, InventedEvidence())
        try:
            raw = _read_regular(path, _MAX_JOURNAL_BYTES)
            value = json.loads(raw)
            if not isinstance(value, dict) or value.get('kind') != 'browser_active_work_v1':
                raise ValueError('Unknown journal kind')
            draft = active._verified_saved_draft(value)
            active._journal_assets(value)
            generation = active._generation(value)
            relative = path.relative_to(root).parts
            if (not draft.synthetic or len(relative) != 7
                    or relative[3] != library._contract_directory(draft.profile.contract)
                    or relative[4] != library._valid_key(draft.profile.key)
                    or relative[5] != draft.period.key):
                raise ValueError('Not an owning synthetic journal')
            timestamp = value.get('updated_at')
            changed = datetime.fromisoformat(timestamp.replace('Z', '+00:00')) if isinstance(timestamp, str) else None
            revision = value.get('revision')
            # Legacy missing identity is explicitly unknown, not a valid empty ID.
            generation = 'synthetic-' + generation if generation else ''
            observation = SyntheticObservation(alias, proof.kind or 'unknown', changed, revision,
                generation, 'synthetic-' + hashlib.sha256(raw).hexdigest(),
                proof.open_editor, proof.active_write, proof.shared_reference)
            decisions.append(assess(observation, now=now))
        except (OSError, ValueError, TypeError, KeyError, library.LibraryError, json.JSONDecodeError):
            unknown += 1
    return Inventory(tuple(decisions), unknown, truncated)
