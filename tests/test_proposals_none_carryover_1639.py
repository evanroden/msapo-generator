"""Owner decision 2026-12-29: empty included Proposals says None.

Prior proposals are only an explicit editor carry-over option; they never
become current-month content automatically. Refs #1639.
"""
from dataclasses import replace
from io import BytesIO

import pytest
from docx import Document
from PIL import Image
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_ai_correction_targets import resolve_paragraph
from app.monthly_report_asset_review import approve_asset, asset_context, pending_asset_indexes
from app.monthly_report_checks import preflight
from app.monthly_report_clear_section import clear_section
from app.monthly_report_conflict_merge import merge_drafts
from app.monthly_report_correction_targets import resolve_target
from app.monthly_report_docx import _builtin_semantic_sections, assemble_docx, estimate_bytes
from app.monthly_report_followups import (
    carry_over_proposals, followup_record, previous_pictures_key, proposal_carryover_available,
)
from app.monthly_report_model import (
    DraftParagraph, ReportFollowUp, ReportPeriod, ReportSource, ReportTable, ResolvedBlock, default_sections,
    synthetic_draft, synthetic_profiles,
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


WAITING = previous_pictures_key("demo_proposals")


def _with_block(draft, key="demo_proposals", **changes):
    """The report with one block changed, or added when it has none."""
    blocks = {block.key: block for block in draft.blocks}
    blocks[key] = replace(blocks.get(key) or ResolvedBlock(key, "Omit"), **changes)
    return replace(draft, blocks=tuple(blocks.values()))


def _block(draft, key="demo_proposals"):
    return next((block for block in draft.blocks if block.key == key), None)


def _picture(colour):
    output = BytesIO()
    Image.new("RGB", (320, 180), colour).save(output, "PNG")
    return output.getvalue()


PICTURES = {library.asset_reference(raw, "png"): raw for raw in map(_picture, ("teal", "navy", "olive"))}
OLDER, CURRENT, THIRD = PICTURES


def _printed_pictures(draft):
    """The pictures of the Word report, in their order there."""
    draft = replace(draft, blocks=tuple(
        approve_asset(block, 0) if block.key == "demo_proposals" and block.asset_hashes else block
        for block in draft.blocks))
    document = Document(BytesIO(assemble_docx(
        draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=PICTURES.__getitem__)))
    related = [document.part.related_parts[shape._inline.graphic.graphicData.pic.blipFill.blip.embed].blob
               for shape in document.inline_shapes]
    return [reference for raw in related for reference, own in PICTURES.items() if own == raw]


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
    prior = replace(
        _with_block(_empty_report(), text="Synthetic September text", source="This month",
                    asset_hashes=("synthetic-proposal.png",), asset_captions=("Synthetic proposal picture",)),
        period=ReportPeriod(2026, 9),
        follow_ups=(
            ReportFollowUp("kept", "proposal", "Synthetic kept proposal",
                           "2026-09", status="pending"),
            ReportFollowUp("gone", "proposal", "Synthetic omitted proposal",
                           "2026-09", status="pending", included=False),
        ))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    kept, gone, text = current.follow_ups
    assert not kept.included and kept.carryover_candidate
    assert not gone.included and not gone.carryover_candidate
    # Last month's free text becomes an item of its own, which waits as well.
    assert text.text == "Synthetic September text" and text.carryover_candidate and not text.included
    assert _block(current).asset_hashes == () and _block(current).text == ""
    assert _block(current, WAITING).asset_hashes == ("synthetic-proposal.png",)
    assert proposal_carryover_available(current)
    paragraphs = _paragraphs(assemble_docx(
        current, acknowledged_fingerprint=current.fingerprint))
    assert "None" in paragraphs
    assert not any(item.text in value for item in current.follow_ups for value in paragraphs)
    assert not [check for check in preflight(current)
                if check.code == "follow_up" and check.blocking]

    carried = carry_over_proposals(current)
    kept, gone, text = carried.follow_ups
    assert all(item.included and not item.carryover_candidate for item in (kept, text))
    assert not gone.included and not gone.carryover_candidate
    block = _block(carried)
    assert block.source != "Omit" and block.asset_hashes == ("synthetic-proposal.png",)
    assert block.asset_captions == ("Synthetic proposal picture",)
    assert not _block(carried, WAITING).asset_hashes and not proposal_carryover_available(carried)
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
from app.monthly_report_guided import _refresh_period_editors_after_commit, _render_ordered_section
from app.monthly_report_ui import _field
current = st.session_state['report']
section = next(section for section in current.sections if section.key == 'proposals')
current, blocks = _render_ordered_section(
    current, section, {block.key: block for block in current.blocks},
    {spec.key: spec for spec in section.blocks},
    SimpleNamespace(profile=current.profile), 'scoped', {}, _field)
st.session_state['report'] = replace(current, blocks=tuple(blocks.values()))
_refresh_period_editors_after_commit('scoped')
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
    prior = _with_block(_empty_report(), source="This month", asset_hashes=("synthetic-proposal.png",),
                        asset_captions=("Synthetic proposal picture",))
    prior = replace(
        prior, period=ReportPeriod(2026, 9),
        profile=replace(prior.profile, excluded_sections=("proposals",)),
        follow_ups=(
            ReportFollowUp("kept", "proposal", "Synthetic kept proposal",
                           "2026-09", status="pending"),
        ))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    item, = current.follow_ups
    assert not item.included and item.carryover_candidate
    assert _block(current, WAITING).asset_hashes == ("synthetic-proposal.png",)
    assert proposal_carryover_available(current)


def test_editor_keeps_current_entry_available_while_pictures_await_carry_over():
    prior = replace(
        _with_block(_empty_report(), source="This month", asset_hashes=(OLDER,),
                    asset_captions=("Synthetic proposal picture",)),
        period=ReportPeriod(2026, 9),
        follow_ups=(_candidate_item(included=True, carryover_candidate=False),))
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = start_report_month(prior, ReportPeriod(2026, 10))
    app.run()
    assert not app.exception
    assert "None" in [item.value for item in app.markdown]
    assert any(item.label == "Carry over proposals from the previous report"
               for item in app.button)
    # Current-month entry stays available beside the pending choice.
    entry = next(item for item in app.text_area
                 if item.label == "Demo proposals")
    entry.set_value("Synthetic current proposal").run()
    assert not app.exception
    # The note belongs to what the page holds now, not to the run before it.
    assert "None" not in [item.value for item in app.markdown]
    report = app.session_state["report"]
    assert _block(report).text == "Synthetic current proposal" and _block(report).source != "Omit"
    # Prior pictures still wait for the explicit carry-over choice.
    assert _block(report).asset_hashes == () and _block(report, WAITING).asset_hashes == (OLDER,)
    paragraphs = _paragraphs(assemble_docx(
        report, acknowledged_fingerprint=report.fingerprint))
    assert "Synthetic current proposal" in paragraphs
    assert "None" not in paragraphs
    assert not any("Synthetic prior proposal" in value for value in paragraphs)
    # One press adds them to what was typed meanwhile.
    next(item for item in app.button
         if item.label == "Carry over proposals from the previous report").click().run()
    app.run()
    assert not app.exception
    report = app.session_state["report"]
    assert _block(report).text == "Synthetic current proposal" and _block(report).asset_hashes == (OLDER,)
    assert not _block(report, WAITING).asset_hashes
    assert not any(item.label == "Carry over proposals from the previous report" for item in app.button)


def _register_report(**changes):
    """An ENFRA design: the Proposals section is a table with cards, and older pictures wait."""
    draft = _empty_report(follow_ups=(_candidate_item(),))
    section = next(section for section in default_sections() if section.key == "proposals")
    draft = replace(
        draft,
        sections=tuple(section if item.key == "proposals" else item for item in draft.sections),
        blocks=tuple(block for block in draft.blocks if block.key != "demo_proposals"))
    draft = _with_block(draft, "proposals", **{"source": "This month", **changes})
    return _with_block(draft, previous_pictures_key("proposals"), asset_hashes=(OLDER,),
                       asset_captions=("Synthetic proposal picture",))


def test_editor_shows_add_proposal_while_pictures_await_carry_over():
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = _register_report()
    app.run()
    assert not app.exception
    labels = [item.label for item in app.button]
    assert "Carry over proposals from the previous report" in labels
    assert "Add proposal" in labels


ROW = ("Synthetic site", "Synthetic vendor", "Synthetic scope", "Pending")


@pytest.mark.parametrize("before, open_row, typed, expected", (
    ({"rows": (ROW,)}, "Edit proposal", ("Scope", "Changed scope"),
     {"rows": ((*ROW[:2], "Changed scope", "Pending"),)}),
    ({}, "Add proposal", ("Vendor", "New vendor"), {"rows": (("", "New vendor", "", ""),)}),
    ({"extra_tables": (ReportTable(("Vendor", "Scope"), (ROW[1:3],), "docx:1"),)}, "Edit proposal",
     ("Scope", "Changed scope"),
     {"extra_tables": (ReportTable(("Vendor", "Scope"), (("Synthetic vendor", "Changed scope"),), "docx:1"),)}),
    ({"text": "Synthetic note"}, None, ("Notes included in this section", "Changed note"), {"text": "Changed note"}),
), ids=("a row", "a new row", "an imported row", "the notes"))
@pytest.mark.parametrize("source", ((), ("docx:" + "a" * 64 + ":p7",)), ids=("plain picture", "picture of a report"))
def test_carrying_over_keeps_what_was_typed_when_the_button_was_pressed(before, open_row, typed, expected, source):
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = _with_block(
        _register_report(**before), previous_pictures_key("proposals"), references=source)
    app.run()
    if open_row:
        next(item for item in app.button if item.label == open_row).click().run()
    # Pressed straight from the field: the browser delivers both at once.
    next(item for item in (*app.text_input, *app.text_area) if item.label == typed[0]).set_value(typed[1])
    next(item for item in app.button
         if item.label == "Carry over proposals from the previous report").click().run()
    assert not app.exception
    report = app.session_state["report"]
    block = _block(report, "proposals")
    assert {name: getattr(block, name) for name in expected} == expected
    assert block.asset_hashes == (OLDER,) and not proposal_carryover_available(report)
    assert report.follow_ups[0].included
    # The page shows the same afterwards, also without another press.
    app.run()
    assert not app.exception
    assert app.session_state["report"] == report


def test_editor_confirms_changed_proposal_rows_while_pictures_await_carry_over():
    from app.monthly_report_structured_uploads import _proposal_row_review_ref
    row = ("P-1", "Synthetic changed proposal")
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = _register_report(
        rows=(row,), references=(_proposal_row_review_ref("P-1", row),))
    app.run()
    assert not app.exception
    confirm = next(item for item in app.button
                   if item.label == "Confirm proposal P-1 decision")
    confirm.click().run()
    app.run()
    assert not app.exception
    report = app.session_state["report"]
    assert not any(ref.startswith("proposal-row-review:")
                   for ref in _block(report, "proposals").references)
    # Pending pictures still wait for the explicit carry-over choice.
    assert _block(report, previous_pictures_key("proposals")).asset_hashes == (OLDER,)


def test_clearing_decides_against_older_pictures_and_can_be_undone():
    draft = _with_block(_empty_report(follow_ups=(_candidate_item(),)), source="This month",
                        text="Synthetic current proposal", asset_hashes=(CURRENT,), asset_captions=("Current",))
    draft = _with_block(draft, WAITING, asset_hashes=(OLDER,), asset_captions=("Older",))
    cleared, blocks = clear_section(draft, {block.key: block for block in draft.blocks}, "proposals", "prior")
    # Only what waited goes; this month's entry stays as it is.
    assert not blocks[WAITING].asset_hashes and not any(item.carryover_candidate for item in cleared.follow_ups)
    assert blocks["demo_proposals"] == _block(draft)

    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = draft
    app.run()
    for label, waiting in (("Clear prior months", ResolvedBlock(WAITING, "Omit")), ("Undo clear", _block(draft, WAITING))):
        next(item for item in app.button if item.label == label).click().run()
        app.run()
        assert not app.exception
        report = app.session_state["report"]
        assert _block(report, WAITING) == waiting
        assert proposal_carryover_available(report) is bool(waiting.asset_hashes)
        assert _block(report).asset_hashes == (CURRENT,) and _block(report).text == "Synthetic current proposal"


def _cleared(draft):
    report, blocks = clear_section(draft, {block.key: block for block in draft.blocks}, "proposals", "all")
    return replace(report, blocks=tuple(blocks.values()))


@pytest.mark.parametrize("decide", (carry_over_proposals, _cleared), ids=("carried over", "cleared"))
def test_what_someone_else_wrote_meanwhile_combines_without_a_question(decide):
    saved = _with_block(_empty_report(follow_ups=(_candidate_item(),)), source="This month")
    saved = _with_block(saved, WAITING, asset_hashes=(OLDER,), asset_captions=("Older",))
    decided = decide(saved)
    assert decided != saved and not proposal_carryover_available(decided)
    for this_page, newer in ((decided, "newer"), ("this page", decided)):
        written = _with_block(saved, "demo_activity", text="Synthetic work of someone else")
        combined, conflicts = merge_drafts(saved, *(written if isinstance(side, str) else side for side in (this_page, newer)))
        assert not conflicts
        assert combined == _with_block(decided, "demo_activity", text="Synthetic work of someone else")


SOURCE = ReportSource("synthetic-source", "synthetic.pdf", "hash", ".pdf", page_texts=("one", "two"))
UNSUPPORTED = DraftParagraph("Synthetic crew replaced 99 seals.", (), (), ("Unsupported number: 99",))


@pytest.mark.parametrize("current", (
    dict(asset_hashes=(CURRENT,), asset_captions=("Repair cost $500",)),
    # The same bytes as an older picture, whose own source page was left out since.
    dict(asset_hashes=(OLDER,), asset_captions=("This month's own upload",)),
    dict(text=UNSUPPORTED.text, ai_written=True, ai_paragraphs=(UNSUPPORTED,)),
), ids=("priced caption", "same picture", "AI text"))
def test_pictures_that_wait_change_nothing_in_the_report(current):
    from app.monthly_report_picture_batch_ui import _manifest
    report = replace(_with_block(_empty_report(), source="This month", **current), sources=(SOURCE,))
    waiting = _with_block(report, WAITING, asset_hashes=(OLDER, THIRD), asset_captions=("Older", "Third"),
                          references=("synthetic-source:1:hash", "synthetic-source:2:hash"))
    assert proposal_carryover_available(waiting)
    checks = preflight(waiting)
    assert checks == preflight(report) and any(check.blocking and check.block_key == "demo_proposals" for check in checks)
    # Every warning still leads to its place.
    targets = [target for check in checks if check.block_key == "demo_proposals" for target in check.targets]
    assert targets and all((resolve_target if hasattr(target, "occurrence") else resolve_paragraph)(waiting, target)
                           for target in targets)
    assert _manifest(waiting, "report")[1] == _manifest(report, "report")[1]
    read = []
    assert estimate_bytes(waiting, lambda ref: read.append(ref) or PICTURES[ref]) == estimate_bytes(
        report, PICTURES.__getitem__)
    assert set(read) == set(current.get("asset_hashes", ()))


def test_only_this_months_pictures_are_printed_until_the_older_ones_are_carried_over():
    draft = _with_block(_empty_report(), source="This month", asset_hashes=(CURRENT,), asset_captions=("Current",))
    draft = _with_block(draft, WAITING, asset_hashes=(OLDER,), asset_captions=("Older",))
    assert _printed_pictures(draft) == [CURRENT]
    carried = carry_over_proposals(draft)
    assert _block(carried).asset_hashes == (OLDER, CURRENT) and _block(carried).asset_captions == ("Older", "Current")


def test_every_later_month_offers_what_was_not_carried_over():
    september = replace(_with_block(_empty_report(), source="This month", asset_hashes=("september.png",),
                                    asset_captions=("September",)), period=ReportPeriod(2026, 9))
    october = start_report_month(september, ReportPeriod(2026, 10))
    october = _with_block(october, source="This month", text="Synthetic October proposal",
                          asset_hashes=("october.png",), asset_captions=("October",))
    for report in (october, carry_over_proposals(october)):
        november = start_report_month(report, ReportPeriod(2026, 11))
        # Both are pictures of earlier months now; neither is current content.
        assert _block(november).asset_hashes == () and _block(november).text == ""
        assert _block(november, WAITING).asset_hashes == ("september.png", "october.png")
        assert _block(november, WAITING).asset_captions == ("September", "October")
    december = start_report_month(november, ReportPeriod(2026, 12))
    assert _block(december, WAITING) == _block(november, WAITING)
    # What was cleared is not offered again.
    december = start_report_month(_cleared(november), ReportPeriod(2026, 12))
    assert _block(december, WAITING) is None and not proposal_carryover_available(december)


def test_a_section_left_out_last_month_makes_no_offer():
    prior = _with_block(_empty_report(included=False, follow_ups=(_candidate_item(),)), source="Omit",
                        asset_hashes=("october.png",), asset_captions=("October",))
    prior = replace(_with_block(prior, WAITING, asset_hashes=("september.png",), asset_captions=("September",)),
                    period=ReportPeriod(2026, 9))
    current = start_report_month(prior, ReportPeriod(2026, 10))
    # The pictures stay as ordinary left-out content. Including the section
    # again does not bring the offer back.
    assert _block(current).asset_hashes == ("september.png", "october.png") and _block(current).source == "Omit"
    assert _block(current, WAITING) is None and not proposal_carryover_available(current)
    assert _block(carry_over_proposals(current)) == _block(current)


def test_carried_pictures_come_first_and_keep_their_own_details():
    waiting = dict(asset_hashes=("same.png", "same.png", "page.png"), asset_captions=("One",),
                   references=("synthetic-source:1:hash",), asset_provenance=(
                       ("same.png", ()), ("page.png", ("synthetic-source:1:hash",))))
    draft = _with_block(_empty_report(), WAITING, **waiting)
    draft = _with_block(draft, WAITING, client_asset_reviews=approve_asset(_block(draft, WAITING), 2).client_asset_reviews)
    draft = _with_block(draft, source="This month", asset_hashes=("current.png",), asset_captions=("Current",),
                        references=("synthetic-source:2:hash",),
                        asset_provenance=(("current.png", ("synthetic-source:2:hash",)),))
    block = _block(carry_over_proposals(draft))
    assert list(zip(block.asset_hashes, block.asset_captions)) == [
        ("same.png", "One"), ("same.png", ""), ("page.png", ""), ("current.png", "Current")]
    assert [asset_context(block, index) for index in range(4)] == [
        (), (), ("synthetic-source:1:hash",), ("synthetic-source:2:hash",)]
    assert pending_asset_indexes(block) == (0, 1, 3)  # Only one was approved, and it stays approved.


def test_a_picture_that_was_added_again_is_not_carried_over_twice():
    page, upload = ("synthetic-source:1:hash",), ()
    draft = _with_block(_empty_report(), WAITING, asset_hashes=("page.png", "upload.png", "older.png"),
                        asset_captions=("Page", "Upload", "Older"), references=page,
                        asset_provenance=(("page.png", page), ("upload.png", upload), ("older.png", upload)))
    draft = _with_block(draft, source="This month", asset_hashes=("upload.png", "page.png"),
                        asset_captions=("New upload", "New page"), references=page,
                        asset_provenance=(("upload.png", upload), ("page.png", page)))
    block = _block(carry_over_proposals(draft))
    assert block.asset_hashes == ("older.png", "upload.png", "page.png")
    assert block.asset_captions == ("Older", "New upload", "New page")


def test_a_saved_report_keeps_what_waits(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft = _with_block(_empty_report(follow_ups=(_candidate_item(),)), WAITING, asset_hashes=(OLDER,),
                        asset_captions=("Older",))
    library.save_snapshot(draft, expected_revision=0, assets=tuple(PICTURES.items()))
    loaded = library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period).draft
    assert loaded == draft and proposal_carryover_available(loaded)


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
