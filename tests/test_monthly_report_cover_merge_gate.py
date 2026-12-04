"""The review gate surfaces save-time cover merge refusals before Continue.

Issue #1323: a starting report carrying a cover photo imported into a month
that already has a cover photo passed the readiness gate ("Your sites and
sections are ready") and then failed the save against the single-image merge
guard, with no control in the review able to resolve it. The gate now reports
the same refusal up front.
"""
from dataclasses import replace

import pytest

from app.monthly_report_model import ReportDraft, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_setup import merge_drafts
from app.monthly_report_start_conflicts import LABELS, cover_photo_left_behind, single_image_merge_refusals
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
