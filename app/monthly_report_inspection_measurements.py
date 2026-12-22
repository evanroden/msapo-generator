"""Source-bound inspection-row candidates; extraction never approves output."""
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re
import unicodedata

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import (
    contains_price, source_has_payment_instructions, table_has_payment_instructions,
)
from app.monthly_report_work_order_normalized import _date

MAX_TABLES = 100
MAX_ROWS = 5000
MAX_CELLS = 100_000
_INSPECTION_LABEL = re.compile(r"\b(?:inspection|inspections|equipment readings|maintenance checks?)\b", re.I)
_PDF_INSPECTION_HEADING = re.compile(
    r"(?im)^[ \t]*(?:(?:equipment|site|maintenance)[ \t]+)?inspections?"
    r"(?:[ \t]+(?:report|readings|checklist|results|log))?[ \t]*$"
    r"|^[ \t]*(?:equipment readings|maintenance checks?)[ \t]*$"
)
_OTHER_FAMILY = re.compile(r"\b(?:water|laboratory|lab|training|proposal|invoice)\b", re.I)
HEADERS = {
    "site": {"site", "facility", "hospital"},
    "equipment": {"equipment", "equipment id", "equipment number", "asset", "asset id", "asset number"},
    "date": {"date", "inspection date", "service date", "reading date"},
    "reading": {"reading", "measurement", "measured value", "reading value", "value"},
    "unit": {"unit", "units", "unit of measure"},
    "note": {"note", "notes", "remark", "remarks", "observation", "observations"},
    "parameter": {"parameter", "measurement type", "reading type", "metric"},
}


def original_row_key(source_sha256, page, location, cells):
    """Identity of one original row, independent of its reviewed values."""
    value = (source_sha256, page, location, tuple(cells))
    return sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class InspectionCandidate:
    source_id: str
    source_sha256: str
    source_fingerprint: str
    page: int
    location: str
    original_cells: tuple[str, ...]
    site: str
    equipment: str
    date: str
    reading: str
    unit: str
    note: str
    issues: tuple[str, ...] = ()
    parameter: str = ""

    @property
    def key(self):
        return original_row_key(self.source_sha256, self.page, self.location, self.original_cells)


@dataclass(frozen=True)
class InspectionExtraction:
    rows: tuple[InspectionCandidate, ...]
    notices: tuple[str, ...]


@dataclass(frozen=True)
class InspectionGroup:
    identity: tuple[str, ...]
    options: tuple[tuple[InspectionCandidate, ...], ...]

    @property
    def conflict(self):
        # Matching rows in different originals can corroborate one reading.
        # Repeated physical rows in the same original may instead be separate
        # observations; require a decision rather than silently collapsing.
        return (len(self.options) > 1 or any(
            len({row.source_id for row in option}) != len(option) for option in self.options))


@dataclass(frozen=True)
class InspectionProposal:
    scope: str
    groups: tuple[InspectionGroup, ...]
    needs_review: tuple[InspectionCandidate, ...]
    notices: tuple[str, ...]

    @property
    def fingerprint(self):
        return sha256(json.dumps(review_identity(self), sort_keys=True, ensure_ascii=False,
                                 separators=(",", ":")).encode()).hexdigest()


def review_identity(value):
    """Keep pre-label review identities when no parameter was extracted."""
    def strip_empty_parameter(item):
        if isinstance(item, dict):
            return {key: strip_empty_parameter(field) for key, field in item.items()
                    if key != "parameter" or field != ""}
        if isinstance(item, (tuple, list)):
            return [strip_empty_parameter(field) for field in item]
        return item
    return strip_empty_parameter(asdict(value))


def offers_review(content):
    """A cheap hint from existing intake metadata, never an approval."""
    source = content.source
    if source.suffix == ".xlsx":
        return any(_INSPECTION_LABEL.search(table.name) and not _OTHER_FAMILY.search(table.name)
                   and _columns(table.columns) is not None for table in content.tables)
    if source.suffix == ".pdf":
        return any(_PDF_INSPECTION_HEADING.search(text[:500]) for text in source.page_texts)
    return False


def inspection_table_page(text):
    """A narrow native-text hint that a PDF page needs row review.

    This holds the page from automatic prose extraction; it does not prove a
    table was extracted or approve any row. The original remains reviewable.
    """
    return bool(_PDF_INSPECTION_HEADING.search(text[:500]) and _columns(text.splitlines()) is not None)


def prepare(draft, contents):
    """Read a current report's originals without accepting any measurements."""
    from app.monthly_report_work_order_review_flow import scope
    current = {source.id: source for source in draft.sources}
    if len(current) != len(draft.sources):
        raise ValueError("The report has ambiguous duplicate source identities; no inspection rows were changed.")
    rows, notices, seen = [], [], set()
    for content in sorted(contents, key=lambda item: item.source.id):
        source = content.source
        if source.suffix not in (".xlsx", ".pdf"):
            continue
        if source.id in seen:
            raise ValueError("A source occurs more than once in this inspection review.")
        seen.add(source.id)
        if source.id not in current or current[source.id].fingerprint != source.fingerprint:
            raise ValueError("An inspection source changed or was removed. Reopen its current file.")
        found = extract(draft.profile, draft.period, content)
        rows.extend(found.rows)
        notices.extend(f"{source.filename} · {notice}" for notice in found.notices)
        if len(rows) > MAX_ROWS:
            raise ValueError("Inspection sources exceed the row review budget.")
    return InspectionProposal(scope(draft), reconcile(rows),
                              tuple(row for row in rows if row.issues), tuple(notices))


def reconcile(rows):
    """Group equivalent evidence; differing values remain explicit choices.

    Separate named measurements only when a single original actually lists
    every named kind for this equipment and day. Different labels in two
    separate originals could be synonyms for the same measurement; keep those
    together as a conflict rather than silently printing both.
    """
    by_equipment = {}
    for row in rows:
        if not row.issues:
            base = (row.site, " ".join(row.equipment.split()), row.date)
            by_equipment.setdefault(base, []).append(row)
    groups = {}
    for base, readings in by_equipment.items():
        def parameter(row):
            return " ".join(unicodedata.normalize("NFKC", row.parameter).casefold().split())

        labels = {parameter(row) for row in readings}
        source_labels = {}
        for row in readings:
            source_labels.setdefault(row.source_id, set()).add(parameter(row))
        separate = ("" not in labels and len(labels) > 1
                    and any(found == labels for found in source_labels.values()))
        for row in readings:
            identity = (*base, parameter(row)) if separate else base
            # Comparison does not change the selected source's spelling.
            # Unit case can be meaningful (mW and MW); never drop the micro
            # sign or punctuation when deciding whether readings agree.
            unit = " ".join(unicodedata.normalize("NFKC", row.unit).split())
            value = (Decimal(row.reading), unit, " ".join(row.note.split()), parameter(row))
            groups.setdefault(identity, {}).setdefault(value, []).append(row)
    return tuple(InspectionGroup(identity, tuple(tuple(option) for option in variants.values()))
                 for identity, variants in groups.items())


def _words(value):
    return " ".join(re.findall(r"[a-z0-9]+", str(value).casefold()))


def _text(value):
    return "" if value is None else str(value).strip()


def _columns(columns):
    """Map explicit headings; a missing unit remains an unresolved row.

    Site, equipment, date and reading still require unambiguous columns.
    A missing unit is never guessed: _row marks each candidate for review.
    """
    names = tuple(_words(value) for value in columns)
    result = {}
    for key, aliases in HEADERS.items():
        found = [index for index, name in enumerate(names) if name in aliases]
        if len(found) > 1 or (key not in {"note", "parameter", "unit"} and not found):
            return None
        result[key] = found[0] if found else None
    return result


def _site(profile, value):
    key = _words(value)
    matches = [facility.key for facility in profile.facilities
               if key and key in {_words(name) for name in (facility.key, facility.title, *facility.aliases)}]
    return matches[0] if len(matches) == 1 else ""


def _site_scope_issues(profile, source, page, site):
    """Compare the row, source and page without changing any site decision."""
    from app.monthly_report_source_scope import page_site_conflicts, page_site_labels, reviewed_scope

    if type(page) is not int or not 1 <= page <= len(source.page_texts):
        return ("The source page is unavailable. Review the source scope.",)
    issues = []
    source_site = _site(profile, source.facility)
    page_text = source.page_texts[page - 1]
    if (source.facility and not source_site) or page_site_conflicts(page_text, profile):
        issues.append("Source page names a site outside this report.")
    elif source_site and site and source_site != site:
        issues.append("Inspection row site conflicts with the source site. Review the source scope.")
    page_sites = {_site(profile, label) for label in page_site_labels(page_text)} - {""}
    if site and page_sites and site not in page_sites:
        issues.append("Inspection row site conflicts with the page site. Review the source scope.")
    if source.scope_review:
        scope = reviewed_scope(source, profile)
        if not scope or scope.get("kind") != "sites":
            issues.append("The source site review is missing or changed. Review the source scope.")
        elif site and site not in scope["facilities"]:
            issues.append("Inspection row site is outside the source's reviewed scope.")
    return tuple(issues)


def _row(profile, period, source, page, location, columns, mapping, cells, *,
         source_fingerprint=None, scope_cache=None):
    cells = tuple(_text(value) for value in cells)
    def cell(name):
        index = mapping[name]
        return cells[index] if index is not None and index < len(cells) else ""
    site, equipment, day = _site(profile, cell("site")), cell("equipment"), _date(cell("date"))
    reading, unit, note, parameter = cell("reading"), cell("unit"), cell("note"), cell("parameter")
    issues = []
    if not site:
        issues.append("Site is missing, ambiguous or outside the selected report.")
    # The scope check scans the page's full text. All rows of this physical
    # table share that text, source and profile, so recheck only for each
    # distinct resolved site. The caller's cache never crosses a table or read.
    if scope_cache is None:
        scope_cache = {}
    if site not in scope_cache:
        scope_cache[site] = _site_scope_issues(profile, source, page, site)
    issues.extend(scope_cache[site])
    if not equipment:
        issues.append("Equipment identity is missing.")
    if not day or not period.start.isoformat() <= day <= period.end.isoformat():
        issues.append("Inspection date is missing, ambiguous or outside this month.")
    try:
        number = Decimal(reading)
        if not reading or not number.is_finite():
            raise InvalidOperation
    except InvalidOperation:
        issues.append("Reading is missing or not an unambiguous number.")
    if not unit:
        issues.append("Unit is missing.")
    from app.monthly_report_text_cleanup import clean_characters
    if (any(len(value) > 500 for value in cells) or contains_price("\n".join(cells))
            or clean_characters(parameter) != parameter or source_has_payment_instructions(parameter)):
        issues.append("The row needs content or financial review before inclusion.")
    return InspectionCandidate(source.id, source.sha256,
                               source.fingerprint if source_fingerprint is None else source_fingerprint,
                               page, location,
                               cells, site, equipment, day, reading, unit, note, tuple(issues), parameter)


def _rows(profile, period, source, page, location, columns, rows):
    mapping = _columns(columns)
    if mapping is None:
        return (), False
    if len(rows) > MAX_ROWS or sum(len(row) for row in rows) > MAX_CELLS:
        raise ValueError("Inspection table exceeds the review budget.")
    financial = table_has_payment_instructions(columns, rows)
    result = []
    scope_cache = {}
    # The fingerprint includes all source pages and can be expensive for a
    # large sheet. Bind every row to this exact immutable source revision once.
    source_fingerprint = source.fingerprint
    for number, row in enumerate(rows):
        if not any(_text(value) for value in row):
            continue
        candidate = _row(profile, period, source, page, location(number), columns, mapping, row,
                         source_fingerprint=source_fingerprint, scope_cache=scope_cache)
        if financial:
            from dataclasses import replace
            candidate = replace(candidate, issues=(*candidate.issues,
                                "The source table needs payment-details review."))
        result.append(candidate)
    return tuple(result), True


def extract(profile, period, content):
    """Read a supported original into review candidates with physical locations."""
    source = content.source
    candidates, notices = [], []
    if source.suffix == ".xlsx":
        raw = sources.source_bytes(profile, source)
        tables = sources._spreadsheet(raw, ".xlsx")
        if len(tables) > MAX_TABLES:
            raise ValueError("Inspection workbook exceeds the table review budget.")
        for number, table in enumerate(tables, 1):
            if (not _INSPECTION_LABEL.search(table.name) or _OTHER_FAMILY.search(table.name)
                    or _columns(table.columns) is None):
                continue
            locations = sources.worksheet_row_locations(table)
            if table.hidden or table.missing_formula_cache_count or len(locations) != len(table.rows):
                notices.append(f"Worksheet {number} needs visible, cached cells and exact row locations.")
                continue
            found, _ = _rows(profile, period, source, number, locations.__getitem__, table.columns, table.rows)
            candidates.extend(found)
    elif source.suffix == ".pdf":
        with sources._open_large_pdf(profile, source) as pdf:
            if len(pdf) > 150:
                raise ValueError("Inspection PDF exceeds the page review budget.")
            if len(pdf) != len(source.page_texts):
                raise ValueError("The saved inspection PDF page inventory changed; review its original again.")
            for page_index, page in enumerate(pdf):
                number = page_index + 1
                if number in source.needs_vision:
                    notices.append(f"Page {number} needs visual review before extracting rows.")
                    continue
                # A generic results grid can be Water, a scorecard or another
                # evidence family. An inspection heading is required before
                # proposing these cells for Activity review.
                page_text = source.page_texts[page_index]
                if not _PDF_INSPECTION_HEADING.search(page_text[:500]):
                    continue
                financial_page = contains_price(page_text) or source_has_payment_instructions(page_text)
                from app.monthly_report_pre_model_routing import classify_page
                role = classify_page(content, number)
                if role.ambiguous or (role.destinations and "activity_summary" not in role.destinations):
                    continue
                tables = page.find_tables(strategy="lines").tables
                if not tables:
                    tables = page.find_tables(strategy="text").tables
                if len(tables) > 16:
                    raise ValueError("Inspection PDF page exceeds the table review budget.")
                matched_page = False
                for index, table in enumerate(sorted(tables, key=lambda item: (item.bbox[1], item.bbox[0])), 1):
                    values = table.extract()
                    if not values:
                        continue
                    columns = tuple(_text(cell) for cell in values[0])
                    rows = tuple(tuple(_text(cell) for cell in row) for row in values[1:])
                    found, matched = _rows(profile, period, source, number,
                        lambda row, page=number, table=index: f"Page {page}, table {table}, row {row + 2}",
                        columns, rows)
                    if matched:
                        matched_page = True
                        if financial_page:
                            from dataclasses import replace
                            found = tuple(replace(item, issues=(*item.issues,
                                "The original page needs financial review before these rows can be included."))
                                for item in found)
                        candidates.extend(found)
                if inspection_table_page(page_text) and not matched_page:
                    notices.append(f"Page {number} has inspection headings but its table could not be read; review the original page.")
    else:
        raise ValueError("Inspection measurements require a PDF or XLSX original.")
    if len(candidates) > MAX_ROWS:
        raise ValueError("Inspection sources exceed the row review budget.")
    return InspectionExtraction(tuple(candidates), tuple(notices))
