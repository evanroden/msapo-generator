"""Revision-guarded storage for an individual user's unfinished work.

The caller supplies an already established opaque identity scope. This module
does not authenticate users or authorize access to shared contract records.
Attachments are immutable by content hash, and a head is published only after
all referenced bytes are safely stored. Clearing writes a tombstone, preserving
old content and preventing an old session from recreating a cleared draft.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any

from app import monthly_report_library as library

_SCOPE = re.compile(r"[0-9a-f]{32}\Z")
_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}\Z")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")
_WORKFLOWS = frozenset({"purchase", "expense"})
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 30 * 1024 * 1024
MAX_TOTAL_BYTES = 60 * 1024 * 1024
MAX_FILES = 100


class SaveConflict(library.RevisionConflict):
    """The saved work changed since this editor read it."""


@dataclass(frozen=True)
class SavedWork:
    revision: int
    metadata: dict[str, Any] | None
    attachments: dict[str, bytes]

    @property
    def active(self) -> bool:
        return self.metadata is not None


@dataclass(frozen=True)
class SavedHead:
    revision: int
    active: bool


def _folder(scope: str, workflow: str) -> Path:
    if not isinstance(scope, str) or not _SCOPE.fullmatch(scope):
        raise library.LibraryError("A verified working-copy identity is required.")
    if workflow not in _WORKFLOWS:
        raise library.LibraryError("This workflow does not support this saved-work store.")
    owner = hashlib.sha256(("workspace-saved-work-v1:" + scope).encode("ascii")).hexdigest()
    return library._root() / "workspace_saved_work" / owner / workflow


def _metadata(value: Any) -> dict:
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise library.LibraryError("The working-copy fields are invalid.")
    def validate(node, depth=0):
        if depth > 64:
            raise ValueError("Metadata nesting is too deep")
        if node is None or type(node) in (str, bool, int):
            return
        if type(node) is float and math.isfinite(node):
            return
        if type(node) is list:
            for item in node:
                validate(item, depth + 1)
            return
        if type(node) is dict and all(isinstance(key, str) for key in node):
            for item in node.values():
                validate(item, depth + 1)
            return
        raise ValueError("Unsupported metadata value")
    try:
        validate(value)
        raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > MAX_METADATA_BYTES:
            raise library.LibraryError("The working-copy fields exceed the save limit.")
        # Round-trip to detach the saved record from mutable caller objects.
        result = json.loads(raw)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise library.LibraryError("The working-copy fields could not be saved safely.") from exc
    if not isinstance(result, dict):
        raise library.LibraryError("The working-copy fields are invalid.")
    return result


def _head(folder: Path) -> dict:
    path = folder / "head.json"
    if not path.exists():
        return {"schema": 1, "revision": 0, "kind": "empty"}
    if path.is_symlink():
        raise library.LibraryError("Saved work could not be read safely.")
    data = library._read(path)
    if (type(data.get("revision")) is not int or data["revision"] < 1
            or data.get("kind") not in {"active", "cleared"}):
        raise library.LibraryError("Saved work is invalid; existing data was preserved.")
    return data


def _manifest(data: dict) -> tuple[dict, dict[str, dict]]:
    if data.get("kind") != "active":
        return {}, {}
    metadata = _metadata(data.get("metadata"))
    files = data.get("files")
    if not isinstance(files, dict) or len(files) > MAX_FILES:
        raise library.LibraryError("The saved attachment list is invalid.")
    total = 0
    for name, spec in files.items():
        if (not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(spec, dict)
                or set(spec) != {"sha256", "size"} or not isinstance(spec["sha256"], str)
                or not _DIGEST.fullmatch(spec["sha256"]) or type(spec["size"]) is not int
                or not 0 <= spec["size"] <= MAX_FILE_BYTES):
            raise library.LibraryError("The saved attachment list is invalid.")
        total += spec["size"]
    if total > MAX_TOTAL_BYTES:
        raise library.LibraryError("Saved attachments exceed the allowed total.")
    return metadata, files


def _read_file(folder: Path, spec: dict) -> bytes:
    path = folder / "objects" / spec["sha256"]
    if path.is_symlink() or not path.is_file():
        raise library.LibraryError("A saved original is missing; existing work was preserved.")
    try:
        with path.open("rb") as source:
            raw = source.read(spec["size"] + 1)
    except OSError as exc:
        raise library.LibraryError("A saved original could not be read.") from exc
    if len(raw) != spec["size"] or hashlib.sha256(raw).hexdigest() != spec["sha256"]:
        raise library.LibraryError("A saved original failed its integrity check.")
    return raw


def load(scope: str, workflow: str) -> SavedWork:
    folder = _folder(scope, workflow)
    if not folder.exists():
        return SavedWork(0, None, {})
    with library._locked(folder):
        head = _head(folder)
        if head["kind"] != "active":
            return SavedWork(head["revision"], None, {})
        metadata, files = _manifest(head)
        return SavedWork(head["revision"], metadata,
                         {name: _read_file(folder, spec) for name, spec in files.items()})


def inspect_head(scope: str, workflow: str) -> SavedHead:
    """Read only bounded metadata; do not load original files on first paint."""
    folder = _folder(scope, workflow)
    if not folder.exists():
        return SavedHead(0, False)
    with library._locked(folder):
        head = _head(folder)
        if head["kind"] == "active":
            _manifest(head)
        return SavedHead(head["revision"], head["kind"] == "active")


def save(scope: str, workflow: str, metadata: dict, attachments: dict[str, bytes], *,
         expected_revision: int) -> SavedWork:
    folder = _folder(scope, workflow)
    if type(expected_revision) is not int or expected_revision < 0:
        raise library.LibraryError("The expected working-copy revision is invalid.")
    safe_metadata = _metadata(metadata)
    if not isinstance(attachments, dict) or len(attachments) > MAX_FILES:
        raise library.LibraryError("The attachment list exceeds the save limit.")
    files, total = {}, 0
    for name, raw in attachments.items():
        if (not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(raw, bytes)
                or len(raw) > MAX_FILE_BYTES):
            raise library.LibraryError("An original file could not be saved safely.")
        total += len(raw)
        files[name] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
    if total > MAX_TOTAL_BYTES:
        raise library.LibraryError("Original files exceed the working-copy save limit.")
    with library._locked(folder):
        head = _head(folder)
        if head["revision"] != expected_revision:
            raise SaveConflict("Another copy changed this saved work. Your edits remain here.")
        # A corrupt previous active save must never be silently replaced.
        if head["kind"] == "active":
            _, prior_files = _manifest(head)
            for spec in prior_files.values():
                _read_file(folder, spec)
        for name, raw in attachments.items():
            spec = files[name]
            path = folder / "objects" / spec["sha256"]
            if path.exists() or path.is_symlink():
                if _read_file(folder, spec) != raw:
                    raise library.LibraryError("A saved original failed its integrity check.")
            else:
                library._atomic_write(path, raw)
        revision = head["revision"] + 1
        data = {"schema": 1, "kind": "active", "revision": revision,
                "metadata": safe_metadata, "files": files}
        library._atomic_write(folder / "head.json", library._store_json_bytes(data))
    return SavedWork(revision, safe_metadata, dict(attachments))


def clear(scope: str, workflow: str, *, expected_revision: int) -> SavedWork:
    folder = _folder(scope, workflow)
    if type(expected_revision) is not int or expected_revision < 0:
        raise library.LibraryError("The expected working-copy revision is invalid.")
    with library._locked(folder):
        head = _head(folder)
        if head["revision"] != expected_revision:
            raise SaveConflict("Another copy changed this saved work. Nothing was cleared.")
        if head["kind"] != "active":
            return SavedWork(head["revision"], None, {})
        # Validate the manifest before changing the head; retained objects are
        # not deleted, including when a previously saved original is damaged.
        _manifest(head)
        revision = head["revision"] + 1
        library._atomic_write(folder / "head.json", library._store_json_bytes(
            {"schema": 1, "kind": "cleared", "revision": revision}))
        return SavedWork(revision, None, {})
