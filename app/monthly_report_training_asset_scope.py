"""Keep identifiable asset tables carried under Training within site scope.

Some imported designs place a covered-equipment table after the Training
content without a separate section boundary. Ordinary Training tables are not
asset registries; only a table with an explicit asset identifier and a site
column is handled here. The stored draft and source evidence are unchanged.
"""
from dataclasses import replace
import re

_ASSET_IDS = frozenset({
    'asset id', 'asset identifier', 'asset number', 'asset tag',
    'equipment id', 'equipment identifier', 'equipment number', 'equipment tag',
})


def _name(value):
    return ' '.join(re.findall(r'[a-z0-9]+', str(value).casefold()))


def _site_columns(columns):
    from app.monthly_report_asset_site_scope import _SITE_COLUMN
    return tuple(index for index, title in enumerate(columns)
                 if _SITE_COLUMN.fullmatch(re.sub(r'[^a-z0-9]', '', str(title).casefold())))


def _asset_table(columns):
    return bool(_site_columns(columns) and any(_name(title) in _ASSET_IDS for title in columns))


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
    keys = {spec.key for section in included_sections(draft.sections) if section.key == 'training'
            for spec in section.blocks if spec.key == 'training_summary'}
    return tuple(block for block in draft.blocks if block.key in keys and block.source != 'Omit')


def _bad_group(group, facilities):
    from app.monthly_report_asset_site_scope import _campus_key
    columns = group[0].columns
    sites = _site_columns(columns)
    if len(sites) != 1:
        return True
    site = sites[0]
    for table in group:
        for row in table.rows:
            if not any(str(cell or '').strip() for cell in row):
                continue
            if len(row) != len(columns) or not _campus_key(row[site], facilities):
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
    """Project asset rows by exact selected site without touching Training rows."""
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
            if len(positions) != 1:
                # Preflight reports the ambiguity. Fail closed even for a
                # direct renderer that did not call preflight first.
                changed = True
                continue
            site = positions[0]
            fragments = []
            for table in group:
                kept = tuple((index, row) for index, row in enumerate(table.rows)
                             if len(row) == len(columns)
                             and _campus_key(row[site], facilities) in selected)
                fragments.append(kept)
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
