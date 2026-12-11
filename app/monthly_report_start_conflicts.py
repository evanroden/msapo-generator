"""Explicit, report-only recovery for a different single organization page.

This is not a merge policy, artwork approval, or a logo selector. The ordinary
merge remains authoritative; only a current exact non-brand collision can be
replaced after its two previews were offered. No disposition is persisted as a
fictional consumed contribution: successful imports save the actual new block.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import re

from app.monthly_report_model import ReportDraft, ResolvedBlock
from app.monthly_report_start_replay import merge_starting_drafts, same_replacement_page_spec

LABELS = {
    "org_chart": "Organization chart",
    "business_hours_workflow": "Daytime outage procedure",
    "after_hours_workflow": "After-hours outage procedure",
    "contact_matrix": "Facility contact page",
}


def _digest(value):
    return hashlib.sha256(json.dumps(asdict(value), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _same_picture_text(first, second):
    """Picture-only review cannot authorize any unshown prose change.

    Captions have no positional provenance in block.text. Even a single line
    equal to this or another picture's caption may be real narrative.
    """
    def lines(block):
        return tuple(line.strip() for line in block.text.splitlines() if line.strip())
    return lines(first) == lines(second)


def _same_table_content(left, right):
    """Same contact-table content, ignoring source identity and placement.

    Reference names the source occurrence and anchor/lead name where the table
    sat in its Word section; none of those is table content. Columns, rows
    and reviewed emphasis are.
    """
    return (left.columns == right.columns and left.rows == right.rows
            and getattr(left, "bold_rows", ()) == getattr(right, "bold_rows", ()))


def _same_extra_tables(present, block):
    """The contact table itself may ride along only when its content matches."""
    return len(present.extra_tables) == len(block.extra_tables) and all(
        _same_table_content(left, right)
        for left, right in zip(present.extra_tables, block.extra_tables))


def _picture_shape(block, *, keep_tables=False):
    """One picture and no other report content, except an identical contact table."""
    return (block.source != "Omit" and len(block.asset_hashes) == 1 and len(block.asset_captions) <= 1
            and not (block.rows or block.org_nodes or block.ai_paragraphs or block.ai_written)
            and (keep_tables or not block.extra_tables))


@dataclass(frozen=True)
class ImageConflict:
    slot: str
    label: str
    current: ResolvedBlock
    incoming: ResolvedBlock
    binding: str


def image_conflicts(existing: ReportDraft | None, incoming: ReportDraft,
                    previous: ReportDraft | None, *, verified: bool,
                    source_sha256: str, profile_revision: int, snapshot_revision: int,
                    incarnation: str) -> tuple[ImageConflict, ...]:
    """Return only real merge conflicts in the finite non-brand page scope."""
    if existing is None:
        return ()
    identity = lambda d: (d.profile.contract, d.profile.key, d.period)
    if identity(existing) != identity(incoming) or previous and identity(previous) != identity(incoming):
        raise ValueError("Picture replacement belongs to a different report or month.")
    if (not re.fullmatch(r"[0-9a-f]{64}", source_sha256) or not incarnation
            or type(profile_revision) is not int or type(snapshot_revision) is not int
            or min(profile_revision, snapshot_revision) < 0):
        raise ValueError("Picture replacement review context is invalid.")
    for draft in (existing, incoming, previous):
        if draft and len({b.key for b in draft.blocks}) != len(draft.blocks):
            raise ValueError("Picture replacement has ambiguous report destinations.")
    old = {b.key: b for b in existing.blocks}
    for draft in (existing, incoming):
        keys = [b.key for section in draft.sections for b in section.blocks if b.key in LABELS]
        if len(keys) != len(set(keys)):
            raise ValueError("Picture replacement has ambiguous section destinations.")
    specs = {b.key: b for s in existing.sections for b in s.blocks}
    new_specs = {b.key: b for s in incoming.sections for b in s.blocks}
    context = (source_sha256, _digest(existing), _digest(incoming),
               _digest(previous) if previous else "", verified, profile_revision,
               snapshot_revision, incarnation)
    result = []
    for block in incoming.blocks:
        present = old.get(block.key)
        if (block.key not in LABELS or not present
                or not same_replacement_page_spec(specs.get(block.key), new_specs.get(block.key))):
            continue
        # The contact table is the contact block's own content, not foreign
        # narrative: it may ride along only when its content is identical, so
        # a Use decision changes the picture and nothing else.
        keep_tables = block.key == "contact_matrix" and _same_extra_tables(present, block)
        if (not _picture_shape(present, keep_tables=keep_tables)
                or not _picture_shape(block, keep_tables=keep_tables)
                or not _same_picture_text(present, block)):
            continue
        # Reuse the actual three-way policy: unchanged consumed source content
        # must not prompt again merely because a human edited the report later.
        narrow = lambda draft: replace(draft, blocks=tuple(b for b in draft.blocks if b.key == block.key)) if draft else None
        try:
            merge_starting_drafts(narrow(existing), narrow(incoming), narrow(previous), verified=verified)
        except ValueError:
            binding = hashlib.sha256(json.dumps((context, block.key, _digest(present), _digest(block))).encode()).hexdigest()
            result.append(ImageConflict(block.key, LABELS[block.key], present, block, binding))
    return tuple(result)


def apply_replacements(existing: ReportDraft, incoming: ReportDraft,
                       previous: ReportDraft | None, decisions: dict[str, str], **context) -> ReportDraft:
    """Validate every intent again, then replace detached blocks, not storage."""
    conflicts = {c.slot: c for c in image_conflicts(existing, incoming, previous, **context)}
    if any(slot not in conflicts or conflicts[slot].binding != binding for slot, binding in decisions.items()):
        raise ValueError("A picture or report changed after preview. Review both pictures again; your report is unchanged.")
    # Incoming is already built by the ordinary importer. Do not transplant old
    # reviews, captions, references or placement onto its independent occurrence.
    replacements = {slot: conflicts[slot].incoming for slot in decisions}
    return replace(existing, blocks=tuple(replacements.get(b.key, b) for b in existing.blocks))


def single_image_merge_refusals(existing: ReportDraft | None, incoming: ReportDraft,
                                previous: ReportDraft | None, *, verified: bool,
                                handled=(), cover_choice_explicit: bool = False) -> tuple[tuple[str, str], ...]:
    """Save-time single-image refusals no control in this review can resolve.

    Only the named page slots get an explicit comparison. Any other
    single-image slot (the cover photo) with independent pictures on both
    sides is refused by the ordinary merge guard at save time; surfacing that
    refusal in the readiness gate keeps Continue from being a dead click. The
    merge stays authoritative: these are its own refusals, raised by the same
    three-way call the save makes. ``cover_choice_explicit`` carries the
    review's explicit cover choice into that call, so the preflight
    evaluates the same policy the save will (#1334): an explicit choice
    that resolves a replay conflict clears here too, while a present saved
    cover keeps refusing under either flag value.
    """
    if existing is None:
        return ()
    from app.monthly_report_model import layout_blocks
    specs = {b.key: b for s in existing.sections for b in s.blocks} | {b.key: b for b in layout_blocks()}
    refusals = []
    for block in incoming.blocks:
        if block.key in handled:
            continue
        spec = specs.get(block.key)
        if spec is None or spec.type != "image_page":
            continue
        # Probe even when the report holds no block for the slot: with a
        # previous contribution the three-way merge can still refuse (a
        # changed selection against a consumed one), and the save would
        # raise that same refusal at Continue.
        narrow = lambda draft: (replace(draft, blocks=tuple(b for b in draft.blocks if b.key == block.key))
                                if draft is not None else None)
        try:
            merge_starting_drafts(narrow(existing), narrow(incoming), narrow(previous),
                                  verified=verified,
                                  cover_choice_explicit=cover_choice_explicit)
        except ValueError as exc:
            message = str(exc)
            if block.key == "cover_photo" and "single-image item" in message:
                message = ("This upload's cover photo cannot join the cover photo already saved in this "
                           "report. Nothing was changed. To use this upload's cover photo, first choose "
                           "No cover photograph in this report's Cover section, then continue; otherwise "
                           "keep the saved cover and clear this pending starting report review.")
            refusals.append((block.key, message))
    return tuple(refusals)


COVER_LEFT_BEHIND_NOTICE = (
    "This upload's cover photo is left behind; the cover photograph saved in this "
    "report stays. To use this upload's picture instead, choose it in the gallery "
    "and remove this report's saved photo when asked."
)

COVER_LEFT_BEHIND_OMIT_NOTICE = (
    "This upload's cover photo is left behind; this report's cover photograph is "
    "left out (No cover photograph). To use this upload's picture instead, "
    "choose it in the gallery."
)


def cover_photo_left_behind(existing: ReportDraft | None, incoming: ReportDraft,
                            previous: ReportDraft | None, *, verified: bool,
                            explicit_choice: bool) -> str:
    """Keep-saved default for an undecided cover collision (owner decision 2 Dec).

    Uploads are content-only when a design is saved: with no explicit gallery
    choice, an incoming cover photo that cannot join the saved one is left
    behind - the import proceeds and the saved cover stays. Returns the notice
    to show when that applies, else "". An explicit gallery choice (a picture
    or No cover photograph) still wins and keeps its own review guidance.
    """
    if explicit_choice or existing is None:
        return ""
    # A No-cover omission retains the left-out photo's hashes for recovery.
    # The slot is empty, so the merge no longer refuses (#1332), but an
    # undecided upload must not override that explicit No cover photograph
    # choice: leave the incoming photo behind until it is chosen.
    present = next((b for b in existing.blocks if b.key == "cover_photo"), None)
    incoming_cover = next((b for b in incoming.blocks if b.key == "cover_photo"), None)
    if (present is not None and present.source == "Omit" and present.asset_hashes
            and incoming_cover is not None and incoming_cover.source != "Omit"
            and incoming_cover.asset_hashes
            and incoming_cover.asset_hashes != present.asset_hashes):
        return COVER_LEFT_BEHIND_OMIT_NOTICE
    for slot, _ in single_image_merge_refusals(
            existing, incoming, previous, verified=verified,
            cover_choice_explicit=explicit_choice):
        if slot == "cover_photo":
            return COVER_LEFT_BEHIND_NOTICE
    return ""


ORG_CHART_LEFT_BEHIND_NOTICE = (
    "This upload's org chart differs from the chart saved in this report, so "
    "the saved chart stays. Replace it in the Organizational Chart section "
    "after import if the incoming chart is the current one."
)


def org_chart_left_behind(existing: ReportDraft | None, incoming: ReportDraft,
                          previous: ReportDraft | None, *, verified: bool) -> str:
    """Keep-saved default for a differing incoming org chart.

    The merge keeps the saved chart and leaves the incoming one behind, so
    the import proceeds; returns the notice to show when that applies.
    """
    if existing is None:
        return ""
    present = next((b for b in existing.blocks if b.key == "org_chart"), None)
    incoming_org = next((b for b in incoming.blocks if b.key == "org_chart"), None)
    if (present is not None and incoming_org is not None
            and present.source != "Omit" and incoming_org.source != "Omit"
            and ((present.org_nodes and incoming_org.asset_hashes)
                 or (incoming_org.org_nodes and present.asset_hashes)
                 or (present.org_nodes and incoming_org.org_nodes
                     and present.org_nodes != incoming_org.org_nodes))):
        return ORG_CHART_LEFT_BEHIND_NOTICE
    return ""


@contextmanager
def snapshot_guard(profile, period, expected_revision, expected_fingerprint):
    """Hold the existing snapshot writer lock through the final import commit.

    save_report_setup independently CAS-checks the library/profile manifest.
    The separate snapshot lock prevents a report edit racing its recorded
    bootstrap_snapshot_revision. No ordinary/default save path is changed.
    """
    from app import monthly_report_library as library
    with library._locked(library._profile_path(profile.contract, profile.key, snapshots=True)):
        current = library.load_snapshot(profile.contract, profile.key, period)
        if ((current.revision if current else 0) != expected_revision
                or (current.draft.fingerprint if current else "") != expected_fingerprint):
            raise ValueError("Another report version was saved after picture review. Reopen the current report; your draft and upload are unchanged.")
        yield
