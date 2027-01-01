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


# Owner decisions for #458 (9 and 11 December 2026), replacing the status-only
# rule of 13 November: Accounts Receivable figures are ENFRA's own billing
# amounts, already invoiced to the client, so this one section may show them.
# 1. Checked pages of an uploaded client statement print as they are. Anything in
#    that upload field has been reviewed by the asset manager for the client.
AR_UPLOAD_DESTINATION = 'accounts_receivable_pdf'
# 2. The section's typed notes, captions and rows may carry amounts too. Bank and
#    remittance details and vendor-invoice totals still stay out of them, and a
#    source page enters the section only through the upload field above.
# Every other section keeps the price check unchanged.
_RECEIVABLE_BLOCKS = frozenset({'accounts_receivable', 'accounts_receivable_notes'})


def is_ar_upload_destination(destination) -> bool:
    """True only for the reviewed-upload AR statement block, never its text blocks."""
    return destination == AR_UPLOAD_DESTINATION


def may_show_billed_amounts(destination) -> bool:
    """True for the typed notes, captions and rows of Accounts Receivable."""
    return destination in _RECEIVABLE_BLOCKS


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
OUTPUT_PAYMENT_BLOCK = "Remove bank or remittance details before including this content in a client report."
OUTPUT_VENDOR_BLOCK = ("Take out the vendor invoice or the amounts beside it. Accounts Receivable "
                       "shows only what ENFRA bills the client. If the invoice is ENFRA's own, "
                       "write \"ENFRA invoice\".")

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

    return contains_price(text) or (may_show_billed_amounts(destination)
                                    and contains_price(_AR_BALANCE_LABEL.sub("Amount", text)))


def _shows_vendor_amount(texts, columns, rows, table_pricing, destination):
    """What a vendor bills is named and an amount stands in the same text or table.

    Which of several invoices an amount belongs to is not certain, so none may
    stand beside a vendor's. Once a vendor is named, a plain number that is
    written like money counts as an amount too.
    """
    from app.monthly_report_content_policy import contains_plain_amount
    from app.monthly_report_vendor_billing import is_vendor_heading, names_vendor_billing

    cells = (*columns, *(cell for row in rows for cell in row))
    named = any(map(names_vendor_billing, (*texts, *cells))) or any(map(is_vendor_heading, cells))
    return named and (table_pricing or any(
        _contains_output_amount(text, destination) or contains_plain_amount(text)
        for text in (*texts, *("\t".join(row) for row in rows))))


def financial_output_gate(*, text="", table_pricing=False, table=((), ()), source=None, page=None,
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
    from app.monthly_report_content_policy import (
        contains_price, page_status, page_fingerprint, page_include_overridden,
        source_has_payment_instructions,
    )

    ar_upload = is_ar_upload_destination(destination)
    if (not ar_upload and (source_has_payment_instructions(text)
            or any(source_has_payment_instructions(c) for c in output_captions))):
        return FinancialDecision(False, OUTPUT_PAYMENT_BLOCK)
    if may_show_billed_amounts(destination):
        if _shows_vendor_amount((text, *output_captions), *table, table_pricing, destination):
            return FinancialDecision(False, OUTPUT_VENDOR_BLOCK)
    elif (not ar_upload
            and (table_pricing or contains_price(text) or any(contains_price(c) for c in output_captions))):
        return FinancialDecision(False, OUTPUT_PRICE_BLOCK)
    if artwork_reviewed is False:
        return FinancialDecision(False, OUTPUT_UNREADABLE_BLOCK)
    if source is None:
        return FinancialDecision(True, "No detected monetary output.")
    if type(page) is not int or not 1 <= page <= len(source.page_texts):
        return FinancialDecision(False, "Restore the exact source page before including it.")
    from app.monthly_report_vendor_excerpt import is_reference_incident
    if is_reference_incident(source):
        return FinancialDecision(False, "Keep the incident packet as reference only; add reviewed technical wording instead.")
    page_text = source.page_texts[page - 1]
    if not ar_upload and source_has_payment_instructions(dict(source.captions).get(page, "")):
        # A caption is the report's own text. The page itself may carry the
        # vendor's payment block: it prints as the vendor sent it (#1780).
        return FinancialDecision(False, OUTPUT_PAYMENT_BLOCK)
    from app.monthly_report_mbcx_financial_pages import financial_page_allowed, has_financial_page_review
    if has_financial_page_review(source, page):
        # Preserve the existing exact MBCx review contract; never fall back to
        # ordinary approval for a stale or stripped financial receipt.
        allowed = financial_page_allowed(source, page, profile, destination,
                                         output_captions=output_captions)
        return FinancialDecision(allowed, "Existing scoped financial-page review." if allowed else
                                 "Remove or renew the existing financial-page review.")
    # A page whose text was read (natively, by OCR or by the AI reader) goes
    # in without a person's look; only a page with no text waits (#1780).
    unreadable = not page_text.strip()
    from app.monthly_report_price_cover import covers_prices, keeps_prices
    # A vendor's prices print covered; ENFRA's own pages keep theirs (#1780).
    # Covering works on a PDF page whose text was read.
    prices_print = (keeps_prices(destination)
                    or covers_prices(destination) and source.suffix == ".pdf" and not unreadable)
    if (not ar_upload
            and (not prices_print and _contains_output_amount(page_text, destination)
                 or _contains_output_amount(dict(source.captions).get(page, ""), destination))):
        return FinancialDecision(False, OUTPUT_PRICE_BLOCK)
    status, _ = page_status(page_text, unreadable=page in source.needs_vision)
    reviewed = (dict(source.client_page_reviews).get(page) == page_fingerprint(source, page)
                or not unreadable)
    if not reviewed and unreadable:
        return FinancialDecision(False, OUTPUT_UNREADABLE_BLOCK)
    # Signature/legal/blank pages may be included only through a
    # deliberate-include receipt on the exact page content (#1245).
    # Pricing never reaches this line outside the AR statement upload
    # (blocked above); inside it, a pricing page still requires the exact
    # current page review, and legal/blank/signature pages still require the
    # deliberate-include receipt.
    allowed = reviewed and (status not in ("pricing", "legal", "blank", "signature")
                            or page_include_overridden(source, page)
                            or ((ar_upload or prices_print) and status == "pricing"))
    return FinancialDecision(allowed, "Current non-financial page review." if allowed else
                             "Remove or review the source page before including it.")
