"""Offer source-bound prior proposal rows for a new report's review."""
from collections import Counter
from dataclasses import replace
from pathlib import Path
import re

from app.monthly_report_model import ReportPeriod, ReportSource, ResolvedBlock


def _name(value):
    return ' '.join(re.findall(r'[a-z0-9]+', str(value).casefold()))


def _row_belongs(columns, row, profile):
    """Do not use a combined cover to assign an unscoped or foreign row."""
    titles = {'facility', 'facility name', 'site', 'site name', 'campus', 'hospital', 'location'}
    indexes = [index for index, title in enumerate(columns) if _name(title) in titles]
    values = [_name(row[index]) for index in indexes if index < len(row) and str(row[index]).strip()]
    if not values:
        return len(profile.facilities) == 1
    matches = []
    for value in values:
        keys = {facility.key for facility in profile.facilities
                if value in {_name(label) for label in (facility.key, facility.title, *facility.aliases)}}
        if len(keys) != 1:
            return False
        matches.extend(keys)
    return len(set(matches)) == 1


def _inventory_only_table(columns, rows):
    """Avoid making proposal decisions from a clearly identified asset list.

    An asset reference on its own is also common in real proposals. Preserve
    explicit proposal/quote fields and an actionable scope with a recognized
    decision for ordinary human review; only the unambiguous inventory shape
    is kept out of automatic proposal carryover.
    """
    from app.monthly_report_followups import _DECISIONS, proposal_decision_titles

    names = tuple(_name(column) for column in columns)
    if (any(re.search(r'\b(?:proposal|quote|quotation|bid)\b', name) for name in names)
            or any(name in {'project number', 'project no'} for name in names)):
        return False
    scope = {'scope', 'scope of work', 'work description', 'description of work'}
    decision_indexes = [index for index, title in enumerate(proposal_decision_titles(columns)) if title]
    if any(name in scope for name in names) and any(
            index < len(row) and ' '.join(str(row[index]).casefold().split()) in _DECISIONS
            for row in rows for index in decision_indexes):
        return False
    identity = {'asset id', 'asset number', 'asset tag', 'equipment id',
                'equipment number', 'equipment tag', 'equipment identifier'}
    characteristics = {'asset', 'asset name', 'asset type', 'equipment', 'equipment name',
                       'equipment type', 'manufacturer', 'model', 'model number',
                       'serial number', 'installation date', 'install date',
                       'replacement year', 'expected replacement', 'end of life'}
    return bool(identity.intersection(names) and len(characteristics.intersection(names)) >= 2)


def carry_starting_proposals(draft, inspection, analysis, plans, *, filename):
    """Add only same-scope prior table rows as unconfirmed carryover.

    The original stays the evidence. Existing edited or excluded follow-ups
    win on replay, and no source, shared default, or report state is written.
    """
    from app.monthly_report_content_policy import proposal_price_columns
    from app.monthly_report_followups import _digest, _proposal_table_details, seed_followups
    from app.monthly_report_sections import table_without_prices
    from app.monthly_report_source_scope import correct_scope
    from app.monthly_report_sources import source_reference
    from app.monthly_report_start_import import cover_report_periods

    if (analysis.site_relation != 'same' or
            {site.key for site in analysis.source_sites} != {site.key for site in draft.profile.facilities} or
            not analysis.source_period or tuple(analysis.source_period) not in cover_report_periods(inspection)):
        return draft
    source_period = ReportPeriod(*analysis.source_period)
    if source_period.start >= draft.period.start:
        return draft
    if ('proposals' in draft.omitted_sections or 'proposals' in draft.profile.excluded_sections or
            not any(section.key == 'proposals' and section.included for section in draft.sections)):
        return draft
    plan = next((p for p in plans if p.get('key') == 'proposals'), None)
    if (not plan or plan.get('omit') or not plan.get('approved') or
            plan.get('source_sha256') != inspection.sha256 or plan.get('source_site_relation') != 'same'):
        return draft
    eligible = set(plan.get('monthly_not_carried', ()))
    items = [(number, item) for number, item in enumerate(inspection.items, 1)
             if item.id in eligible and item.kind == 'table' and item.section == 'proposals'
             and item.part == 'word/document.xml']
    if not items:
        return draft

    texts = tuple(item.text or '\n'.join('\t'.join(row) for row in item.rows)
                  for item in inspection.items)
    source = next((item for item in draft.sources if item.id == inspection.sha256), None)
    if source is not None:
        if source.sha256 != inspection.sha256 or source.suffix != '.docx' or source.page_texts != texts:
            raise ValueError('The saved starting-report source differs from this original. Review the source before importing proposals.')
    else:
        source = ReportSource(inspection.sha256, Path(str(filename).replace('\\', '/')).name or 'Starting report.docx',
                              inspection.sha256, '.docx', page_texts=texts,
                              notices=('DOCX selections are extracted items, not Word page numbers.',))
        source = correct_scope(source, draft.profile, tuple(site.key for site in analysis.source_sites))

    tables, anchors, occurrences = [], {}, Counter()
    for number, item in items:
        table, _ = table_without_prices(item)
        if table is None or not table.columns:
            continue
        if _inventory_only_table(table.columns, table.rows):
            continue
        positions = [index for index in range(item.table_header_row, len(item.rows))
                     if index >= len(item.table_row_roles) or item.table_row_roles[index] != 'repeated_header'][1:]
        if len(positions) != len(table.rows):
            continue  # A derived row without an exact original coordinate is not a candidate.
        selected = []
        prices = proposal_price_columns(table.columns, table.rows)
        for position, row in zip(positions, table.rows):
            if not _row_belongs(table.columns, row, draft.profile):
                continue
            original, text, _ = _proposal_table_details(table.columns, row, prices)
            if not text:
                continue
            identity = ('proposal', original)
            occurrences[identity] += 1
            count = occurrences[identity]
            key = 'follow-' + _digest(identity if count == 1 else (*identity, 'occurrence', count))[:20]
            anchors[key] = f'docx:{inspection.sha256}:{item.id}:row:{position + 1}'
            selected.append(row)
        if selected:
            tables.append(replace(table, rows=tuple(selected), reference=source_reference(source, number)))
    if not tables:
        return draft
    block = ResolvedBlock('proposals', 'Last month', extra_tables=tuple(tables))
    scratch = replace(draft, period=source_period, blocks=(block,))
    existing = {item.key for item in draft.follow_ups}
    proposed = tuple(replace(item, source_item_ref=anchors[item.key]) for item in seed_followups(scratch)
                     if item.category == 'proposal' and item.key not in existing and item.key in anchors)
    if not proposed:
        return draft
    sources = draft.sources if any(item.id == source.id for item in draft.sources) else (*draft.sources, source)
    return replace(draft, follow_ups=(*draft.follow_ups, *proposed), sources=sources)
