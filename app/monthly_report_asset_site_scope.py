"""Scope carried contract-asset tables to the report's own sites (#1450).

A covered-asset (Contract Asset List / New Equipment) table is standing
content carried across months for the whole contract. A report that covers
one site must show only that site's rows; a multi-site report shows the rows
for each of its selected sites. Rows for the contract's other campuses drop
out, and a campus's section header row drops with its rows. Rows whose
campus cannot be identified stay: an unrecognized label is never proof that
a row belongs to another site, and silently keeping it beats silently
dropping real content.

The stored draft is untouched; the scoped view is computed on the render
path, so the standing contract-wide table remains intact for other sites'
reports and for the editor.
"""
from __future__ import annotations

from dataclasses import replace
import re

_SITE_COLUMN = re.compile(
    r"^(facility|site|campus|location|building|hospital)(name|id|key|code)?$", re.I)
_ASSET_BLOCK_KEYS = frozenset({"end_of_life"})
_ITEM_RANGE = re.compile(
    r"(?i)\bitems?\s+(\d{1,6})(\s*(?:-|\u2013|\u2014|to|through)\s*)(\d{1,6})\b")
_ITEM_NUMBER = re.compile(r"\d{1,6}\Z")


def _known_facilities(profile):
    from app.monthly_report_capacity import contract_facilities
    return contract_facilities(profile)


def _campus_key(label, facilities):
    from app.monthly_report_capacity import match_site
    label = " ".join(str(label or "").split())
    return match_site(label, facilities) if label else ""


def _campus_column(columns):
    matches = [index for index, title in enumerate(columns)
               if _SITE_COLUMN.fullmatch(re.sub(r"[^a-z0-9]", "", str(title).casefold()))]
    return matches[0] if len(matches) == 1 else None


def _band_label(row):
    """A row whose only text sits in its first cell: a group header or a one-line note."""
    return bool(row) and str(row[0]).strip() and not any(str(cell).strip() for cell in row[1:])


def _filter_rows(rows, columns, *, facilities, selected):
    """Return (kept rows, changed). Campus evidence comes from one campus
    column, or from campus band rows that name a known contract facility."""
    if not rows:
        return rows, False
    column = _campus_column(columns) if columns else None
    if column is not None:
        kept = []
        for row in rows:
            key = _campus_key(row[column] if column < len(row) else "", facilities)
            if key and key not in selected:
                continue
            kept.append(row)
        return tuple(kept), len(kept) != len(rows)
    kept = []
    current = None  # None: no campus named yet; otherwise the current campus group key
    for row in rows:
        if _band_label(row):
            key = _campus_key(row[0], facilities)
            if key:
                current = key
                if key not in selected:
                    continue  # Another campus's header drops with its rows.
            elif current is not None and current not in selected:
                # A non-campus band ("NEW EQUIPMENT") is a category inside the
                # current campus group, not a new campus: the directory knows
                # every contract campus, so an unrecognized label inherits the
                # group and drops with it rather than leaking its rows.
                continue
            kept.append(row)
            continue
        if current is not None and current not in selected:
            continue
        kept.append(row)
    return tuple(kept), len(kept) != len(rows)


def _scope_block(block, *, facilities, selected):
    if block.key not in _ASSET_BLOCK_KEYS or block.source == "Omit":
        return block
    changed = False
    rows = block.rows
    if rows:
        from app.monthly_report_model import known_sections
        spec = next((spec for section in known_sections() for spec in section.blocks
                     if spec.key == block.key), None)
        columns = tuple(column.title for column in spec.columns) if spec else ()
        scoped, edited = _filter_rows(rows, columns, facilities=facilities, selected=selected)
        if edited:
            rows, changed = scoped, True
    tables = []
    for table in block.extra_tables:
        scoped, edited = _filter_rows(table.rows, table.columns,
                                      facilities=facilities, selected=selected)
        if not edited:
            tables.append(table)
            continue
        changed = True
        # A table left with no data rows renders an empty grid under a stale
        # intro; drop it. Its source reference stays on the block: the
        # content was reviewed, this site simply has no rows in it.
        if scoped:
            tables.append(replace(table, rows=scoped))
    if not changed:
        return block
    return replace(block, rows=rows, extra_tables=tuple(tables),
                   text=_scoped_intro(block.text, tables))


def _scoped_intro(text, tables):
    """Keep the asset list's intro line true after rows drop (#1450).

    Only an explicit "items N-M" line is updated, and only when the kept
    rows still form one contiguous numbered run, so the rewritten range is
    exactly the rows the report shows. Anything else (prose, campus
    enumerations, gaps) is source text this view cannot verify, and stays.
    """
    if not text.strip():
        return text
    numbers = []
    for table in tables:
        if _campus_column(table.columns) is not None:
            return text  # A campus-column table's first cell is not an item number.
        for row in table.rows:
            if _band_label(row):
                continue
            first = str(row[0]).strip() if row else ""
            if not _ITEM_NUMBER.fullmatch(first):
                return text
            numbers.append(int(first))
    if not numbers:
        return text
    low, high = min(numbers), max(numbers)
    if sorted(set(numbers)) != list(range(low, high + 1)):
        return text
    matches = list(_ITEM_RANGE.finditer(text))
    if len(matches) != 1:
        return text
    match = matches[0]
    if (int(match.group(1)), int(match.group(3))) == (low, high):
        return text
    if low == high:
        singular = match.group(0).startswith("Item") and "Item" or "item"
        return text[:match.start()] + singular + " " + str(low) + text[match.end():]
    prefix = match.group(0)[:match.start(1) - match.start(0)]
    return text[:match.start()] + prefix + str(low) + match.group(2) + str(high) + text[match.end():]


def scope_asset_tables_to_report(draft):
    """Render-time view: carried asset tables limited to this report's sites."""
    selected = {facility.key for facility in draft.profile.facilities}
    if not selected:
        return draft
    facilities = _known_facilities(draft.profile)
    if len({facility.key for facility in facilities}) <= len(selected):
        return draft  # No other known campus could appear.
    blocks = tuple(_scope_block(block, facilities=facilities, selected=selected)
                   for block in draft.blocks)
    if blocks == draft.blocks:
        return draft
    return replace(draft, blocks=blocks)
