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
    date_in_period, facility_choice, labeled_service_dates, page_service_period_conflict,
)
from app.monthly_report_source_scope import page_site_conflicts, visual_source_scope_valid
from app.monthly_report_sources import _existing_original_path, _native_site_evidence, _stream_verified_original, source_reference
from app.monthly_report_vendor_passages import (
    _LABEL, _STATUS, _BOUNDARY, block_spans, field_boundary, validated_block_index,
)

MAX_PAGES = 30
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
    if (source.suffix != ".pdf" or source.classification != "Vendor service"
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
    relevant = [n for n in indexed if n not in source.needs_vision
                and len(source.page_texts[n - 1]) <= MAX_PAGE_CHARS
                and source_has_payment_instructions(source.page_texts[n - 1])]
    if not relevant or len(relevant) > MAX_PAGES:
        return ()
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
            actual = set(block_spans(page, native, number))
            for start, end in indexed[number]:
                raw = native[start:end]
                digest = sha256(raw.encode()).hexdigest()
                text = _passage(raw)
                outside = native[:start] + "\n" + native[end:]
                if text and not _UNBOUND_QUALIFIER.search(outside) and (number, start, end, digest) in actual:
                    output.append(VendorExcerpt(number, source_reference(source, number), text,
                                                source.fingerprint, digest))
                    if len(output) > MAX_EXCERPTS:
                        return ()
    _stream_verified_original(profile, source)
    return tuple(output)
