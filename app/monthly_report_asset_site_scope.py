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
_ASSET_BLOCK_KEYS = frozenset({"capital_renewal", "end_of_life"})
_ITEM_RANGE = re.compile(
    r"(?i)\bitems?\s+(\d{1,6})(\s*(?:-|\u2013|\u2014|to|through)\s*)(\d{1,6})\b")
_ITEM_NUMBER = re.compile(r"\d{1,6}\Z")
_CAMPUS_BAND = re.compile(r"\b(?:site|campus|facility|hospital|annex|medical center)\b", re.I)
SCOPE_REVIEW_MESSAGE = ("Some covered-asset rows have an unrecognized or missing site. "
                        "Review their site or remove them from this report before creating files.")


def _known_facilities(profile):
    from app.monthly_report_capacity import contract_facilities
    return contract_facilities(profile)


def _campus_key(label, facilities):
    from app.monthly_report_capacity import match_site
    label = " ".join(str(label or "").split())
    return match_site(label, facilities) if label else ""


def _site_columns(columns):
    """Site-like columns; a Building or Location beside a Campus is not a second site.

    A contract asset list commonly prints "Campus" and "Building" side by
    side. The campus names the site; the building is a place inside it
    (#1780). Two campus-level columns stay ambiguous.
    """
    matches = [index for index, title in enumerate(columns)
               if _SITE_COLUMN.fullmatch(re.sub(r"[^a-z0-9]", "", str(title).casefold()))]
    if len(matches) > 1:
        campus = [index for index in matches
                  if not re.sub(r"[^a-z]", "", str(columns[index]).casefold()).startswith(("building", "location"))]
        if len(campus) == 1:
            return campus
    return matches


def _campus_column(columns):
    matches = _site_columns(columns)
    return matches[0] if len(matches) == 1 else None


def _band_label(row):
    """A row whose only text sits in its first cell: a group header or a one-line note."""
    return bool(row) and str(row[0]).strip() and not any(str(cell).strip() for cell in row[1:])


def _table_groups(tables):
    """Group only the headerless continuations the renderer will fold."""
    groups = []
    for table in tables:
        columns = groups[-1][0].columns if groups else ()
        if (not table.columns and table.rows and columns
                and all(len(row) == len(columns) for row in table.rows)
                and any(cell is not None and str(cell).strip() for row in table.rows for cell in row)):
            groups[-1].append(table)
        else:
            groups.append([table])
    return tuple(tuple(group) for group in groups)


def _is_asset_schedule(block, columns):
    if block.key == "end_of_life":
        return True
    # Priority Zero recommendations have their own policy. Only a Capital
    # table with an identifiable asset and end-of-life field is this schedule.
    from app.monthly_report_capital_replacement import _columns
    return bool(_columns(columns, ("asset", "year")))


def _primary_columns(key, spec):
    if spec is not None and spec.columns:
        return tuple(column.title for column in spec.columns)
    # Older saved section specs can omit columns while their primary rows
    # still use the known built-in schema.
    from app.monthly_report_model import known_sections
    fallback = next((item for section in known_sections() for item in section.blocks
                     if item.key == key), None)
    return tuple(column.title for column in fallback.columns) if fallback else ()


def asset_scope_issues(draft):
    """Find explicit ambiguous campus evidence before any rows are filtered.

    A missing site on a populated site-column row and a campus-like band not
    in the contract directory cannot safely inherit the previous campus. The
    original table is retained; this is a review gate, not a row deletion.
    """
    from app.monthly_report_training_asset_scope import training_asset_scope_issues
    if problems := training_asset_scope_issues(draft):
        return problems
    from app.monthly_report_model import included_sections
    specs = {spec.key: spec for section in included_sections(draft.sections)
             for spec in section.blocks if spec.key in _ASSET_BLOCK_KEYS}
    blocks = [block for block in draft.blocks
              if block.key in specs and block.source != 'Omit']
    if not blocks:
        return ()
    facilities = _known_facilities(draft.profile)

    def ambiguous(rows, columns):
        site_columns = _site_columns(columns)
        if len(site_columns) > 1 and rows:
            return True
        if site_columns:
            index = site_columns[0]
            for row in rows:
                if not any(str(cell or '').strip() for cell in row):
                    continue
                label = str(row[index] or '').strip() if index < len(row) else ''
                if _band_label(row) and index == 0 and not _CAMPUS_BAND.search(label):
                    continue  # A non-site category band is not an asset row.
                if _band_label(row) and index != 0:
                    # A campus band before the site column ("#, Description,
                    # Campus") heads its rows; it is checked, not read as a row
                    # with an empty site (#1780).
                    band = str(row[0]).strip()
                    if _CAMPUS_BAND.search(band) and not _campus_key(band, facilities):
                        return True
                    continue
                if not label or not _campus_key(label, facilities):
                    return True
            return False
        return any(_band_label(row) and _CAMPUS_BAND.search(str(row[0]))
                   and not _campus_key(row[0], facilities) for row in rows)

    for block in blocks:
        columns = _primary_columns(block.key, specs[block.key])
        if (_is_asset_schedule(block, columns) and ambiguous(block.rows, columns)) or any(
                _is_asset_schedule(block, group[0].columns)
                and ambiguous(tuple(row for table in group for row in table.rows), group[0].columns)
                for group in _table_groups(block.extra_tables)):
            return (SCOPE_REVIEW_MESSAGE,)
    return ()


def _filter_row_indices(rows, columns, *, facilities, selected):
    """Keep physical row indices, so repeated values cannot change identity."""
    if not rows:
        return ()
    column = _campus_column(columns) if columns else None
    if column is not None:
        kept = []
        for index, row in enumerate(rows):
            # A campus band before the site column names the rows below it.
            label = row[0] if column and _band_label(row) else (row[column] if column < len(row) else "")
            key = _campus_key(label, facilities)
            if key and key not in selected:
                continue
            kept.append(index)
        return tuple(kept)
    kept = []
    current = None  # None: no campus named yet; otherwise the current campus group key
    for index, row in enumerate(rows):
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
            kept.append(index)
            continue
        if current is not None and current not in selected:
            continue
        kept.append(index)
    return tuple(kept)


def _filter_rows(rows, columns, *, facilities, selected):
    """Return (kept rows, changed) using campus columns or named bands."""
    indices = _filter_row_indices(rows, columns, facilities=facilities, selected=selected)
    return tuple(rows[index] for index in indices), len(indices) != len(rows)


def _scope_block(block, *, facilities, selected, specs):
    if block.key not in _ASSET_BLOCK_KEYS or block.source == "Omit":
        return block
    changed = False
    rows = block.rows
    if rows:
        spec = specs.get(block.key)
        columns = _primary_columns(block.key, spec)
        if _is_asset_schedule(block, columns):
            scoped, edited = _filter_rows(rows, columns, facilities=facilities, selected=selected)
            if edited:
                rows, changed = scoped, True
    tables = []
    for group in _table_groups(block.extra_tables):
        if not _is_asset_schedule(block, group[0].columns):
            tables.extend(group)
            continue
        combined = tuple(row for table in group for row in table.rows)
        kept = _filter_row_indices(combined, group[0].columns, facilities=facilities, selected=selected)
        if len(kept) == len(combined):
            tables.extend(group)
            continue
        changed = True
        kept = set(kept)
        offset, fragments = 0, []
        for table in group:
            fragments.append(tuple((index, row) for index, row in enumerate(table.rows)
                                   if offset + index in kept))
            offset += len(table.rows)
        for index, (table, fragment) in enumerate(zip(group, fragments)):
            # A surviving continuation needs its original column header even
            # when every row on the first page belonged to another campus.
            if fragment or index == 0 and any(fragments[1:]):
                fields = {"rows": tuple(row for _, row in fragment)}
                if hasattr(table, "bold_rows"):
                    positions = {old: new for new, (old, _) in enumerate(fragment)}
                    fields["bold_rows"] = tuple((positions[old], expected)
                        for old, expected in table.bold_rows
                        if old in positions and tuple(table.rows[old]) == tuple(expected))
                tables.append(replace(table, **fields))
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
    from app.monthly_report_training_asset_scope import scope_training_asset_tables
    draft = scope_training_asset_tables(draft)
    selected = {facility.key for facility in draft.profile.facilities}
    if not selected:
        return draft
    facilities = _known_facilities(draft.profile)
    if {facility.key for facility in facilities} <= selected:
        return draft  # No other known campus could appear.
    specs = {spec.key: spec for section in draft.sections for spec in section.blocks}
    blocks = tuple(_scope_block(block, facilities=facilities, selected=selected, specs=specs)
                   for block in draft.blocks)
    if blocks == draft.blocks:
        return draft
    return replace(draft, blocks=blocks)
