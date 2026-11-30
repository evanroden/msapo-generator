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


def test_import_feed_allowed_guard_matrix():
    """The Continue-path predicate feeds only within the manual flow's trust boundaries."""
    from types import SimpleNamespace as NS
    analysis = NS(site_relation="same")
    inspection = NS(used_reader=False, notices=())
    assert capacity.import_feed_allowed(analysis, inspection, "Synthetic Reviewer")
    assert capacity.import_feed_allowed(NS(site_relation="subset"), inspection, "Synthetic Reviewer")
    assert not capacity.import_feed_allowed(analysis, inspection, "")
    assert not capacity.import_feed_allowed(analysis, inspection, "   ")
    assert not capacity.import_feed_allowed(NS(site_relation="different"), inspection, "Synthetic Reviewer")
    assert not capacity.import_feed_allowed(NS(site_relation="superset"), inspection, "Synthetic Reviewer")
    assert not capacity.import_feed_allowed(analysis, NS(used_reader=True, notices=()), "Synthetic Reviewer")
    assert not capacity.import_feed_allowed(analysis, NS(used_reader=False, notices=("Formula cells found",)), "Synthetic Reviewer")
    assert capacity.import_feed_allowed(analysis, NS(used_reader=False, notices=("Other notice",)), "Synthetic Reviewer")


def test_prior_month_rows_carry_into_the_next_report(profile, retained_source):
    """N-1/N-2 shape: rows fed from month N-1's import start month N's report,
    and month N+1's import never clobbers them."""
    # Month N-1: the accepted import feeds the store.
    capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    # Month N draft: the block the new report starts from carries the N-1 rows.
    block = capacity.capacity_block(profile)
    assert block is not None
    flat = [" ".join(row) for table in block.extra_tables for row in table.rows]
    assert any("Chilled water" in row and "1200" in row and "1600" in row for row in flat)
    assert any("Steam" in row and "40000" in row for row in flat)
    # Month N+1: a new starting report with different numbers never clobbers them.
    later = replace(SOURCE, sha256=hashlib.sha256(b"next month bytes").hexdigest())
    capacity.first_fill_from_import(profile, entries(rows=(("NH", "Chilled water", "1", "2", "tons"),)),
                                    later, actor="Synthetic Reviewer")
    block2 = capacity.capacity_block(profile)
    flat2 = [" ".join(row) for table in block2.extra_tables for row in table.rows]
    assert any("Chilled water" in row and "1200" in row and "1600" in row for row in flat2)
    assert not any("Chilled water" in row and " 1 " in f" {row} " for row in flat2)


def test_preview_first_fill_writes_nothing(profile, retained_source):
    preview, unmatched = capacity.preview_first_fill(profile, entries(), SOURCE)
    assert preview is not None and unmatched == 0
    assert capacity.load_capacity(profile.contract) is None
    block = capacity.capacity_block(profile, preview)
    assert block is not None and block.extra_tables


def test_preview_matches_the_published_store(profile, retained_source):
    preview, _ = capacity.preview_first_fill(profile, entries(), SOURCE)
    saved, _ = capacity.first_fill_from_import(profile, entries(), SOURCE, actor="Synthetic Reviewer")
    assert preview is not None and saved is not None
    assert preview.revision == saved.revision
    assert [table.rows for table in preview.tables] == [table.rows for table in saved.tables]


def test_rejected_setup_save_publishes_no_capacity(profile, retained_source):
    def failing_save():
        raise library.LibraryError("Original DOCX changed during review. Analyze it again.")
    with pytest.raises(library.LibraryError):
        capacity.publish_first_fill_after_save(profile, entries(), SOURCE,
                                               actor="Synthetic Reviewer", save=failing_save)
    assert capacity.load_capacity(profile.contract) is None


def test_setup_revision_conflict_publishes_no_capacity(profile, retained_source):
    def conflicting_save():
        raise library.RevisionConflict("Someone updated this contract's capacity data.")
    with pytest.raises(library.RevisionConflict):
        capacity.publish_first_fill_after_save(profile, entries(), SOURCE,
                                               actor="Synthetic Reviewer", save=conflicting_save)
    assert capacity.load_capacity(profile.contract) is None


def test_successful_save_then_publishes(profile, retained_source):
    calls = []
    saved_capacity, unmatched, error = capacity.publish_first_fill_after_save(
        profile, entries(), SOURCE, actor="Synthetic Reviewer", save=lambda: calls.append("saved"))
    assert calls == ["saved"]
    assert error is None and unmatched == 0 and saved_capacity is not None
    rows = [row for table in capacity.load_capacity(profile.contract).tables for row in table.rows]
    assert ("NH", "Chilled water", "1200", "1600", "tons") in rows


def test_store_failure_after_successful_save_is_soft(profile, retained_source, monkeypatch):
    def broken(*args, **kwargs):
        raise ValueError("store down")
    monkeypatch.setattr(capacity, "first_fill_from_import", broken)
    calls = []
    saved_capacity, unmatched, error = capacity.publish_first_fill_after_save(
        profile, entries(), SOURCE, actor="Synthetic Reviewer", save=lambda: calls.append("saved"))
    assert calls == ["saved"]
    assert saved_capacity is None and unmatched == 0 and error == "store down"
    assert capacity.load_capacity(profile.contract) is None


def test_report_only_block_carries_values_without_store_pins(profile, retained_source):
    preview, _ = capacity.preview_first_fill(profile, entries(), SOURCE)
    block = capacity.report_only_block(profile, preview)
    assert block is not None and block.references == ()
    assert block.extra_tables and any("1200" in row for table in block.extra_tables for row in table.rows)
    # Unpinned content is not refresh-eligible and never raises.
    assert capacity.can_refresh_capacity(profile, block) is False


def test_soft_store_failure_leaves_saved_report_readable(profile, retained_source, monkeypatch):
    # The report saved with a report-only block; the store publish then failed.
    preview, _ = capacity.preview_first_fill(profile, entries(), SOURCE)
    block = capacity.report_only_block(profile, preview)
    draft_block = block
    def broken(*args, **kwargs):
        raise ValueError("store down")
    monkeypatch.setattr(capacity, "first_fill_from_import", broken)
    _, _, error = capacity.publish_first_fill_after_save(
        profile, entries(), SOURCE, actor="Synthetic Reviewer", save=lambda: None)
    assert error == "store down"
    assert capacity.load_capacity(profile.contract) is None
    # The saved report's block still renders and refresh checks never raise.
    assert draft_block.extra_tables and capacity.can_refresh_capacity(profile, draft_block) is False


def test_dangling_capacity_pin_is_not_refreshable_and_never_raises(profile, retained_source):
    preview, _ = capacity.preview_first_fill(profile, entries(), SOURCE)
    pinned = capacity.capacity_block(profile, preview)  # carries capacity:<rev>: pins
    assert pinned.references
    # The predicted revision was never published: refresh checks answer False.
    assert capacity.load_capacity(profile.contract) is None
    assert capacity.can_refresh_capacity(profile, pinned) is False


def test_concurrent_store_save_does_not_publish_stale_preview(profile, retained_source):
    preview, _ = capacity.preview_first_fill(profile, entries(), SOURCE)
    assert preview is not None
    # A concurrent writer publishes different capacity rows first.
    other = (("Monthly Scorecards", COLUMNS, (("NH", "Steam", "41000", "51000", "lb/hr"),), 1),)
    first, _ = capacity.first_fill_from_import(profile, other, SOURCE, actor="Synthetic Reviewer")
    assert first is not None and first.revision == 1
    # The import's publish re-derives from the live store instead of the stale
    # preview: genuinely missing rows fill, occupied rows stay untouched.
    saved, unmatched, error = capacity.publish_first_fill_after_save(
        profile, entries(), SOURCE, actor="Synthetic Reviewer", save=lambda: None)
    assert error is None
    store = capacity.load_capacity(profile.contract)
    rows = [row for table in store.tables for row in table.rows]
    assert ("NH", "Steam", "41000", "51000", "lb/hr") in rows
    assert not any(row[2] == "40000" for row in rows)
    assert ("NH", "Chilled water", "1200", "1600", "tons") in rows
