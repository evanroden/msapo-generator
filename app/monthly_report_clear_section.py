"""One-tap "Clear prior months" / "Clear all data" for carried-forward sections.

Pending & Declined Proposals, Accounts Receivable and the capital lists now carry
forward silently. These two actions let a manager trim them without hunting row by
row. Both are undoable: the pre-clear state is kept for the session and one tap
restores it. Proposals use the existing left-out mark (so a re-import cannot bring
them back); table rows are removed from the block.
"""
from __future__ import annotations

import re
from dataclasses import replace

MONTHS = {name: i for i, names in enumerate(
    (("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"),
     ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"),
     ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"),
     ("december", "dec")), 1) for name in names}
_NAME = "|".join(sorted(MONTHS, key=len, reverse=True))
_WORD = re.compile(rf"\b({_NAME})\.?\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?(\d{{4}})\b", re.I)
_ISO = re.compile(r"\b(\d{4})-(\d{2})(?:-\d{2})?\b")
_US = re.compile(r"\b(\d{1,2})/(?:\d{1,2}/)?(\d{4}|\d{2})\b")

# Sections that carry forward and get the two buttons: section key -> block keys.
CLEARABLE = {
    "proposals": ("proposals",),
    "accounts_receivable": ("accounts_receivable", "accounts_receivable_notes"),
    "capital": ("capital_renewal", "end_of_life"),
}


def month_mentions(text):
    """Every (year, month) a piece of text names. Empty when it names none."""
    found = []
    for name, year in _WORD.findall(text or ""):
        found.append((int(year), MONTHS[name.lower()]))
    for year, month in _ISO.findall(text or ""):
        if 1 <= int(month) <= 12:
            found.append((int(year), int(month)))
    for month, year in _US.findall(text or ""):
        year = int(year) + 2000 if len(year) == 2 else int(year)
        if 1 <= int(month) <= 12:
            found.append((year, int(month)))
    return found


def is_prior(text, period):
    """True only when the text has dates and every one is before the report month."""
    dates = month_mentions(text)
    return bool(dates) and all(d < (period.year, period.month) for d in dates)


def _row_prior(row, period):
    return is_prior(" ".join(row), period)


def clear_block(block, period, mode):
    """Return the block with prior-dated (or all) content removed."""
    everything = mode == "all"
    keep = lambda row: not everything and not _row_prior(row, period)
    rows = tuple(row for row in block.rows if keep(row))
    extra = tuple(replace(t, rows=tuple(r for r in t.rows if keep(r))) for t in block.extra_tables)
    text = block.text
    if everything:
        text = ""
    elif text:
        paragraphs = re.split(r"(\n\s*\n)", text)
        text = "".join("" if (i % 2 == 0 and is_prior(p, period)) else p
                       for i, p in enumerate(paragraphs)).strip()
    if (rows, extra, text) == (block.rows, block.extra_tables, block.text) and not (everything and (block.asset_hashes or block.ai_paragraphs)):
        return block
    cleared = replace(block, rows=rows, extra_tables=extra, text=text,
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    if everything:
        cleared = replace(cleared, asset_hashes=(), asset_captions=(), asset_instances=(),
                          asset_provenance=(), ai_paragraphs=(), ai_written=False,
                          references=tuple(r for r in block.references if r.startswith(("report-period:", "report-origin:"))))
    elif not rows and not any(t.rows for t in extra) and not text:
        cleared = replace(cleared, references=tuple(r for r in block.references if r.startswith(("report-period:", "report-origin:"))))
    return cleared


def clear_followups(follow_ups, period, mode):
    """Leave proposals out (the durable mark) rather than deleting them."""
    result = []
    for item in follow_ups:
        if item.category == "proposal" and item.included and (
                mode == "all" or _prior_item(item, period)):
            item = replace(item, included=False, reviewed_fingerprint="")
        result.append(item)
    return tuple(result)


def _prior_item(item, period):
    if is_prior(item.text + " " + item.update, period):
        return True
    try:
        year, month = (int(v) for v in item.carried_from.split("-"))
    except (ValueError, AttributeError):
        return False
    return (year, month) < (period.year, period.month)


def clear_section(draft, blocks, section_key, mode):
    """Apply a clear to the section's blocks and proposals. Pure; returns (draft, blocks)."""
    blocks = dict(blocks)
    for key in CLEARABLE[section_key]:
        if key in blocks:
            blocks[key] = clear_block(blocks[key], draft.period, mode)
    if section_key == "proposals":
        draft = replace(draft, follow_ups=clear_followups(draft.follow_ups, draft.period, mode))
    return draft, blocks


def render_clear_buttons(draft, blocks, section_key, prefix):
    """Two buttons and an undo. Returns (draft, blocks), changed only on a tap."""
    import streamlit as st
    if section_key not in CLEARABLE:
        return draft, blocks
    key = prefix + "_clear_" + section_key
    undo_key = key + "_undo"
    left, right, third = st.columns(3)
    for column, label, mode in ((left, "Clear prior months", "prior"), (right, "Clear all data", "all")):
        if column.button(label, key=key + "_" + mode):
            cleared_draft, cleared = clear_section(draft, blocks, section_key, mode)
            if cleared_draft != draft or cleared != blocks:
                st.session_state[undo_key] = (draft, dict(blocks), label)
                draft, blocks = cleared_draft, cleared
            else:
                st.caption("Nothing to clear.")
    saved = st.session_state.get(undo_key)
    if saved is not None:
        st.caption("Cleared with “" + saved[2] + "”.")
        if third.button("Undo clear", key=key + "_undo_button"):
            draft, blocks = saved[0], saved[1]
            st.session_state.pop(undo_key, None)
    return draft, blocks
