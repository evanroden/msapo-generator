"""Per-browser recovery journal, independent from finished report snapshots.

A device cookie is *convenience identity*, not authentication. It scopes one
working copy to one browser, contract, exact selected-site profile and month.
No monthly edit is promoted into contract-wide standing storage by this code.
History is never deleted. ``monthly_report_draft_expiry`` (#1642) can clear a
copy nobody has used for 30 days, and keeps it aside for its browser first.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import uuid

from app import monthly_report_library as library
from app.monthly_report_model import ReportDraft, ReportPeriod

_TOKEN = re.compile(r"[0-9a-f]{32}\Z")


class ActiveWorkConflict(library.RevisionConflict):
    """A newer browser-tab journal exists; never overwrite it automatically."""


@dataclass(frozen=True)
class ActiveWork:
    draft: ReportDraft
    revision: int
    base_snapshot_revision: int
    assets: tuple[tuple[str, bytes], ...] = ()
    generation: str = ""
    updated_at: str = ""
    editor_epoch: str = ""


def _editor_epoch(value) -> str:
    """The editor incarnation identity persisted with the journal.

    It binds rich-text widget identities across Streamlit sessions for one
    journal incarnation, so a replacement session receives delivered
    widget input instead of orphaning it (#1240 cycle 3). Advisory only:
    an absent or malformed value derives a fresh identity, never blocks
    recovery of the draft itself.
    """
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{1,64}", value) else ""


def enabled(token: str) -> bool:
    return isinstance(token, str) and bool(_TOKEN.fullmatch(token))


def _directory(token: str, contract: str, key: str, period: ReportPeriod) -> Path:
    if not enabled(token):
        raise library.LibraryError("Automatic recovery requires this browser's device cookie.")
    browser = hashlib.sha256(token.encode("ascii")).hexdigest()
    return (library._root() / "active_work" / browser /
            library._contract_directory(contract) / library._valid_key(key) / period.key)


def _generation(value: dict) -> str:
    """Legacy journals have no generation; current ones use opaque random IDs."""
    generation = value.get("generation", "")
    if not isinstance(generation, str) or (generation and not enabled(generation)):
        raise library.LibraryError("The unfinished report has an invalid recovery identity.")
    return generation


def _verified_saved_draft(value: dict) -> ReportDraft:
    """A browser snapshot's content must match its persisted recovery identity."""
    draft = library.draft_from_dict(value.get("draft", {}))
    if value.get("fingerprint") != draft.fingerprint:
        raise library.LibraryError(
            "The unfinished browser journal fingerprint does not match its saved draft. "
            "Shared reports are unchanged.")
    return draft


def _journal_assets(value: dict) -> tuple[str, ...]:
    """A manifest is a bounded list of distinct content-addressed aliases.

    A dict or string is not a list even if iteration happens to yield a valid
    picture name. Never silently adopt a malformed journal or its old receipt.
    """
    names = value.get("assets", ())
    if (not isinstance(names, (list, tuple)) or len(names) > 100
            or any(not isinstance(name, str) or not library._ASSET.fullmatch(name)
                   for name in names)
            or len(set(names)) != len(names)):
        raise library.LibraryError("The unfinished report picture list is invalid. Saved reports are unchanged.")
    return tuple(names)


def _verify_picture_scope(draft: ReportDraft, pending_names) -> None:
    """Each included draft picture must be in this journal or this report.

    Content digests establish byte identity, not permission to use another
    site's image. The library path is report-scoped; final asset reads retain
    their existing bounded digest/integrity verification. This check does not
    change unused/removed picture history or publish standing information.
    """
    pending = set(pending_names)
    contract, key = draft.profile.contract, draft.profile.key
    for reference in library.used_asset_references(draft):
        if not isinstance(reference, str) or not library._ASSET.fullmatch(reference):
            raise library.LibraryError("An unfinished report picture reference is invalid.")
        if reference not in pending:
            own = library._profile_path(contract, key) / "assets" / reference
            if own.is_symlink() or not own.is_file():
                raise library.LibraryError(
                    "An unfinished report references a picture unavailable to this report. "
                    "Saved reports are unchanged.")


def current_generation(token: str, contract: str, key: str, period: ReportPeriod) -> str:
    """Recover the new identity after an explicit discard, even without a draft."""
    if not enabled(token):
        return ""
    path = _directory(token, contract, key, period) / "working.json"
    return _generation(library._read(path)) if path.exists() else ""


def current_editor_epoch(token: str, contract: str, key: str, period: ReportPeriod) -> str:
    """The editor identity of the current journal incarnation, if recorded.

    Readable after a discard tombstone too, so the replacement incarnation
    keeps the identity the discard retired the old widgets into.
    """
    if not enabled(token):
        return ""
    path = _directory(token, contract, key, period) / "working.json"
    return _editor_epoch(library._read(path).get("editor_epoch")) if path.exists() else ""


def load(token: str, contract: str, key: str, period: ReportPeriod) -> ActiveWork | None:
    if not enabled(token):
        return None
    folder = _directory(token, contract, key, period)
    path = folder / "working.json"
    if not path.exists():
        return None
    value = library._read(path)
    if value.get("kind") == "browser_active_work_discarded_v1":
        _generation(value)
        return None
    draft, names = read_copy(value, (contract, key, period))
    return ActiveWork(draft, value["revision"], value["base_snapshot_revision"], tuple(read_pictures(folder, names)),
                      _generation(value),
                      value.get("updated_at", "") if isinstance(value.get("updated_at"), str) else "",
                      _editor_epoch(value.get("editor_epoch")))


def read_copy(value: dict, scope: tuple | None = None) -> tuple[ReportDraft, tuple[str, ...]]:
    """The verified draft and picture names of one unfinished copy, whole or not at all."""
    if (value.get("kind") != "browser_active_work_v1" or
            not isinstance(value.get("revision"), int) or value["revision"] < 1 or
            not isinstance(value.get("base_snapshot_revision"), int) or
            value["base_snapshot_revision"] < 0):
        raise library.LibraryError("The browser's unfinished report data could not be read safely.")
    draft = _verified_saved_draft(value)
    if scope is not None and (draft.profile.contract, draft.profile.key, draft.period) != scope:
        raise library.LibraryError("Unfinished browser work belongs to a different report.")
    names = _journal_assets(value)
    _verify_picture_scope(draft, names)
    return draft, names


def read_pictures(folder: Path, names):
    """Yield each picture of a copy with its verified bytes, one at a time."""
    for name in names:
        path = folder / "assets" / name
        try:
            if path.stat().st_size > library.MAX_ASSET_BYTES:
                raise library.LibraryError("An unfinished report picture exceeds the file limit.")
            with path.open("rb") as source:
                raw = source.read(library.MAX_ASSET_BYTES + 1)
            if len(raw) > library.MAX_ASSET_BYTES:
                raise library.LibraryError("An unfinished report picture exceeds the file limit.")
        except OSError as exc:
            raise library.LibraryError("An unfinished picture could not be restored. Saved reports are unchanged.") from exc
        if library.asset_reference(raw, name.rsplit(".", 1)[-1]) != name:
            raise library.LibraryError("An unfinished report picture failed its integrity check.")
        yield name, raw


def save(token: str, draft: ReportDraft, *, expected_revision: int,
         base_snapshot_revision: int, assets: dict[str, bytes] | None = None,
         expected_generation: str | None = None, operation_id: str = "",
         editor_epoch: str = "") -> ActiveWork:
    """Atomically retain active input without creating report-history revisions.

    Content-addressed pictures are published before the journal manifest. If a
    write fails, the old manifest and all previously saved business data remain.
    Same-browser tabs use a revision guard; a stale one cannot replace new work.
    """
    folder = _directory(token, draft.profile.contract, draft.profile.key, draft.period)
    pending = assets or {}
    if expected_revision < 0 or base_snapshot_revision < 0:
        raise library.LibraryError("Invalid active report revision.")
    if expected_generation is not None and (not isinstance(expected_generation, str) or
                                           (expected_generation and not enabled(expected_generation))):
        raise library.LibraryError("Invalid active report recovery identity.")
    if operation_id != "" and (not enabled(operation_id) or expected_generation is None):
        raise library.LibraryError("Invalid active report save identity.")
    if editor_epoch != _editor_epoch(editor_epoch):
        raise library.LibraryError("Invalid active report editor identity.")
    if len(pending) > 100:
        raise library.LibraryError("There are too many unsaved pictures to retain automatically.")
    for name, raw in pending.items():
        if (not isinstance(name, str) or not library._ASSET.fullmatch(name)
                or not isinstance(raw, bytes) or len(raw) > library.MAX_ASSET_BYTES
                or library.asset_reference(raw, name.rsplit(".", 1)[-1]) != name):
            raise library.LibraryError("An unsaved picture could not be retained safely.")
    _verify_picture_scope(draft, pending)
    with library._locked(folder):
        path = folder / "working.json"
        previous = library._read(path) if path.exists() else None
        if previous and (previous.get("kind") not in ("browser_active_work_v1", "browser_active_work_discarded_v1")
                         or type(previous.get("revision")) is not int or previous["revision"] < 1
                         or (previous["kind"] == "browser_active_work_v1"
                             and not isinstance(previous.get("draft"), dict))):
            raise library.LibraryError("The unfinished browser journal could not be read safely.")
        if previous and previous["kind"] == "browser_active_work_v1":
            previous_draft = _verified_saved_draft(previous)
            previous_assets = _journal_assets(previous)
            _verify_picture_scope(previous_draft, previous_assets)
        generation = _generation(previous) if previous else ""
        revision = previous["revision"] if previous and previous["kind"] == "browser_active_work_v1" else 0
        asset_names = tuple(sorted(pending))
        same = bool(previous and previous["kind"] == "browser_active_work_v1"
                    and previous.get("fingerprint") == draft.fingerprint
                    and previous.get("draft", {}).get("cover_recovery_request") == (
                        json.loads(json.dumps(asdict(draft.cover_recovery_request))) if draft.cover_recovery_request else None)
                    and previous.get("draft", {}).get("water_draft_review") == (
                        asdict(draft.water_draft_review) if draft.water_draft_review else None)
                    and previous.get("base_snapshot_revision") == base_snapshot_revision
                    and _editor_epoch(previous.get("editor_epoch")) == editor_epoch
                    and tuple(previous.get("assets", ())) == asset_names)
        operation = {"id": operation_id, "parent_revision": expected_revision,
                     "parent_generation": expected_generation}
        prior_operation = previous.get("save_operation") if previous else None
        if prior_operation is not None:
            if (not isinstance(prior_operation, dict)
                    or set(prior_operation) != {"id", "parent_revision", "parent_generation", "revision", "generation"}
                    or not enabled(prior_operation.get("id"))
                    or type(prior_operation.get("parent_revision")) is not int
                    or prior_operation["parent_revision"] < 0
                    or not isinstance(prior_operation.get("parent_generation"), str)
                    or prior_operation["parent_generation"] and not enabled(prior_operation["parent_generation"])
                    or prior_operation.get("revision") != revision
                    or prior_operation.get("generation") != generation
                    or prior_operation["parent_generation"] and prior_operation["parent_generation"] != generation):
                raise library.LibraryError("The browser save operation could not be read safely.")
        if operation_id and prior_operation and prior_operation.get("id") == operation_id:
            # A rerun can interrupt local acknowledgment AFTER the atomic
            # write. Only this exact last operation may replay its receipt;
            # equal content from another tab is never authority to adopt it.
            if prior_operation != {**operation, "revision": revision, "generation": generation} or not same:
                raise ActiveWorkConflict("The pending browser save no longer matches its committed operation.")
            if library.draft_from_dict(previous.get("draft", {})) != draft:
                raise ActiveWorkConflict("The pending browser save no longer matches its committed report.")
            for name, raw in pending.items():
                target = folder / "assets" / name
                if target.is_symlink() or not target.is_file():
                    raise library.LibraryError("A committed browser-save picture failed its integrity check.")
                try:
                    if target.stat().st_size > library.MAX_ASSET_BYTES:
                        raise library.LibraryError("A committed browser-save picture failed its integrity check.")
                    with target.open("rb") as source:
                        retained = source.read(library.MAX_ASSET_BYTES + 1)
                except OSError as exc:
                    raise library.LibraryError("A committed browser-save picture failed its integrity check.") from exc
                if len(retained) > library.MAX_ASSET_BYTES or retained != raw:
                    raise library.LibraryError("A committed browser-save picture failed its integrity check.")
            return ActiveWork(draft, revision, base_snapshot_revision, generation=generation,
                              updated_at=previous.get("updated_at", ""),
                              editor_epoch=_editor_epoch(previous.get("editor_epoch")))
        if revision != expected_revision or (expected_generation is not None
                                             and generation != expected_generation):
            raise ActiveWorkConflict(
                "Another tab or a new working copy changed this browser's unfinished report. "
                "Your current edits remain on this page; reload and compare before continuing.")
        next_revision = (previous["revision"] if previous else 0) + 1
        missing = any(not (folder / "assets" / name).is_file() for name in asset_names)
        if same and not missing:
            # A present picture alias can be damaged after the last save. The
            # caller supplied and content-verified its bytes above; repair only
            # that private alias, without advancing the unchanged journal.
            repairs = []
            for name, raw in pending.items():
                target = folder / "assets" / name
                if target.is_symlink():
                    raise library.LibraryError("A retained browser-save picture cannot be verified safely.")
                try:
                    with target.open("rb") as source:
                        retained = source.read(library.MAX_ASSET_BYTES + 1)
                except OSError as exc:
                    raise library.LibraryError("A retained browser-save picture could not be verified safely.") from exc
                if retained != raw:
                    repairs.append((target, raw))
            for target, raw in repairs:
                try:
                    library._atomic_write(target, raw)
                except OSError as exc:
                    raise library.LibraryError("A retained browser-save picture could not be restored safely.") from exc
            return ActiveWork(draft, revision, base_snapshot_revision, generation=generation,
                              updated_at=previous.get("updated_at", ""),
                              editor_epoch=editor_epoch)
        for name, raw in pending.items():
            target = folder / "assets" / name
            if not target.is_file():
                library._atomic_write(target, raw)
        next_generation = generation or uuid.uuid4().hex
        value = {"schema": 1, "kind": "browser_active_work_v1", "revision": next_revision,
                 "generation": next_generation, "base_snapshot_revision": base_snapshot_revision,
                 "fingerprint": draft.fingerprint, "editor_epoch": editor_epoch,
                 "updated_at": library._now(), "assets": asset_names,
                 "draft": asdict(draft)}
        if operation_id:
            value["save_operation"] = {**operation, "revision": next_revision, "generation": next_generation}
        library._atomic_write(path, library._store_json_bytes(value))
        return ActiveWork(draft, next_revision, base_snapshot_revision, generation=next_generation,
                          updated_at=value["updated_at"], editor_epoch=editor_epoch)


def discard(token: str, contract: str, key: str, period: ReportPeriod, *,
            expected_revision: int | None = None,
            expected_generation: str | None = None,
            editor_epoch: str = "") -> str:
    """Discard only this browser copy; retain a durable, nonrepeating boundary.

    An atomic tombstone replaces the working manifest. A later first save starts
    beyond the old revision, and a stale tab cannot reuse its old generation.
    The immutable saved-report library is never touched.
    """
    if not enabled(token):
        return ""
    folder = _directory(token, contract, key, period)
    if not folder.exists():
        return ""
    with library._locked(folder):
        path = folder / "working.json"
        if not path.exists():
            return ""
        try:
            value = library._read(path)
        except library.LibraryError:
            # Explicitly confirmed restart of a corrupt copy is permitted
            # only without a previously observed positive revision.
            if expected_revision not in (None, 0):
                raise
            value = {"revision": 0}
        revision = value.get("revision", 0)
        if type(revision) is not int or revision < 0:
            raise library.LibraryError("The unfinished browser journal is invalid.")
        active_revision = 0 if value.get("kind") == "browser_active_work_discarded_v1" else revision
        if (expected_revision is not None and active_revision != expected_revision or
                expected_generation is not None and _generation(value) != expected_generation):
            raise ActiveWorkConflict("Another tab changed this unfinished report. Nothing was cleared.")
        return _write_tombstone(folder, revision, editor_epoch)


def _write_tombstone(folder: Path, revision: int, editor_epoch: str = "", generation: str = "") -> str:
    """Replace the journal with a discard boundary; caller holds the folder lock.

    Only this browser copy's private picture aliases are removed. Saved report
    snapshots, history and the shared object pool are never touched.
    """
    next_generation = generation or uuid.uuid4().hex
    tombstone = {"schema": 1, "kind": "browser_active_work_discarded_v1",
                 "revision": revision + 1, "generation": next_generation,
                 "editor_epoch": _editor_epoch(editor_epoch)}
    library._atomic_write(folder / "working.json", library._store_json_bytes(tombstone))
    assets = folder / "assets"
    if assets.is_dir():
        for picture in assets.iterdir():
            if library._ASSET.fullmatch(picture.name) and picture.is_file() and not picture.is_symlink():
                picture.unlink()
    return next_generation
