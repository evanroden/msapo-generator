"""Explicit, report-local clear and undo for proposal, AR and capital sections."""

from __future__ import annotations

import calendar
from dataclasses import replace
from datetime import date
import re


CLEARABLE = {
    "proposals": ("proposals",),
    "accounts_receivable": ("accounts_receivable", "accounts_receivable_notes", "accounts_receivable_pdf"),
    "capital": ("capital_renewal", "end_of_life"),
}

_MONTHS = {name.casefold(): n for n in range(1, 13)
           for name in (calendar.month_name[n], calendar.month_abbr[n])}
_MONTHS["sept"] = 9
_NAMES = "|".join(sorted(_MONTHS, key=len, reverse=True))
_NAMED = re.compile(
    rf"\b(?:(\d+)(?:st|nd|rd|th)?\s+)?({_NAMES})\b\.?"
    rf"(?:\s+(\d{{1,2}})(?:st|nd|rd|th)?\b,?)?(?:\s+(\d{{4}})\b)?", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)")
_NUMERIC = re.compile(r"(?<![\w/.-])\d{1,4}([/-])\d{1,4}(?:\1\d{1,4})?(?![\w/-]|\.\d)")


def _dates(text):
    """Yield every supported date; an ambiguous or invalid one protects the item."""
    for match in _NAMED.finditer(text):
        leading_day, month, trailing_day, year = match.groups()
        if not year or (leading_day and trailing_day):
            yield None
            continue
        try:
            yield date(int(year), _MONTHS[month.casefold()], int(leading_day or trailing_day or 1))
        except ValueError:
            yield None
    for match in _NUMERIC.finditer(text):
        parts = match[0].split(match[1])
        if len(parts[0]) == 4:
            year, month, *days = parts
            day = days[0] if days else 1
        elif len(parts[-1]) == 4:
            month, *days, year = parts
            day = days[0] if days else 1
        else:
            yield None
            continue
        try:
            yield date(int(year), int(month), int(day))
        except ValueError:
            yield None

    # A fiscal year, quarter or unparsed date gives no exact earlier month.
    # It must also protect a row that separately names a proven older date.
    unmatched = _NAMED.sub(" ", _NUMERIC.sub(" ", text))
    if _YEAR.search(unmatched):
        yield None


def _prior(text, period, *, carried_from=""):
    dates = tuple(_dates(text))
    if dates:
        return all(stamp is not None and stamp < period.start for stamp in dates)
    if re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", carried_from):
        return carried_from < period.key
    return False


def _clear_prior_wording(block, period, sources):
    from app.monthly_report_ai import ai_references, evidence_fingerprint
    from app.monthly_report_ai_ui import _linked_manual_text

    manual = _linked_manual_text(block) if block.ai_paragraphs else block.text
    kept = "".join(line for line in manual.splitlines(keepends=True) if not _prior(line, period))
    paragraphs = tuple(p for p in block.ai_paragraphs if not _prior(p.text, period))
    if kept == manual and paragraphs == block.ai_paragraphs:
        return block
    # The native editor renders these records as one bullet per paragraph.
    # Keep a mixed-date paragraph and its exact fact bindings as a unit.
    rendered = "\n".join("- " + p.text for p in paragraphs)
    text = "\n".join(part for part in (kept, rendered) if part)
    updated = replace(block, text=text, ai_paragraphs=paragraphs)
    if block.ai_paragraphs and not paragraphs:
        return replace(updated, ai_written=False, ai_evidence_fingerprint="")
    if paragraphs != block.ai_paragraphs and block.ai_evidence_fingerprint:
        if block.ai_evidence_fingerprint == evidence_fingerprint(sources, ai_references(block)):
            updated = replace(updated, ai_evidence_fingerprint=evidence_fingerprint(sources, ai_references(updated)))
    return updated


def _clear_block(block, period, mode, sources):
    if block.source == "Omit":
        return block
    # The status table and its receipt are inseparable. Omit the complete
    # reviewed derivative, leaving the source and all evidence available.
    bound_ar = block.key == "accounts_receivable" and any(
        ref.startswith("receivable:v1:") for ref in block.references)
    if bound_ar:
        return replace(block, source="Omit") if mode == "all" else block
    # A standing recommendation's target or recorded status month is not the
    # month of the recommendation. Keep the pinned item and all child rows.
    pinned_capital = block.key == "capital_renewal" and (
        any(ref.startswith("capital-master:") for ref in block.references)
        or any(table.columns == ("Facility", "Capital ID", "Field", "Value") for table in block.extra_tables))
    if mode == "prior" and pinned_capital:
        return block
    if mode == "all":
        if not (block.text or block.rows or any(t.rows for t in block.extra_tables)
                or block.asset_hashes or block.ai_paragraphs):
            return block
        return replace(block, rows=(), text="", extra_tables=tuple(replace(t, rows=()) for t in block.extra_tables),
                       asset_hashes=(),
                       asset_captions=(), asset_instances=(), asset_provenance=(),
                       client_asset_reviews=(), client_asset_deferrals=(), ai_paragraphs=(),
                       ai_written=False, ai_evidence_fingerprint="",
                       reviewed_fingerprint="", client_reviewed_fingerprint="")

    def keep(rows):
        return tuple(row for row in rows if not _prior(" ".join(row), period))

    rows = keep(block.rows)
    tables = tuple(replace(table, rows=keep(table.rows)) for table in block.extra_tables)
    wording = _clear_prior_wording(block, period, sources)
    if (rows, tables, wording) == (block.rows, block.extra_tables, block):
        return block
    return replace(wording, rows=rows, extra_tables=tables,
                   reviewed_fingerprint="", client_reviewed_fingerprint="")


def _clearable_keys(draft, section):
    if section != "proposals":
        return CLEARABLE[section]
    return tuple(dict.fromkeys((
        *CLEARABLE[section],
        *(spec.key for item in draft.sections if item.key == "proposals"
          for spec in item.blocks))))


def clear_section(draft, blocks, section, mode):
    if mode not in {"all", "prior"}:
        raise ValueError("Choose a supported clear action.")
    blocks = dict(blocks)
    for key in _clearable_keys(draft, section):
        if key in blocks:
            block = blocks[key]
            if section == "proposals":
                from app.monthly_report_followups import (
                    PROPOSAL_CARRYOVER_BLOCK_REFERENCE,
                    retained_asset_provenance,
                    pending_proposal_picture_count,
                )
                if PROPOSAL_CARRYOVER_BLOCK_REFERENCE in block.references:
                    # Clearing is a deliberate choice not to carry these
                    # prior pictures over. Current-month entry beside them
                    # is not prior content: keep its inclusion and let the
                    # normal clear logic below judge it.
                    pending = pending_proposal_picture_count(block)
                    def current_tail(values):
                        return values[pending:] if len(values) >= pending else ()
                    has_current = bool(
                        block.text.strip() or block.org_nodes
                        or block.ai_paragraphs or current_tail(block.asset_hashes)
                        or any(cell is not None and str(cell).strip()
                               for row in block.rows for cell in row)
                        or any(cell is not None and str(cell).strip()
                               for table in block.extra_tables
                               for row in table.rows for cell in row))
                    block = replace(
                        block,
                        source=block.source if has_current else "Omit",
                        asset_hashes=current_tail(block.asset_hashes),
                        asset_captions=current_tail(block.asset_captions),
                        asset_instances=current_tail(block.asset_instances),
                        asset_provenance=retained_asset_provenance(
                            block, current_tail(block.asset_hashes),
                            current_tail(block.asset_instances)),
                        references=tuple(
                            ref for ref in block.references
                            if ref != PROPOSAL_CARRYOVER_BLOCK_REFERENCE
                            and not ref.startswith(
                                "proposal-carryover-pending:")))
            blocks[key] = _clear_block(block, draft.period, mode, draft.sources)
    if section == "proposals":
        follow_ups = tuple(
            replace(item, included=False, carryover_candidate=False,
                    reviewed_fingerprint="")
            if item.category == "proposal" and (
                item.carryover_candidate
                or item.included and (
                    mode == "all" or _prior(item.text + "\n" + item.update, draft.period, carried_from=item.carried_from)))
            else item for item in draft.follow_ups)
        draft = replace(draft, follow_ups=follow_ups)
    return draft, blocks


def _section_state(draft, blocks, section):
    owned = {key: blocks[key] for key in _clearable_keys(draft, section)
             if key in blocks}
    proposals = tuple(i for i in draft.follow_ups if i.category == "proposal") if section == "proposals" else ()
    return owned, proposals


def render_clear_buttons(draft, blocks, section, prefix, scope):
    """Called after section inputs are captured and before the report commit."""
    import streamlit as st

    key = f"{prefix}_clear_{scope}_{section}"
    undo = key + "_undo"
    before = _section_state(draft, blocks, section)
    saved = st.session_state.get(undo)
    if saved and saved[1] != before:
        st.session_state.pop(undo)
        saved = None
    left, middle, right = st.columns(3)
    for column, label, mode in ((left, "Clear prior months", "prior"), (middle, "Clear all data", "all")):
        if column.button(label, key=key + "_" + mode):
            draft, blocks = clear_section(draft, blocks, section, mode)
            after = _section_state(draft, blocks, section)
            if after != before:
                st.session_state[undo] = before, after
            else:
                st.caption("No matching report content to clear.")
            return draft, blocks
    if saved and right.button("Undo clear", key=undo + "_button"):
        (original_blocks, proposals), _ = st.session_state.pop(undo)
        if proposals:
            previous = iter(proposals)
            draft = replace(draft, follow_ups=tuple(next(previous) if i.category == "proposal" else i
                                                     for i in draft.follow_ups))
        return draft, {**blocks, **original_blocks}
    return draft, blocks
