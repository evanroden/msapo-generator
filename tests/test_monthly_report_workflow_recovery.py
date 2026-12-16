"""Earlier reviewed procedures can be recovered without changing their reports."""

from dataclasses import replace

import pytest

from app import monthly_report_library as library
from app import monthly_report_workflow_recovery as recovery
from app import monthly_report_workflow_standards as workflows
from app.monthly_report_model import ResolvedBlock, default_sections
from test_monthly_report_contract_workflows import image_block, report
from test_monthly_report_contract_workflow_ui import APP, button, start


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


def test_operator_can_preview_and_use_an_earlier_procedure_in_one_action():
    snapshot, assets = saved_source()
    notes = "Keep this report's note"
    contacts = ResolvedBlock("contact_matrix", "This month", text="Keep current contacts")
    current = report(blocks=(ResolvedBlock("business_hours_workflow", "This month", text=notes),
                             contacts), key="current")
    app = start(current)
    button(app, "Find reviewed procedures in earlier reports").click().run()
    assert not app.exception and workflows.load_standards("Contract A").revision == 0
    candidate = recovery.find_reviewed("Contract A", "business_hours_workflow").candidates[0]
    next(widget for widget in app.selectbox if widget.label == "Earlier report").set_value(candidate).run()
    assert not app.exception and not workflows.load_standards("Contract A").workflows
    button(app, "Use here and save as contract default").click().run()
    assert not app.exception
    assert workflows.load_standards("Contract A").workflows[0].block.asset_hashes == candidate.references
    result = app.session_state["draft"]
    assert result.blocks[0].asset_hashes == candidate.references
    assert result.blocks[0].text == notes and result.blocks[1] == contacts
    assert app.session_state["assets"] == assets and app.session_state["explicit"]
    assert any("added to this report" in message.value for message in app.success)
    assert library.load_snapshot("Contract A", "site", snapshot.draft.period) == snapshot
    before = workflows.load_standards("Contract A")
    app.run()
    assert app.session_state["draft"] == result and workflows.load_standards("Contract A") == before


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
    button(app, "Use here and save as contract default").click()
    app.session_state["draft"] = replace(current, prepared_by="Another editor")
    app.run()
    assert not app.exception
    assert any("changed" in warning.value for warning in app.warning)
    assert workflows.load_standards("Contract A").revision == 0


@pytest.mark.parametrize('changed', ('contract', 'period', 'incarnation', 'block'))
def test_pending_earlier_choice_is_retired_if_report_scope_or_content_changes(changed):
    saved_source()
    current = report(blocks=(ResolvedBlock('business_hours_workflow', 'This month'),), key='current')
    app = start(current)
    button(app, 'Find reviewed procedures in earlier reports').click().run()
    candidate = recovery.find_reviewed('Contract A', 'business_hours_workflow').candidates[0]
    next(widget for widget in app.selectbox if widget.label == 'Earlier report').set_value(candidate).run()
    button(app, 'Use here and save as contract default').click()
    if changed == 'contract':
        current = replace(current, profile=replace(current.profile, contract='Contract B'))
    elif changed == 'period':
        current = replace(current, period=replace(current.period, month=11))
    elif changed == 'incarnation':
        app.session_state['test_rich_text_epoch'] = 'new-editor'
    else:
        current = replace(current, blocks=(replace(current.blocks[0], text='Newer note'),))
    app.session_state['draft'] = current
    app.run()
    assert not app.exception and app.session_state['draft'] == current
    assert any('changed' in warning.value for warning in app.warning)
    assert workflows.load_standards('Contract A').revision == 0
    assert workflows.load_standards('Contract B').revision == 0
    app.run()
    assert workflows.load_standards('Contract A').revision == 0


def test_competing_default_after_save_does_not_apply_another_picture(monkeypatch):
    saved_source()
    current = report(blocks=(ResolvedBlock('business_hours_workflow', 'This month', text='Keep'),), key='current')
    app = start(current)
    button(app, 'Find reviewed procedures in earlier reports').click().run()
    candidate = recovery.find_reviewed('Contract A', 'business_hours_workflow').candidates[0]
    next(widget for widget in app.selectbox if widget.label == 'Earlier report').set_value(candidate).run()
    publish = recovery.save_candidate
    other, other_assets = image_block(color='red')

    def publish_and_compete(*args, **kwargs):
        state = publish(*args, **kwargs)
        other_draft = report(blocks=(other,), key='competing')
        workflows.save_standard(other_draft, other, other_assets, expected_revision=state.revision,
                                expected_fingerprint=other.fingerprint, confirmed=True)
        return state

    monkeypatch.setattr(recovery, 'save_candidate', publish_and_compete)
    button(app, 'Use here and save as contract default').click().run()
    assert not app.exception and app.session_state['draft'] == current
    assert not app.session_state['explicit'] and app.session_state['assets'] == {}
    assert workflows.load_standards('Contract A').workflows[0].block.asset_hashes == other.asset_hashes
    assert any('saved as a contract default, but could not be added' in warning.value for warning in app.warning)


@pytest.mark.parametrize('key', workflows.WORKFLOW_KEYS)
def test_recovered_picture_is_available_at_another_site_in_the_same_slot_only(key):
    reviewed, assets = image_block(key=key, color='red')
    snapshot, _ = saved_source(key='original', block=reviewed)
    other_key = next(part for part in workflows.WORKFLOW_KEYS if part != key)
    untouched = ResolvedBlock(other_key, 'This month')
    current = report(blocks=(ResolvedBlock(key, 'This month'), untouched), key='current')
    app = start(current, script=APP.replace('business_hours_workflow', key))
    button(app, 'Find reviewed procedures in earlier reports').click().run()
    candidate = recovery.find_reviewed('Contract A', key).candidates[0]
    next(widget for widget in app.selectbox if widget.label == 'Earlier report').set_value(candidate).run()
    button(app, 'Use here and save as contract default').click().run()
    assert not app.exception and app.session_state['draft'].blocks[0].asset_hashes == reviewed.asset_hashes
    assert app.session_state['draft'].blocks[1] == untouched
    assert app.session_state['assets'] == assets
    future = replace(report(blocks=(ResolvedBlock(key, 'This month'), untouched), key='another-site'),
                     sections=default_sections())
    recovered_assets = {}
    later = workflows.apply_defaults(future, recovered_assets)
    assert later.blocks[0].asset_hashes == reviewed.asset_hashes and later.blocks[1] == untouched
    assert recovered_assets == assets
    foreign = replace(future, profile=replace(future.profile, contract='Contract B'))
    assert workflows.apply_defaults(foreign, {}) == foreign
    assert library.load_snapshot('Contract A', 'original', snapshot.draft.period) == snapshot


def test_choosing_one_of_multiple_reviewed_pictures_uses_that_exact_picture():
    first, _ = saved_source(key='first')
    red, _ = image_block(color='red')
    saved_source(key='second', block=red)
    current = report(blocks=(ResolvedBlock('business_hours_workflow', 'This month'),), key='current')
    app = start(current)
    button(app, 'Find reviewed procedures in earlier reports').click().run()
    result = recovery.find_reviewed('Contract A', 'business_hours_workflow')
    assert len(result.candidates) == 2
    selected = next(candidate for candidate in result.candidates if candidate.references == red.asset_hashes)
    assert selected.references != first.draft.blocks[0].asset_hashes
    next(widget for widget in app.selectbox if widget.label == 'Earlier report').set_value(selected).run()
    assert len(app.get('imgs')) + len(app.get('image')) >= 1
    button(app, 'Use here and save as contract default').click().run()
    assert not app.exception and app.session_state['draft'].blocks[0].asset_hashes == red.asset_hashes
    assert workflows.load_standards('Contract A').workflows[0].block.asset_hashes == red.asset_hashes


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
