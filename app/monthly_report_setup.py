"""Conservative report setup and continuation; a cover is never date evidence for a page."""

from __future__ import annotations

import calendar
from collections import Counter
from dataclasses import replace
from datetime import date
import re

from app.monthly_report_checks import stale_period_mentions
from app.monthly_report_import import DocxInspection, ImportMapping, _heading
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, default_sections, known_sections, layout_blocks
from app.monthly_report_asset_review import asset_fingerprint, normalize_asset_reviews as normalize_asset_reviews, pending_asset_indexes, preserve_asset_reviews


MONTHLY_BLOCKS = frozenset({"work_orders", "activity_summary", "improvements", "mbcx_report", "service_calls",
                          "vendor_reports", "water_monthly_update", "water_reports", "training_summary", "accounts_receivable", "accounts_receivable_notes"})
PAGE_BLOCKS = frozenset({"vendor_reports", "water_reports", "mbcx_report"})
PERIOD_REVIEW_BLOCKS = frozenset({"utility_analysis", "mbcx_status", "equipment_issues", "equipment_issues_evidence"})
# This set controls starting-report import. Its proposal handling still needs
# an item-level, review-bound carry path; saved-report rollover handles that
# register separately. Ordinary monthly work starts fresh.
MONTHLY_CARRYOVER_BLOCKS = MONTHLY_BLOCKS | PERIOD_REVIEW_BLOCKS | {"proposals"}
DECISIONS = ("Needs review", "Keep in report", "Save for reference", "Exclude from this draft")


class WorkOrderRolloverError(ValueError):
    """A prior report cannot be reused without verified grid and site identity."""


def suggested_period(today: date) -> ReportPeriod:
    """During closeout (1–10) suggest last month, otherwise the current month."""
    return ReportPeriod.previous(today) if today.day <= 10 else ReportPeriod(today.year, today.month)


def month_selector(field, prefix: str, default: ReportPeriod, *, label: str = "Reporting") -> ReportPeriod:
    """One month-and-year control, so changing the period is one rerun.

    The chosen month and year are mirrored to the plain `<prefix>_month_number`
    and `<prefix>_year` session keys that the rest of the report reads.
    """
    import streamlit as st
    from app.monthly_report_native_loading import reserve_period_selector
    month_key, year_key = field(prefix + "_month_number", default.month), field(prefix + "_year", default.year)
    options = [(year, month) for year in range(default.year + 5, 1999, -1) for month in range(12, 0, -1)]
    period_key = prefix + "_period"
    kept = (st.session_state.get(year_key), st.session_state.get(month_key))
    mirror_key = period_key + "_mirror"
    if kept in options and kept != st.session_state.get(mirror_key):
        # Another part of the app set the plain month/year (a saved report, a
        # restored session): the control follows it.
        st.session_state[period_key] = kept
    elif st.session_state.get(period_key) not in options:
        st.session_state[period_key] = kept if kept in options else (default.year, default.month)
    # An older upload run may have queued a scope switch. Never apply it.
    st.session_state.pop(month_key + "_inferred", None)
    reserve_period_selector(period_key, label + " month")
    year, month = st.selectbox(label + " month", options, index=options.index(st.session_state[period_key]),
                               format_func=lambda item: calendar.month_name[item[1]] + " " + str(item[0]),
                               key=period_key)
    st.session_state[year_key], st.session_state[month_key] = year, month
    st.session_state[mirror_key] = (year, month)
    return ReportPeriod(year, month)


def native_index(options, key):
    """Declare the kept choice as the browser's own default, not option 0.

    After a reload the browser can re-register a select from its declared
    default before it reports the restored choice. Option 0 then replaced
    the report period (January 2000) on the next ordinary click.
    """
    import streamlit as st
    value = st.session_state.get(key)
    return options.index(value) if value in options else 0


def report_period_findings(inspection, period):
    """Describe body evidence without classifying a whole mixed report by its cover."""
    monthly_sections = {"activity", "maintenance", "water", "mbcx", "training"}
    month = calendar.month_name[period.month]
    abbreviation = "Sep(?:t)?" if period.month == 9 else re.escape(month[:3])
    numeric_month = f"0?{period.month}" if period.month < 10 else str(period.month)
    current_pattern = re.compile(
        rf"\b(?:{month}|{abbreviation}\.?)\s+{period.year}\b|"
        rf"\b{period.year}-{period.month:02d}-\d{{2}}\b|"
        rf"\b{numeric_month}/\d{{1,2}}/{period.year}\b|"
        rf"(?<![\w/\\.-]){numeric_month}/{period.year}(?![\w/\\-]|\.\d)", re.I)
    current = older = images = 0
    for item in inspection.items:
        if item.section not in monthly_sections:
            continue
        if item.kind == "image":
            images += 1
            continue  # nearby text/captions cannot establish an image's service date
        if item.kind not in ("text", "table"):
            continue
        text = "\n".join((item.text, *(" ".join(row) for row in item.rows)))
        current += bool(current_pattern.search(text))
        older += bool(stale_period_mentions(text, period.year, period.month))
    return {"current": current, "older": older, "images": images}


def suggested_mappings(inspection: DocxInspection) -> tuple[ImportMapping, ...]:
    """Ambiguous single-image/table destinations stay unmatched, not last-one-wins."""
    specs = {b.key: b for s in known_sections() for b in s.blocks} | {b.key: b for b in layout_blocks()}
    counts = Counter(i.suggested_slot for i in inspection.items if i.kind in ("image", "table"))
    result = []
    for item in inspection.items:
        spec = specs.get(item.suggested_slot)
        if not spec or item.kind not in ("image", "table", "text"):
            continue
        if counts[spec.key] > 1 and (spec.type == "image_page" or item.kind == "table"):
            continue
        if (item.kind == "image" and spec.type not in ("image_page", "image_grid", "pdf_pages") or
                item.kind == "text" and spec.type not in ("rich_text", "stock_text") or
                item.kind == "table" and spec.type not in ("table", "work_order_grid") and spec.key != "contact_matrix"):
            continue
        result.append(ImportMapping(item.id, spec.key))
    return tuple(result)


def item_findings(item, period: ReportPeriod, image_text: str = "") -> tuple[str, ...]:
    text = "\n".join((item.text, *(" ".join(row) for row in item.rows), image_text))
    findings = []
    stale = stale_period_mentions(text, period.year, period.month)
    if stale:
        findings.append("Other-month/date references: " + ", ".join(stale))
    if item.kind == "image" and not image_text.strip():
        findings.append("Image content has not been read. A nearby heading or cover date does not date this image.")
    if item.suggested_slot in MONTHLY_BLOCKS and not re.search(r"\d{4}|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)", text, re.I):
        findings.append("No reliable month established; undated does not mean old.")
    if item.kind == "unsupported":
        findings.append("Unsupported content: retained in the original; inspect it before deciding whether it belongs in the output.")
    return tuple(findings)


def initial_decision(item, mapped: bool, period: ReportPeriod) -> str:
    if item.suggested_slot in MONTHLY_BLOCKS or item_findings(item, period) or item.kind == "unsupported":
        return "Needs review"
    if not mapped and not (item.kind == "text" and _heading(item.text)):
        return "Needs review"  # Unmatched new work must not default out of the output.
    return "Keep in report" if mapped else "Save for reference"


def design_profile(profile, inspection, mappings, overrides=()):
    """Persist confirmed logical order without treating Word section counts as a design."""
    destinations = {m.item_id: m.slot for m in mappings}
    actual = {item.section for item in inspection.items}
    skeleton = tuple(s for s in known_sections() if (s.key != "accounts_receivable" or s.key in actual)
                     and (s.key != "rfi" or "accounts_receivable" not in actual or "rfi" in actual))
    owner = {b.key: s.key for s in skeleton for b in s.blocks}
    found, order, block_order, included = {}, [], {}, set()
    for item in inspection.items:
        slot = destinations.get(item.id)
        # Layout text/images do not belong to the last body section seen by
        # the XML inspector. Never insert footer/logo keys into section order.
        if item.part != "word/document.xml" or (slot and slot not in owner):
            continue
        section = owner.get(slot, item.section)
        if section not in {s.key for s in skeleton}:
            continue
        if slot and section not in order:
            order.append(section)
        if slot:
            included.add(section)
        if item.kind == "text" and (_heading(item.text) == section or item.note == "Native section heading") and section not in found:
            if section not in order:
                order.append(section)
            # Floating text boxes can put an address footer, heading and large
            # decorative section number in the same XML paragraph. Recognizing
            # a section does not make that whole paragraph a usable title.
            title = re.sub(r"^\s*(?:Section\s+)?\d+[.\s:–-]*", "", item.text, flags=re.I).strip()
            title = re.sub(r"[\s\n]+\d+[.\s]*$", "", title).strip()
            if _heading(item.text) != section or not title or len(title) > 90 or re.search(r"[\d@|\n]", title):
                title = next(s.title for s in skeleton if s.key == section)
            found[section] = title
        if slot:
            block_order.setdefault(section, [])
            if slot not in block_order[section]:
                block_order[section].append(slot)
    for s in skeleton:
        if s.key not in order:
            order.append(s.key)
        block_order.setdefault(s.key, [])
        if (s.key == "water" and "water_reports" in block_order[s.key]
                and "water_monthly_update" not in block_order[s.key]):
            # A missing optional slot is a new default, not a user-selected
            # trailing update. Preserve order when both slots were mapped.
            block_order[s.key].insert(block_order[s.key].index("water_reports"), "water_monthly_update")
        block_order[s.key].extend(b.key for b in s.blocks if b.key not in block_order[s.key])
    # The RFI Matrix appendix is included by default even when the imported
    # report had none (owner decision, 11 Dec 2026); it can still be removed.
    return replace(profile, section_order=tuple(order), excluded_sections=tuple(
                       s.key for s in skeleton if s.key not in included and s.key != "rfi"),
                   section_titles=tuple(found.items()), section_block_order=tuple((k, tuple(v)) for k, v in block_order.items()),
                   block_overrides=overrides, imported_from=inspection.sha256)


def _contains_narrative_fragment(text: str, fragment: str) -> bool:
    """Match a whole contribution without normalizing its internal wording."""
    fragment = fragment.strip()
    if not fragment:
        return True

    def boundary(position, step):
        # Imports join contributions with blank lines. A soft line break or
        # inline quotation does not establish a complete existing contribution.
        newlines = 0
        while 0 <= position < len(text) and text[position].isspace():
            newlines += text[position] == "\n"
            if newlines >= 2:
                return True
            position += step
        return not 0 <= position < len(text)

    start = text.find(fragment)
    if start < 0:
        return False
    if boundary(start - 1, -1) and boundary(start + len(fragment), 1):
        return True

    # Continue overlapping matches without rescanning long repeated fragments.
    # Each entry is the length of that prefix's matching proper suffix.
    overlaps = [0] * len(fragment)
    matched = 0
    for position in range(1, len(fragment)):
        while matched and fragment[position] != fragment[matched]:
            matched = overlaps[matched - 1]
        if fragment[position] == fragment[matched]:
            matched += 1
        overlaps[position] = matched

    matched = overlaps[-1]
    for position in range(start + len(fragment), len(text)):
        while matched and text[position] != fragment[matched]:
            matched = overlaps[matched - 1]
        if text[position] == fragment[matched]:
            matched += 1
        if matched == len(fragment):
            start = position + 1 - len(fragment)
            if boundary(start - 1, -1) and boundary(position + 1, 1):
                return True
            matched = overlaps[matched - 1]
    return False


def _new_extra_tables(existing, incoming):
    """Incoming tables not already carried, by content or by source item.

    A table keeps its source reference and rows when headings are added to
    it (for example positional headings on a headerless continuation).
    Appending the original beside the edited copy would carry that source
    item twice. A table with the same reference but different rows is a
    distinct edit and stays on the generic merge path.
    """
    carried = {(t.reference, t.rows) for t in existing.extra_tables if t.reference}
    return tuple(t for t in incoming.extra_tables
                 if t not in existing.extra_tables and (t.reference, t.rows) not in carried)


def merge_blocks(existing: ResolvedBlock | None, incoming: ResolvedBlock) -> ResolvedBlock:
    """Merge evidence into a partial draft without replacing another editor's work."""
    if existing is None or existing.source == "Omit":
        return incoming
    if (incoming.fingerprint == existing.fingerprint
            and all(asset_fingerprint(incoming, n) == asset_fingerprint(existing, n)
                    for n in range(len(existing.asset_hashes)))):
        return preserve_asset_reviews(incoming, existing)
    if ((existing.org_nodes and incoming.asset_hashes) or (incoming.org_nodes and existing.asset_hashes)
            or (existing.org_nodes and incoming.org_nodes and existing.org_nodes != incoming.org_nodes)):
        raise ValueError("The incoming report has a different org chart. Keep it for reference and explicitly replace the existing chart after import; neither chart was overwritten.")
    text = existing.text
    if not _contains_narrative_fragment(text, incoming.text):
        text = "\n\n".join(t for t in (text, incoming.text) if t)
    from app.monthly_report_asset_instances import merge_picture_occurrences, with_asset_instances
    images, captions, instances = merge_picture_occurrences(
        existing, incoming, preserve_source_page_order=(
            existing.key == incoming.key == "water_reports"
            and not existing.manual_page_order and not incoming.manual_page_order),
        manual_page_order=existing.manual_page_order or incoming.manual_page_order)
    merged = replace(existing, source="This month", text=text,
                   rows=existing.rows + tuple(r for r in incoming.rows if r not in existing.rows),
                   asset_hashes=images, asset_captions=captions,
                   references=tuple(dict.fromkeys((*existing.references, *incoming.references))),
                   extra_tables=existing.extra_tables + _new_extra_tables(existing, incoming),
                   org_nodes=existing.org_nodes or incoming.org_nodes,
                   manual_page_order=existing.manual_page_order or incoming.manual_page_order,
                   photos_per_page=existing.photos_per_page if existing.asset_hashes else incoming.photos_per_page,
                   ai_written=existing.ai_written or incoming.ai_written, reviewed_fingerprint="", client_reviewed_fingerprint="")
    # Each occurrence keeps only its own source/page context. The immutable
    # bytes can be reused without transferring ownership of a human photograph.
    merged = with_asset_instances(merged, instances)
    merged = preserve_asset_reviews(existing, merged)
    merged = preserve_asset_reviews(incoming, merged)
    # Empty placeholders and repeated imports must not demand another review of
    # an unchanged approved page. Transfer approval only for identical content,
    # allowing the internal carry-forward label to become "This month".
    # New references, text, captions or assets continue to invalidate approval.
    # Stamp the final occurrence-bound fingerprint only after every retained
    # picture's actual provenance and approval have been reconciled.
    for reviewed in (existing, incoming):
        reviewed_captions = reviewed.asset_captions + ("",) * (len(reviewed.asset_hashes) - len(reviewed.asset_captions))
        if (reviewed.client_reviewed_fingerprint == reviewed.fingerprint
                and not pending_asset_indexes(merged)
                and replace(merged, client_asset_reviews=(), client_asset_deferrals=(), asset_provenance=(), asset_instances=())
                == replace(reviewed, source=merged.source, asset_captions=reviewed_captions,
                           reviewed_fingerprint="", client_reviewed_fingerprint="",
                           client_asset_reviews=(), client_asset_deferrals=(), asset_provenance=(), asset_instances=())):
            merged = replace(merged, client_reviewed_fingerprint=merged.fingerprint)
            break
    return merged


def merge_report_block(existing: ResolvedBlock | None, incoming: ResolvedBlock,
                       old_spec: BlockSpec | None, new_spec: BlockSpec | None, *, profile=None) -> ResolvedBlock:
    """Merge known CMMS rows by identity without silently duplicating corrections.

    Imported tables can use arbitrary schemas, so column positions are trusted
    only for the complete column identities emitted by the CMMS mapper. A blank
    cell may acquire a value; conflicting known values require an explicit edit.
    This function is pure so callers can validate a whole upload before applying it.
    """
    schemas = {
        "service_calls": ("table", ("facility", "wo", "finished", "area", "task", "tag"), (0, 1)),
        "work_orders": ("work_order_grid", ("month", "facility", "pm", "cm", "total"), (0, 1)),
    }
    schema = schemas.get(incoming.key)
    if existing is None or existing.source == "Omit" or not schema or not old_spec or not new_spec:
        return merge_blocks(existing, incoming)
    kind, columns, identity_columns = schema
    if (existing.key != incoming.key or any(
            spec.key != incoming.key or spec.type != kind or tuple(c.key for c in spec.columns) != columns
            for spec in (old_spec, new_spec))):
        return merge_blocks(existing, incoming)
    # A mapper with no accepted service row has nothing to attach. Keeping
    # its broad reference here would retroactively cite independent saved rows.
    if incoming.key == "service_calls" and not incoming.rows:
        return existing
    if any(len(row) != len(columns) for row in (*existing.rows, *incoming.rows)):
        raise ValueError("The saved or uploaded work-order table has incomplete columns. Check its rows before adding; nothing was replaced.")
    rows, identities = [], {}
    for row in (*existing.rows, *incoming.rows):
        identity = tuple(" ".join(row[n].casefold().split()) for n in identity_columns)
        # An unfinished manually entered row is not evidence of the same work.
        if not all(identity):
            if row not in rows:
                rows.append(row)
            continue
        if identity not in identities:
            identities[identity] = len(rows)
            rows.append(row)
            continue
        index = identities[identity]
        saved = rows[index]
        differences = [n for n in range(len(columns)) if n not in identity_columns
                       and saved[n].strip() and row[n].strip() and saved[n].strip() != row[n].strip()]
        if differences:
            fields = ", ".join(old_spec.columns[n].title for n in differences)
            label = (f"service-call rows for {saved[0]}, WO {saved[1]}" if incoming.key == "service_calls"
                     else f"work-order totals for {saved[0]} at {saved[1]}")
            raise ValueError(f"Conflicting {label} ({fields}). Check the saved table and uploaded export before adding; nothing was replaced.")
        rows[index] = tuple(old if old.strip() else new for old, new in zip(saved, row))
    if incoming.key == "service_calls" and profile is not None:
        from app.monthly_report_source_scope import carry_independent_service_rows
        incoming = carry_independent_service_rows(existing, incoming, tuple(c.title for c in new_spec.columns), profile)
    merged = merge_blocks(existing, incoming)
    if tuple(rows) == merged.rows:
        return merged
    return replace(merged, rows=tuple(rows), reviewed_fingerprint="", client_reviewed_fingerprint="")


def _aligned_contact_rows(existing: BlockSpec | None, incoming: BlockSpec, rows):
    """Match complete, unambiguous headings; importer-generated keys are not a schema.

    Do not guess synonyms or trim away unfamiliar columns. A genuinely changed
    set of headings still needs explicit mapping before it can join saved rows.
    """
    if existing is None or existing.type != "table" or incoming.type != "table":
        return None
    old_titles = tuple(" ".join(c.title.casefold().split()) for c in existing.columns)
    new_titles = tuple(" ".join(c.title.casefold().split()) for c in incoming.columns)
    if (not old_titles or "" in old_titles or "" in new_titles
            or len(set(old_titles)) != len(old_titles) or len(set(new_titles)) != len(new_titles)
            or set(old_titles) != set(new_titles)):
        return None
    order = tuple(new_titles.index(title) for title in old_titles)
    if (any(old.type != incoming.columns[index].type for old, index in zip(existing.columns, order))
            or any(len(row) > len(new_titles) for row in rows)):
        return None
    return tuple(tuple(row[index] if index < len(row) else "" for index in order) for row in rows)


def merge_drafts(existing: ReportDraft | None, incoming: ReportDraft) -> ReportDraft:
    if existing is None:
        return incoming
    if (existing.profile.contract, existing.profile.key, existing.period) != (incoming.profile.contract, incoming.profile.key, incoming.period):
        raise ValueError("Only merge drafts for the same confirmed profile and month.")
    old_specs = {b.key: b for s in existing.sections for b in s.blocks} | {b.key: b for b in layout_blocks()}
    old_blocks = {b.key: b for b in existing.blocks}
    occupied = {b.key for b in existing.blocks if b.text.strip() or b.rows or b.asset_hashes or b.org_nodes or b.extra_tables}
    new_specs = {b.key: b for s in incoming.sections for b in s.blocks}
    incoming_blocks = {b.key: b for b in incoming.blocks}
    for s in incoming.sections:
        for spec in s.blocks:
            old = old_blocks.get(spec.key)
            block = incoming_blocks.get(spec.key)
            # A partial import also carries unused template specifications.
            # Those cannot conflict with a contact table reviewed in this draft.
            if not (old and old.rows and block and block.rows) or old_specs.get(spec.key) == spec:
                continue
            rows = _aligned_contact_rows(old_specs.get(spec.key), spec, block.rows) if spec.key == "contact_matrix" else None
            if rows is None:
                raise ValueError("Imported table columns differ from the saved report. Review the table mapping; existing work was not changed.")
            incoming_blocks[spec.key] = replace(block, rows=rows)
    for block in incoming.blocks:
        block = incoming_blocks[block.key]
        old = old_blocks.get(block.key)
        spec = old_specs.get(block.key)
        # An omitted picture is not an occupying one: "No cover photograph"
        # retains the saved hashes for recovery, but the slot is empty, so an
        # incoming picture joins it instead of colliding with it (#1332).
        # merge_blocks already returns the incoming block for an Omit slot.
        if old and old.source != "Omit" and spec and spec.type == "image_page" and old.asset_hashes and block.asset_hashes and old.asset_hashes != block.asset_hashes:
            raise ValueError("Two different images target a single-image item. Keep the existing one and save the incoming image for reference, then explicitly replace it after import.")
        merged = merge_blocks(old_blocks.get(block.key), block)
        if spec and spec.type == "image_page" and len(merged.asset_hashes) > 1:
            raise ValueError(
                "Independent picture occurrences target a single-image item "
                f"({block.key}: {len(merged.asset_hashes)} pictures). "
                "Keep the existing report unchanged and explicitly choose its incoming page "
                "before importing again; no picture or saved report was replaced."
            )
        old_blocks[block.key] = merged
    incoming_sections = {s.key: s for s in incoming.sections}
    sections = tuple(replace(s, included=s.included or incoming_sections.get(s.key, s).included,
                             blocks=tuple(new_specs.get(b.key, b) if b.key not in occupied else b for b in s.blocks)) for s in existing.sections)
    return replace(existing, blocks=tuple(old_blocks.values()), sections=sections)


def _leave_out_plain_status(status: ResolvedBlock) -> ResolvedBlock:
    """Owner decision (25 Nov 2026): MBCx has no free-text status box.

    A plain note saved earlier or carried from an earlier month has no editor,
    so it is left out of the report rather than printed unchecked. Its text
    stays in the draft and history; nothing is deleted.
    """
    if not status.ai_paragraphs and status.source != "Omit" and status.text.strip():
        return replace(status, source="Omit", reviewed_fingerprint="", client_reviewed_fingerprint="")
    return status


def normalize_mbcx(draft: ReportDraft) -> ReportDraft:
    """Separate legacy MBCx wording from monthly pages on a detached draft.

    Saved snapshots remain immutable. References stay with the pages as well as
    the copied text because legacy blocks do not identify which reference backs
    which part. Changed review fingerprints are deliberately invalidated.
    """
    section = next((s for s in draft.sections if s.key == "mbcx"), None)
    if not section or not any(b.key == "mbcx_report" for b in section.blocks):
        return replace(draft, blocks=tuple(_leave_out_plain_status(b) if b.key == "mbcx_status" else b
                                           for b in draft.blocks))
    status_spec = next(b for s in default_sections() if s.key == "mbcx" for b in s.blocks if b.key == "mbcx_status")
    specs = section.blocks
    if not any(b.key == "mbcx_status" for b in specs):
        index = next(n for n, b in enumerate(specs) if b.key == "mbcx_report")
        specs = (*specs[:index], status_spec, *specs[index:])
    blocks = {b.key: b for b in draft.blocks}
    legacy = blocks.get("mbcx_report")
    status = blocks.get("mbcx_status")
    if legacy and (legacy.text.strip() or legacy.ai_paragraphs):
        # Conflicting explicit omissions cannot safely become one combined note.
        # Retain both blocks untouched so no excluded text is silently revived.
        conflicting_omission = bool(status and status.text.strip()
                                    and (status.source == "Omit") != (legacy.source == "Omit"))
        if not conflicting_omission:
            incoming = ResolvedBlock(
                "mbcx_status", legacy.source, text=legacy.text, references=legacy.references,
                ai_written=legacy.ai_written, ai_paragraphs=legacy.ai_paragraphs,
                ai_evidence_fingerprint=legacy.ai_evidence_fingerprint,
            )
            if status and (status.text.strip() or status.ai_paragraphs):
                # Do not replace one editor's wording with another editor's work.
                merged = merge_blocks(status, incoming)
                paragraphs = tuple(dict.fromkeys((*status.ai_paragraphs, *incoming.ai_paragraphs)))
                status = replace(merged, source="Omit" if legacy.source == "Omit" else merged.source,
                                 ai_paragraphs=paragraphs, ai_evidence_fingerprint="")
            else:
                status = incoming
            blocks["mbcx_report"] = preserve_asset_reviews(legacy, replace(legacy, text="", ai_written=False, ai_paragraphs=(),
                                             ai_evidence_fingerprint="", reviewed_fingerprint="",
                                             client_reviewed_fingerprint=""))
    if status is None:
        status = ResolvedBlock("mbcx_status", "This month")
    blocks["mbcx_status"] = _leave_out_plain_status(status)
    return replace(draft, sections=tuple(replace(s, blocks=specs) if s.key == "mbcx" else s for s in draft.sections),
                   blocks=tuple(blocks.values()))


def carried_period(block: ResolvedBlock, current_period: ReportPeriod) -> ReportPeriod | None:
    """Return the last confirmed period of populated, carried monthly content."""
    if (block.key not in PERIOD_REVIEW_BLOCKS or block.source == "Omit"
            or not (block.text.strip() or block.rows or block.asset_hashes
                    or any(table.rows for table in block.extra_tables) or block.ai_paragraphs)):
        return None
    for reference in block.references:
        if reference.startswith("report-period:"):
            try:
                prior = ReportPeriod(*(int(value) for value in reference.split(":", 1)[1].split("-")))
            except (TypeError, ValueError):
                continue
            if prior != current_period:
                return prior
    return None


def confirm_current_period(block: ResolvedBlock, period: ReportPeriod) -> ResolvedBlock:
    """Explicit current-month confirmation preserves original evidence and dates."""
    references = tuple(r for r in block.references if not r.startswith("report-period:"))
    return preserve_asset_reviews(block, replace(block, source="Omit" if block.source == "Omit" else "This month",
                   references=(*references, "report-period:" + period.key),
                   reviewed_fingerprint="", client_reviewed_fingerprint=""))


def _carry_period_content(block: ResolvedBlock, period: ReportPeriod) -> ResolvedBlock:
    if block.key not in PERIOD_REVIEW_BLOCKS or not (
            block.text.strip() or block.rows or block.asset_hashes
            or any(table.rows for table in block.extra_tables) or block.ai_paragraphs):
        return block
    references = block.references
    if not any(r.startswith("report-period:") for r in references):
        references = (*references, "report-period:" + period.key)
    if not any(r.startswith("report-origin:") for r in references):
        references = (*references, "report-origin:" + period.key)
    return preserve_asset_reviews(block, replace(block, source="Omit" if block.source == "Omit" else "Last month", references=references,
                   reviewed_fingerprint="", client_reviewed_fingerprint=""))


def start_report_month(draft: ReportDraft, period: ReportPeriod, *, profile=None) -> ReportDraft:
    """Seed a live submission. Raw historical rollover remains available for saved-data replay."""
    if isinstance(period, ReportPeriod) and draft.period != period:
        # A prior utility narrative, its charts and its report-only references
        # belong to the saved month. Reset before resolving retained sources.
        draft = replace(draft, blocks=tuple(
            ResolvedBlock(block.key, "Omit" if block.source == "Omit" else "This month")
            if block.key == "utility_analysis" else block for block in draft.blocks))
    result = new_month_draft(draft, period, profile=profile)
    if not isinstance(period, ReportPeriod) or draft.period == period:
        return result
    # Owner decision 2026-12-29: a new month's Proposals start as "None".
    # What the previous report included is available only through the
    # editor's explicit carry-over choice, never automatically. A section
    # or item the previous report deliberately left out stays left out.
    from app.monthly_report_followups import PROPOSAL_CARRYOVER_BLOCK_REFERENCE
    from app.monthly_report_model import included_sections
    # The saved report's effective section choice decides: a profile
    # default exclusion does not veto a report that explicitly included it.
    prior_included = ("proposals" in {
        section.key for section in included_sections(draft.sections)}
        and "proposals" not in draft.omitted_sections)
    follow_ups = tuple(
        replace(item, included=False,
                carryover_candidate=bool(prior_included and (
                    item.included or item.carryover_candidate)),
                reviewed_fingerprint="")
        if item.category == "proposal" else item
        for item in result.follow_ups)
    proposal_blocks = {spec.key for section in draft.sections
                       if section.key == "proposals" for spec in section.blocks}
    prior_blocks = {block.key: block for block in draft.blocks}
    blocks = []
    for block in result.blocks:
        prior = prior_blocks.get(block.key)
        if block.key in proposal_blocks and prior is not None:
            if prior_included and prior.source != "Omit" and block.asset_hashes:
                # Every retained picture belongs to a previous month now,
                # including any added beside an earlier pending choice, so
                # the pending count covers all of them, not just the old
                # pending head.
                references = tuple(dict.fromkeys((
                    *(ref for ref in block.references
                      if not ref.startswith("proposal-carryover-pending:")),
                    PROPOSAL_CARRYOVER_BLOCK_REFERENCE,
                    f"proposal-carryover-pending:{len(block.asset_hashes)}")))
                block = replace(block, source="Omit", references=references)
            elif not prior_included and block.asset_hashes:
                # Deliberately omitting the section retires any pending
                # carry-over offer too: pictures stay as ordinary omitted
                # content, never revived when the section is re-enabled.
                block = replace(
                    block, source="Omit",
                    references=tuple(
                        ref for ref in block.references
                        if ref != PROPOSAL_CARRYOVER_BLOCK_REFERENCE
                        and not ref.startswith(
                            "proposal-carryover-pending:")))
        blocks.append(block)
    return replace(result, follow_ups=follow_ups, blocks=tuple(blocks))


def new_month_draft(draft: ReportDraft, period: ReportPeriod, *, profile=None, fresh_proposals: bool = False) -> ReportDraft:
    """Carry a month forward only for the *same* saved contract and site set.

    ``fresh_proposals`` is an explicit fresh-register option. By default,
    carried proposals remain available for a new period's decision review;
    left-out proposals remain tombstones so imports cannot recreate them.

    A changed title, confirmed alias or pinned design may be carried forward;
    a reused key with changed membership may not. Validate before the same-month
    fast path too: otherwise a stale tab can relabel its saved contacts, charts,
    thermal data and current work as belonging to a different site without
    ever exercising the work-order grid identity checks below.
    """
    if not isinstance(period, ReportPeriod):
        raise WorkOrderRolloverError("Choose a valid reporting month before reusing saved content.")
    if profile is not None and (
        (profile.contract, profile.key) != (draft.profile.contract, draft.profile.key)
        or {site.key for site in profile.facilities} != {site.key for site in draft.profile.facilities}
    ):
        raise WorkOrderRolloverError(
            "A different report profile, contract or site membership changes report identity and cannot inherit standing data. "
            "Start a separate report for those sites.")
    if period.start < draft.period.start:
        raise WorkOrderRolloverError("An earlier reporting month must be reopened, not rolled backward.")
    draft = normalize_mbcx(draft)
    if period == draft.period:
        return replace(draft, profile=profile) if profile is not None else draft
    # A reading reviewed for this month is not standing content. Drop it and
    # its receipts before issues roll forward, so it can neither become an
    # issue card nor leave a stale review link in the next report.
    # Reviewed incident wording is a dated finding, so it stays behind too.
    from app.monthly_report_inspection_review import without_inspection_tables
    from app.monthly_report_source_scope import without_incident_passages
    draft = replace(draft, blocks=tuple(
        without_incident_passages(without_inspection_tables(block)) if block.key == "equipment_issues" else block
        for block in draft.blocks))
    from app.monthly_report_issues import canonical_issues
    draft = canonical_issues(draft)
    from app.monthly_report_followups import seed_followups
    follow_ups = seed_followups(draft)
    if fresh_proposals:
        follow_ups = tuple(item for item in follow_ups if item.category != "proposal" or not item.included)
    # Reviewed Accounts Receivable statement pages carry across months until
    # the operator clears them (owner decision, #458): the statement on file
    # stays attached to the new month's report.
    proposal_blocks = {spec.key for section in draft.sections
                       if section.key == "proposals" for spec in section.blocks}
    carried_keys = {"equipment_issues", "proposals", "accounts_receivable_pdf"} | proposal_blocks
    from app.monthly_report_training import new_month_training
    from app.monthly_report_subcontractor_standing import rollover_subcontractor_block
    from app.monthly_report_capacity import rollover_capacity_block
    from app.monthly_report_model import BandedWorkOrderTable

    def cleared(table):
        # Keep the band subtype for an empty next-month draft. Only a reset
        # table with no rows may temporarily lack the original master reference.
        # A populated historical band is rebound against the pinned master below.
        return replace(table, rows=(), reference="")

    blocks = tuple(
        rollover_subcontractor_block(b, period) if b.key == "subcontractor_matrix" else
        new_month_training(b) if b.key == "training_summary" else
        rollover_capacity_block(profile if profile is not None else draft.profile, b)
        if b.key == "thermal_capacity" else
        _carry_period_content(b, draft.period)
        if b.key == "equipment_issues" and (b.ai_written or b.ai_paragraphs) else
        _carry_period_content(preserve_asset_reviews(b, ResolvedBlock(
                      b.key, "Omit" if b.key in carried_keys and b.source == "Omit" else "This month",
                      photos_per_page=b.photos_per_page,
                      asset_hashes=b.asset_hashes if b.key in carried_keys and not (fresh_proposals and b.key in proposal_blocks) else (),
                      asset_captions=b.asset_captions if b.key in carried_keys and not (fresh_proposals and b.key in proposal_blocks) else (),
                      references=(tuple(ref for ref in b.references
                                        if not ref.startswith("issue-statement-removed:"))
                                  if b.key == "equipment_issues" else
                                  b.references if b.key in carried_keys and b.asset_hashes and not (fresh_proposals and b.key in proposal_blocks) else ()),
                      extra_tables=tuple(cleared(t) for t in b.extra_tables))), draft.period)
        if b.key in MONTHLY_BLOCKS or b.key in carried_keys else _carry_period_content(b, draft.period) for b in draft.blocks)
    # A reviewed covered-asset appendix bound into Equipment Performance
    # Issues or Training (#1709) is standing schedule evidence: the
    # rollover above clears its table and note (and, for Training, its
    # receipt references), which would strand the binding. Carry the
    # bound table(s) and the latest provenance note, like the Capital
    # blocks; ordinary issue/training prose and tables still start
    # fresh. (The ai_written branch already carries the whole block.)
    from app.monthly_report_capital_replacement import (
        bound_appendix_evidence, carried_appendix_receipts, mark_carried,
        materialize_bound_columns)
    from app.monthly_report_training import EVENT_REF
    preserved = []
    for prior, rolled in zip(draft.blocks, blocks):
        if prior.key in {"equipment_issues", "training_summary"} and not (
                prior.key == "equipment_issues" and (prior.ai_written or prior.ai_paragraphs)):
            try:
                bound_tables, bound_notes, _ = bound_appendix_evidence(prior)
            except ValueError:
                bound_tables, bound_notes = set(), ()  # Binding check reports it.
            if bound_tables:
                # A bound headerless continuation fragment inherits its
                # schema from the unbound tables the rollover cleared;
                # carry that header explicitly or the binding strands.
                preserved_tables = materialize_bound_columns(prior, bound_tables)
                # The Training rollover drops its event table, shifting
                # later indices; map each bound table to its rolled slot.
                slots, slot = {}, 0
                for index, table in enumerate(prior.extra_tables):
                    if prior.key == "training_summary" and table.reference == EVENT_REF:
                        continue
                    slots[index] = slot
                    slot += 1
                tables = list(rolled.extra_tables)
                for index in bound_tables:
                    if index in slots and slots[index] < len(tables):
                        tables[slots[index]] = preserved_tables[index]
                # Receipts follow their appendix to its rolled slot
                # and keep the sources backing them (see
                # carried_appendix_receipts); copying them unchanged
                # strands the binding when indices shift or no other
                # block references the evidence.
                receipts, source_ids = carried_appendix_receipts(prior, slots)
                rolled = replace(
                    rolled, text="\n\n".join(bound_notes),
                    references=tuple(dict.fromkeys(
                        (*rolled.references, *source_ids, *receipts))),
                    extra_tables=tuple(tables))
        preserved.append(rolled)
    blocks = tuple(mark_carried(block, draft.period, period, sections=draft.sections)
                   for block in preserved)
    # Keep evidence backing carried content at its original date and hash;
    # removing all sources would strand reviewed wording and attached charts.
    references = {r for b in blocks for r in (*b.references, *(t.reference for t in b.extra_tables),
                                               *(r for p in b.ai_paragraphs for r in p.references))}
    references.update(r for item in follow_ups for r in item.references)
    sources = tuple(s for s in draft.sources if any(r == s.id or r.startswith(s.id + ":") for r in references))
    target_profile = profile if profile is not None else draft.profile
    result = replace(draft, profile=target_profile, period=period, sources=sources,
                     follow_ups=follow_ups, blocks=blocks, cover_recovery_request=None,
                     water_draft_review=None,
                     source_row_reviews=())
    prior = next((block for block in draft.blocks if block.key == "work_orders"), None)
    from app.monthly_report_master_tables import is_work_order_history_grid
    # Only month-by-month history is rebound. Any other populated native
    # table, whatever its width, keeps the ordinary clearing above.
    if prior and any(table.rows and (isinstance(table, BandedWorkOrderTable)
            or is_work_order_history_grid(table) and table.reference.startswith("master-table:"))
            for table in prior.extra_tables):
        try:
            # Verify the prior source-linked counts before discarding their
            # review receipts. Otherwise stale counts become unlinked history.
            from app.monthly_report_rolling_workflow import check_binding as check_grid_binding
            binding_problem = check_grid_binding(draft)
            if binding_problem:
                raise WorkOrderRolloverError(binding_problem)
            if ((target_profile.contract, target_profile.key) !=
                    (draft.profile.contract, draft.profile.key)):
                raise ValueError("Historical work-order grids belong to a different report profile.")
            from app.monthly_report_master_tables import rebind_carried_master_tables
            result = rebind_carried_master_tables(result, {prior.key: prior}, draft.profile.template)
        except ValueError as exc:
            raise WorkOrderRolloverError(str(exc)) from exc
    return result
