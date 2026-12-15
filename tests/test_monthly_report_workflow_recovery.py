"""Earlier reviewed procedures can be recovered without changing their reports."""

from dataclasses import replace

import pytest

from app import monthly_report_library as library
from app import monthly_report_workflow_recovery as recovery
from app import monthly_report_workflow_standards as workflows
from app.monthly_report_model import ResolvedBlock, default_sections
from test_monthly_report_contract_workflows import image_block, report
from test_monthly_report_contract_workflow_ui import button, start


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


def saved_source(*, key="site", contract="Contract A", block=None, sections=None):
    if block is None:
        block, assets = image_block()
    else:
        _, assets = image_block(color="red")
    draft = report(contract, (block,), key=key)
    draft = replace(draft, sections=default_sections() if sections is None else sections)
    library.save_profile(draft.profile, expected_revision=0, actor="Editor", confirmed=True)
    snapshot = library.save_snapshot(draft, expected_revision=0, assets=tuple(assets.items()))
    return snapshot, assets


def test_search_is_read_only_and_recovers_only_reviewed_included_same_contract():
    snapshot, assets = saved_source()
    saved_source(key="foreign", contract="Contract B")
    # A saved but omitted procedure is not a valid candidate.
    red, _ = image_block(color="red")
    saved_source(key="omitted", block=replace(red, source="Omit"))
    saved_source(key="unreviewed", block=replace(red, client_asset_reviews=(), client_reviewed_fingerprint=""))
    before = workflows.load_standards("Contract A")
    result = recovery.find_reviewed("Contract A", "business_hours_workflow")
    assert len(result.candidates) == 1 and not result.skipped and not result.truncated
    assert workflows.load_standards("Contract A") == before
    candidate = result.candidates[0]
    draft, block, source_assets = recovery.load_candidate("Contract A", "business_hours_workflow", candidate)
    assert draft == snapshot.draft and source_assets == assets
    result = recovery.save_candidate("Contract A", block.key, candidate, actor="New editor", expected_revision=0)
    assert result.workflows[0].block.asset_hashes == block.asset_hashes
    assert library.load_snapshot("Contract A", "site", snapshot.draft.period) == snapshot
    assert workflows.load_standards("Contract B").revision == 0
    assert library._read(workflows._path("Contract A") / "manifest.json")["actor"] == "New editor"


def test_changed_saved_report_and_competing_default_are_not_overwritten():
    snapshot, assets = saved_source()
    candidate = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    changed = replace(snapshot.draft, prepared_by="New author")
    library.save_snapshot(changed, expected_revision=1, assets=tuple(assets.items()))
    with pytest.raises(ValueError, match="changed"):
        recovery.save_candidate("Contract A", "business_hours_workflow", candidate,
                                actor="Editor", expected_revision=0)
    current = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    red, red_assets = image_block(color="red")
    draft = replace(changed, blocks=(red,))
    latest = workflows.save_standard(draft, red, red_assets, expected_revision=0,
                                     expected_fingerprint=red.fingerprint, confirmed=True)
    with pytest.raises(library.RevisionConflict):
        recovery.save_candidate("Contract A", "business_hours_workflow", current,
                                actor="Editor", expected_revision=0)
    assert workflows.load_standards("Contract A") == latest


def test_missing_or_corrupt_picture_is_never_published():
    snapshot, _ = saved_source()
    candidate = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    path = library._profile_path("Contract A", "site") / "assets" / candidate.references[0]
    path.unlink()
    path.write_bytes(b"not a valid image")
    with pytest.raises(ValueError):
        recovery.save_candidate("Contract A", "business_hours_workflow", candidate,
                                actor="Editor", expected_revision=0)
    assert workflows.load_standards("Contract A").revision == 0
    assert library.load_snapshot("Contract A", "site", snapshot.draft.period) == snapshot


def test_operator_can_preview_and_explicitly_save_an_earlier_procedure():
    snapshot, _ = saved_source()
    current = report(blocks=(ResolvedBlock("business_hours_workflow", "This month"),), key="current")
    app = start(current)
    button(app, "Find reviewed procedures in earlier reports").click().run()
    assert not app.exception and workflows.load_standards("Contract A").revision == 0
    candidate = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    next(widget for widget in app.selectbox if widget.label == "Earlier report").set_value(candidate).run()
    assert not app.exception and not workflows.load_standards("Contract A").workflows
    button(app, "Save this procedure as the default").click().run()
    assert not app.exception
    assert workflows.load_standards("Contract A").workflows[0].block.asset_hashes == candidate.references
    assert app.session_state["draft"] == current
    assert library.load_snapshot("Contract A", "site", snapshot.draft.period) == snapshot


def test_search_limit_is_reported_instead_of_claiming_all_reports_were_checked(monkeypatch):
    saved_source()
    saved_source(key="second")
    monkeypatch.setattr(recovery, "MAX_PROFILES", 1)
    result = recovery.find_reviewed("Contract A", "business_hours_workflow")
    assert result.truncated


def test_old_preview_action_does_not_publish_after_current_report_changes():
    saved_source()
    current = report(blocks=(ResolvedBlock("business_hours_workflow", "This month"),), key="current")
    app = start(current)
    button(app, "Find reviewed procedures in earlier reports").click().run()
    candidate = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    next(widget for widget in app.selectbox if widget.label == "Earlier report").set_value(candidate).run()
    button(app, "Save this procedure as the default").click()
    app.session_state["draft"] = replace(current, prepared_by="Another editor")
    app.run()
    assert not app.exception
    assert any("changed" in warning.value for warning in app.warning)
    assert workflows.load_standards("Contract A").revision == 0


def test_earlier_version_keeps_reviewed_picture_when_latest_removed_it():
    first, assets = saved_source()
    original = first.draft.blocks[0]
    removed = replace(original, source="Omit")
    latest = library.save_snapshot(replace(first.draft, blocks=(removed,)), expected_revision=1,
                                   assets=tuple(assets.items()))
    result = recovery.find_reviewed("Contract A", "business_hours_workflow")
    assert not result.skipped and not result.truncated
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.kind == "history" and candidate.revision == 1
    draft, block, recovered = recovery.load_candidate("Contract A", original.key, candidate)
    assert draft == first.draft and block == original and recovered == assets
    assert library.load_snapshot("Contract A", "site", first.draft.period) == latest
    published = recovery.save_candidate("Contract A", original.key, candidate,
                                        actor="Editor", expected_revision=0)
    assert published.workflows[0].block.asset_hashes == original.asset_hashes
    assert library.load_snapshot("Contract A", "site", first.draft.period) == latest


def test_identical_history_pictures_are_offered_once_and_limit_is_reported(monkeypatch):
    first, assets = saved_source()
    second = library.save_snapshot(replace(first.draft, prepared_by="Second editor"),
                                   expected_revision=1, assets=tuple(assets.items()))
    library.save_snapshot(replace(second.draft, prepared_by="Third editor"),
                          expected_revision=2, assets=tuple(assets.items()))
    result = recovery.find_reviewed("Contract A", "business_hours_workflow")
    assert len(result.candidates) == 1 and result.candidates[0].revision == 3
    monkeypatch.setattr(recovery, "MAX_HISTORY_VERSIONS", 1)
    limited = recovery.find_reviewed("Contract A", "business_hours_workflow")
    assert limited.truncated and len(limited.candidates) == 1


def test_historical_candidate_is_rechecked_before_publishing():
    first, assets = saved_source()
    omitted = replace(first.draft.blocks[0], source="Omit")
    library.save_snapshot(replace(first.draft, blocks=(omitted,)), expected_revision=1,
                          assets=tuple(assets.items()))
    candidate = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    history = library._profile_path("Contract A", "site", snapshots=True) / "history" / f"{first.draft.period.key}-00000001.json"
    record = library._read(history)
    record["draft"]["prepared_by"] = "Changed historical author"
    library._atomic_write(history, library._store_json_bytes(record))
    with pytest.raises(ValueError, match="changed or needs review"):
        recovery.save_candidate("Contract A", "business_hours_workflow", candidate,
                                actor="Editor", expected_revision=0)
    assert workflows.load_standards("Contract A").revision == 0


def test_damaged_duplicate_does_not_hide_a_healthy_profile_copy():
    first, _ = saved_source(key='a-damaged')
    second, assets = saved_source(key='z-healthy')
    reference = first.draft.blocks[0].asset_hashes[0]
    assert reference == second.draft.blocks[0].asset_hashes[0]
    path = library._profile_path('Contract A', 'a-damaged') / 'assets' / reference
    path.unlink()
    path.write_bytes(b'damaged synthetic image')
    result = recovery.find_reviewed('Contract A', 'business_hours_workflow')
    assert result.skipped >= 1 and len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.profile_key == 'z-healthy'
    _, block, recovered = recovery.load_candidate('Contract A', 'business_hours_workflow', candidate)
    assert recovered == assets
    saved = recovery.save_candidate('Contract A', block.key, candidate, actor='Editor', expected_revision=0)
    assert saved.workflows[0].block.asset_hashes == (reference,)
