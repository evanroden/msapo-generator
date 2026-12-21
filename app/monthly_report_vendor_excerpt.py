"""Review-only, original-bound technical passages from held vendor pages.

This does not approve a page, publish a passage, or infer site, date or work
status. A person must compare each offered passage with the original before
using it. Scans and pages with uncertain native reading order stay held.
"""
from dataclasses import dataclass, replace
from hashlib import sha256
import re

import pymupdf

from app.extracted_text import normalize_extracted_text
from app.monthly_report_content_policy import (
    contains_price, contains_private_contact, page_status,
    source_has_payment_instructions,
)
from app.monthly_report_source_details import (
    body_dates, date_in_period, facility_choice, labeled_service_dates, page_service_period_conflict,
)
from app.monthly_report_source_scope import page_site_conflicts, visual_source_scope_valid
from app.monthly_report_sources import _existing_original_path, _native_site_evidence, _stream_verified_original, source_reference
from app.monthly_report_vendor_passages import (
    _LABEL, _STATUS, _BOUNDARY, block_spans, field_boundary, validated_block_index,
)

# This opt-in heading identifies a reference packet, not permission to quote it.
_INCIDENT_RECORD = re.compile(r"(?im)^equipment incident technical record[ \t]*$")


def is_reference_incident(source):
    return (source.suffix == ".pdf" and source.classification == "Reference only"
            and any(_INCIDENT_RECORD.search(text) for text in source.page_texts))


MAX_PAGES = 30
MAX_INCIDENT_BYTES = 20 * 1024 * 1024
MAX_EXCERPTS = 30
MAX_PAGE_CHARS = 100_000
MAX_EXCERPT_CHARS = 4_000
_PRIVATE_CONTEXT = re.compile(
    r"\b(?:confidential|privileged|internal(?:[ -]+only)?|dispute|settlement|"
    r"remittance|bank(?:ing)?|routing|payment|iban|swift|bic|invoice|billing|billable|"
    r"legal|attorney|litigation|quotation|quoted|pricing|signature|"
    r"signed[ -]+by|authorized[ -]+by|telephone|phone|fax|e-?mail)\b", re.I)
_PRIVATE_PAGE = re.compile(
    r"\b(?:confidential|privileged|internal[ -]+only|not[ -]+for[ -]+(?:the[ -]+)?client|"
    r"attorney|litigation|dispute|settlement)\b", re.I)
_INLINE_STATUS = re.compile(
    r"(?:^|[;|])\s*(?:(?:work|service|completion|job|repair)\s+)?status\s*[:=]", re.I | re.M)
_UNBOUND_QUALIFIER = re.compile(
    r"\b(?:pending|awaiting|unresolved|incomplete|cancelled|canceled|failed|"
    r"scheduled|planned|not[ -]+(?:yet|completed?|done|installed|working)|did[ -]+not)\b", re.I)


@dataclass(frozen=True)
class VendorExcerpt:
    page: int
    reference: str
    text: str
    source_fingerprint: str
    span_digest: str


def _eligible_source(source, profile, period):
    if (source.suffix != ".pdf" or (source.classification != "Vendor service"
                                   and not is_reference_incident(source))
            or date_in_period(source, period) is not True
            or not visual_source_scope_valid(source, profile)):
        return False
    primary = _native_site_evidence(source, profile)
    if primary == "":
        return False  # conflicting primary-site evidence
    if primary and facility_choice(replace(source, facility=primary, scope_review=""), profile) not in {
            site.key for site in profile.facilities}:
        return False
    return True


def _passage(raw):
    """Keep one complete, separately bounded native field, unchanged in meaning."""
    raw = raw.strip()
    if not raw or len(raw) > MAX_EXCERPT_CHARS:
        return ""
    matches = tuple(_LABEL.finditer(raw))
    if len(matches) != 1 or raw[:matches[0].start()].strip():
        return ""
    lines = raw.splitlines()
    if any(field_boundary(line) or _BOUNDARY.match(line) for line in lines[1:]):
        return ""
    if (not re.search(r'[.!?]["\')\]]*$', raw)
            or contains_price(raw) or contains_private_contact(raw)
            or source_has_payment_instructions(raw) or _PRIVATE_CONTEXT.search(raw)
            or page_status(raw)[0] in {"pricing", "legal", "signature", "blank"}):
        return ""
    return " ".join(raw.split())


def valid_incident_original(profile, source):
    if not is_reference_incident(source):
        return False
    path = _existing_original_path(profile, source.sha256, source.suffix)
    if path.stat().st_size > MAX_INCIDENT_BYTES:
        return False
    _stream_verified_original(profile, source)
    return True


_INCIDENT_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|"
                   r"jul(?:y)?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_INCIDENT_DAY = (r"(?:[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}|" + _INCIDENT_MONTH
                 + r"\.? +[0-9]{1,2}(?:st|nd|rd|th)?(?:,? +[0-9]{4})?)")
# An explicitly dated finding, not a bag of dates in nearby facts. Only the
# stated piece of equipment, one fault, an optional bounded response and an
# explicit unknown can enter this path. Narrative history stays in the source.
_INCIDENT_EQUIPMENT = (r"the (?:(?:synthetic|primary|secondary|standby) )?"
                       r"(?:feed pump|pump|water softener|chiller|boiler|motor|fan|valve)")
_INCIDENT_FAULT = r"(?:stalled|failed|stopped|did not start|lost pressure|lost power|leaked)"
_INCIDENT_FACT_LINE = re.compile(
    r"findings?: (?:on (?P<lead>" + _INCIDENT_DAY + r"), " + _INCIDENT_EQUIPMENT + " " + _INCIDENT_FAULT
    + r"|" + _INCIDENT_EQUIPMENT + " " + _INCIDENT_FAULT + r" on (?P<trail>" + _INCIDENT_DAY + r"))\."
    r"(?: the (?:operator|technician) (?:checked|inspected|isolated|reset) the "
    r"(?:inlet|outlet|filter|breaker|pump|equipment|valve)"
    r"(?: on (?P<response>" + _INCIDENT_DAY + r"))?\.)?"
    r"(?: (?:restart status|operational impact|cause) was not recorded\.)?", re.IGNORECASE)


def _incident_date_bound(text, period, days):
    """Require the incident predicate itself, not its follow-up, to name the day."""
    match = _INCIDENT_FACT_LINE.fullmatch(text)
    return bool(match and all(body_dates(token, period) == days for token in match.groups() if token))


def reviewed_excerpt_candidates(source, profile, period):
    """Return bounded proposals from the exact stored PDF, with no writes.

    Payment details never become proposals and the raw page remains held. The
    source file is hashed before and after reading its native text and geometry.
    """
    if not _eligible_source(source, profile, period):
        return ()
    indexed = validated_block_index(source)
    if not indexed:
        return ()
    incident = is_reference_incident(source)
    if incident and (len(source.page_texts) > MAX_PAGES or not valid_incident_original(profile, source)):
        return ()
    relevant = [n for n in indexed if n not in source.needs_vision
                and len(source.page_texts[n - 1]) <= MAX_PAGE_CHARS
                and (_INCIDENT_RECORD.search(source.page_texts[n - 1]) if incident
                     else source_has_payment_instructions(source.page_texts[n - 1]))]
    if not relevant or len(relevant) > MAX_PAGES:
        return ()
    if not incident:
        _stream_verified_original(profile, source)
    output = []
    path = _existing_original_path(profile, source.sha256, source.suffix)
    with pymupdf.open(str(path)) as pdf:
        for number in relevant:
            if number > len(pdf):
                continue
            page = pdf[number - 1]
            native = normalize_extracted_text(page.get_text()).strip()
            labeled, dates, clean_dates = labeled_service_dates(native)
            if (native != source.page_texts[number - 1] or _STATUS.search(native) or _INLINE_STATUS.search(native)
                    or _PRIVATE_PAGE.search(native)
                    or len(tuple(_LABEL.finditer(native))) != 1
                    or page_site_conflicts(native, profile)
                    or (labeled and (not clean_dates or any(not period.start <= day <= period.end
                                                            for day in dates)))
                    or page_service_period_conflict(native, period, "improvements")):
                continue
            if incident:
                from app.monthly_report_source_scope import page_site_labels
                # No inferred dates or sites, and no excerpting a mixed page.
                # An independent, clean native facts page in the packet is required.
                if (not labeled or not clean_dates or len(set(dates)) != 1 or not page_site_labels(native)
                        or page_status(native)[0] != "technical" or contains_private_contact(native)
                        or _PRIVATE_CONTEXT.search(native)
                        or re.search(r"\b(?:private|contract terms|negotiations?|not for (?:the )?client)\b", native, re.I)
                        or page.get_images() or page.get_drawings()
                        or page.get_links() or any(page.annots() or ())):
                    continue
            actual = set(block_spans(page, native, number))
            for start, end in indexed[number]:
                raw = native[start:end]
                digest = sha256(raw.encode()).hexdigest()
                text = _passage(raw)
                outside = native[:start] + "\n" + native[end:]
                # A current service header is not evidence for a stale incident.
                # This narrow path requires a date in the offered wording itself
                # and confines every recognized date to that exact service day.
                if incident and not _incident_date_bound(text, period, dates):
                    continue
                if text and not _UNBOUND_QUALIFIER.search(outside) and (number, start, end, digest) in actual:
                    output.append(VendorExcerpt(number, source_reference(source, number), text,
                                                source.fingerprint, digest))
                    if len(output) > MAX_EXCERPTS:
                        return ()
    _stream_verified_original(profile, source)
    return tuple(output)
