"""Starting from the same month's Word reference retains exact-project originals."""
from dataclasses import replace
from hashlib import sha256

import pytest

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_model import Facility, ReportPeriod
from app.monthly_report_setup import new_month_draft
from app.monthly_report_source_recovery import restore_sources
from tests.test_monthly_report_start_import import PERIOD, report_file, save_start, start_app
from tests.test_monthly_report_starting_replay_edits import repeat_saved_start


def test_same_month_starting_report_reopens_with_saved_original_once(monkeypatch, tmp_path):
    path = report_file(tmp_path, activity=("Starting Word narrative is reference only.",))
    initial = save_start(start_app(monkeypatch, tmp_path, path))
    raw = b"Synthetic separately uploaded original."
    original, _ = sources.ingest(initial.profile, "prior-upload.txt", raw)
    reviewed = replace(original.source, classification="Vendor service", service_date="2026-09-15",
                       facility=initial.profile.facilities[0].key, selected_pages=(1,),
                       captions=((1, "Existing report-only review"),))
    saved = replace(initial, sources=(reviewed,))
    library.save_snapshot(saved, expected_revision=0, entered_editor="Synthetic Editor")
    # Re-open the real Starting UI from a clean session. The existing shared
    # source list is retained even though nothing is uploaded through it.
    imported = save_start(repeat_saved_start())
    assert imported.sources == (reviewed,)
    assert not any("Starting Word narrative" in block.text for block in imported.blocks)
    restored, missing = restore_sources(imported.profile, imported.sources)
    assert not missing and len(restored) == 1 and restored[0].source == reviewed
    assert sources.source_bytes(imported.profile, reviewed) == raw
    assert reviewed.sha256 == sha256(raw).hexdigest()
    assert new_month_draft(imported, ReportPeriod(2026, 10)).sources == ()


@pytest.mark.parametrize("mismatch", ("draft", "contribution", "stored_project"))
def test_starting_save_rejects_same_key_if_site_membership_changed(monkeypatch, tmp_path, mismatch):
    path = report_file(tmp_path)
    initial = save_start(start_app(monkeypatch, tmp_path, path))
    profile = initial.profile
    before = library.load_profile(profile.contract, profile.key)
    other = replace(initial, profile=replace(profile, facilities=(Facility("different", "Other site"),)))
    with pytest.raises(library.LibraryError, match="sites"):
        library.save_report_setup(
            other.profile if mismatch == "stored_project" else profile,
            other if mismatch in ("draft", "stored_project") else initial, path,
            {"sha256": sha256(path.read_bytes()).hexdigest()}, assets=(),
            expected_revision=before.revision, actor="Synthetic Editor", confirmed=True,
            source_draft=other if mismatch in ("contribution", "stored_project") else initial,
        )
    assert library.load_profile(profile.contract, profile.key) == before
    assert library.load_imported_draft(profile.contract, profile.key) == initial
