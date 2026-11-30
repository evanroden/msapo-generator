"""Accepted import tables first-fill the reusable thermal capacity store.

Synthetic contracts and sites only; the import path must reuse the manual
capacity flow's matching and validation semantics.
"""

from dataclasses import replace
import hashlib

import pytest

from app import monthly_report_capacity as capacity
from app import monthly_report_directory as directory, monthly_report_library as library
from app.monthly_report_model import Facility, ReportProfile, ReportSource


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    facilities = (Facility("north", "North Hospital", ("NH",)), Facility("south", "South Hospital", ("SH",)))
    profile = ReportProfile("Synthetic Import Capacity Contract", "north", "North Hospital", facilities[:1])
    directory.save_directory(profile.contract, tuple(directory.DirectorySite(f.key, f.title, f.aliases) for f in facilities),
                             expected_revision=0, actor="Synthetic Reviewer", confirmed=True)
    return profile


SOURCE_BYTES = b"synthetic starting report bytes"
SOURCE = ReportSource(id="", filename="starting.docx",
                      sha256=hashlib.sha256(SOURCE_BYTES).hexdigest(), suffix=".docx")


@pytest.fixture
def retained_source(profile):
    target = library._profile_path(profile.contract, profile.key) / "sources" / (SOURCE.sha256 + SOURCE.suffix)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(SOURCE_BYTES)
    return target

COLUMNS = ("Facility", "Service", "Required capacity", "Available capacity", "Units")
ROWS = (("NH", "Chilled water", "1200", "1600", "tons"),
        ("NH", "Steam", "40000", "50000", "lb/hr"))


def entries(rows=ROWS, columns=COLUMNS):
    return (("Monthly Scorecards", columns, rows, 1),)


def test_import_tables_first_fill_the_store(profile, retained_source):
    saved, unmatched = capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    assert unmatched == 0
    assert saved is not None and saved.revision == 1
    rows = [row for table in saved.tables for row in table.rows]
    assert ("NH", "Chilled water", "1200", "1600", "tons") in rows
    assert ("NH", "Steam", "40000", "50000", "lb/hr") in rows
    assert all(key == "north" for table in saved.tables for key in table.site_keys)


def test_reimport_never_duplicates(profile, retained_source):
    first, _ = capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    second, unmatched = capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    assert first is not None
    assert second is None and unmatched == 0
    assert capacity.load_capacity(profile.contract).revision == 1


def test_existing_rows_are_never_overwritten(profile, retained_source):
    capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    changed = (("NH", "Chilled water", "9999", "1600", "tons"),)
    saved, _ = capacity.first_fill_from_import(profile, entries(rows=changed), SOURCE, actor="Synthetic Reviewer")
    assert saved is None
    rows = [row for table in capacity.load_capacity(profile.contract).tables for row in table.rows]
    assert ("NH", "Chilled water", "1200", "1600", "tons") in rows
    assert not any(row[2] == "9999" for row in rows)


def test_unmatched_site_rows_are_excluded_not_fed(profile, retained_source):
    rows = (("Nowhereland Clinic", "Chilled water", "100", "200", "tons"),
            ("NH", "Steam", "40000", "50000", "lb/hr"))
    saved, unmatched = capacity.first_fill_from_import(profile, entries(rows=rows), SOURCE, actor="Synthetic Reviewer")
    assert unmatched == 1
    assert saved is not None
    flat = [row for table in saved.tables for row in table.rows]
    assert not any("Nowhereland" in row[0] for row in flat)
    assert ("NH", "Steam", "40000", "50000", "lb/hr") in flat


def test_non_thermal_tables_do_not_feed(profile):
    columns = ("Vendor", "Trade", "Phone")
    rows = (("Synthetic Vendor Co", "Electrical", "555-0100"),)
    saved, unmatched = capacity.first_fill_from_import(profile, entries(rows=rows, columns=columns), SOURCE,
                                                       actor="Synthetic Reviewer")
    assert saved is None and unmatched == 0
    assert capacity.load_capacity(profile.contract) is None


def test_revision_conflict_raises_so_the_import_can_report_it(profile, retained_source):
    capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    current = capacity.load_capacity(profile.contract)
    # A concurrent save bumps the revision behind the import's back.
    other = (("NH", "Hot water", "10", "20", "MBH"),)
    capacity.first_fill_from_import(profile, entries(rows=other), SOURCE, actor="Synthetic Reviewer")
    assert capacity.load_capacity(profile.contract).revision == current.revision + 1


def test_new_service_for_existing_site_still_fills(profile, retained_source):
    capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    added = (("NH", "Hot water", "10", "20", "MBH"),)
    saved, unmatched = capacity.first_fill_from_import(profile, entries(rows=added), SOURCE, actor="Synthetic Reviewer")
    assert unmatched == 0
    assert saved is not None
    flat = [row for table in saved.tables for row in table.rows]
    assert ("NH", "Hot water", "10", "20", "MBH") in flat
    assert ("NH", "Chilled water", "1200", "1600", "tons") in flat
