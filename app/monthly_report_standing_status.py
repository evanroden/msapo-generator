"""Carry standing "pending" status wording into each new month (#1780).

Some monthly parts hold no month's work yet, only a standing status: the
work-order grids say "Pending" while the CMMS is set up, the utility-rate
page says it is pending M&V approval, and the MBCx page explains ENFRA
Connect and says its report is pending. The owner decided on 31 Dec 2026
that these carry into each new month with the month updated, as in the
hand-made reports. Dated work (a day, another month, or a bare month
name) never carries: a paragraph keeps only its sentences before the
first dated one.
"""
from __future__ import annotations

import calendar
import re

# Section 5's service-call note and its "pending" table carry too (#1780).
STANDING_STATUS_BLOCKS = frozenset({"work_orders", "utility_analysis", "mbcx_status", "service_calls"})

_MONTHS = {name.casefold(): number for number, name in enumerate(calendar.month_name) if name}
_MONTHS.update({name.casefold(): number for number, name in enumerate(calendar.month_abbr) if name})
_MONTHS["sept"] = 9
_MONTH_WORD = r"(?:" + "|".join(sorted((re.escape(k) for k in _MONTHS), key=len, reverse=True)) + r")"
_MONTH_YEAR = re.compile(r"\b(?P<name>" + _MONTH_WORD + r")\.?(?P<space>\s+)(?P<year>20\d{2})\b", re.I)
_BARE_MONTH = re.compile(r"\b(?:" + _MONTH_WORD + r")\b\.?", re.I)
_SENTENCE = re.compile(r"(?<=[.;!?])\s+(?=[A-Z])")
_PENDING_CELLS = frozenset({"", "pending"})
# "May" and "March" are ordinary words too; they only count with a year.
_AMBIGUOUS = frozenset({"may", "march", "mar"})


def _roll(sentence, source, target):
    """Name the target month where the source month (with its year) appears."""
    def swap(match):
        number = _MONTHS[match["name"].casefold()]
        if (int(match["year"]), number) != (source.year, source.month):
            return match[0]
        return calendar.month_name[target.month] + match["space"] + str(target.year)
    return _MONTH_YEAR.sub(swap, sentence)


_DAY = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH_WORD + r"\b"
    r"|\b" + _MONTH_WORD + r"\.?\s+\d{1,2}(?:st|nd|rd|th)?\b(?!\d)"
    r"|\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}\b|\b20\d{2}-\d{1,2}-\d{1,2}\b"
    r"|\b(?:this|last|next)\s+(?:month|week)\b|\b(?:today|yesterday|tomorrow)\b", re.I)


def _dated(sentence, source):
    """A day, another month or year, or a bare month name makes it dated work."""
    from app.monthly_report_content_policy import contains_price
    from app.monthly_report_start_import import mentioned_periods
    if contains_price(sentence) or _DAY.search(sentence):
        return True
    if not mentioned_periods(sentence) <= {(source.year, source.month)}:
        return True
    rest = _MONTH_YEAR.sub(" ", sentence)
    return any(word[0].casefold().rstrip(".") not in _AMBIGUOUS for word in _BARE_MONTH.finditer(rest))


def standing_text(text, source, target):
    """The standing part of a status paragraph, rolled to the target month."""
    if not isinstance(text, str) or source is None or target is None or not text.strip():
        return ""
    kept_lines = []
    for line in text.split("\n"):
        kept = []
        for sentence in _SENTENCE.split(line):
            if _dated(sentence, source):
                break
            kept.append(_roll(sentence, source, target))
        if len(kept) != len(_SENTENCE.split(line)):
            # A paragraph with dated work keeps only what comes before it,
            # and nothing after it on later lines.
            if any(part.strip() for part in kept):
                kept_lines.append(" ".join(kept))
            break
        kept_lines.append(" ".join(kept))
    return "\n".join(kept_lines).strip("\n")


def pending_table(rows) -> bool:
    """A grid whose every value reads "Pending" (or is blank, or repeats a month
    label), with a heading row and at most a short label in each row's first cell."""
    rows = [tuple(str(cell or "").strip() for cell in row) for row in rows]
    if len(rows) < 2:
        return False
    values = [cell for row in rows[1:] for cell in row[1:]]
    # Year grids repeat their month labels between the rows of values.
    if not values or any(cell.casefold() not in _PENDING_CELLS
                         and cell.casefold().rstrip(".") not in _MONTHS for cell in values):
        return False
    if not any(cell.casefold() == "pending" for cell in values):
        return False
    # A headerless continuation has an empty first row.
    labels = [row[0] if row else "" for row in rows]
    return not any(re.search(r"\d", cell) or len(cell) > 40 for cell in labels)


_PLACEHOLDER = re.compile(r"Column \d+")


def pending_note_table(rows, source, target):
    """A titled table whose only entries are a standing "pending" note.

    The Service Calls table while the CMMS is set up: a title row naming the
    month, a heading row, and rows that each hold one note saying the counts
    are pending. Returns the rows with the title's month updated, or None.
    """
    rows = [tuple(str(cell or "").strip() for cell in row) for row in rows]
    if len(rows) < 3 or source is None or target is None:
        return None

    def filled(row):
        return [cell for cell in row if cell and not _PLACEHOLDER.fullmatch(cell)]

    title = filled(rows[0])
    if len(title) != 1 or standing_text(title[0], source, target) != _roll(title[0], source, target):
        return None
    heading = rows[1]
    if len(filled(heading)) < 2 or any(len(cell) > 40 for cell in heading):
        return None
    # Blank rows (kept by the row editor after a removal) are not entries.
    notes = [row for row in rows[2:] if filled(row)]
    if not notes:
        return None
    for row in notes:
        cells = filled(row)
        if (len(cells) != 1 or not has_standing_marker(cells[0])
                or standing_text(cells[0], source, target) != _roll(cells[0], source, target)):
            return None
    return [tuple(_roll(cell, source, target) for cell in row) for row in rows]


def _standing_table(table, source, target):
    """The table to carry, month updated, or None if it is monthly work."""
    from dataclasses import replace
    if not table.rows:
        return None
    if pending_table((table.columns, *table.rows)):
        return table
    rolled = pending_note_table((table.columns, *table.rows), source, target)
    if rolled is None:
        return None
    return replace(table, columns=rolled[0], rows=tuple(rolled[1:]))


def carry_standing_status(prior, result, source, target):
    """Keep last month's standing status wording and Pending grids, month updated.

    ``prior`` is the saved month's draft and ``result`` the new month's. Only
    blocks that were printed last month carry, and only their standing part:
    dated work still starts fresh.
    """
    from dataclasses import replace
    if source is None or target is None or (source.year, source.month) >= (target.year, target.month):
        return result
    previous = {block.key: block for block in prior.blocks if block.key in STANDING_STATUS_BLOCKS}
    blocks = []
    for block in result.blocks:
        old = previous.get(block.key)
        if old is None or old.source == "Omit" or old.ai_paragraphs or old.ai_written:
            blocks.append(block)
            continue
        # Only wording that still says something is pending is standing. An
        # edit that turned it into a monthly update starts fresh as usual.
        old_tables = {index: carried for index, table in enumerate(old.extra_tables)
                      if (carried := _standing_table(table, source, target)) is not None}
        # Headings and lead-in wording of a standing Pending grid carry with
        # the grid; wording alone carries only while it still says pending.
        standing = has_standing_marker(old.text) or (bool(old_tables) and STANDING_REF in old.references)
        text = standing_text(old.text, source, target) if standing else ""
        if not text and not old_tables:
            if STANDING_REF in block.references:
                block = replace(block, references=tuple(r for r in block.references if r != STANDING_REF))
                if block.key == "mbcx_status" and block.text.strip() and block.source != "Omit":
                    # Back under the 25 Nov rule for plain MBCx notes.
                    block = replace(block, source="Omit")
            blocks.append(block)
            continue
        tables = list(block.extra_tables)
        for index, table in old_tables.items():
            if index < len(tables) and not tables[index].rows:
                tables[index] = replace(tables[index], columns=table.columns, rows=table.rows)
            elif index >= len(tables):
                tables.append(table)
        # The wording is updated for the new month, so it is not last
        # month's content waiting for a month check.
        references = tuple(dict.fromkeys((*(r for r in block.references
                                            if not r.startswith(("report-period:", "report-origin:"))),
                                          STANDING_REF)))
        blocks.append(replace(
            block, source="This month", text=text if text else block.text, references=references,
            extra_tables=tuple(tables), reviewed_fingerprint="", client_reviewed_fingerprint=""))
    return replace(result, blocks=tuple(blocks))


STANDING_REF = "standing-status:v1"
_MARKER = re.compile(r"\bpending\b|\bstill being established\b|\bnot yet\b", re.I)


def has_standing_marker(text) -> bool:
    return bool(_MARKER.search(str(text or "")))


def imported_standing_blocks(inspection, plans, blocks, target, *, builtin=True):
    """Fill standing status parts from an earlier month's starting report.

    The starting report's monthly work starts fresh, but its standing
    "pending" status (the Pending work-order grids, the M&V pending wording,
    the ENFRA Connect explanation) carries with the month updated (owner
    decision, 31 Dec 2026). Returns the blocks with those parts filled.
    """
    from dataclasses import replace
    from app.monthly_report_model import AnchoredTable, ReportPeriod, ResolvedBlock, known_sections
    from app.monthly_report_sections import default_slot, table_without_prices
    from app.monthly_report_sections import is_formatting
    from app.monthly_report_start_import import cover_report_periods
    from app.monthly_report_content_policy import contains_price
    periods = cover_report_periods(inspection)
    if target is None or len(periods) != 1 or tuple(periods[0]) >= (target.year, target.month):
        return blocks
    source = ReportPeriod(*periods[0])
    # Another site's report never supplies this site's status (its grids
    # are imported with their rows cleared); only a report for the same
    # sites carries standing status.
    active = {plan.get("key") for plan in plans if not plan.get("omit")
              and plan.get("source_site_relation") == "same"
              and plan.get("source_sha256") == inspection.sha256}
    known = {b.key for section in known_sections() for b in section.blocks}
    sections = {section.key for section in known_sections()}
    runs = {}
    for item in inspection.items:
        if is_formatting(item) or item.section not in active:
            continue
        slot = item.suggested_slot if item.suggested_slot in known else (
            default_slot(item.section) if item.section in sections else "")
        if slot not in STANDING_STATUS_BLOCKS:
            continue
        if item.kind == "text" and (item.suggested_slot or "").startswith("divider_"):
            continue
        runs.setdefault(slot, []).append(item)
    by_key = {block.key: block for block in blocks}
    order = [block.key for block in blocks]
    for slot, items in runs.items():
        kept = set()
        for index, item in enumerate(items):
            if item.kind == "text" and has_standing_marker(item.text) and standing_text(item.text, source, target):
                kept.add(index)
            elif item.kind == "table":
                table, _ = table_without_prices(item)
                if table and _standing_table(table, source, target) is not None:
                    kept.add(index)
        if not kept:
            continue
        if slot == "mbcx_status":
            # The ENFRA Connect explanation around the pending note is standing too.
            kept.update(i for i, item in enumerate(items) if item.kind == "text")
        else:
            # Headings and lead-in lines just above a kept part describe it.
            for index in sorted(kept):
                back = index - 1
                while back >= 0 and back not in kept and items[back].kind == "text":
                    kept.add(back)
                    back -= 1
        texts, tables, refs = [], [], [STANDING_REF]
        for index in sorted(kept):
            item = items[index]
            reference = f"docx:{inspection.sha256}:{item.id}"
            if item.kind == "text":
                text = standing_text(item.text, source, target)
                if text and not contains_price(text):
                    texts.append(text)
                    refs.append(reference)
            else:
                table, _ = table_without_prices(item)
                table = _standing_table(table, source, target) if table else None
                if not table:
                    continue
                lines = [line.strip() for t in texts for line in t.splitlines() if line.strip()]
                if lines and builtin:
                    table = AnchoredTable(table.columns, table.rows, reference, lines[-1], "")
                else:
                    table = replace(table, reference=reference)
                tables.append(table)
                refs.append(reference)
        if not texts and not tables:
            continue
        block = by_key.get(slot) or ResolvedBlock(slot, "This month")
        if block.source == "Omit" or block.text.strip() or any(t.rows for t in block.extra_tables):
            continue
        by_key[slot] = replace(block, source="This month", text="\n\n".join(texts),
                               extra_tables=tuple(tables),
                               references=tuple(dict.fromkeys((*block.references, *refs))))
        if slot not in order:
            order.append(slot)
    return tuple(by_key[key] for key in order)
