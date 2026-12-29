"""Offer source-bound prior proposal rows for a new report's review."""
import calendar
from collections import Counter
from datetime import date as _date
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


_EXPLICIT_SCOPE_TITLES = {'scope', 'scope of work', 'proposed work', 'proposal scope', 'project scope',
                          'proposal description', 'recommended work', 'proposed scope', 'work scope'}
# Plain description variants: review only with actionable wording and a
# recognized decision, so an inventory row under one stays out.
_PLAIN_SCOPE_TITLES = {'description', 'work description', 'description of work', 'project description'}
# Exact header roles that name a proposal/quote/bid identifier. Anything else
# (for example "Proposal Scope" or "Proposal Log") is not an identity column.
_IDENTITY_HEADERS = {
    'proposal', 'proposal id', 'proposal number', 'proposal no', 'proposal ref', 'proposal reference',
    'quote', 'quote id', 'quote number', 'quote no', 'quote ref', 'quote reference',
    'quotation', 'quotation id', 'quotation number', 'quotation no',
    'bid', 'bid id', 'bid number', 'bid no'}
_IDENTIFIER = re.compile(r'(?=[^\s]*\d)[A-Za-z0-9][A-Za-z0-9._/#\-]{1,31}')
_WORK_ORDER_HEADING = re.compile(r'^(?:work ?order|wo|ticket|maintenance|pm|service request|cmms)\b')
_PLACEHOLDERS = {'', 'n a', 'na', 'none', 'nil', 'null', 'tbd', 'tba', 'tbc', 'unknown', 'pending',
                 'approved', 'declined', 'x', 'xx', 'xxx', 'no', 'not applicable', 'not available',
                 'not assigned', 'unassigned', 'no quote', 'no proposal', 'no project', 'see above'}
# Actionable wording: an imperative work verb followed by an object, or a work
# noun followed by "of". The text must not read as a status, date or history.
_ACTION_START = re.compile(
    r'^\W*(?:(?:proposal|proposed|recommended|quote[d]?|bid)\b[\s:\-]*(?:to\s+)?)?'
    r'(?:(?:replace|repair|install|upgrade|inspect|rebuild|retrofit|overhaul|recommission|rewire|'
    r'reseal|add|remove|convert|modify)\s+(?=[A-Za-z0-9])|'
    r'(?:replacement|repair|installation|upgrade|inspection|overhaul|retrofit)\s+of\s+(?=[A-Za-z0-9]))',
    re.I)
_NOT_WORK = re.compile(
    r'\b(?:date|year|completed?|done|finished|unknown|since|operating|in service|condition|age|status|'
    r'last|previous(?:ly)?|history|scheduled|due|expected|estimated|life)\b|\b(?:from|out of) service\b|\b(?:19|20)\d\d\b', re.I)
# Negation is only ever a reason to hold a row back, never proof of proposal type.
_NEGATION = re.compile(
    r"\b(?:do not|don'?t|dont|dnr|dnp|do-not|not|no|none|never|without|w/o|cancel(?:l?ed)?|skip|ignore|"
    r"omit(?:ted)?|exclude[d]?|n\W?/?\W?[ar]|inv(?:entory)?\.?\s*only|ref(?:erence)?\.?\s*only|"
    r"for\s+ref(?:erence)?|info(?:rmation)?\s*only|fyi|nothing)\b", re.I)
_MONTH_NAMES = {}
for _number, _full in enumerate(calendar.month_name):
    if _number:
        _MONTH_NAMES[_full.lower()] = _number
        _MONTH_NAMES[_full[:3].lower()] = _number
_MONTH_NAMES['sept'] = 9
_DATE_SKIP = re.compile(r'install|replace|expir|end of life|warranty|due|completion|target|service')
_DATE_NAME = re.compile(r'date|quoted|issued|received|submitted|sent')


def _meaningful(value):
    name = _name(value)
    return bool(name) and name not in _PLACEHOLDERS and bool(re.search(r'[a-z0-9]', name))


def _negated(text):
    """Negation check on text with typographic apostrophes and dashes normalised."""
    text = str(text).translate({0x2019: "'", 0x2018: "'", 0x02BC: "'", 0x0060: "'", 0x00B4: "'",
                                0x2010: '-', 0x2011: '-', 0x2012: '-', 0x2013: '-', 0x2014: '-'})
    return bool(_NEGATION.search(text))


def _is_identifier(value):
    text = str(value).strip()
    return bool(_IDENTIFIER.fullmatch(text)) and _meaningful(text) and not _negated(text)


def _actionable(text):
    return bool(_ACTION_START.match(text)) and not _NOT_WORK.search(text) and not _negated(text)


def _year(text):
    year = int(text)
    return year + 2000 if year < 100 else year


def _real_date(year, month, day):
    try:
        return _date(year, month, day)
    except ValueError:
        return None


def _month_interpretations(text):
    """Every real (year, month) a date cell can mean; None when it is not a valid date."""
    text = ' '.join(str(text).split())
    match = re.fullmatch(r'(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})'
                         r'(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?\s*(?:Z|([+-])(\d{2}):?(\d{2}))?)?', text)
    if match:
        y, m, d, hh, mm, ss, _sign, oh, om = match.groups()
        if (oh and (int(oh) > 14 or int(om) > 59)) or (hh and int(hh) > 23) or (mm and int(mm) > 59) or (ss and int(ss) > 59):
            return None
        return [(int(y), int(m))] if _real_date(int(y), int(m), int(d)) else None
    match = re.fullmatch(r'(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4})', text)
    if match:
        a, b, y = int(match[1]), int(match[2]), _year(match[3])
        found = []
        if _real_date(y, a, b):
            found.append((y, a))
        if _real_date(y, b, a) and (y, b) not in found:
            found.append((y, b))
        return found or None
    match = re.fullmatch(r'(\d{4})[-/.](\d{1,2})', text)
    if match:
        return [(int(match[1]), int(match[2]))] if 1 <= int(match[2]) <= 12 else None
    match = re.fullmatch(r'(?:(\d{1,2})(?:st|nd|rd|th)?\s+)?([A-Za-z]{3,9})\.?,?\s*'
                         r'(?:(\d{1,2})(?:st|nd|rd|th)?,?\s*)?(\d{4})', text)
    if match and not (match[1] and match[3]):
        month = _MONTH_NAMES.get(match[2].lower())
        day = match[1] or match[3]
        year = int(match[4])
        if month and (not day or _real_date(year, month, int(day))):
            return [(year, month)]
    return None


def _date_state(columns, row, source_period):
    """'ok', 'future' (drop) or 'hold' (explicit date that cannot be typed or is ambiguous)."""
    limit = (source_period.year, source_period.month)
    state = 'ok'
    for index, column in enumerate(columns):
        name = _name(column)
        if index >= len(row) or not _DATE_NAME.search(name) or _DATE_SKIP.search(name):
            continue
        value = str(row[index]).strip()
        if _name(value) in _PLACEHOLDERS or not re.search(r'[A-Za-z0-9]', value):
            continue
        parsed = _month_interpretations(value)
        if not parsed:
            state = 'hold'
        elif all(found > limit for found in parsed):
            return 'future'
        elif any(found > limit for found in parsed):
            state = 'hold'
    return state


def _classify_row(columns, row, source_period):
    """Return 'admit', 'review' or 'drop' for one row of a proposal-section table.

    One strict rule for every table layout, with no layout fallback:
    - admit: only a meaningful per-row identifier under an exact allowlisted
      proposal/quote/quotation/bid identity header, with no negated scope,
      no future date and no held date;
    - review: a scope without such an ID, however action-like (an explicit
      scope column, or an actionable plain Description with a recognized
      decision), a real ID whose scope is negated, or an admitted row whose
      explicit date is ambiguous or cannot be typed. Review rows are carried
      excluded, not_confirmed and unreviewed, so only a person can promote them;
    - drop: negation without an ID, placeholders, future-dated rows and any
      work-order layout without a real proposal identifier.
    Negation only ever lowers a row; it never proves a row is a proposal.
    """
    from app.monthly_report_followups import _DECISIONS, proposal_decision_titles

    names = tuple(_name(column) for column in columns)
    decision_columns = {i for i, title in enumerate(proposal_decision_titles(columns)) if title}

    def cell(index):
        return str(row[index]).strip() if index < len(row) else ''

    dates = _date_state(columns, row, source_period)
    if dates == 'future':
        return 'drop'
    work_order = any(_WORK_ORDER_HEADING.search(name) for name in names)
    identified = any(name in _IDENTITY_HEADERS and index not in decision_columns and _is_identifier(cell(index))
                     for index, name in enumerate(names))
    explicit = [cell(i) for i, name in enumerate(names) if name in _EXPLICIT_SCOPE_TITLES and _meaningful(cell(i))]
    plain = [cell(i) for i, name in enumerate(names) if name in _PLAIN_SCOPE_TITLES and _meaningful(cell(i))]
    decided = any(' '.join(cell(i).casefold().split()) in _DECISIONS for i in decision_columns)
    negated = any(_negated(text) for text in explicit + plain)
    # Automatic admission needs a meaningful ID under an allowlisted identity
    # header. A scope without one, however action-like, is only ever an
    # excluded, not_confirmed suggestion that a person can promote.
    verdict = 'drop'
    if identified:
        verdict = 'review' if negated else 'admit'
    elif work_order or negated:
        verdict = 'drop'
    elif explicit or (decided and any(_actionable(t) for t in plain)):
        verdict = 'review'
    if dates == 'hold' and verdict == 'admit':
        verdict = 'review'
    return verdict


def _inventory_only_table(columns, rows, source_period):
    """True when no row of the table is a candidate or a review item."""
    return all(_classify_row(columns, row, source_period) == 'drop' for row in rows)


def carry_starting_proposals(draft, inspection, analysis, plans, *, filename):
    """Offer only same-scope prior table rows for explicit carry-over.

    The original stays the evidence. Every offered row starts left out as a
    carry-over candidate; existing edited or excluded follow-ups win on
    replay, and no source, shared default, or report state is written.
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

    tables, anchors, occurrences, review_keys = [], {}, Counter(), set()
    for number, item in items:
        table, _ = table_without_prices(item)
        if table is None or not table.columns:
            continue
        if _inventory_only_table(table.columns, table.rows, source_period):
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
            kind = _classify_row(table.columns, row, source_period)
            if kind == 'drop':
                continue
            original, text, _ = _proposal_table_details(table.columns, row, prices)
            if not text:
                continue
            identity = ('proposal', original)
            occurrences[identity] += 1
            count = occurrences[identity]
            key = 'follow-' + _digest(identity if count == 1 else (*identity, 'occurrence', count))[:20]
            if kind == 'review':
                review_keys.add(key)
            anchors[key] = f'docx:{inspection.sha256}:{item.id}:row:{position + 1}'
            selected.append(row)
        if selected:
            tables.append(replace(table, rows=tuple(selected), reference=source_reference(source, number)))
    if not tables:
        return draft
    block = ResolvedBlock('proposals', 'Last month', extra_tables=tuple(tables))
    scratch = replace(draft, period=source_period, blocks=(block,))
    existing = {item.key for item in draft.follow_ups}
    proposed = tuple(replace(item, source_item_ref=anchors[item.key],
                             included=False, carryover_candidate=True,
                             **({'status': 'not_confirmed'} if item.key in review_keys else {}))
                     for item in seed_followups(scratch)
                     if item.category == 'proposal' and item.key not in existing and item.key in anchors)
    if not proposed:
        return draft
    sources = draft.sources if any(item.id == source.id for item in draft.sources) else (*draft.sources, source)
    return replace(draft, follow_ups=(*draft.follow_ups, *proposed), sources=sources)
