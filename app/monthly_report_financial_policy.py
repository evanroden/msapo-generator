"""Non-enabling foundation for source-aware Monthly financial output.

The Monthly output gate below is conservative: provenance is not permission to
introduce new monetary output. Review records must be created by a
trusted, explicit application review of verified original bytes; parser/AI labels
are NOT authorization. Fingerprints bind data, not signatures or authenticity.
A caller must map every monetary dependency to the exact current output item;
this module cannot detect omitted dependencies or visually inspect image totals.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import re


def _digest(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


# Owner decision for #458 (11 December 2026), superseding the 13 November
# status-only rule and extending the 9 December upload exemption: Accounts
# Receivable figures are money ENFRA bills the client, so they are fine to
# include. The AR section (its table, notes, and reviewed statement uploads)
# may carry monetary figures in client output. This is the scoped exception
# to the general monetary exclusion (#276): every other destination keeps
# the no-prices gate unchanged, and vendor-invoice totals remain denied.
AR_FINANCIAL_DESTINATIONS = frozenset({
    'accounts_receivable', 'accounts_receivable_notes', 'accounts_receivable_pdf'})
_RECEIVABLE_BLOCKS = frozenset({'accounts_receivable', 'accounts_receivable_notes'})

# Reviewed client-facing PDF statement uploads print as-is, amounts visible
# (9 December 2026 decision, retained).
AR_UPLOAD_DESTINATION = 'accounts_receivable_pdf'


def is_ar_upload_destination(destination) -> bool:
    """True only for the reviewed-upload AR statement block, never its text blocks."""
    return destination == AR_UPLOAD_DESTINATION


def is_ar_destination(destination) -> bool:
    """True only for the Accounts Receivable blocks, never any other section."""
    if not destination:
        return False
    head = str(destination).strip().split(':', 1)[0].strip().lower()
    return head in AR_FINANCIAL_DESTINATIONS


def _is_receivable_locator(locator: str) -> bool:
    head = locator.strip().split(':', 1)[0].strip().lower()
    return head in _RECEIVABLE_BLOCKS


@dataclass(frozen=True)
class FinancialScope:
    contract_id: str
    site_id: str


@dataclass(frozen=True)
class SourceFinancialReview:
    source_id: str
    source_sha256: str
    scope: FinancialScope
    role: str
    audience: str
    version: int = 1

    @property
    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(('financial-review-v1\0' + payload).encode()).hexdigest()


@dataclass(frozen=True)
class MonetaryEvidence:
    source_id: str
    review_fingerprint: str
    locator: str
    content_sha256: str
    kind: str


@dataclass(frozen=True)
class FinancialDecision:
    allowed: bool
    reason: str


def financial_permission(*, purpose: str, scope: FinancialScope, locator: str,
                         content_sha256: str, evidence: tuple[MonetaryEvidence, ...],
                         reviews: tuple[SourceFinancialReview, ...],
                         current_sources: tuple[tuple[str, str], ...]) -> FinancialDecision:
    """Evaluate trusted, complete item provenance without mutating original data.

    `locator` is destination/item scoped, not merely a source-page number: copying
    a value elsewhere cannot reuse its permission implicitly. `current_sources`
    must come from verified original bytes, never unchecked imported metadata.
    All source dependencies must pass; one forbidden/unknown dependency denies.
    Non-Monthly callers retain their own policy; unsupported purposes are denied.
    """
    def deny(reason):
        return FinancialDecision(False, reason)

    if purpose == 'internal_display':
        return FinancialDecision(True, 'Internal display does not authorize client output.')
    if purpose != 'monthly_export':
        return deny('Unsupported purpose; use the existing workflow policy.')
    if (not scope.contract_id.strip() or not scope.site_id.strip()
            or not locator.strip() or not _digest(content_sha256)):
        return deny('Missing or malformed current content/scope binding.')
    if not evidence:
        return deny('Monetary provenance is missing.')
    by_source = {r.source_id: r for r in reviews}
    originals = dict(current_sources)
    if len(by_source) != len(reviews) or len(originals) != len(current_sources):
        return deny('Ambiguous source identities.')
    for item in evidence:
        if item.kind == 'vendor_invoice_total':
            return deny('Vendor-invoice totals cannot appear in monthly reports.')
        if item.kind != 'amount':
            return deny('Unclassified monetary content.')
        review = by_source.get(item.source_id)
        if review is None or review.version != 1:
            return deny('Missing or unsupported source review.')
        if (not review.source_id.strip() or not _digest(review.source_sha256)
                or originals.get(review.source_id) != review.source_sha256
                or review.scope != scope or item.review_fingerprint != review.fingerprint):
            return deny('Source review is stale or outside the current scope.')
        if (item.locator != locator or item.content_sha256 != content_sha256):
            return deny('Content changed or permission was copied to another item.')
        if review.role == 'vendor_invoice':
            return deny('Vendor financial content has no monthly-output permission.')
        if review.role == 'contract':
            if review.audience not in ('client', 'internal'):
                return deny('Source audience is unknown.')
        elif review.role == 'enfra_client_report':
            if review.audience != 'client':
                return deny('ENFRA source is not confirmed client-facing.')
        else:
            return deny('Source is not an approved contract or client-facing ENFRA report.')
    # Accounts Receivable locators are permitted here: ENFRA-billed amounts
    # may appear in the AR section (owner decision 11 December 2026). The
    # provenance rules above still apply, and vendor-invoice content was
    # already denied, so this grants no vendor totals.
    return FinancialDecision(True, 'All monetary dependencies have current permitted provenance.')


@dataclass(frozen=True)
class ReviewedFinancialPage:
    number: int
    fingerprint: str
    source_review_fingerprint: str
    semantics: str
    version: int = 1


OUTPUT_PRICE_BLOCK = "Remove pricing before including this content in a client report."
OUTPUT_UNREADABLE_BLOCK = "Review the unreadable source page as non-financial before including it."


# Bare balance labels are ambiguous outside a receivable section (e.g. air
# balance). Within AR, use the existing bounded price-value recognizer with
# an explicit monetary label. Dates, identifiers and technical units retain
# its existing negative controls.
_AR_BALANCE_LABEL = re.compile(
    r"\b(?:(?:outstanding|open|unpaid|remaining|aged|invoice)\s+)?balance\b",
    re.I,
)


def _contains_output_amount(text, destination):
    from app.monthly_report_content_policy import contains_price

    if contains_price(text):
        return True
    return bool(destination and _is_receivable_locator(destination)
                and contains_price(_AR_BALANCE_LABEL.sub("Amount", text)))


def financial_output_gate(*, text="", table_pricing=False, source=None, page=None,
                          profile=None, destination=None, output_captions=(),
                          artwork_reviewed=None):
    """Shared output decision for visible content and immutable source artwork.

    Use the existing detector and exact review receipts, not parser/AI labels.
    Directly uploaded photos have no source page and retain their own occurrence
    review and renderer. The earlier reviewed MBCx exception is preserved only
    through its original, narrower validator; this gate grants no new exception.
    Native artwork callers supply a suitability result only after checking the
    exact original occurrence inventory. This function does not read pixels.
    """
    from app.monthly_report_content_policy import page_status, page_fingerprint, page_include_overridden

    # Accounts Receivable is the scoped monetary exception: ENFRA-billed
    # amounts may appear in its table, notes, captions, and reviewed
    # statement pages. Every other destination keeps the no-prices gate.
    ar = is_ar_destination(destination)
    if (not ar
            and (table_pricing or _contains_output_amount(text, destination)
                 or any(_contains_output_amount(c, destination) for c in output_captions))):
        return FinancialDecision(False, OUTPUT_PRICE_BLOCK)
    if artwork_reviewed is False:
        return FinancialDecision(False, OUTPUT_UNREADABLE_BLOCK)
    if source is None:
        return FinancialDecision(True, "No detected monetary output.")
    if type(page) is not int or not 1 <= page <= len(source.page_texts):
        return FinancialDecision(False, "Restore the exact source page before including it.")
    from app.monthly_report_mbcx_financial_pages import financial_page_allowed, has_financial_page_review
    if has_financial_page_review(source, page):
        # Preserve the existing exact MBCx review contract; never fall back to
        # ordinary approval for a stale or stripped financial receipt.
        allowed = financial_page_allowed(source, page, profile, destination,
                                         output_captions=output_captions)
        return FinancialDecision(allowed, "Existing scoped financial-page review." if allowed else
                                 "Remove or renew the existing financial-page review.")
    page_text = source.page_texts[page - 1]
    if (not ar
            and (_contains_output_amount(page_text, destination)
                 or _contains_output_amount(dict(source.captions).get(page, ""), destination))):
        return FinancialDecision(False, OUTPUT_PRICE_BLOCK)
    unreadable = page in source.needs_vision or not page_text.strip()
    status, _ = page_status(page_text, unreadable=page in source.needs_vision)
    reviewed = dict(source.client_page_reviews).get(page) == page_fingerprint(source, page)
    if not reviewed and unreadable:
        return FinancialDecision(False, OUTPUT_UNREADABLE_BLOCK)
    # Signature/legal/blank pages may be included only through a
    # deliberate-include receipt on the exact page content (#1245).
    # Pricing never reaches this line outside Accounts Receivable
    # (blocked above); inside it, a pricing page still requires the exact
    # current page review, and legal/blank/signature pages still require the
    # deliberate-include receipt.
    allowed = reviewed and (status not in ("pricing", "legal", "blank", "signature")
                            or page_include_overridden(source, page)
                            or (ar and status == "pricing"))
    return FinancialDecision(allowed, "Current non-financial page review." if allowed else
                             "Remove or review the source page before including it.")
