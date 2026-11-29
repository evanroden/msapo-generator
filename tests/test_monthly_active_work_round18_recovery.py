"""Round-18 synthetic browser recovery with existing shared and private history."""
from dataclasses import replace

import pytest

from app import monthly_report_active_work as active
from app import monthly_report_library as library
from app.monthly_report_model import ResolvedBlock
from test_monthly_report_active_work import DEVICE_A, DEVICE_B, _image, make_draft


def test_picture_recovery_replay_repair_and_discard_preserve_other_work(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    original = make_draft()
    shared = library.save_snapshot(
        original, expected_revision=0, entered_editor="Synthetic reviewer",
    )
    other = replace(original, prepared_by="Second synthetic browser")
    other_saved = active.save(
        DEVICE_B, other, expected_revision=0, base_snapshot_revision=shared.revision,
    )
    raw = _image()
    name = library.asset_reference(raw, "png")
    draft = replace(
        original, prepared_by="First synthetic browser",
        blocks=(ResolvedBlock("improvements", "This month", asset_hashes=(name,)),),
    )
    scope = (draft.profile.contract, draft.profile.key, draft.period)
    operation = "c" * 32

    def save(candidate=draft, *, revision=0, generation="", operation_id=operation):
        return active.save(
            DEVICE_A, candidate, expected_revision=revision,
            expected_generation=generation, base_snapshot_revision=shared.revision,
            operation_id=operation_id, assets={name: raw},
        )

    def assert_other_work():
        assert library.load_snapshot(*scope) == shared
        recovered_other = active.load(DEVICE_B, *scope)
        assert recovered_other.draft == other
        assert recovered_other.revision == other_saved.revision
        assert recovered_other.generation == other_saved.generation

    first = save()
    folder = active._directory(DEVICE_A, *scope)
    journal = folder / "working.json"
    picture = folder / "assets" / name
    committed = journal.read_bytes()
    recovered = active.load(DEVICE_A, *scope)
    assert recovered.draft == draft
    assert dict(recovered.assets) == {name: raw}
    assert recovered.revision == first.revision
    assert recovered.generation == first.generation
    assert save() == first
    assert save(revision=first.revision, generation=first.generation, operation_id="") == first
    assert journal.read_bytes() == committed
    assert_other_work()

    # A receipt replay is not authorization to repair damaged private bytes.
    # An ordinary current-revision no-op can repair from verified pending bytes.
    picture.unlink()
    damaged_picture = raw[:-1] + bytes((raw[-1] ^ 1,))
    picture.write_bytes(damaged_picture)
    with pytest.raises(library.LibraryError, match="integrity"):
        save()
    with pytest.raises(library.LibraryError, match="integrity"):
        active.load(DEVICE_A, *scope)
    assert picture.read_bytes() == damaged_picture
    assert journal.read_bytes() == committed
    assert_other_work()

    assert save(revision=first.revision, generation=first.generation, operation_id="") == first
    assert picture.read_bytes() == raw
    assert journal.read_bytes() == committed
    assert save() == first
    assert dict(active.load(DEVICE_A, *scope).assets) == {name: raw}
    assert_other_work()

    # Even a healthy alias cannot authorize an exact receipt, no-op or later
    # write if the saved draft no longer matches its retained fingerprint.
    value = library._read(journal)
    value["draft"]["prepared_by"] = "Corrupted synthetic browser"
    journal.write_bytes(library._json(value))
    damaged_journal = journal.read_bytes()
    updated = replace(draft, prepared_by="Next synthetic edit")
    with pytest.raises(library.LibraryError, match="fingerprint"):
        active.load(DEVICE_A, *scope)
    with pytest.raises(library.LibraryError, match="fingerprint"):
        save()
    with pytest.raises(library.LibraryError, match="fingerprint"):
        save(revision=first.revision, generation=first.generation, operation_id="")
    with pytest.raises(library.LibraryError, match="fingerprint"):
        save(updated, revision=first.revision, generation=first.generation, operation_id="")
    assert journal.read_bytes() == damaged_journal
    assert picture.read_bytes() == raw
    assert_other_work()

    journal.write_bytes(committed)
    assert save() == first
    next_saved = save(
        updated, revision=first.revision, generation=first.generation, operation_id="d" * 32,
    )
    assert next_saved.revision == first.revision + 1
    assert next_saved.generation == first.generation
    assert active.load(DEVICE_A, *scope).draft == updated
    assert dict(active.load(DEVICE_A, *scope).assets) == {name: raw}
    with pytest.raises(active.ActiveWorkConflict):
        save()
    assert_other_work()

    active.discard(
        DEVICE_A, *scope, expected_revision=next_saved.revision,
        expected_generation=next_saved.generation,
    )
    assert active.load(DEVICE_A, *scope) is None
    assert_other_work()
