from concurrent.futures import ThreadPoolExecutor

import pytest

from app import monthly_report_library as library
from app import workspace_saved_work as saved

A = "a" * 32
B = "b" * 32


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


def test_originals_and_fields_roundtrip_across_sessions_and_scopes():
    fields = {"requester": "Synthetic user", "edits": ["corrected", {"cost": "00072"}]}
    files = {"quote.pdf": b"%PDF-synthetic\x00original", "receipt-1.png": b"\x89PNG\x00original"}
    first = saved.save(A, "purchase", fields, files, expected_revision=0)
    fields["edits"][1]["cost"] = "changed after save"
    restored = saved.load(A, "purchase")
    assert first.revision == restored.revision == 1
    assert restored.metadata["edits"][1]["cost"] == "00072"
    assert restored.attachments == files
    assert not saved.load(B, "purchase").active
    assert not saved.load(A, "expense").active


def test_clear_rejects_stale_tab_and_does_not_remove_original_bytes():
    old = saved.save(A, "expense", {"name": "one"}, {"receipt.png": b"original"}, expected_revision=0)
    second = saved.save(A, "expense", {"name": "two"}, {"receipt.png": b"original"}, expected_revision=old.revision)
    with pytest.raises(saved.SaveConflict):
        saved.clear(A, "expense", expected_revision=old.revision)
    assert saved.load(A, "expense").metadata == {"name": "two"}
    tombstone = saved.clear(A, "expense", expected_revision=second.revision)
    assert not tombstone.active and tombstone.revision == 3
    assert list((saved._folder(A, "expense") / "objects").iterdir())[0].read_bytes() == b"original"
    with pytest.raises(saved.SaveConflict):
        saved.save(A, "expense", {"stale": True}, {}, expected_revision=second.revision)
    assert not saved.load(A, "expense").active
    assert saved.save(A, "expense", {"new": True}, {}, expected_revision=3).revision == 4


def test_concurrent_edits_do_not_overwrite_each_other():
    saved.save(A, "purchase", {"initial": True}, {}, expected_revision=0)
    def attempt(value):
        try:
            return saved.save(A, "purchase", {"value": value}, {}, expected_revision=1)
        except saved.SaveConflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("first", "second")))
    assert sum(result is not None for result in results) == 1
    assert saved.load(A, "purchase").revision == 2


def test_missing_or_modified_original_refuses_read_and_replacement():
    saved.save(A, "expense", {"input": "kept"}, {"receipt.png": b"original"}, expected_revision=0)
    folder = saved._folder(A, "expense")
    original_head = (folder / "head.json").read_bytes()
    obj = next((folder / "objects").iterdir())
    obj.write_bytes(b"corrupted")
    with pytest.raises(library.LibraryError, match="integrity"):
        saved.load(A, "expense")
    with pytest.raises(library.LibraryError, match="integrity"):
        saved.save(A, "expense", {"input": "replacement"}, {}, expected_revision=1)
    assert (folder / "head.json").read_bytes() == original_head


def test_failed_head_write_keeps_last_complete_revision(monkeypatch):
    saved.save(A, "purchase", {"edit": "old"}, {"quote.pdf": b"old"}, expected_revision=0)
    original = library._atomic_write
    def fail_head(path, raw):
        if path.name == "head.json":
            raise OSError("synthetic write failure")
        return original(path, raw)
    monkeypatch.setattr(library, "_atomic_write", fail_head)
    with pytest.raises(OSError):
        saved.save(A, "purchase", {"edit": "new"}, {"quote.pdf": b"new"}, expected_revision=1)
    restored = saved.load(A, "purchase")
    assert restored.revision == 1 and restored.metadata == {"edit": "old"}
    assert restored.attachments == {"quote.pdf": b"old"}


@pytest.mark.parametrize("metadata,attachments", [
    ({"invalid": float("nan")}, {}), ({"invalid": {1: "ambiguous"}}, {}),
    ({"invalid": ("tuple",)}, {}), ({}, {"../outside": b"x"}), ({}, {"x": "not bytes"}),
])
def test_invalid_values_never_replace_existing_work(metadata, attachments):
    saved.save(A, "purchase", {"ok": True}, {}, expected_revision=0)
    with pytest.raises(library.LibraryError):
        saved.save(A, "purchase", metadata, attachments, expected_revision=1)
    assert saved.load(A, "purchase").metadata == {"ok": True}


def test_unscoped_or_unsupported_workflow_fails_closed():
    for identity, workflow in (("", "purchase"), (A, "monthly"), ("../../invalid", "expense")):
        with pytest.raises(library.LibraryError):
            saved.load(identity, workflow)
