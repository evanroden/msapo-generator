"""Deterministic page roles before paid Monthly section reading.

This is a reading filter, NOT an export/page-inclusion approval. Decisions are
source-id/page bound and cannot change original files or reviewed report blocks.
Ambiguous pages remain available to an operator for one explicit correction.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from hashlib import sha256
import re


# Narrow native document titles shared by file and page routing. Do not
# match "VFD inspection proposal" or arbitrary body mentions.
SERVICE_SUMMARY_HEADING = re.compile(
    r"^(?:(?:preventive|preventative) maintenance(?: job)? summary|"
    r"pm job summary|(?:vfd|variable[ -]frequency[ -]drive) inspection"
    r"(?: data| report| summary)?)\s*:?\s*$", re.I)
_PRICE_FIELD_HEADING = re.compile(
    r"^(?:proposal|quotation|quote)\s+(?:amount|total|price|cost|fees?|budget)\s*[:=]",
    re.I)


def is_price_field_heading(line):
    return bool(_PRICE_FIELD_HEADING.match(line))


# Anchored evidence only. Mentioning a quote, water sample or commissioning in
# the body of a technical service report does not change the report destination.
_HEADINGS = (
    ("activity_summary", re.compile(
        r"^(?:vendor (?:service|technical) report|service (?:report|visit)|"
        r"maintenance (?:service )?report|technical service report|"
        r"monthly activity(?: summary)?)(?:\b|\s*[:\-])", re.I)),
    ("activity_summary", SERVICE_SUMMARY_HEADING),
    ("water_reports", re.compile(
        r"^(?:water[ -]treatment(?:\s+(?:report|log|results?|analysis))?|"
        r"water[ -]analysis|chemical[ -]treatment(?:\s+(?:report|log))?)(?:\b|\s*[:\-])", re.I)),
    ("mbcx_report", re.compile(
        r"^(?:mbcx(?:\s+(?:report|results?|summary))?|"
        r"monitoring[ -]based commissioning(?:\s+report)?|"
        r"system performance report)(?:\b|\s*[:\-])", re.I)),
    ("utility_analysis", re.compile(
        r"^(?:utility (?:scorecard|results?|report|analysis|consumption|usage)|"
        r"monthly (?:energy|utility) (?:scorecard|results?|report|analysis))\b", re.I)),
    ("work_orders", re.compile(
        r"^(?:work[ -]orders?(?:\s+(?:summary|status|report|log|export))?|"
        r"cmms (?:export|report))\b(?!\s*[:#=]|\s+(?:number|id)\b)", re.I)),
    ("training", re.compile(
        r"^(?:training (?:attendance|records?|log|summary|roster)|"
        r"completed training|safety training roster)\b", re.I)),
    ("capital_renewal", re.compile(
        r"^(?:capital (?:renewal|replacement|plan|projects?)|"
        r"equipment replacement plan)\b", re.I)),
    ("proposals", re.compile(
        r"^(?:proposals?(?:\s+(?:scope|summary|report))?|"
        r"quotation|quote(?:\s+(?:summary|scope))?|scope of work)\b", re.I)),
)
_SOURCE_TYPES = {
    "Vendor service": "activity_summary",
    "Improvement / training photo": "activity_summary",
    "Water treatment": "water_reports",
    "MBCx": "mbcx_report",
    "Utility results": "utility_analysis",
    "CMMS export": "work_orders",
    "Training": "training",
    "Capital renewal": "capital_renewal",
    "Proposal / quote": "proposals",
}
_TITLE_TYPES = {destination: kind for kind, destination in _SOURCE_TYPES.items()
                if kind != "Improvement / training photo"}


def title_source_type(text: str) -> tuple[str, tuple[str, ...]]:
    """The source type a document's own title names, with its title lines.

    Reads the first six non-empty lines with the same anchored headings that
    route pages. A price field such as "Quote amount:" is not a title. Returns
    ("", ()) when no title or titles of different types are found.
    """
    lines = [line.strip() for line in str(text).splitlines() if line.strip()][:6]
    found, titles = set(), []
    for line in lines:
        if is_price_field_heading(line):
            continue
        if len(line) <= 150:
            hits = {destination for destination, pattern in _HEADINGS if pattern.match(line)}
            if hits:
                found |= hits
                titles.append(line)
    return (_TITLE_TYPES[found.pop()], tuple(titles)) if len(found) == 1 else ("", ())


_JOB_SUMMARY_TITLE = re.compile(r"^job summary\s*:?$", re.I)
_JOB_ID_FIELD = re.compile(r"^job (?:no\.?|number|#)\s*[:=]?\s*(?P<value>[\w-]*\d[\w-]*)?\s*$", re.I)
_JOB_QUOTE_FIELD = re.compile(
    r"^(?:proposal|quotation|quote|estimate)\b", re.I)
_LABOR_USED = re.compile(r"^parts,? labor and items used\s*:?$", re.I)


def structured_service_job_summary(page_texts):
    """Recognize a field-service form, never a bare or prospective title.

    A job identifier and a native labor-used table with a recorded quantity
    must corroborate the first-page title. Terms on a separate page do not
    classify the document, but explicit commercial fields or a price on
    the form pages defeat this inference. This is not inclusion approval.
    """
    from app.monthly_report_content_policy import page_status

    if not page_texts:
        return False
    pages = tuple((text, tuple(line.strip() for line in text.splitlines() if line.strip()))
                  for text in page_texts)
    first_text, first = pages[0]
    has_job_id = any(
        match["value"] or (i + 1 < len(first) and re.fullmatch(r"[\w-]*\d[\w-]*", first[i + 1]))
        for i, line in enumerate(first[:24]) if (match := _JOB_ID_FIELD.fullmatch(line))
    )
    if (not any(_JOB_SUMMARY_TITLE.fullmatch(line) for line in first[:6])
            or not has_job_id
            or page_status(first_text)[0] != "technical"
            or any(_JOB_QUOTE_FIELD.match(line) for line in first)):
        return False
    from app.monthly_report_content_policy import _without_payment_instructions, contains_price

    for text, lines in pages:
        for i, line in enumerate(lines):
            if not _LABOR_USED.fullmatch(line):
                continue
            # A vendor's remittance block printed on the labor page names how
            # to pay, not a price or an offer, so it does not make the form a
            # quote (#1780). The page itself stays held back from the report.
            # A price anywhere on the original page (even on a remittance
            # line) still keeps the form out of service reports.
            if (contains_price(text)
                    or page_status(_without_payment_instructions(text))[0] != "technical"
                    or any(_JOB_QUOTE_FIELD.match(x) for x in lines)):
                continue
            row = lines[i + 1:i + 9]
            if (any(x.casefold() in {"qty", "quantity"} for x in row)
                    and any(x.casefold() == "labor" for x in row)
                    and any(re.fullmatch(r"[1-9]\d*(?:\.\d+)?|0\.\d*[1-9]\d*", x) for x in row)):
                return True
    return False


_READER_DESTINATIONS = frozenset({"activity_summary", "capital_renewal", "proposals"})
_SITE_LABEL = re.compile(r"(?im)^\s*(?:facility|site|building)\s*[:=]\s*([^\r\n]{1,160})")


@dataclass(frozen=True)
class PageRole:
    source_id: str
    page: int
    destinations: tuple[str, ...]
    rule: str
    page_sha256: str

    @property
    def ambiguous(self) -> bool:
        return len(self.destinations) > 1


def _table_role(content, number):
    # The table index is the spreadsheet page identity. Do not allow an
    # unrelated worksheet to give a second page its table/role.
    if number > len(content.tables):
        return ""
    table = content.tables[number - 1]
    headings = {"".join(re.findall(r"[a-z0-9]+", label.casefold()))
                for label in table.columns}
    if (headings & {"workorder", "wonumber", "wo", "taskcode"}
            and headings & {"finishdate", "completeddate", "status", "taskcodedescription"}):
        return "work_orders"
    if "scope" in headings and (headings & {"vendor", "status", "decision"}):
        return "proposals"
    if "recommendation" in headings and (headings & {"priority", "facility", "site"}):
        return "capital_renewal"
    if "training" in headings and (headings & {"hours", "date", "attendee"}):
        return "training"
    return ""


def classify_page(content, number: int) -> PageRole:
    source = content.source
    if type(number) is not int or not 1 <= number <= len(source.page_texts):
        raise ValueError("Source page is missing or out of range.")
    value = source.page_texts[number - 1]
    found = set()
    for line in (line.strip() for line in value.splitlines()[:6]):
        # A price field is not a Proposal/Quote section heading. Assigning
        # the whole mixed page to Proposals would discard independent work.
        if is_price_field_heading(line):
            continue
        if 0 < len(line) <= 150:
            found.update(destination for destination, pattern in _HEADINGS if pattern.match(line))
    # Strong per-page headings override broad file-level classification.
    if found:
        targets = tuple(sorted(found))
        rule = "page heading" if len(targets) == 1 else "conflicting page headings"
    elif table_role := _table_role(content, number):
        targets, rule = (table_role,), "native table columns"
    elif fallback := _SOURCE_TYPES.get(source.classification):
        targets, rule = (fallback,), "reviewable source type"
    else:
        targets, rule = (), "unclassified source page"
    return PageRole(source.id, number, targets, rule, sha256(value.encode()).hexdigest())


def _site_matches(source, text, profile) -> bool:
    if profile is None:
        return True
    names = {" ".join(name.casefold().split())
             for facility in profile.facilities
             for name in (facility.key, facility.title, *facility.aliases)}
    source_site = " ".join(source.facility.casefold().split())
    if source_site and source_site not in names:
        return False
    # Unknown site stays unresolved in later report preflight; an explicit
    # foreign page label blocks unnecessary AI transmission immediately.
    return all(" ".join(label.casefold().split()) in names for label in _SITE_LABEL.findall(text))


def _period_matches(source, period) -> bool:
    if period is None or not source.service_date:
        return True
    try:
        observed = date.fromisoformat(source.service_date)
    except (TypeError, ValueError):
        return False
    return (observed.year, observed.month) == (period.year, period.month)


def hidden_worksheet_pages(contents):
    """Hidden workbook sheets need explicit row review, so no reader admits them.

    Spreadsheet tables map one-to-one to extracted pages. If that pairing is
    ever missing, every page of a workbook with a hidden sheet stays out.
    """
    hidden = set()
    for content in contents:
        source = content.source
        if not any(table.hidden for table in content.tables):
            continue
        if len(content.tables) == len(source.page_texts):
            hidden.update((source.id, number)
                          for number, table in enumerate(content.tables, 1) if table.hidden)
        else:
            hidden.update((source.id, number) for number in range(1, len(source.page_texts) + 1))
    return frozenset(hidden)


def payment_source_page(content, number):
    """Hold a mixed payment page until a separate excerpt is reviewed."""
    from app.monthly_report_content_policy import source_has_payment_instructions, table_has_payment_instructions
    source = content.source
    if type(number) is not int or not 1 <= number <= len(source.page_texts):
        return True
    if source_has_payment_instructions(source.page_texts[number - 1]):
        return True
    if source.suffix in {'.csv', '.xlsx'} and number <= len(content.tables):
        table = content.tables[number - 1]
        return table_has_payment_instructions(table.columns, table.rows)
    return False


def choose_reader_pages(profile, contents, destination, *, period=None, corrections=None,
                        accepted_pages=(), native_mapped=()):
    """Return exact eligible (source id, page) pairs without modifying evidence.

    Corrections are source/id/page/immutable SHA scoped and can only select one
    of the page's observed candidate roles. One mixed page requires one choice,
    not multiple independent classification/drop-down prompts. Native mapped
    table pages, hidden worksheet pages and report-accepted pages are omitted
    from model input only; the originals stay available for explicit review.
    """
    if destination not in _READER_DESTINATIONS:
        raise ValueError("Unknown reader destination.")
    corrections = corrections or {}
    accepted = set(accepted_pages)
    native = set(native_mapped)
    hidden = hidden_worksheet_pages(contents)
    seen, result = {}, []
    for content in contents:
        source = content.source
        previous = seen.get(source.id)
        if previous is not None:
            if previous != source.fingerprint:
                raise ValueError("Conflicting revisions for the same source identity.")
            continue
        seen[source.id] = source.fingerprint
        if not _period_matches(source, period):
            continue
        for number, text in enumerate(source.page_texts, 1):
            identity = (source.id, number)
            if (identity in accepted or identity in native or identity in hidden
                    or payment_source_page(content, number)
                    or not _site_matches(source, text, profile)):
                continue
            role = classify_page(content, number)
            choice = corrections.get((source.id, number, source.sha256))
            if choice is not None and choice not in role.destinations:
                raise ValueError("The corrected destination is not a candidate for this source page.")
            if role.ambiguous:
                if choice != destination:
                    continue
            elif role.destinations and destination not in role.destinations:
                continue
            elif choice is not None and choice != destination:
                continue
            # No confident role remains eligible under the legacy reader path:
            # never misclassify an unscanned/unstructured unknown by filename.
            result.append(identity)
    return tuple(result)
