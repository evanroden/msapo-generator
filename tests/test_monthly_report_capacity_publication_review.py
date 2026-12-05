"""Post-save capacity publication outcomes remain associated with the import."""
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_library as library
from app.monthly_report_model import synthetic_profiles
from tests.test_monthly_report_capacity_feed_notice import PERIOD, continue_once, start_app, thermal_report
from tests.test_monthly_report_source_view_library import prepared


@pytest.mark.parametrize("outcome", ["store_failure", "unmatched", "success"])
def test_capacity_feed_outcome_survives_session_notice_consumption(monkeypatch, tmp_path, outcome):
    from app.monthly_report_capacity_publication import saved_capacity_feed_outcome

    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))
    if outcome == "store_failure":
        def fail_store(*_args, **_kwargs):
            raise OSError("synthetic disk failure")
        monkeypatch.setattr(capacity, "save_capacity", fail_store)
        expected_state, expected_text = "failed", "synthetic disk failure"
    elif outcome == "unmatched":
        def unmatched(*_args, save, **_kwargs):
            save()
            return None, 1, None
        monkeypatch.setattr(capacity, "publish_first_fill_after_save", unmatched)
        expected_state, expected_text = "unmatched", "1 capacity row(s)"
    else:
        expected_state, expected_text = "updated", ""

    continue_once(app)
    record = saved_capacity_feed_outcome(synthetic_profiles()[0], PERIOD)
    assert record is not None
    assert record["state"] == expected_state
    assert expected_text in record["notice"]
    if outcome != "success":
        assert expected_text in app.session_state["report_capacity_feed_notice"]
        del app.session_state["report_capacity_feed_notice"]
    assert saved_capacity_feed_outcome(synthetic_profiles()[0], PERIOD) == record


def test_failed_outcome_write_leaves_a_durable_pending_record_and_a_warning(monkeypatch, tmp_path):
    from app import monthly_report_capacity_publication as publication

    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))

    def unable_to_record(*_args, **_kwargs):
        raise OSError("synthetic receipt failure")

    monkeypatch.setattr(publication, "record_capacity_feed_outcome", unable_to_record)
    continue_once(app)
    record = publication.saved_capacity_feed_outcome(synthetic_profiles()[0], PERIOD)
    assert record is not None and record["state"] == "pending"
    assert "could not be recorded" in app.session_state["report_capacity_feed_notice"]


def test_stale_capacity_result_cannot_attach_to_a_newer_profile_revision(monkeypatch, tmp_path):
    from app import monthly_report_capacity_publication as publication

    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))
    record = publication.record_capacity_feed_outcome
    monkeypatch.setattr(publication, "record_capacity_feed_outcome",
                        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("synthetic interruption")))
    continue_once(app)
    profile = synthetic_profiles()[0]
    folder = library._profile_path(profile.contract, profile.key)
    manifest = library._read(folder / "manifest.json")
    review = library._read(folder / "imports" / (manifest["import_review"] + ".json"))
    state = library.load_profile(profile.contract, profile.key)
    library.save_profile(state.profile, expected_revision=state.revision,
                         actor="Synthetic Operator", confirmed=True)
    with pytest.raises(library.RevisionConflict):
        record(profile, PERIOD, manifest["import_review"], state.revision,
               review["capacity_feed_attempt"], state="failed", notice="Synthetic stale outcome")
    assert publication.saved_capacity_feed_outcome(profile, PERIOD) == {"state": "pending", "notice": ""}
    assert not list((folder / "imports").glob("*.capacity-feed.json"))


def test_source_view_review_keeps_its_immutable_history_and_capacity_result(prepared):
    from app.monthly_report_capacity_publication import record_capacity_feed_outcome, saved_capacity_feed_outcome

    source, view, profile, draft = prepared
    attempt = "a" * 32
    review = {"sha256": view.original_inspection.sha256, "period": draft.period.key,
              "image_review_scope": "synthetic-review", "capacity_feed_attempt": attempt}
    saved = library.save_report_setup(
        profile, draft, source, review, assets=(), expected_revision=1,
        actor="Synthetic Editor", confirmed=True, source_draft=draft, source_view=view)
    folder = library._profile_path(profile.contract, profile.key)
    before = (folder / "manifest.json").read_bytes()
    history = (folder / "history" / f"{saved.revision:08d}.json").read_bytes()
    assert saved_capacity_feed_outcome(profile, PERIOD) == {"state": "pending", "notice": ""}
    record_capacity_feed_outcome(profile, PERIOD, view.original_inspection.sha256,
                                 saved.revision, attempt, state="failed", notice="Synthetic capacity failure")
    assert saved_capacity_feed_outcome(profile, PERIOD) == {
        "state": "failed", "notice": "Synthetic capacity failure"}
    assert (folder / "manifest.json").read_bytes() == before
    assert (folder / "history" / f"{saved.revision:08d}.json").read_bytes() == history


def test_changed_or_linked_outcome_receipt_is_rejected(monkeypatch, tmp_path):
    from app.monthly_report_capacity_publication import saved_capacity_feed_outcome

    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))
    continue_once(app)
    profile = synthetic_profiles()[0]
    folder = library._profile_path(profile.contract, profile.key)
    receipt = next((folder / "imports").glob("*.capacity-feed.json"))
    retained = receipt.with_suffix(".retained")
    receipt.rename(retained)
    receipt.symlink_to(retained)
    with pytest.raises(library.LibraryError, match="regular receipt"):
        saved_capacity_feed_outcome(profile, PERIOD)
    assert retained.is_file()


def test_outcome_receipt_cannot_be_rewritten_to_a_different_valid_state(monkeypatch, tmp_path):
    from app.monthly_report_capacity_publication import saved_capacity_feed_outcome

    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))
    continue_once(app)
    profile = synthetic_profiles()[0]
    folder = library._profile_path(profile.contract, profile.key)
    receipt = next((folder / "imports").glob("*.capacity-feed.json"))
    value = library._read(receipt)
    assert value["state"] == "updated"
    value["state"] = "unchanged"
    library._atomic_write(receipt, library._json(value))
    with pytest.raises(library.LibraryError, match="changed|invalid"):
        saved_capacity_feed_outcome(profile, PERIOD)


def test_saved_failure_can_be_read_in_a_fresh_capacity_editor(monkeypatch, tmp_path):
    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))

    def fail_store(*_args, **_kwargs):
        raise OSError("synthetic saved-store failure")

    monkeypatch.setattr(capacity, "save_capacity", fail_store)
    continue_once(app)
    fresh = AppTest.from_string('''
from app.monthly_report_capacity_publication import render_saved_capacity_feed_audit
from app.monthly_report_model import synthetic_profiles, ReportPeriod
render_saved_capacity_feed_audit(synthetic_profiles()[0], ReportPeriod(2026, 9))
''').run()
    assert not fresh.exception
    assert any(item.label == "Starting report capacity record" for item in fresh.expander)
    assert any("synthetic saved-store failure" in item.value for item in fresh.warning)
