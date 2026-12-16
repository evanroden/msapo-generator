"""Private active-draft picture review: missing-source pictures stay unapprovable."""
from dataclasses import replace

from app.monthly_report_asset_review import (
    approve_asset, asset_fingerprint, asset_reviewed, pending_asset_indexes,
    refresh_asset_source_context, source_excluded_asset_indexes,
    source_missing_asset_indexes,
)
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ReportSource, ResolvedBlock, SectionSpec,
    synthetic_profiles,
)
from app.monthly_report_sources import source_reference
from app.monthly_report_staged_private_ui import _apply_approved_pictures, _render_matches_reference


def _source(selected=(1, 2)):
    return ReportSource("synthetic-source", "synthetic.pdf", "a" * 64, ".pdf",
                        vendor="Synthetic vendor", facility="Synthetic site",
                        service_date="2026-09-12", work_order="WO-101",
                        page_texts=("First technical page", "Second technical page"),
                        selected_pages=selected)


def _block(*references):
    return ResolvedBlock("equipment_issues", "This month",
                         asset_hashes=tuple(f"pic{i}.png" for i in range(len(references))),
                         asset_captions=tuple(f"Picture {i}" for i in range(len(references))),
                         references=references)


def _draft(block, sources):
    return ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), "Synthetic Editor",
                       (SectionSpec("issues", "8", "Equipment issues",
                                    (BlockSpec(block.key, "rich_text"),)),),
                       (block,), sources=tuple(sources))


def test_missing_source_marker_is_detected_and_unapprovable():
    source = _source()
    block = _block(source_reference(source, 1))
    assert source_missing_asset_indexes(block, (source,)) == ()
    missing = refresh_asset_source_context(block, ())
    assert source_missing_asset_indexes(missing) == (0,)
    # The explicit missing marker cannot carry an approval across a refresh.
    fingerprint = asset_fingerprint(missing, 0)
    stamped = replace(missing, client_asset_reviews=(fingerprint,))
    assert not asset_reviewed(refresh_asset_source_context(stamped, ()), 0)


def test_overlay_never_applies_against_missing_source():
    source = _source()
    block = _block(source_reference(source, 1))
    # Approve while the source is present; then drop the source.
    refreshed = refresh_asset_source_context(block, (source,))
    approved = approve_asset(refreshed, 0)
    assert asset_reviewed(refresh_asset_source_context(approved, (source,)), 0)
    stored = asset_fingerprint(refreshed, 0)
    draft = _draft(block, ())  # source missing now
    reapplied = _apply_approved_pictures(draft, (stored,))
    assert pending_asset_indexes(reapplied.blocks[0], ()) == (0,)
    # A fingerprint recorded against the missing marker itself is also refused.
    missing_fp = asset_fingerprint(refresh_asset_source_context(block, ()), 0)
    reapplied = _apply_approved_pictures(draft, (missing_fp,))
    assert pending_asset_indexes(reapplied.blocks[0], ()) == (0,)


def test_overlay_reapplies_only_still_current_approvals():
    source = _source()
    block = _block(source_reference(source, 1), source_reference(source, 2))
    refreshed = refresh_asset_source_context(block, (source,))
    approved = approve_asset(refreshed, 0)
    stored = (asset_fingerprint(approved, 0),)
    draft = _draft(block, (source,))
    reapplied = _apply_approved_pictures(draft, stored)
    assert pending_asset_indexes(reapplied.blocks[0], (source,)) == (1,)
    # An unrelated page's text changing must not disturb this page's approval.
    other = replace(source, page_texts=("First technical page", "Edited second page"))
    reapplied = _apply_approved_pictures(_draft(block, (other,)), stored)
    assert pending_asset_indexes(reapplied.blocks[0], (other,)) == (1,)
    # Source-level facts are part of every page marker: changing them is stale.
    other = replace(source, vendor="Changed vendor")
    reapplied = _apply_approved_pictures(_draft(block, (other,)), stored)
    assert pending_asset_indexes(reapplied.blocks[0], (other,)) == (0, 1)


def test_mixed_block_approves_only_source_bound_pictures():
    source = _source()
    block = _block(source_reference(source, 1), "gone-source:1:deadbeef")
    refreshed = refresh_asset_source_context(block, (source,))
    assert pending_asset_indexes(refreshed) == (0, 1)
    assert source_missing_asset_indexes(refreshed) == (1,)
    approvable = tuple(n for n in pending_asset_indexes(refreshed)
                       if n not in source_missing_asset_indexes(refreshed))
    recorded = tuple(asset_fingerprint(refreshed, n) for n in approvable)
    assert recorded == (asset_fingerprint(refreshed, 0),)


def test_reference_only_switch_makes_linked_picture_unapprovable():
    source = _source()
    block = _block(source_reference(source, 1))
    refreshed = refresh_asset_source_context(block, (source,))
    approved = approve_asset(refreshed, 0)
    stored = asset_fingerprint(approved, 0)
    # Switching the source to Reference only clears its page selection; the
    # content marker is unchanged but the page is no longer included.
    reference_only = replace(source, classification='Reference only',
                             selected_pages=(), client_page_reviews=())
    draft = _draft(block, (reference_only,))
    assert source_excluded_asset_indexes(refresh_asset_source_context(block, (reference_only,)),
                                         (reference_only,)) == (0,)
    reapplied = _apply_approved_pictures(draft, (stored,))
    assert pending_asset_indexes(reapplied.blocks[0], (reference_only,)) == (0,)
    # Re-including the page restores eligibility and the exact approval.
    restored = _apply_approved_pictures(_draft(block, (source,)), (stored,))
    assert pending_asset_indexes(restored.blocks[0], (source,)) == ()


def test_unbound_carried_picture_stays_reviewable_without_page_reference():
    block = _block("docx:" + "c" * 64 + ":item-0001")
    refreshed = refresh_asset_source_context(block, ())
    assert source_excluded_asset_indexes(refreshed, ()) == ()
    assert source_missing_asset_indexes(refreshed) == ()
    approved = approve_asset(refreshed, 0)
    stored = asset_fingerprint(approved, 0)
    reapplied = _apply_approved_pictures(_draft(block, ()), (stored,))
    assert pending_asset_indexes(reapplied.blocks[0], ()) == ()


def test_render_binding_requires_matching_bytes():
    import io

    from PIL import Image

    from app.monthly_report_library import asset_reference

    def png(color):
        out = io.BytesIO()
        Image.new("RGB", (8, 8), color).save(out, "PNG")
        return out.getvalue()

    blue, red = png((0, 0, 255)), png((255, 0, 0))
    reference = asset_reference(blue, "png")
    assert _render_matches_reference(blue, reference)
    assert not _render_matches_reference(red, reference)
    assert not _render_matches_reference(b"not an image", reference)
    assert not _render_matches_reference(blue, "no-extension")


def test_inherited_stamp_cleaned_on_active_copy_only_when_page_excluded():
    source = _source()
    block = _block(source_reference(source, 1))
    # A valid approval stamped on the immutable base block.
    stamped = approve_asset(refresh_asset_source_context(block, (source,)), 0)
    assert asset_reviewed(refresh_asset_source_context(stamped, (source,)), 0)
    reference_only = replace(source, classification='Reference only',
                             selected_pages=(), client_page_reviews=())
    # No stored session approvals at all: the cleaning pass still runs.
    reapplied = _apply_approved_pictures(_draft(stamped, (reference_only,)), ())
    assert pending_asset_indexes(reapplied.blocks[0], (reference_only,)) == (0,)
    # The base block is untouched, and exact re-inclusion recovers the stamp.
    assert asset_reviewed(refresh_asset_source_context(stamped, (source,)), 0)
    restored = _apply_approved_pictures(_draft(stamped, (source,)), ())
    assert pending_asset_indexes(restored.blocks[0], (source,)) == ()
