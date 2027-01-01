"""Keep identifiable asset tables beside Training/performance within site scope.

Some imported designs place a covered-equipment (asset appendix) table after
the Training content, or inside Equipment Performance Issues, without a
separate section boundary. Ordinary Training/performance tables are not asset
registries; only a table with an explicit asset identifier is handled here,
whether its rows carry a site column or are grouped under campus band rows.
An asset table with neither is this report's own list and stays untouched.
The stored draft and source evidence are unchanged.
"""
from dataclasses import replace
import re

_ASSET_IDS = frozenset({
    'asset id', 'asset identifier', 'asset number', 'asset tag',
    'equipment id', 'equipment identifier', 'equipment number', 'equipment tag',
})
# Destinations where a reviewed performance/asset appendix record can land
# without its own section; its rows must never cross a site boundary.
_SCOPED_BLOCKS = frozenset({('training', 'training_summary'),
                            ('issues', 'equipment_issues')})


def _name(value):
    return ' '.join(re.findall(r'[a-z0-9]+', str(value).casefold()))


# A contract asset list gives each item's end of useful life. A designation
# alone is also a staff job title, so it is no evidence on its own.
_ASSET_LIST_FIELDS = frozenset({'end of useful life', 'expected end of useful life',
                                'estimated end of useful life'})


def _site_columns(columns):
    from app.monthly_report_asset_site_scope import _site_columns as site_columns
    return tuple(site_columns(columns))


def _asset_table(columns):
    if any(_name(title) in _ASSET_IDS for title in columns):
        return True
    # The contract's covered-asset list carried beside Training (#1780). Its
    # rows name their site in a column or under campus band rows; a list
    # with neither is this report's own and stays untouched (_band_sites).
    if any(_name(title) in _ASSET_LIST_FIELDS for title in columns):
        return True
    # Any asset schedule the capital checks recognize (an asset and its life
    # year) is scoped the same way wherever it is carried.
    from app.monthly_report_capital_replacement import _columns
    return bool(_columns(columns, ('asset', 'year')))


def _row_site_label(row, columns, site):
    """A campus band before the site column names the rows below it."""
    if site and _band_label(row, columns):
        return str(row[0]).strip()
    return row[site]


def _category_band(row, columns, site, facilities):
    """A band such as NEW EQUIPMENT beside a site column names no campus."""
    from app.monthly_report_asset_site_scope import _CAMPUS_BAND, _campus_key
    label = _band_label(row, columns) if site else ''
    return bool(label) and not _campus_key(label, facilities) and not _CAMPUS_BAND.search(label)


def _groups(tables):
    """Keep headerless continuations attached to their identifiable table."""
    groups = []
    for table in tables:
        if (groups and not table.columns and table.rows
                and _asset_table(groups[-1][0].columns)):
            groups[-1].append(table)
        else:
            groups.append([table])
    return tuple(tuple(group) for group in groups)


def _training_blocks(draft):
    from app.monthly_report_model import included_sections
    keys = {spec.key for section in included_sections(draft.sections)
            for spec in section.blocks if (section.key, spec.key) in _SCOPED_BLOCKS}
    return tuple(block for block in draft.blocks if block.key in keys and block.source != 'Omit')


def _band_label(row, columns):
    """A row whose only text sits in its first cell: a campus/category band."""
    if len(row) != len(columns) or not str(row[0] or '').strip():
        return ''
    return str(row[0]).strip() if not any(str(cell or '').strip() for cell in row[1:]) else ''


def _band_sites(group, facilities):
    """Site key governing each row of a band-grouped table, or None per row.

    Returns None when no band row carries campus evidence: without a site
    column or campus bands it is this report's own asset list, so a lone
    category band (``NEW EQUIPMENT``) or an asset row with an empty
    condition never activates scoping. Once campus evidence exists, a
    category band inherits the current campus; a campus-like band the
    contract directory does not know, and any row before the first campus
    band, govern nothing and need review.
    """
    from app.monthly_report_asset_site_scope import _CAMPUS_BAND, _campus_key
    columns = group[0].columns
    rows = [row for table in group for row in table.rows]
    labels = [_band_label(row, columns) for row in rows]
    if not any(label and (_campus_key(label, facilities)
                          or _CAMPUS_BAND.search(label)) for label in labels):
        return None
    sites, current = [], ''
    for row in rows:
        label = _band_label(row, columns)
        if label:
            key = _campus_key(label, facilities)
            if key:
                current = key
            elif _CAMPUS_BAND.search(label):
                current = ''
            # else: a category band inherits the current campus (or none).
            sites.append(current or None)
        elif not any(str(cell or '').strip() for cell in row):
            sites.append(current)  # A blank row names no site and blocks nothing.
        else:
            sites.append(current if current and len(row) == len(columns) else None)
    return tuple(sites)


def _bad_group(group, facilities):
    from app.monthly_report_asset_site_scope import _campus_key
    columns = group[0].columns
    sites = _site_columns(columns)
    if len(sites) > 1:
        return True
    if not sites:
        band_sites = _band_sites(group, facilities)
        return band_sites is not None and any(site is None for site in band_sites)
    site = sites[0]
    for table in group:
        for row in table.rows:
            if not any(str(cell or '').strip() for cell in row):
                continue
            if _category_band(row, columns, site, facilities):
                continue
            if len(row) != len(columns) or not _campus_key(_row_site_label(row, columns, site), facilities):
                return True
    return False


def training_asset_scope_issues(draft):
    from app.monthly_report_asset_site_scope import SCOPE_REVIEW_MESSAGE, _known_facilities
    blocks = _training_blocks(draft)
    if not blocks:
        return ()
    facilities = _known_facilities(draft.profile)
    if any(_asset_table(group[0].columns) and _bad_group(group, facilities)
           for block in blocks for group in _groups(block.extra_tables)):
        return (SCOPE_REVIEW_MESSAGE,)
    return ()


def _kept_table(table, selected_rows):
    """Preserve physical row emphasis when the disposable view is filtered."""
    fields = {'rows': tuple(row for _, row in selected_rows)}
    if hasattr(table, 'bold_rows'):
        positions = {old: new for new, (old, _) in enumerate(selected_rows)}
        fields['bold_rows'] = tuple((positions[old], expected)
            for old, expected in table.bold_rows
            if old in positions and tuple(table.rows[old]) == tuple(expected))
    if hasattr(table, 'row_tokens'):
        fields['row_tokens'] = (tuple(table.row_tokens[old] for old, _ in selected_rows)
                                if len(table.row_tokens) == len(table.rows) else ())
    return replace(table, **fields)


def scope_training_asset_tables(draft):
    """Project asset rows by exact selected site without touching other rows."""
    from app.monthly_report_asset_site_scope import _campus_key, _known_facilities
    blocks = _training_blocks(draft)
    if not blocks:
        return draft
    selected = {site.key for site in draft.profile.facilities}
    facilities = _known_facilities(draft.profile)
    replacements = {}
    for block in blocks:
        tables, changed = [], False
        for group in _groups(block.extra_tables):
            columns = group[0].columns
            if not _asset_table(columns):
                tables.extend(group)
                continue
            positions = _site_columns(columns)
            if len(positions) > 1:
                # Preflight reports the ambiguity. Fail closed even for a
                # direct renderer that did not call preflight first.
                changed = True
                continue
            if positions:
                site = positions[0]
                rows = [row for table in group for row in table.rows]
                sites = [_campus_key(_row_site_label(row, columns, site), facilities)
                         if len(row) == len(columns) else None for row in rows]
                # A category band goes with the campus of the rows it heads.
                following = None
                for index in reversed(range(len(rows))):
                    if _category_band(rows[index], columns, site, facilities):
                        sites[index] = following
                    elif any(str(cell or '').strip() for cell in rows[index]):
                        following = sites[index]
                row_sites = tuple(sites)
            else:
                row_sites = _band_sites(group, facilities)
                if row_sites is None:
                    tables.extend(group)  # This report's own asset list.
                    continue
            fragments, offset = [], 0
            for table in group:
                kept = tuple((index, row) for index, row in enumerate(table.rows)
                             if row_sites[offset + index] in selected
                             or not any(str(cell or '').strip() for cell in row))
                fragments.append(kept)
                offset += len(table.rows)
            if all(len(kept) == len(table.rows) for table, kept in zip(group, fragments)):
                tables.extend(group)
                continue
            changed = True
            for index, (table, kept) in enumerate(zip(group, fragments)):
                if kept or index == 0 and any(fragments[1:]):
                    tables.append(_kept_table(table, kept))
        if changed:
            replacements[block.key] = replace(block, extra_tables=tuple(tables))
    return replace(draft, blocks=tuple(replacements.get(block.key, block) for block in draft.blocks)) if replacements else draft
