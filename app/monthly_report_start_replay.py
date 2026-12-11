"""Replay an acknowledged Starting source without restoring report-only deletions."""

from dataclasses import replace
import re

from app.monthly_report_model import ReportDraft, ResolvedBlock, known_sections
from app.monthly_report_setup import MONTHLY_CARRYOVER_BLOCKS, merge_drafts



def same_replacement_page_spec(current, incoming):
    """Only guided optionality may differ for an exact non-brand page slot."""
    return (current is not None and incoming is not None
            and current.key in {"org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"}
            and current.type == "image_page"
            and replace(current, required=False) == replace(incoming, required=False))


def _content(block: ResolvedBlock | None):
    if block is None:
        return None
    # A saved review or carry label is not a new contribution from the source.
    # Retain all actual text, rows, captions, evidence and per-picture provenance.
    return replace(block, source="Omit" if block.source == "Omit" else "This month", reviewed_fingerprint="",
                   client_reviewed_fingerprint="", client_asset_reviews=(), client_asset_deferrals=())


def retain_automatic_logo_contributions(incoming: ReportDraft,
                                        previous: ReportDraft | None, *, verified: bool,
                                        inspection, plans, preferred_logos=()) -> ReportDraft:
    """Keep a consumed exact source logo when automatic setup uses saved art.

    The prior source contribution stays separate from the current human-edited
    report. Ordinary three-way replay can then preserve current edits/omission.
    A manually rebuilt review plan has no automatic skip receipt, so explicit
    deselection still uses the normal conservative recovery.
    """
    if previous is None or not verified:
        return incoming
    identity = lambda draft: (draft.profile.contract, draft.profile.key, draft.period)
    if identity(previous) != identity(incoming):
        return incoming
    plans = tuple(plans)
    items = {item.id: item for item in inspection.items}
    selected = {item_id for plan in plans for item_id in plan.get("selected", ())}
    existing_keys = {block.key for block in incoming.blocks}
    retained = []
    for role in ("brand_logo", "client_logo"):
        if role not in preferred_logos or role in existing_keys:
            continue
        skipped = {item_id for plan in plans
                   if plan.get("automatic") and not plan.get("omit")
                   and plan.get("source_sha256") == inspection.sha256
                   for item_id in plan.get("automatic_logo_skips", {}).get(role, ())
                   if item_id in items and items[item_id].kind == "image"
                   and items[item_id].suggested_slot == role}
        if not skipped or skipped & selected:
            continue
        prior = next((block for block in previous.blocks if block.key == role), None)
        references = {f"docx:{inspection.sha256}:{item_id}" for item_id in skipped}
        if (prior is not None and prior.asset_hashes and prior.references
                and set(prior.references) <= references):
            retained.append(prior)
    return _retain_contribution_blocks(incoming, previous, retained)


def retain_automatic_divider_contributions(incoming: ReportDraft,
                                           previous: ReportDraft | None, *, verified: bool,
                                           inspection, plans, native_design=False) -> ReportDraft:
    """Retain only an exact acknowledged native-owned divider contribution.

    The previous source receipt stays separate from the current report.
    Three-way replay preserves edits, omissions, clears, and removals.
    """
    if not native_design or previous is None or not verified:
        return incoming
    identity = lambda draft: (draft.profile.contract, draft.profile.key, draft.period)
    if identity(previous) != identity(incoming):
        return incoming
    plans = tuple(plans)
    items = {item.id: item for item in inspection.items}
    selected = {item_id for plan in plans for item_id in plan.get("selected", ())}
    existing_keys = {block.key for block in incoming.blocks}
    retained = []
    for role in ("divider_" + section.key for section in known_sections()):
        if role in existing_keys:
            continue
        skipped = {item_id for plan in plans
                   if plan.get("automatic") and not plan.get("omit")
                   and plan.get("source_sha256") == inspection.sha256
                   and plan.get("source_site_relation") == "same"
                   for item_id in plan.get("automatic_divider_skips", {}).get(role, ())
                   if item_id in items and items[item_id].kind == "image"
                   and items[item_id].suggested_slot == role}
        if not skipped or skipped & selected:
            continue
        prior = next((block for block in previous.blocks if block.key == role), None)
        references = {f"docx:{inspection.sha256}:{item_id}" for item_id in skipped}
        if (prior is not None and prior.source != "Omit" and prior.asset_hashes
                and prior.references and set(prior.references) <= references):
            retained.append(prior)
    return _retain_contribution_blocks(incoming, previous, retained)


def _retain_contribution_blocks(incoming, previous, retained):
    if not retained:
        return incoming
    blocks = list(incoming.blocks)
    prior_order = tuple(block.key for block in previous.blocks)
    for block in retained:
        successors = set(prior_order[prior_order.index(block.key) + 1:])
        position = next((index for index, present in enumerate(blocks)
                         if present.key in successors), len(blocks))
        blocks.insert(position, block)
    return replace(incoming, blocks=tuple(blocks))


_CAPITAL_TABLE_KEYS = frozenset({"capital_renewal", "end_of_life"})
_DOCX_TABLE_REFERENCE = re.compile(r"docx:[0-9a-f]{64}:item-[0-9]{4,}")


def _guard_carried_capital_tables(existing: ReportDraft, incoming: ReportDraft) -> None:
    """Do not append an old table over a carried correction without a receipt.

    Starting contributions are month-scoped. A carried table still identifies
    its immutable source occurrence, but that identity alone cannot reconcile
    competing report/source-review edits. Unchanged tables use the normal
    idempotent merge. Changed/omitted ones require the existing report editor;
    a verified same-month contribution still uses the three-way path below.
    """
    current = {block.key: block for block in existing.blocks}
    capital = next((section for section in existing.sections if section.key == "capital"), None)

    def occurrences(block):
        result = {}
        for table in block.extra_tables:
            if (isinstance(table.reference, str) and table.reference in block.references
                    and _DOCX_TABLE_REFERENCE.fullmatch(table.reference)):
                result.setdefault(table.reference, []).append(table)
        return result

    for block in incoming.blocks:
        if block.key not in _CAPITAL_TABLE_KEYS or block.key not in current:
            continue
        present = current[block.key]
        old_tables, new_tables = occurrences(present), occurrences(block)
        shared = old_tables.keys() & new_tables.keys()
        if not shared:
            continue  # Never infer identity from row text, labels or business IDs.
        if existing.profile.facilities != incoming.profile.facilities:
            raise ValueError(
                "Capital source tables belong to different selected sites. "
                "Reopen the intended report; your report and original are unchanged."
            )
        changed = any(len(old_tables[ref]) != 1 or len(new_tables[ref]) != 1
                      or old_tables[ref][0] != new_tables[ref][0] for ref in shared)
        # A source table and its prose can share the same section block. An
        # appended old paragraph must not resurrect a deliberate clear/edit.
        changed_notes = bool(block.text.strip() and block.text.strip() not in present.text)
        if (changed or changed_notes or present.source == "Omit"
                or capital is not None and not capital.included):
            label = "Capital renewal" if block.key == "capital_renewal" else "Capital end-of-life schedule"
            raise ValueError(
                f"{label} already contains edits or an exclusion for this exact source table. "
                "Keep your current report and edit the current list instead of reimporting this table. "
                "Your report and original are unchanged; no duplicate rows were added."
            )


def merge_starting_drafts(existing: ReportDraft | None, incoming: ReportDraft,
                          previous: ReportDraft | None = None, *, verified: bool = True,
                          cover_choice_explicit: bool = False, project_contribution=None, project_previous=None) -> ReportDraft:
    """Three-way, report-scoped replay; unrelated sources use the normal merge.

    ``previous`` is the last acknowledged contribution from these exact bytes
    to this profile/month, not the current edited report. Unchanged source
    items stay consumed even when their current report block is blank/missing.
    Concurrent changes in both the report and its source review need a named
    correction, never an automatic overwrite or resurrection.
    """
    def project_all(draft, present=()):
        if project_contribution is None:
            return draft
        by_key = {block.key: block for block in present if block.source != "Omit"}
        return replace(draft, blocks=tuple(project_contribution(block, by_key.get(block.key))
                                           for block in draft.blocks))

    def project(block):
        return project_contribution(block) if block is not None and project_contribution else block

    if existing is None:
        return merge_drafts(existing, project_all(incoming))
    identity = lambda d: (d.profile.contract, d.profile.key, d.period)
    if identity(existing) != identity(incoming) or previous is not None and identity(previous) != identity(incoming):
        raise ValueError("Starting report replay belongs to different sites or a different month.")

    omission = next((block for block in incoming.blocks if block.key == "cover_photo" and block.source == "Omit"), None)
    present_photo = next((block for block in existing.blocks if block.key == "cover_photo"), None)
    if omission and present_photo:
        old_photo = next((block for block in previous.blocks if block.key == "cover_photo"), None) if previous else None
        unchanged_omission = verified and _content(omission) == _content(old_photo)
        populated = present_photo.source != "Omit" and bool(
            present_photo.asset_hashes or present_photo.text.strip() or present_photo.rows
            or present_photo.org_nodes or any(table.rows for table in present_photo.extra_tables))
        if populated and not unchanged_omission:
            raise ValueError(
                "Cover photo is still in this report, but the Starting review chooses No cover photograph. "
                "Your report and original are unchanged. Choose No cover photograph in this report first, "
                "or keep the earlier source selection before importing again."
            )
        if not populated:
            # An already omitted picture can retain hashes for report-level
            # recovery. Do not replace it with the source's empty Omit payload.
            retained = replace(present_photo, source="Omit")
            existing = replace(existing, blocks=tuple(retained if block.key == "cover_photo" else block for block in existing.blocks))
            incoming = replace(incoming, blocks=tuple(block for block in incoming.blocks if block.key != "cover_photo"))
    # Org-chart keep-saved default: a differing incoming chart must not
    # dead-end the import (its own refusal says to replace the chart after
    # import, which the refusal itself made impossible). Drop the incoming
    # chart block so the saved chart stays; the review shows a notice.
    present_org = next((block for block in existing.blocks if block.key == "org_chart"), None)
    incoming_org = next((block for block in incoming.blocks if block.key == "org_chart"), None)
    if (present_org is not None and incoming_org is not None
            and present_org.source != "Omit" and incoming_org.source != "Omit"
            and ((present_org.org_nodes and incoming_org.asset_hashes)
                 or (incoming_org.org_nodes and present_org.asset_hashes)
                 or (present_org.org_nodes and incoming_org.org_nodes
                     and present_org.org_nodes != incoming_org.org_nodes))):
        incoming = replace(incoming, blocks=tuple(
            block for block in incoming.blocks if block.key != "org_chart"))
    if previous is None:
        _guard_carried_capital_tables(existing, incoming)
        return merge_drafts(existing, project_all(incoming, existing.blocks))

    prior = {b.key: b for b in previous.blocks}
    current = {b.key: b for b in existing.blocks}
    previous_specs = {b.key: b for s in previous.sections for b in s.blocks}
    current_specs = {b.key: b for s in existing.sections for b in s.blocks}
    incoming_specs = {b.key: b for s in incoming.sections for b in s.blocks}
    additions, replacements, reselected_tables = [], {}, {}
    # A receipt proves what the source contained, not sole ownership of equal
    # report content: generic merging may have deduplicated earlier human text.
    # Do not silently acknowledge a blank source review while retaining that
    # content, or delete it by guessing ownership. Clear/omit it explicitly in
    # the report editor first; an already blank/omitted block stays unchanged.
    incoming_keys = {b.key for b in incoming.blocks}
    for key in prior:
        if key in incoming_keys:
            continue
        # Monthly blocks are never a Starting review's contribution:
        # monthly work starts fresh, so its absence from the repeated
        # review is not a deselection. Existing monthly content is the
        # operator's own work and stays untouched.
        if key in MONTHLY_CARRYOVER_BLOCKS:
            continue
        present = current.get(key)
        # Retaining table headings is not retaining monthly rows. The normal
        # editor keeps the schema after deleting every row; it must not make
        # the named Clear recovery impossible. Populated rows still block.
        populated = present is not None and present.source != "Omit" and bool(
            present.text.strip() or present.rows or present.asset_hashes
            or present.org_nodes or any(table.rows for table in present.extra_tables)
            or present.ai_paragraphs)
        # Imported footer text also lives outside the block in address_line.
        # Native generators use that value even when the block is absent.
        footer_remaining = key == "footer_text" and bool(existing.address_line.strip())
        if populated or footer_remaining:
            label = key.replace("_", " ").capitalize()
            raise ValueError(
                f"{label} is still in this report, but the repeated Starting review leaves it out. "
                "Your report and original are unchanged. Clear or omit this content in the report editor "
                "before importing again, or keep the earlier source selection."
            )
    for block in incoming.blocks:
        if (block.key == "cover_photo" and cover_choice_explicit
                and block.source != "Omit" and block.asset_hashes):
            # An explicit gallery choice after No cover photograph wins over
            # the omission (#1332). Three-way replay otherwise preserves the
            # omission: an unchanged source cover is skipped as consumed, and
            # a cover absent from the receipt is consumed without importing.
            # A present saved cover is untouched here; its refusal guidance
            # (choose No cover photograph first) still governs.
            present = current.get("cover_photo")
            if present is None:
                additions.append(block)
                continue
            if present.source == "Omit":
                replacements[block.key] = block
                continue
        old = prior.get(block.key)
        if old is None:
            present = current.get(block.key)
            if present is not None and present.source == "Omit":
                # A deselected receipt has no block, but the report may retain
                # omitted human work. Consume this source selection without
                # letting generic merging replace or re-include that work.
                continue
            if present is not None and present.source != "Omit":
                # A deselected receipt has no block, while the report editor
                # retains empty table schemas after Clear. Explicitly selecting
                # that same source table again fills its empty slot, rather
                # than appending a second table beside the stale schema. Only
                # exact nonempty source identities qualify: other empty tables
                # and every populated table remain normal additive content.
                selected = {table.reference for table in block.extra_tables if table.reference}
                tables = tuple(table for table in present.extra_tables
                               if table.rows or not table.reference or table.reference not in selected)
                if tables != present.extra_tables:
                    reselected_tables[block.key] = replace(present, extra_tables=tables)
            additions.append(block)
            continue
        same_source = (_content(block) == _content(old)
                       and incoming_specs.get(block.key) == previous_specs.get(block.key))
        if same_source and (project_previous is None or project_previous(old) == project(block)):
            continue
        present = current.get(block.key)
        # Native output also consumes address_line. A footer block matching
        # the prior source does not prove that independently edited value is
        # unchanged; the guided editor would copy a replacement block over it.
        address_compatible = (block.key != "footer_text" or existing.address_line in (
            previous.address_line, "" if block.source == "Omit" else block.text))
        if (_content(present) == _content(project(block))
                and (current_specs.get(block.key) == incoming_specs.get(block.key)
                     or same_replacement_page_spec(current_specs.get(block.key), incoming_specs.get(block.key)))
                and address_compatible):
            continue
        old_output = project_previous(old) if project_previous else project(old)
        unchanged_report = (_content(present) == _content(old_output)
                            and current_specs.get(block.key) == previous_specs.get(block.key)
                            and address_compatible)
        if not verified or not unchanged_report:
            label = block.key.replace("_", " ").capitalize()
            raise ValueError(
                f"{label} differs between this report and the repeated Starting report review. "
                "Your report and original are unchanged. Keep the earlier source selection, "
                "or make this correction directly in the report editor before importing again."
            )
        # An explicit changed source-review choice can replace only its own
        # unchanged contribution, never a block with intervening report edits.
        replacements[block.key] = project(block)

    revised = replace(existing, blocks=tuple(replacements.get(b.key, reselected_tables.get(b.key, b))
                                             for b in existing.blocks),
                      sections=tuple(replace(s, blocks=tuple(
                          incoming_specs[b.key] if b.key in replacements and b.key in incoming_specs else b
                          for b in s.blocks)) for s in existing.sections))
    if not additions:
        return revised
    keys = {b.key for b in additions}
    delta = replace(incoming, blocks=tuple(additions), sections=tuple(
        replace(s, blocks=tuple(b for b in s.blocks if b.key in keys)) for s in incoming.sections))
    return merge_drafts(revised, project_all(delta, revised.blocks))
