"""Explicit source metadata corrections; original bytes and page decisions stay intact."""
from dataclasses import replace
import re
from datetime import date

KEEP_FACILITY = "__keep_source_facility__"


def source_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


_MONTH_YEAR = (
    r"(January|February|March|April|May|June|July|August|September|October|November|December)"
    r"\s+(20\d{2})")
_PERIOD_LABEL = re.compile(
    r"(?:reporting period|reporting month|service period|service month)\s*[:=]\s*"
    + _MONTH_YEAR, re.IGNORECASE)
_MONTH_LINE = re.compile(_MONTH_YEAR, re.IGNORECASE)
_REPORT_HEADING = re.compile(r"(?:monthly (?:activity |service |inspection )?report)", re.IGNORECASE)


def source_month(source):
    """(year, month) of the source: its full date, else its recorded title-page month."""
    when = source_date(source.service_date)
    if when:
        return when.year, when.month
    value = getattr(source, "service_month", "")
    try:
        year, month = value.split("-")
        return (int(year), int(month)) if 1 <= int(month) <= 12 else None
    except ValueError:
        return None


def date_in_period(source, period):
    """True/False when the date or month is known; None when nothing is established."""
    when = source_date(source.service_date)
    if when:
        return period.start <= when <= period.end
    if source.service_date:
        return None  # an unreadable typed date still needs a person
    month = source_month(source)
    return None if month is None else month == (period.year, period.month)


def title_page_month(source):
    """Read an explicit report period, never a date mentioned in body prose."""
    import calendar
    pages = getattr(source, "page_texts", ()) or ()
    head = (pages[0] if pages else "")[:1500]
    lines = [line.strip() for line in head.splitlines() if line.strip()][:12]
    found = set()
    for i, line in enumerate(lines):
        match = _PERIOD_LABEL.fullmatch(line)
        if match is None and i and _REPORT_HEADING.fullmatch(lines[i - 1]):
            match = _MONTH_LINE.fullmatch(line)
        if match:
            found.add((int(match[2]), [n.lower() for n in calendar.month_name].index(match[1].lower())))
    return next(iter(found)) if len(found) == 1 else None



def facility_choice(source, profile):
    """Map only a unique exact title/key/alias; never infer a site from a filename."""
    value = source.facility.strip().casefold()
    if not value:
        from app.monthly_report_source_scope import (
            CONTRACT_ARTWORK, MULTIPLE_FACILITIES, source_review,
        )
        scope = source_review(source)
        if scope:
            return CONTRACT_ARTWORK if scope.get("kind") == "contract_artwork" else MULTIPLE_FACILITIES
        return ""
    matches = [site.key for site in profile.facilities
               if value in {name.strip().casefold() for name in
                            (site.key, site.title, *site.aliases)}]
    return matches[0] if len(matches) == 1 else KEEP_FACILITY


def detail_problems(source, profile, period, *, in_report=False, draft=None):
    """Short, read-only reasons to expose a saved source's correction route."""
    if not in_report and (source.classification == "Reference only" or not source.selected_pages):
        return ()
    problems = []
    in_period = date_in_period(source, period)
    if in_period is None:
        problems.append("date unreadable" if source.service_date else "date unknown")
    elif not in_period:
        problems.append("date outside this report month")
    site = facility_choice(source, profile)
    if not site:
        from app.monthly_report_source_scope import included_scope_valid
        if not (in_report and draft is not None and draft.profile == profile and draft.period == period
                and included_scope_valid(draft, source)):
            problems.append("site unknown")
    elif site == KEEP_FACILITY:
        problems.append("site does not match this report")
    elif source.scope_review:
        from app.monthly_report_source_scope import reviewed_scope
        if reviewed_scope(source, profile) is None:
            problems.append("source scope changed; review its sites")
    return tuple(problems)


def correct_source_details(source, profile, chosen_date, chosen_facility, *, chosen_facilities=(), artwork_keys=()):
    """Apply an explicit correction without relabeling a source or approving its pages."""
    if chosen_date is not None and type(chosen_date) is not date:
        raise ValueError("Choose one source date, or leave the date unknown.")
    sites = {site.key: site for site in profile.facilities}
    from app.monthly_report_source_scope import CONTRACT_ARTWORK, MULTIPLE_FACILITIES, correct_scope
    if chosen_facility in (MULTIPLE_FACILITIES, CONTRACT_ARTWORK):
        updated = replace(source, service_date=chosen_date.isoformat() if chosen_date else "",
                          facility="", scope_review="")
        return correct_scope(updated, profile, chosen_facilities,
                             contract_artwork=chosen_facility == CONTRACT_ARTWORK, artwork_keys=artwork_keys)
    if chosen_facility == KEEP_FACILITY:
        facility = source.facility
    elif chosen_facility == "":
        facility = ""
    elif chosen_facility in sites:
        facility = sites[chosen_facility].key
    else:
        raise ValueError("Choose an exact site from this report, or keep the source identity unresolved.")
    updated = replace(source, service_date=chosen_date.isoformat() if chosen_date else "",
                      facility=facility, scope_review="")
    return correct_scope(updated, profile, (chosen_facility,)) if chosen_facility in sites else updated


def inherit_report_site(source, profile, blocks):
    """A file that IS the report's own starting report belongs to the report's sites.

    It is recognised only by its exact bytes: the report already holds content
    cited to this file's SHA-256 (docx:<sha>:item). Any other file keeps its own
    site decision. One report site is set directly; several are recorded as the
    report's multi-site scope. Never overrides a site that is already set."""
    if source.facility or source.scope_review or not source.sha256 or not profile.facilities:
        return source
    marker = "docx:" + source.sha256 + ":"
    if not any(ref.startswith(marker) for block in blocks for ref in block.references):
        return source
    keys = tuple(site.key for site in profile.facilities)
    from app.monthly_report_source_scope import MULTIPLE_FACILITIES
    try:
        return correct_source_details(
            source, profile, source_date(source.service_date),
            keys[0] if len(keys) == 1 else MULTIPLE_FACILITIES,
            chosen_facilities=keys if len(keys) > 1 else ())
    except ValueError:
        return source


def _words(value):
    import re
    return " ".join(re.findall(r"[a-z0-9]+", (value or "").casefold()))


def suggest_sites(source, facilities):
    """Sites a source's file name or text names, as a pre-ticked suggestion.

    Matches whole saved names, keys and aliases ignoring case and punctuation,
    plus the initials of a multi-word site name (USH for Unity Specialty
    Hospital): in the file name in any case, in the text only in capitals.
    A suggestion is never saved; the person still confirms it.
    """
    import re
    known = {_words(n) for f in facilities for n in (f.title, f.key, *f.aliases)} - {""}
    labeled = re.finditer(r"(?im)^[ \t]*(?:site|facility|location|property|campus|hospital)[ \t]*[:=][ \t]*([^\r\n]{1,160})",
                          "\n".join(source.page_texts))
    # A labeled site this report does not have means conflicting evidence:
    # suggest nothing and keep the site decision required.
    if any(_words(match[1]) not in known for match in labeled):
        return ()
    name_words = " " + _words(source.filename.rsplit(".", 1)[0]) + " "
    text = "\n".join(source.page_texts)[:30_000]
    text_words = " " + _words(text) + " "
    hits = []
    for site in facilities:
        terms = {_words(n) for n in (site.title, site.key, *site.aliases)} - {""}
        found = [t for t in terms if " " + t + " " in name_words or " " + t + " " in text_words]
        words = [w for w in re.findall(r"[A-Za-z0-9]+", site.title) if w[0].isalpha()]
        initials = "".join(w[0] for w in words).upper() if len(words) >= 3 else ""
        if initials and (" " + initials.casefold() + " " in name_words
                         or re.search(r"(?<![A-Za-z0-9])" + initials + r"(?![A-Za-z0-9])", text)):
            found.append(initials.casefold())
        hits.extend((site, t) for t in found)
    # A short alias inside another matched site's longer name does not count.
    return tuple({site.key: site for site, term in hits
                  if not any(other.key != site.key and term != longer
                             and " " + term + " " in " " + longer + " "
                             for other, longer in hits)}.values())


_MONTH_NAMES = {name: number for number, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), 1)}


def body_dates(text, period=None):
    """Dates a source's own text writes, as real dates.

    Full dates (2026-11-30, 11/30/2026, 11/30/26, "November 30, 2026") count as
    written. A date with no year (11/30, "Nov 30") takes the report's year.
    Numbers that are not clearly dates (1/2 inside a longer figure) are skipped.
    """
    import re
    found = set()

    def add(year, month, day):
        try:
            found.add(date(year, month, day))
        except ValueError:
            pass
    text = text[:30_000]
    for y, m, d in re.findall(r"(?<![\d/.-])(\d{4})-(\d{1,2})-(\d{1,2})(?![\d/-])", text):
        add(int(y), int(m), int(d))
    for m, d, y in re.findall(r"(?<![\d/.-])(\d{1,2})/(\d{1,2})/(\d{4}|\d{2})(?![\d/])", text):
        add(int(y) + (2000 if len(y) == 2 else 0), int(m), int(d))
    if period is not None:
        for m, d in re.findall(r"(?<![\d/.,$-])(\d{1,2})/(\d{1,2})(?!\d|/|%|[.,]\d|-[A-Za-z]|\s*(?:of|per)\b)", text):
            add(period.year, int(m), int(d))
    names = "|".join(sorted(_MONTH_NAMES, key=len, reverse=True))
    short = {name[:3]: number for name, number in _MONTH_NAMES.items()}
    for word, d, y in re.findall(rf"(?i)\b({names}|{'|'.join(short)})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?\b", text):
        month = _MONTH_NAMES.get(word.casefold()) or short.get(word.casefold()[:3])
        if month and (y or period is not None):
            add(int(y) if y else period.year, month, int(d))
    return found


_SERVICE_DATE_LINE = re.compile(
    r"(?:service date|inspection date|visit date|work performed date|work completed date)"
    r"\s*[:=]\s*(.+)", re.IGNORECASE)
_FULL_SERVICE_DATE = re.compile(
    r"(?:20\d{2}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/20\d{2}|"
    r"[A-Za-z]+\.?\s+\d{1,2}(?:st|nd|rd|th)?[,]?\s+20\d{2})", re.IGNORECASE)


def labeled_service_dates(text):
    """Return (label_present, dates, clean): every explicitly labeled service date.

    clean is False when a labeled value is garbled or ambiguous, so callers can
    keep those files for a person instead of inferring from partial evidence.
    No report year or month is borrowed here."""
    found = set()
    labeled = False
    if len(text) > 30_000:
        return True, frozenset(), False  # the bounded scan cannot rule out contradictory fields
    for line in text.splitlines():
        field = _SERVICE_DATE_LINE.fullmatch(line.strip())
        if not field:
            continue
        labeled = True
        value = field[1].strip()
        if not _FULL_SERVICE_DATE.fullmatch(value):
            return True, frozenset(found), False
        values = body_dates(value)
        if len(values) != 1:
            return True, frozenset(found), False
        found.update(values)
    return labeled, frozenset(found), True


MONTHLY_EVENT_PAGE_SLOTS = frozenset({
    "improvements", "vendor_reports", "water_reports", "mbcx_report",
})
_PAGE_EVENT_DATE = re.compile(
    r"(?:^|[;|\t]| {2,}|(?<=\d))\s*"
    r"(?:service dates?|inspection dates?|visit dates?|work performed dates?|"
    r"work completed dates?|sample dates?|sampled dates?|date sampled|date collected|"
    r"collection dates?|service period|inspection period|visit period|sample period|work period)"
    r"\s*[:=]\s*(?P<start>" + _FULL_SERVICE_DATE.pattern + r")(?![\w/]|\.\d)"
    r"(?:\s*(?:to|through|[-–—])\s*(?P<end>" + _FULL_SERVICE_DATE.pattern + r")(?![\w/]|\.\d))?",
    re.IGNORECASE,
)


def page_service_period_conflict(text, period, destination):
    """Recognize proved out-of-month service dates on a monthly evidence page.

    Report/issue dates and other incidental dates are not service dates. This
    bounded check only rejects explicit, independently parsed service labels;
    it does not certify that an otherwise accepted page has complete timing.
    """
    if period is None or destination not in MONTHLY_EVENT_PAGE_SLOTS:
        return False
    if len(text) > 30_000:
        return False  # This bounded check cannot certify long or unreadable pages.
    for line in text.splitlines():
        line = line.strip()
        for field in _PAGE_EVENT_DATE.finditer(line):
            prefix = line[:field.start()].rstrip(' \t;|')
            if re.search(r"\b(?:previous|prior|historical|last|former)\s*$", prefix, re.IGNORECASE):
                continue
            for text_date in (field.group('start'), field.group('end')):
                if not text_date:
                    continue
                values = body_dates(text_date)
                if len(values) == 1 and any((value.year, value.month) != (period.year, period.month)
                                            for value in values):
                    return True
    return False


def explicit_service_date(text):
    """Return (label_present, date) without borrowing the report year or month."""
    labeled, found, clean = labeled_service_dates(text)
    if labeled and not clean:
        return True, None
    return labeled, next(iter(found)) if len(found) == 1 else None


def consistent_month(dates):
    """The one (year, month) every date shares, else None."""
    months = {(d.year, d.month) for d in dates}
    return next(iter(months)) if dates and len(months) == 1 else None


def establish_sites(source, profile, *, tables=()):
    """Record the sites a file's own labels name, while none is recorded.

    One site, or several when the file names no other place. A pre-ticked
    correction suggestion is not scope evidence: this takes the same native
    evidence as intake, never filenames/body mentions. A spreadsheet names
    its sites in the rows of its ``tables``.
    """
    when = source_date(source.service_date)
    if source.scope_review or facility_choice(source, profile) or source.service_date and when is None:
        return source
    from app.monthly_report_source_scope import MULTIPLE_FACILITIES
    from app.monthly_report_sources import named_report_sites
    named = named_report_sites(source, profile, tables=tables)
    if not named:
        return source
    return correct_source_details(source, profile, when, named[0] if len(named) == 1 else MULTIPLE_FACILITIES,
                                  chosen_facilities=named)


def establish_from_body(source, profile, period, *, tables=()):
    """Fill exact, blank details without treating the chosen month as evidence.

    Date: only a single explicit labeled service date fills the field. Month:
    when every date the body carries (labeled service dates, or unlabeled dates
    when no service label exists) falls inside the report month, the source is
    of this month, so month evidence is established without inventing a day.
    Rows keep their own dates; nothing here picks one date for the file.
    Sites: see ``establish_sites``."""
    if source.scope_review:
        # Dates bind existing site/contribution receipts. An automatic date
        # update must neither discard nor renew a saved scope decision.
        return source
    when = source_date(source.service_date)
    new_date = when
    new_month = None
    if when is None and not source.service_date:
        pages = source.page_texts
        if source.suffix == ".pdf":
            from app.monthly_report_vendor_passages import passage_notice
            pages = tuple(text for n, text in enumerate(pages, 1)
                          if passage_notice(n, reason="geometry") not in source.notices)
        text = "\n".join(pages)
        labeled, labeled_values, clean = labeled_service_dates(text)
        if labeled and clean and len(labeled_values) == 1:
            new_date = next(iter(labeled_values))
        elif not getattr(source, "service_month", ""):
            candidates = labeled_values if labeled and clean else frozenset()
            if not candidates and not labeled:
                candidates = body_dates(text, period)
            if candidates and all(period.start <= d <= period.end for d in candidates):
                new_month = (period.year, period.month)
            elif labeled and clean:
                # Fully written labeled dates are the source's own evidence even
                # when they say the file is not of this report month.
                new_month = consistent_month(labeled_values)
    if new_date != when:
        source = replace(source, service_date=new_date.isoformat())
    elif new_month:
        source = replace(source, service_month=f"{new_month[0]:04d}-{new_month[1]:02d}")
    # Last: the record of a file's sites is bound to its dates.
    return establish_sites(source, profile, tables=tables)
