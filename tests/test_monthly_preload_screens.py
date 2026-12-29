"""Preload: one guided render reuses directory reads; neighbours warm."""
from contextvars import Context
from pathlib import Path

import pytest

from app import monthly_report_directory as directory
from app import monthly_report_library as library
from app.monthly_report_preview_preparation import next_preparation


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


def test_preloaded_directory_reads_reuse_then_see_writes(monkeypatch):
    site = directory.DirectorySite("demo-north", "Demo North")
    directory.save_directory("Synthetic Contract", (site,), expected_revision=0,
                             actor="Synthetic Reviewer", confirmed=True)
    reads = []
    original = library._read

    def counted(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(library, "_read", counted)
    with directory.preloaded_directory_reads():
        first = directory.load_directory("Synthetic Contract")
        again = directory.load_directory("Synthetic Contract")
        names = directory.directory_contracts()
        assert first == again and first.revision == 1
        assert names == ("Synthetic Contract",)
        manifest_reads = [p for p in reads if p.name == "manifest.json"]
        assert len(manifest_reads) == 1, manifest_reads
        # A write inside the same render must be seen, never served stale.
        renamed = directory.DirectorySite("demo-north", "Demo North Renamed")
        directory.save_directory("Synthetic Contract", (renamed,), expected_revision=1,
                                 actor="Synthetic Reviewer", confirmed=True)
        assert directory.load_directory("Synthetic Contract").revision == 2


def test_a_save_compares_with_the_stored_file_not_with_an_earlier_read(monkeypatch):
    """A network drive can report a file's old size and time for a moment."""
    contract = "Synthetic Contract"
    person = {"actor": "Synthetic Reviewer", "confirmed": True}
    directory.save_directory(contract, (directory.DirectorySite("demo-north", "Demo North"),),
                             expected_revision=0, **person)
    manifest = directory._path(contract) / "manifest.json"
    before, stat = manifest.stat(), Path.stat
    with directory.preloaded_directory_reads():
        assert directory.load_directory(contract).revision == 1
        # Somebody else saves while this page is being drawn.
        theirs = Context().run(directory.save_directory, contract,
                               (directory.DirectorySite("demo-north", "Demo North, renamed"),),
                               expected_revision=1, **person)
        assert theirs.revision == 2
        monkeypatch.setattr(Path, "stat", lambda self, **options:
                            before if self == manifest else stat(self, **options))
        with pytest.raises(library.RevisionConflict):
            directory.save_directory(contract, (directory.DirectorySite("demo-south", "Demo South"),),
                                     expected_revision=1, **person)
        assert directory.load_directory(contract, fresh=True) == theirs
    assert directory.load_directory(contract) == theirs


def test_both_neighbours_are_prepared():
    order = ("cover", "organization", "activity", "scorecards")
    registered = {key: object() for key in order}
    assert next_preparation(order, {"activity": True}, registered) == (
        "scorecards", "organization")
    assert next_preparation(order, {"cover": True}, registered) == ("organization",)
    assert next_preparation(order, {"scorecards": True}, registered) == ("activity",)
