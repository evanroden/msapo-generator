"""Owner decision 2026-12-29: empty included Proposals says None.

Prior proposals are only an explicit editor carry-over option; they never
become current-month content automatically. Refs #1639.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_docx import _builtin_semantic_sections, assemble_docx
from app.monthly_report_followups import carry_over_proposals, followup_record
from app.monthly_report_model import (
    ReportFollowUp, ReportPeriod, synthetic_draft, synthetic_profiles,
)
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_section_preview_ui import _preview_order
from app.monthly_report_setup import start_report_month
from app.monthly_report_start_proposals import carry_starting_proposals
from test_monthly_report_native_table_context import scenario
from test_monthly_report_start_proposals import _candidate, _source


def _empty_report(*, follow_ups=(), included=True):
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 10))
    sections = tuple(
        replace(section, included=included,
                blocks=tuple(replace(spec, required=False) for spec in section.blocks))
        if section.key == "proposals" else section
        for section in draft.sections)
    blocks = tuple(
        replace(block, text="", rows=(), extra_tables=(), asset_hashes=(),
                asset_captions=(), asset_instances=(), asset_provenance=())
        if block.key == "demo_proposals" else block
        for block in draft.blocks)
    return replace(draft, sections=sections, blocks=blocks, follow_ups=follow_ups)


def _candidate_item(**changes):
    item = ReportFollowUp(
        "prior-proposal", "proposal", "Synthetic prior proposal", "2026-09",
        status="pending", included=False, carryover_candidate=True)
    return replace(item, **changes)


def _paragraphs(data):
    return [paragraph.text for paragraph in Document(BytesIO(data)).paragraphs]


def test_included_empty_proposals_prints_none_and_candidate_stays_out():
    draft = _empty_report(follow_ups=(_candidate_item(),))
    assert "proposals" in [section.key for section in _builtin_semantic_sections(draft)]
    paragraphs = _paragraphs(assemble_docx(
        draft, acknowledged_fingerprint=draft.fingerprint))
    assert "10. Pending & Declined Proposals" in paragraphs
    assert "None" in paragraphs
    assert not any("Synthetic prior proposal" in value for value in paragraphs)
    checks = preflight(draft)
    assert not [check for check in checks
                if check.code == "follow_up" and check.blocking]
    assert not [check for check in checks
                if check.code == "empty" and "Proposals" in check.message]


def test_omitted_proposals_section_does_not_print_none_heading():
    draft = _empty_report(follow_ups=(_candidate_item(),), included=False)
    assert "proposals" not in [
        section.key for section in _builtin_semantic_sections(draft)]
    paragraphs = _paragraphs(assemble_docx(
        draft, acknowledged_fingerprint=draft.fingerprint))
    assert "10. Pending & Declined Proposals" not in paragraphs


def test_empty_proposals_preview_is_a_none_page():
    draft = _empty_report(follow_ups=(_candidate_item(),))
    assert "proposals" in _preview_order(draft)
    paragraphs = _paragraphs(section_preview_docx(draft, "proposals"))
    assert "10. Pending & Declined Proposals" in paragraphs
    assert "None" in paragraphs
    assert not any("Synthetic prior proposal" in value for value in paragraphs)


def test_native_empty_proposals_replaces_old_source_content_with_none(tmp_path):
    path, draft = scenario(tmp_path)
    proposals, training = draft.blocks
    draft = replace(
        draft,
        blocks=(replace(proposals, text="", rows=(), extra_tables=()), training),
        follow_ups=(_candidate_item(),))
    for section_key in (None, "proposals"):
        paragraphs = _paragraphs(build_native_docx(
            draft, path, section_key=section_key))
        assert "None" in paragraphs
        assert not any("Synthetic rejected item" in value for value in paragraphs)
        assert not any("Synthetic pending item" in value for value in paragraphs)
        assert not any("Synthetic prior proposal" in value for value in paragraphs)


def test_previous_month_proposals_wait_for_explicit_carry_over():
    prior = _empty_report()
    prior = replace(
        prior, period=ReportPeriod(2026, 9),
        blocks=tuple(
            replace(block, asset_hashes=("synthetic-proposal.png",),
                    asset_captions=("Synthetic proposal picture",))
            if block.key == "demo_proposals" else block
            for block in prior.blocks),
        follow_ups=(
            ReportFollowUp("kept", "proposal", "Synthetic kept proposal",
                           "2026-09", status="pending"),
            ReportFollowUp("gone", "proposal", "Synthetic omitted proposal",
                           "2026-09", status="pending", included=False),
        ))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    kept, gone = current.follow_ups
    assert not kept.included and kept.carryover_candidate
    assert not gone.included and not gone.carryover_candidate
    block = next(block for block in current.blocks if block.key == "demo_proposals")
    assert block.source == "Omit" and block.asset_hashes == ("synthetic-proposal.png",)
    paragraphs = _paragraphs(assemble_docx(
        current, acknowledged_fingerprint=current.fingerprint))
    assert "None" in paragraphs
    assert not any("Synthetic kept proposal" in value for value in paragraphs)
    assert not [check for check in preflight(current)
                if check.code == "follow_up" and check.blocking]

    carried = carry_over_proposals(current)
    kept, gone = carried.follow_ups
    assert kept.included and not kept.carryover_candidate
    assert not gone.included and not gone.carryover_candidate
    block = next(block for block in carried.blocks if block.key == "demo_proposals")
    assert block.source != "Omit" and block.asset_hashes == ("synthetic-proposal.png",)
    assert any(check.code == "follow_up" and check.blocking
               for check in preflight(carried))


def test_uploaded_reference_proposals_wait_for_explicit_carry_over(tmp_path):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(
        tmp_path, profile,
        headings=("Facility", "Quote ID", "Scope", "Status"),
        rows=[(title, "Q-1", "Replace seal", "Pending"),
              (title, "", "Repair damper", "Unknown")])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(
        draft, inspection, analysis, plans.values(), filename=path.name)
    assert len(result.follow_ups) == 2
    assert all(not item.included and item.carryover_candidate
               for item in result.follow_ups)
    assert [item.status for item in result.follow_ups] == ["pending", "not_confirmed"]
    assert not [check for check in preflight(result)
                if check.code == "follow_up" and check.blocking]

    edited = replace(result, follow_ups=(
        replace(result.follow_ups[0], text=result.follow_ups[0].text + "; note"),
        replace(result.follow_ups[1], included=False, carryover_candidate=False),
    ))
    assert carry_starting_proposals(
        edited, inspection, analysis, plans.values(), filename=path.name) == edited


def test_candidate_marker_persists_without_changing_historical_records(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    ordinary = replace(_candidate_item(), included=True, carryover_candidate=False)
    assert "carryover_candidate" not in followup_record(ordinary)
    assert followup_record(_candidate_item())["carryover_candidate"] is True
    draft = _empty_report(follow_ups=(_candidate_item(),))
    library.save_snapshot(draft, expected_revision=0)
    loaded = library.load_snapshot(
        draft.profile.contract, draft.profile.key, draft.period)
    assert loaded is not None and loaded.draft.follow_ups == draft.follow_ups


EDITOR = """
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _render_ordered_section
from app.monthly_report_ui import _field
current = st.session_state['report']
section = next(section for section in current.sections if section.key == 'proposals')
current, blocks = _render_ordered_section(
    current, section, {block.key: block for block in current.blocks},
    {spec.key: spec for spec in section.blocks},
    SimpleNamespace(profile=current.profile), 'scoped', {}, _field)
st.session_state['report'] = replace(current, blocks=tuple(blocks.values()))
"""


def test_editor_shows_none_and_explicit_carry_over_button():
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = _empty_report(follow_ups=(_candidate_item(),))
    app.run()
    assert not app.exception
    visible = [item.value for item in (*app.markdown, *app.caption, *app.info)]
    assert any(value.strip() == "None" for value in visible)
    assert not any("Synthetic prior proposal" in value for value in visible)
    assert not any("Synthetic prior proposal" in item.value
                   for item in app.text_input)
    button = next(item for item in app.button
                  if item.label == "Carry over proposals from the previous report")
    button.click().run()
    app.run()
    assert not app.exception
    item, = app.session_state["report"].follow_ups
    assert item.included and not item.carryover_candidate
    assert not any(item.label == "Carry over proposals from the previous report"
                   for item in app.button)
    assert any(check.code == "follow_up" and check.blocking
               for check in preflight(app.session_state["report"]))


def test_editor_shows_none_without_candidates():
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = _empty_report()
    app.run()
    assert not app.exception
    visible = [item.value for item in (*app.markdown, *app.caption, *app.info)]
    assert any(value.strip() == "None" for value in visible)
    assert not any("Carry over proposals" in item.label for item in app.button)


def test_prior_report_specific_inclusion_offers_carry_over_despite_profile_default():
    # Profile excludes Proposals by default, but the saved report explicitly
    # included it: its proposals appeared, so they stay carry-over candidates.
    prior = _empty_report()
    prior = replace(
        prior, period=ReportPeriod(2026, 9),
        profile=replace(prior.profile, excluded_sections=("proposals",)),
        blocks=tuple(
            replace(block, asset_hashes=("synthetic-proposal.png",),
                    asset_captions=("Synthetic proposal picture",))
            if block.key == "demo_proposals" else block
            for block in prior.blocks),
        follow_ups=(
            ReportFollowUp("kept", "proposal", "Synthetic kept proposal",
                           "2026-09", status="pending"),
        ))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    item, = current.follow_ups
    assert not item.included and item.carryover_candidate
    block = next(block for block in current.blocks if block.key == "demo_proposals")
    assert block.source == "Omit" and block.asset_hashes == ("synthetic-proposal.png",)


def test_editor_keeps_current_entry_available_while_pictures_await_carry_over():
    prior = _empty_report()
    prior = replace(
        prior, period=ReportPeriod(2026, 9),
        blocks=tuple(
            replace(block, asset_hashes=("synthetic-proposal.png",),
                    asset_captions=("Synthetic proposal picture",))
            if block.key == "demo_proposals" else block
            for block in prior.blocks),
        follow_ups=(_candidate_item(included=True, carryover_candidate=False),))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = current
    app.run()
    assert not app.exception
    assert any(item.label == "Carry over proposals from the previous report"
               for item in app.button)
    # Current-month entry stays available beside the pending choice.
    entry = next(item for item in app.text_area
                 if item.label == "Demo proposals")
    entry.set_value("Synthetic current proposal").run()
    app.run()
    assert not app.exception
    report = app.session_state["report"]
    block = next(block for block in report.blocks if block.key == "demo_proposals")
    assert block.text == "Synthetic current proposal"
    assert block.source != "Omit"
    # Prior pictures still wait for the explicit carry-over choice.
    assert block.asset_hashes == ("synthetic-proposal.png",)
    from app.monthly_report_followups import (
        PROPOSAL_CARRYOVER_BLOCK_REFERENCE, proposal_carryover_available,
    )
    assert PROPOSAL_CARRYOVER_BLOCK_REFERENCE in block.references
    assert proposal_carryover_available(report)
    paragraphs = _paragraphs(assemble_docx(
        report, acknowledged_fingerprint=report.fingerprint))
    assert "Synthetic current proposal" in paragraphs
    assert "None" not in paragraphs
    assert not any("Synthetic prior proposal" in value for value in paragraphs)


def test_editor_shows_add_proposal_while_pictures_await_carry_over():
    from app.monthly_report_model import ResolvedBlock, default_sections
    builtin = next(section for section in default_sections()
                   if section.key == "proposals")
    current = _empty_report(follow_ups=(_candidate_item(),))
    current = replace(
        current,
        sections=tuple(builtin if section.key == "proposals" else section
                       for section in current.sections),
        blocks=tuple(
            ResolvedBlock(
                "proposals", "Omit", asset_hashes=("synthetic-proposal.png",),
                asset_captions=("Synthetic proposal picture",),
                references=("proposal-carryover-candidate",))
            if block.key == "demo_proposals" else block
            for block in current.blocks))
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = current
    app.run()
    assert not app.exception
    labels = [item.label for item in app.button]
    assert "Carry over proposals from the previous report" in labels
    assert "Add proposal" in labels


def test_clear_prior_months_preserves_current_proposals_beside_pending_pictures():
    from app.monthly_report_clear_section import clear_section
    draft = _empty_report(follow_ups=(_candidate_item(),))
    blocks = {block.key: block for block in draft.blocks}
    blocks["demo_proposals"] = replace(
        blocks["demo_proposals"], source="This month",
        text="Synthetic current proposal",
        asset_hashes=("synthetic-proposal.png",),
        asset_captions=("Synthetic proposal picture",),
        references=("proposal-carryover-candidate",))
    _draft, cleared = clear_section(draft, blocks, "proposals", "prior")
    block = cleared["demo_proposals"]
    # Only the pending prior pictures go; current entry stays included.
    assert block.text == "Synthetic current proposal"
    assert block.source != "Omit"
    assert block.asset_hashes == ()
    assert "proposal-carryover-candidate" not in block.references


def test_editor_confirms_changed_proposal_rows_while_pictures_await_carry_over():
    from app.monthly_report_model import ResolvedBlock, default_sections
    from app.monthly_report_structured_uploads import _proposal_row_review_ref
    builtin = next(section for section in default_sections()
                   if section.key == "proposals")
    row = ("P-1", "Synthetic changed proposal")
    current = _empty_report(follow_ups=(_candidate_item(),))
    current = replace(
        current,
        sections=tuple(builtin if section.key == "proposals" else section
                       for section in current.sections),
        blocks=tuple(
            ResolvedBlock(
                "proposals", "This month", rows=(row,),
                asset_hashes=("synthetic-proposal.png",),
                asset_captions=("Synthetic proposal picture",),
                references=("proposal-carryover-candidate",
                            _proposal_row_review_ref("P-1", row)))
            if block.key == "demo_proposals" else block
            for block in current.blocks))
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = current
    app.run()
    assert not app.exception
    confirm = next(item for item in app.button
                   if item.label == "Confirm proposal P-1 decision")
    confirm.click().run()
    app.run()
    assert not app.exception
    block = next(block for block in app.session_state["report"].blocks
                 if block.key == "proposals")
    assert not any(ref.startswith("proposal-row-review:")
                   for ref in block.references)
    # Pending pictures still wait for the explicit carry-over choice.
    assert "proposal-carryover-candidate" in block.references
    assert block.asset_hashes == ("synthetic-proposal.png",)


def _pending_block(**changes):
    from app.monthly_report_model import ResolvedBlock
    values = dict(
        source="This month", text="Synthetic current proposal",
        asset_hashes=("pending.png",), asset_captions=("Pending",),
        references=("proposal-carryover-candidate",))
    values.update(changes)
    return ResolvedBlock("demo_proposals", **values)


def test_estimate_bytes_ignores_pending_proposal_pictures():
    from app.monthly_report_docx import estimate_bytes
    draft = _empty_report()
    draft = replace(draft, blocks=tuple(
        _pending_block() if block.key == "demo_proposals" else block
        for block in draft.blocks))
    def loader(ref):
        raise AssertionError(f"pending picture loaded: {ref}")
    assert estimate_bytes(draft, loader) > 0


def test_current_picture_beside_pending_survives_merge_and_render_filter():
    from app.monthly_report_followups import (
        merge_pending_proposal_pictures, without_pending_proposal_pictures,
    )
    pending = _pending_block(source="Omit", text="")
    edited = replace(pending, source="This month", text="",
                     asset_hashes=("current.png",),
                     asset_captions=("Current",), references=())
    merged = merge_pending_proposal_pictures(pending, edited)
    assert merged.source == "This month"
    assert merged.asset_hashes == ("pending.png", "current.png")
    draft = replace(_empty_report(), blocks=tuple(
        merged if block.key == "demo_proposals" else block
        for block in _empty_report().blocks))
    filtered = without_pending_proposal_pictures(draft)
    block = next(b for b in filtered.blocks if b.key == "demo_proposals")
    assert block.asset_hashes == ("current.png",)
    assert block.asset_captions == ("Current",)


def test_correction_page_ignores_hidden_carryover_candidates(monkeypatch):
    import streamlit as st
    from app.monthly_report_followup_navigation import (
        consume_after_capture, followup_target,
    )
    from app.monthly_report_issues import _action_scope
    candidates = tuple(_candidate_item(key=f"candidate-{n}")
                       for n in range(25))
    ordinary = tuple(
        _candidate_item(key=f"ordinary-{n}", included=False,
                        carryover_candidate=False,
                        reviewed_fingerprint="")
        for n in range(30))
    target_item = replace(ordinary[0], included=True)
    draft = _empty_report(follow_ups=(*candidates, target_item, *ordinary[1:]))
    # Target must have a correction problem to resolve.
    from app.monthly_report_followups import problem_details
    reasons = problem_details(target_item, draft)
    assert reasons
    target = followup_target(draft, target_item, reasons[0].reason)
    state = {}
    monkeypatch.setattr(st, "session_state", state)
    state["p_followup_navigation_pending"] = {
        "target": target, "scope": _action_scope(draft, "p"),
        "nonce": "synthetic"}
    consume_after_capture(draft, "p", "proposal")
    assert state["p_carried_proposal_page"] == 1


def test_pending_picture_filtering_is_idempotent():
    from app.monthly_report_followups import (
        pending_proposal_picture_count, without_pending_proposal_pictures,
    )
    block = _pending_block(
        asset_hashes=("pending.png", "current.png"),
        asset_captions=("Pending", "Current"),
        references=("proposal-carryover-candidate",
                    "proposal-carryover-pending:1"))
    draft = replace(_empty_report(), blocks=tuple(
        block if item.key == "demo_proposals" else item
        for item in _empty_report().blocks))
    once = without_pending_proposal_pictures(draft)
    twice = without_pending_proposal_pictures(once)
    filtered = next(b for b in twice.blocks if b.key == "demo_proposals")
    # Native generation filters twice; the current picture must survive both.
    assert filtered.asset_hashes == ("current.png",)
    assert filtered.asset_captions == ("Current",)
    assert pending_proposal_picture_count(filtered) == 0
    assert "proposal-carryover-candidate" not in filtered.references


def test_new_month_pending_count_covers_all_retained_pictures():
    from app.monthly_report_followups import pending_proposal_picture_count
    prior = _empty_report()
    prior = replace(prior, blocks=tuple(
        replace(block, source="This month",
                text="Synthetic October proposal",
                asset_hashes=("september.png", "october.png"),
                asset_captions=("September", "October"),
                references=("proposal-carryover-candidate",
                            "proposal-carryover-pending:1"))
        if block.key == "demo_proposals" else block
        for block in prior.blocks))
    current = start_report_month(prior, ReportPeriod(2026, 11))
    block = next(b for b in current.blocks if b.key == "demo_proposals")
    # Both retained pictures are prior-month now; neither is current content.
    assert block.asset_hashes == ("september.png", "october.png")
    assert block.source == "Omit"
    assert pending_proposal_picture_count(block) == 2


def test_removing_pending_picture_updates_pending_count():
    from app.monthly_report_followups import (
        pending_proposal_picture_count, without_pending_proposal_pictures,
    )
    from app.monthly_report_saved_pictures_ui import remove_saved_picture
    block = _pending_block(
        asset_hashes=("pending.png", "current.png"),
        asset_captions=("Pending", "Current"),
        references=("proposal-carryover-candidate",
                    "proposal-carryover-pending:1"))
    updated = remove_saved_picture(block, 0)
    assert updated.asset_hashes == ("current.png",)
    # The current picture must not inherit the pending marker.
    assert pending_proposal_picture_count(updated) == 0
    draft = replace(_empty_report(), blocks=tuple(
        updated if item.key == "demo_proposals" else item
        for item in _empty_report().blocks))
    filtered = next(b for b in without_pending_proposal_pictures(draft).blocks
                    if b.key == "demo_proposals")
    assert filtered.asset_hashes == ("current.png",)


def test_correction_target_binds_to_original_block_beside_pending():
    from app.monthly_report_correction_targets import resolve_target
    block = _pending_block(
        asset_hashes=("pending.png", "current.png"),
        asset_captions=("Pending", "Repair cost $500"),
        references=("proposal-carryover-candidate",
                    "proposal-carryover-pending:1"))
    draft = replace(_empty_report(), blocks=tuple(
        block if item.key == "demo_proposals" else item
        for item in _empty_report().blocks))
    targets = [target for check in preflight(draft)
               for target in check.targets if target.block_key]
    assert targets
    resolved = [resolve_target(draft, target) for target in targets]
    # Current-content warnings keep working correction links against the
    # original (unfiltered) draft the Review UI holds.
    assert any(item is not None and item[1] == 1 for item in resolved)


def test_merge_pads_pending_caption_slots_before_current_captions():
    from app.monthly_report_followups import (
        merge_pending_proposal_pictures, without_pending_proposal_pictures,
    )
    pending = _pending_block(source="Omit", text="", asset_captions=())
    edited = replace(pending, source="This month", text="",
                     asset_hashes=("current.png",),
                     asset_captions=("Current proposal caption",),
                     references=())
    merged = merge_pending_proposal_pictures(pending, edited)
    assert merged.asset_hashes == ("pending.png", "current.png")
    assert merged.asset_captions == ("", "Current proposal caption")
    draft = replace(_empty_report(), blocks=tuple(
        merged if item.key == "demo_proposals" else item
        for item in _empty_report().blocks))
    filtered = next(b for b in without_pending_proposal_pictures(draft).blocks
                    if b.key == "demo_proposals")
    assert filtered.asset_captions == ("Current proposal caption",)


def test_merge_provenance_by_hash_for_duplicate_pending_pictures():
    from app.monthly_report_followups import merge_pending_proposal_pictures
    pending = _pending_block(
        source="Omit", text="",
        asset_hashes=("same.png", "same.png"),
        asset_captions=("One", "Two"),
        asset_provenance=(("same.png", ("prior-source",)),),
        references=("proposal-carryover-candidate",
                    "proposal-carryover-pending:2"))
    edited = replace(
        pending, source="This month", asset_hashes=("current.png",),
        asset_captions=("Current",),
        asset_provenance=(("current.png", ("current-source",)),),
        references=())
    merged = merge_pending_proposal_pictures(pending, edited)
    # Provenance is one hash-to-context entry, not one entry per picture:
    # padding it positionally would append a bare "" and break dict().
    assert merged.asset_provenance == (
        ("same.png", ("prior-source",)),
        ("current.png", ("current-source",)))
    assert dict(merged.asset_provenance)["same.png"] == ("prior-source",)
    # A current picture with the pending bytes merges contexts by hash.
    edited_same = replace(
        edited, asset_hashes=("same.png",),
        asset_provenance=(("same.png", ("current-source",)),))
    merged_same = merge_pending_proposal_pictures(pending, edited_same)
    assert merged_same.asset_provenance == (
        ("same.png", ("prior-source", "current-source")),)


def test_omitted_proposals_section_rollover_clears_pending_markers():
    from app.monthly_report_followups import (
        carry_over_proposals, proposal_carryover_available,
    )
    prior = _empty_report(included=False)
    prior = replace(
        prior, period=ReportPeriod(2026, 9),
        blocks=tuple(
            replace(block, source="Omit",
                    asset_hashes=("pending.png",),
                    asset_captions=("Pending",),
                    references=("proposal-carryover-candidate",
                                "proposal-carryover-pending:1"))
            if block.key == "demo_proposals" else block
            for block in prior.blocks))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    block = next(b for b in current.blocks if b.key == "demo_proposals")
    # Pictures stay as ordinary omitted content; the deliberate section
    # omission retires the carry-over offer instead of reviving it later.
    assert block.asset_hashes == ("pending.png",)
    assert block.source == "Omit"
    assert "proposal-carryover-candidate" not in block.references
    assert not any(ref.startswith("proposal-carryover-pending:")
                   for ref in block.references)
    assert not proposal_carryover_available(current)
    carried = carry_over_proposals(current)
    carried_block = next(
        b for b in carried.blocks if b.key == "demo_proposals")
    assert carried_block.source == "Omit"


def test_filtered_provenance_rebuilt_from_retained_occurrences():
    from app.monthly_report_asset_instances import valid_instances
    from app.monthly_report_asset_review import asset_context
    from app.monthly_report_followups import without_pending_proposal_pictures
    from app.monthly_report_model import AssetInstance
    block = _pending_block(
        asset_hashes=("same.png", "same.png"),
        asset_captions=("Pending", "Current"),
        asset_instances=(
            AssetInstance("pending-occ", "same.png", ("prior-page",)),
            AssetInstance("current-occ", "same.png", ("current-page",))),
        asset_provenance=(("same.png", ("current-page", "prior-page")),),
        references=("proposal-carryover-candidate",
                    "proposal-carryover-pending:1",
                    "prior-page", "current-page"))
    draft = replace(_empty_report(), blocks=tuple(
        block if item.key == "demo_proposals" else item
        for item in _empty_report().blocks))
    filtered = next(b for b in without_pending_proposal_pictures(draft).blocks
                    if b.key == "demo_proposals")
    # Equal bytes, different origins: the retained current picture must not
    # inherit the pending picture's source requirements.
    assert filtered.asset_provenance == (("same.png", ("current-page",)),)
    assert valid_instances(filtered)
    assert asset_context(filtered, 0) == ("current-page",)


def test_preflight_paragraph_targets_beside_pending_pictures():
    from app.monthly_report_ai_correction_targets import ParagraphTarget
    from app.monthly_report_model import DraftParagraph
    block = _pending_block(
        asset_hashes=("pending.png", "current.png"),
        asset_captions=("Pending", "Current"),
        ai_written=True,
        ai_paragraphs=(DraftParagraph(
            "Synthetic AI proposal paragraph.", (), (), ()),),
        references=("proposal-carryover-candidate",
                    "proposal-carryover-pending:1"))
    draft = replace(_empty_report(), blocks=tuple(
        block if item.key == "demo_proposals" else item
        for item in _empty_report().blocks))
    # Paragraph targets have no picture occurrence; the rebinder must pass
    # them through instead of raising AttributeError.
    checks = preflight(draft)
    targets = [target for check in checks for target in check.targets
               if isinstance(target, ParagraphTarget)]
    assert targets
