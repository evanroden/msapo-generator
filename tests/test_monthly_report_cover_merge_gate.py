"""The review gate surfaces save-time cover merge refusals before Continue.

Issue #1323: a starting report carrying a cover photo imported into a month
that already has a cover photo passed the readiness gate ("Your sites and
sections are ready") and then failed the save against the single-image merge
guard, with no control in the review able to resolve it. The gate now reports
the same refusal up front.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.shared import Inches
from PIL import Image
import pytest

from app.monthly_report_import import inspect_docx, imported_draft
from app.monthly_report_model import ReportDraft, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_setup import merge_drafts
from app.monthly_report_start_conflicts import LABELS, cover_photo_left_behind, single_image_merge_refusals
from app.monthly_report_start_import import (
    analyze_starting_report, automatic_section_plans, build_starting_import,
    cover_photo_choice_pending,
)
from app.monthly_report_start_replay import merge_starting_drafts
from tests.test_monthly_report_start_import import PERIOD


def _draft(*blocks):
    return ReportDraft(synthetic_profiles()[0], PERIOD, "Synthetic", default_sections(), blocks)


def _cover(hash_, reference):
    return ResolvedBlock("cover_photo", "This month", asset_hashes=(hash_,), references=(reference,))


def test_independent_cover_pictures_are_refused_before_the_save():
    existing = _draft(_cover("same-bytes.png", "human:cover"))
    incoming = _draft(_cover("same-bytes.png", "docx:" + "b" * 64 + ":item-0002"))
    # Same bytes under an independent source identity: the live #1323 shape.
    with pytest.raises(ValueError, match="single-image item"):
        merge_drafts(existing, incoming)
    refusals = single_image_merge_refusals(existing, incoming, None, verified=True)
    assert [slot for slot, _ in refusals] == ["cover_photo"]
    assert "cover photo already saved" in refusals[0][1]
    assert "Nothing was changed" in refusals[0][1]


def test_different_cover_bytes_are_refused_too():
    existing = _draft(_cover("old-cover.png", "human:cover"))
    incoming = _draft(_cover("new-cover.png", "docx:" + "b" * 64 + ":item-0002"))
    with pytest.raises(ValueError, match="single-image item"):
        merge_drafts(existing, incoming)
    assert [slot for slot, _ in single_image_merge_refusals(existing, incoming, None, verified=True)] == ["cover_photo"]


def test_cover_flows_into_a_month_without_a_cover():
    existing = _draft()
    incoming = _draft(_cover("new-cover.png", "docx:" + "b" * 64 + ":item-0002"))
    assert single_image_merge_refusals(existing, incoming, None, verified=True) == ()
    merged = merge_drafts(existing, incoming)
    assert next(b for b in merged.blocks if b.key == "cover_photo").asset_hashes == ("new-cover.png",)


def test_unchanged_cover_reimport_is_not_a_refusal():
    cover = _cover("kept.png", "docx:" + "b" * 64 + ":item-0002")
    existing = _draft(cover)
    incoming = _draft(cover)
    assert single_image_merge_refusals(existing, incoming, existing, verified=True) == ()


def test_omitted_incoming_cover_against_a_saved_cover_reports_the_named_refusal():
    existing = _draft(_cover("saved.png", "human:cover"))
    omitted = ResolvedBlock("cover_photo", "Omit", references=("docx:" + "b" * 64 + ":item-0002",))
    incoming = _draft(omitted)
    with pytest.raises(ValueError, match="No cover photograph"):
        merge_starting_drafts(existing, incoming, None)
    refusals = single_image_merge_refusals(existing, incoming, None, verified=True)
    assert [slot for slot, _ in refusals] == ["cover_photo"]
    assert "No cover photograph" in refusals[0][1]


@pytest.mark.parametrize("slot", sorted(LABELS))
def test_comparison_slots_are_only_reported_when_not_handled(slot):
    old = ResolvedBlock(slot, "This month", asset_hashes=("old.png",), references=("human:separate",))
    new = ResolvedBlock(slot, "This month", asset_hashes=("new.png",),
                        references=("docx:" + "a" * 64 + ":item-0004",))
    existing, incoming = _draft(old), _draft(new)
    with pytest.raises(ValueError):
        merge_drafts(existing, incoming)
    assert single_image_merge_refusals(existing, incoming, None, verified=True, handled={slot}) == ()
    # Unhandled (the comparison could not be offered) the refusal still surfaces.
    assert [key for key, _ in single_image_merge_refusals(existing, incoming, None, verified=True)] == [slot]


def test_non_picture_blocks_are_never_reported():
    existing = _draft(ResolvedBlock("activity_summary", "This month", text="Saved work"))
    incoming = _draft(ResolvedBlock("activity_summary", "This month", text="More work"))
    assert single_image_merge_refusals(existing, incoming, None, verified=True) == ()


def _without_cover(draft):
    if draft is None:
        return None
    return replace(draft, blocks=tuple(b for b in draft.blocks if b.key != "cover_photo"))


def test_undecided_cover_collision_defaults_to_keep_saved_with_a_notice():
    existing = _draft(_cover("saved.png", "human:cover"))
    incoming = _draft(_cover("new.png", "docx:" + "b" * 64 + ":item-0002"))
    notice = cover_photo_left_behind(existing, incoming, None, verified=True, explicit_choice=False)
    assert "left behind" in notice
    assert "saved in this report stays" in notice
    # The stripped import the Continue handler then performs keeps the saved cover.
    merged = merge_starting_drafts(existing, _without_cover(incoming), None)
    assert next(b for b in merged.blocks if b.key == "cover_photo").asset_hashes == ("saved.png",)


def test_reimport_after_a_left_behind_save_needs_no_second_decision():
    # The saved receipt keeps the left-behind source cover (source_draft is
    # never stripped). Replaying those same bytes must neither refuse nor
    # resurrect the incoming cover over the report's saved one.
    cover = _cover("new.png", "docx:" + "b" * 64 + ":item-0002")
    existing = _draft(_cover("saved.png", "human:cover"))
    incoming = _draft(cover)
    previous = _draft(cover)
    assert cover_photo_left_behind(existing, incoming, previous, verified=True, explicit_choice=False) == ""
    merged = merge_starting_drafts(existing, incoming, previous)
    assert next(b for b in merged.blocks if b.key == "cover_photo").asset_hashes == ("saved.png",)


def test_explicit_cover_choice_never_defaults_to_keep_saved():
    existing = _draft(_cover("saved.png", "human:cover"))
    incoming = _draft(_cover("new.png", "docx:" + "b" * 64 + ":item-0002"))
    assert cover_photo_left_behind(existing, incoming, None, verified=True, explicit_choice=True) == ""
    # The refusal remains for the gate to report against the explicit choice.
    assert [slot for slot, _ in single_image_merge_refusals(existing, incoming, None, verified=True)] == ["cover_photo"]


def test_no_cover_collision_means_no_left_behind():
    existing = _draft()
    incoming = _draft(_cover("new.png", "docx:" + "b" * 64 + ":item-0002"))
    assert cover_photo_left_behind(existing, incoming, None, verified=True, explicit_choice=False) == ""
    assert cover_photo_left_behind(None, incoming, None, verified=True, explicit_choice=False) == ""
    # An identical already-saved cover is a reuse, not a collision.
    cover = _cover("same.png", "docx:" + "b" * 64 + ":item-0002")
    assert cover_photo_left_behind(_draft(cover), _draft(cover), None, verified=True, explicit_choice=False) == ""


def _no_cover():
    """The saved cover after "No cover photograph": Omit, bytes retained.

    app/monthly_report_cover_ui.py sets source="Omit" and deliberately keeps
    asset_hashes/references so the omission stays recoverable.
    """
    return replace(_cover("saved.png", "human:cover"), source="Omit")


def test_explicit_cover_choice_imports_after_no_cover_photograph():
    # Issue #1332: No cover photograph in the Cover section, then an explicit
    # gallery choice of the upload's cover. The gate refused and Continue
    # stayed disabled because the Omit block still carried the saved hashes.
    existing = _draft(_no_cover())
    incoming = _draft(_cover("new.png", "docx:" + "b" * 64 + ":item-0002"))
    assert single_image_merge_refusals(existing, incoming, None, verified=True) == ()
    assert cover_photo_left_behind(existing, incoming, None, verified=True, explicit_choice=True) == ""
    merged = merge_starting_drafts(existing, incoming, None)
    cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert cover.asset_hashes == ("new.png",)
    assert cover.source != "Omit"


def test_undecided_cover_stays_behind_a_no_cover_omission():
    # Fail-closed: an undecided upload must not override the report's
    # No cover photograph choice. The incoming photo is left behind with a
    # visible notice; the omission (and its retained bytes) stays.
    existing = _draft(_no_cover())
    incoming = _draft(_cover("new.png", "docx:" + "b" * 64 + ":item-0002"))
    notice = cover_photo_left_behind(existing, incoming, None, verified=True, explicit_choice=False)
    assert "left behind" in notice
    assert "No cover photograph" in notice
    merged = merge_starting_drafts(existing, _without_cover(incoming), None)
    cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert cover.source == "Omit"
    assert cover.asset_hashes == ("saved.png",)


def test_explicit_cover_choice_wins_on_replay_after_no_cover():
    # Re-import of the same bytes: the receipt already holds the source
    # cover, the report's cover was left out afterwards, and the operator
    # now explicitly chooses the upload's cover in the gallery.
    cover = _cover("new.png", "docx:" + "b" * 64 + ":item-0002")
    existing = _draft(_no_cover())
    incoming = _draft(cover)
    previous = _draft(cover)
    merged = merge_starting_drafts(existing, incoming, previous, cover_choice_explicit=True)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.asset_hashes == ("new.png",)
    assert merged_cover.source != "Omit"
    # Without the explicit choice the No-cover omission is preserved.
    merged = merge_starting_drafts(existing, incoming, previous)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.source == "Omit"
    assert merged_cover.asset_hashes == ("saved.png",)


def _gate_todo(existing, incoming, previous, *, explicit):
    """The readiness gate's cover decision, composed as section_ui does.

    Continue is enabled exactly when this todo stays empty: the left-behind
    notice suppresses the cover refusal, and every other refusal blocks.
    """
    notice = cover_photo_left_behind(existing, incoming, previous,
                                     verified=True, explicit_choice=explicit)
    todo = [refusal for slot, refusal in single_image_merge_refusals(
        existing, incoming, previous, verified=True,
        cover_choice_explicit=explicit)
        if not (slot == "cover_photo" and notice)]
    return notice, todo


def test_readiness_preflight_matches_save_for_explicit_cover_choice_on_replay():
    # PR #1334 Codex P2: replaying an upload whose previous contribution
    # holds a different cover selection. The save resolves the three-way
    # conflict via cover_choice_explicit, so the readiness preflight must
    # evaluate that same policy instead of refusing and disabling Continue.
    existing = _draft(_no_cover())
    incoming = _draft(_cover("b.png", "docx:" + "b" * 64 + ":item-0005"))
    previous = _draft(_cover("a.png", "docx:" + "b" * 64 + ":item-0002"))
    # Undecided: the preflight refuses and the save merge refuses identically.
    assert [slot for slot, _ in single_image_merge_refusals(
        existing, incoming, previous, verified=True)] == ["cover_photo"]
    with pytest.raises(ValueError, match="differs between this report"):
        merge_starting_drafts(existing, incoming, previous)
    # Explicit: preflight clears, save imports the chosen photo, and the
    # gate appends nothing (no left-behind notice to hide behind).
    assert single_image_merge_refusals(
        existing, incoming, previous, verified=True,
        cover_choice_explicit=True) == ()
    merged = merge_starting_drafts(existing, incoming, previous,
                                   cover_choice_explicit=True)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.asset_hashes == ("b.png",)
    assert merged_cover.source != "Omit"
    notice, todo = _gate_todo(existing, incoming, previous, explicit=True)
    assert notice == "" and todo == []


def test_readiness_preflight_matches_save_when_previous_omitted_the_cover():
    # Same P2 shape with an omitted cover in the previous contribution:
    # explicitly choosing the photo now must clear the preflight too.
    existing = _draft(_no_cover())
    incoming = _draft(_cover("b.png", "docx:" + "b" * 64 + ":item-0005"))
    previous = _draft(ResolvedBlock(
        "cover_photo", "Omit", references=("docx:" + "b" * 64 + ":item-0002",)))
    assert [slot for slot, _ in single_image_merge_refusals(
        existing, incoming, previous, verified=True)] == ["cover_photo"]
    with pytest.raises(ValueError, match="differs between this report"):
        merge_starting_drafts(existing, incoming, previous)
    assert single_image_merge_refusals(
        existing, incoming, previous, verified=True,
        cover_choice_explicit=True) == ()
    merged = merge_starting_drafts(existing, incoming, previous,
                                   cover_choice_explicit=True)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.asset_hashes == ("b.png",)
    assert merged_cover.source != "Omit"
    notice, todo = _gate_todo(existing, incoming, previous, explicit=True)
    assert notice == "" and todo == []
    # Undecided still left-behinds exactly as before: notice shown, the
    # omission kept, Continue enabled via the strip.
    notice, todo = _gate_todo(existing, incoming, previous, explicit=False)
    assert "left behind" in notice and "No cover photograph" in notice
    assert todo == []


def test_explicit_flag_never_clears_a_present_saved_cover_refusal():
    # Fail-closed: a present saved cover keeps its refusal guidance under
    # the explicit flag, on replay and on a first import alike.
    incoming = _draft(_cover("b.png", "docx:" + "b" * 64 + ":item-0005"))
    replay_existing = _draft(_cover("saved.png", "human:cover"))
    previous = _draft(_cover("a.png", "docx:" + "b" * 64 + ":item-0002"))
    assert [slot for slot, _ in single_image_merge_refusals(
        replay_existing, incoming, previous, verified=True,
        cover_choice_explicit=True)] == ["cover_photo"]
    with pytest.raises(ValueError, match="differs between this report"):
        merge_starting_drafts(replay_existing, incoming, previous,
                              cover_choice_explicit=True)
    notice, todo = _gate_todo(replay_existing, incoming, previous, explicit=True)
    assert notice == "" and len(todo) == 1
    assert [slot for slot, _ in single_image_merge_refusals(
        replay_existing, incoming, None, verified=True,
        cover_choice_explicit=True)] == ["cover_photo"]
    with pytest.raises(ValueError, match="single-image item"):
        merge_starting_drafts(replay_existing, incoming, None,
                              cover_choice_explicit=True)


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("shape", [
    "different_previous_selection",
    "omitted_previous_cover",
    "absent_existing_cover",
    "present_saved_cover",
    "same_previous_selection",
])
def test_preflight_and_save_agree_across_cover_replay_shapes(shape, explicit):
    # The parity property the P2 broke: for every replay shape and choice
    # state, the preflight reports a cover refusal exactly when the save
    # merge raises one.
    chosen = _cover("b.png", "docx:" + "b" * 64 + ":item-0005")
    earlier = _cover("a.png", "docx:" + "b" * 64 + ":item-0002")
    shapes = {
        "different_previous_selection": (_draft(_no_cover()), _draft(earlier)),
        "omitted_previous_cover": (
            _draft(_no_cover()),
            _draft(ResolvedBlock("cover_photo", "Omit",
                                 references=("docx:" + "b" * 64 + ":item-0002",)))),
        "absent_existing_cover": (_draft(), _draft(earlier)),
        "present_saved_cover": (_draft(_cover("saved.png", "human:cover")),
                                _draft(earlier)),
        "same_previous_selection": (_draft(_no_cover()), _draft(chosen)),
    }
    existing, previous = shapes[shape]
    incoming = _draft(chosen)
    refusals = single_image_merge_refusals(
        existing, incoming, previous, verified=True,
        cover_choice_explicit=explicit)
    try:
        merge_starting_drafts(existing, incoming, previous,
                              cover_choice_explicit=explicit)
        save_refuses = False
    except ValueError:
        save_refuses = True
    assert bool(refusals) == save_refuses, (shape, explicit, refusals)


def test_blocked_interpretation_leaves_cover_behind_and_imports_the_rest(tmp_path):
    # Issue #1329: artwork interpretation is blocked (the source view cannot
    # be derived), so the review records no deliberate cover choice while the
    # automatic plan still selects the upload's cover photo. Against a saved
    # cover that undecided selection must be left behind with a notice, and
    # the rest of the import must proceed.
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · September 2026")
    data = BytesIO()
    Image.new("RGB", (1200, 800), "navy").save(data, "PNG")
    doc.add_picture(BytesIO(data.getvalue()), width=Inches(6))
    doc.add_heading("1 Organizational Chart", 1)
    grid = doc.add_table(rows=2, cols=2)
    for row, values in zip(grid.rows, (("Role", "Name"), ("Site lead", "Synthetic Contact"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "blocked-cover.docx"
    doc.save(path)

    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, PERIOD)
    plans = automatic_section_plans(inspection, analysis)
    cover_plan = plans["cover"]
    # The automatic plan selects the photo and approves without any
    # deliberate gallery click: no explicit choice is recorded, and the
    # pending-choice guard does not block approval on the auto-selection.
    assert "cover_photo" in cover_plan["destinations"].values()
    assert cover_plan["approved"] and not cover_plan["questions"]
    explicit = bool(cover_plan.get("cover_choice_explicit")
                    or cover_plan.get("cover_photo_omitted"))
    assert not explicit
    cover_items = [item for item in inspection.items if item.section in ("", "cover")]
    assert not cover_photo_choice_pending(cover_items, cover_plan, native_furniture_ids=())

    mapped, _ = build_starting_import(path, inspection, tuple(plans.values()))
    incoming = imported_draft(profile, PERIOD, "Synthetic", mapped)
    incoming_cover = next(b for b in incoming.blocks if b.key == "cover_photo")
    assert incoming_cover.asset_hashes
    existing = _draft(_cover("saved.png", "human:cover"))

    # Unstripped, the undecided collision is a genuine save-time refusal:
    # the left-behind default is what carries this journey through.
    assert [slot for slot, _ in single_image_merge_refusals(
        existing, incoming, None, verified=True)] == ["cover_photo"]
    notice = cover_photo_left_behind(existing, incoming, None, verified=True,
                                     explicit_choice=explicit)
    assert "left behind" in notice
    assert "saved in this report stays" in notice

    merged = merge_starting_drafts(existing, _without_cover(incoming), None)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.asset_hashes == ("saved.png",)
    contact = next(b for b in merged.blocks if b.key == "contact_matrix")
    assert contact.extra_tables and contact.extra_tables[0].rows

    # An explicit choice keeps its own guidance instead of the default.
    assert cover_photo_left_behind(existing, incoming, None, verified=True,
                                   explicit_choice=True) == ""


def test_explicit_cover_choice_wins_when_receipt_has_no_cover():
    # The earlier import of these bytes deselected the cover, so the receipt
    # has no cover block; an explicit choice now must still import it over
    # the report's No-cover omission instead of being silently consumed.
    existing = _draft(_no_cover())
    incoming = _draft(_cover("new.png", "docx:" + "b" * 64 + ":item-0002"))
    previous = _draft()
    merged = merge_starting_drafts(existing, incoming, previous, cover_choice_explicit=True)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.asset_hashes == ("new.png",)
    assert merged_cover.source != "Omit"
    merged = merge_starting_drafts(existing, incoming, previous)
    merged_cover = next(b for b in merged.blocks if b.key == "cover_photo")
    assert merged_cover.source == "Omit"
