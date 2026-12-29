"""Preload: one guided render reuses directory reads; neighbours warm."""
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


def test_both_neighbours_are_prepared():
    order = ("cover", "organization", "activity", "scorecards")
    registered = {key: object() for key in order}
    assert next_preparation(order, {"activity": True}, registered) == (
        "scorecards", "organization")
    assert next_preparation(order, {"cover": True}, registered) == ("organization",)
    assert next_preparation(order, {"scorecards": True}, registered) == ("activity",)
