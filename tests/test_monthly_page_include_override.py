"""#1245: deliberate-include override for signature/legal/blank pages.

Detection default-deselects signature-only, legal-only and blank pages.
The operator may include one deliberately, with a receipt bound to the
exact page content. Pricing (page or caption) and wrong-site evidence
stay hard-blocked. Near-blank pages are surfaced for an explicit choice
instead of being silently suggested. A blank page that reaches the
generated output is flagged in preflight.
"""
from dataclasses import replace

import pymupdf as fitz
import pytest

from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_checks import preflight
from app.monthly_report_content_policy import (
    is_near_blank, page_allowed, page_fingerprint, page_include_overridden,
    page_status, suggested_pages,
)
from app.monthly_report_financial_policy import financial_output_gate
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_sources import ingest, prepare_pages
from app.monthly_report_source_details import correct_source_details
from datetime import date

PERIOD = ReportPeriod(2026, 9)
TECHNICAL = ("Water Treatment Reports\nSite: Demo North\nService date: 2026-09-16\n"
             "Conductivity stayed within limits. The softener was inspected "
             "and brine draw completed normally during the visit.")
LEGAL = ("Terms and conditions. This agreement is governed by applicable law. "
         "Liability is limited as set out in the contract terms. Warranty "
         "disclaimers apply to all services under this agreement.")
SIGNATURE = "Accepted by: ______________________  Date: __________"
PRICED = "Invoice total: $8,765.43 for services rendered."
NEAR_BLANK = "All work complete. Thank you."


def pdf_bytes(*texts):
    with fitz.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            if text:
                page.insert_textbox(fitz.Rect(40, 40, 550, 760), text, fontsize=11)
        return pdf.tobytes()


@pytest.fixture
def content(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = pdf_bytes(TECHNICAL, LEGAL, SIGNATURE, "", PRICED, NEAR_BLANK)
    result, _ = ingest(profile, "vendor-report.pdf", raw)
    return result, profile


def reviewed(source, *pages):
    return replace(
        source, selected_pages=tuple(sorted(set(source.selected_pages) | set(pages))),
        client_page_reviews=tuple(sorted(
            {**dict(source.client_page_reviews),
             **{p: page_fingerprint(source, p) for p in pages}}.items())))


def overridden(source, *pages):
    source = reviewed(source, *pages)
    return replace(source, client_page_include_overrides=tuple(sorted(
        {**dict(source.client_page_include_overrides),
         **{p: page_fingerprint(source, p) for p in pages}}.items())))


def test_classification_kinds(content):
    source = content[0].source
    kinds = [page_status(t, unreadable=n in source.needs_vision)[0]
             for n, t in enumerate(source.page_texts, 1)]
    assert kinds[0] == "technical"
    assert kinds[1] == "legal"
    assert kinds[2] == "signature"
    assert kinds[3] == "blank"
    assert kinds[4] == "pricing"


def test_blocked_kinds_stay_blocked_without_override(content):
    source, profile = content[0].source, content[1]
    source = reviewed(source, 2, 3, 4)
    for page in (2, 3, 4):
        assert not page_include_overridden(source, page)
        assert not page_allowed(source, page, profile=profile, destination="water_reports")
        assert not financial_output_gate(source=source, page=page, profile=profile,
                                         destination="water_reports").allowed


def test_deliberate_override_allows_legal_signature_blank(content):
    source, profile = content[0].source, content[1]
    source = overridden(source, 2, 3, 4)
    for page in (2, 3, 4):
        assert page_include_overridden(source, page)
        assert page_allowed(source, page, profile=profile, destination="water_reports")
        assert financial_output_gate(source=source, page=page, profile=profile,
                                     destination="water_reports").allowed


def test_pricing_is_never_overridable(content):
    source, profile = content[0].source, content[1]
    source = overridden(source, 5)
    assert not page_include_overridden(source, 5)
    assert not page_allowed(source, 5, profile=profile, destination="water_reports")
    assert not financial_output_gate(source=source, page=5, profile=profile,
                                     destination="water_reports").allowed


def test_priced_caption_still_blocks_overridden_page(content):
    source, profile = content[0].source, content[1]
    source = overridden(source, 2)
    source = replace(source, captions=((2, "Total $8,765.43"),))
    assert not financial_output_gate(source=source, page=2, profile=profile,
                                     destination="water_reports").allowed


def test_stale_override_receipt_fails_closed(content):
    source, profile = content[0].source, content[1]
    source = overridden(source, 2)
    stale = replace(source, client_page_include_overrides=((2, "0" * 64),))
    assert not page_include_overridden(stale, 2)
    assert not page_allowed(stale, 2, profile=profile, destination="water_reports")


def test_override_without_review_still_blocked(content):
    source, profile = content[0].source, content[1]
    source = replace(source, selected_pages=(2,),
                     client_page_include_overrides=((2, page_fingerprint(source, 2)),))
    assert not page_allowed(source, 2, profile=profile, destination="water_reports")


def test_routing_blocks_without_override_and_routes_with_it(content):
    result, profile = content
    source = reviewed(result.source, 1, 2, 3, 4)
    routes = {r.page: r for r in route_pages([replace(result, source=source)],
                                             profile, period=PERIOD)}
    assert routes[1].action in ("ready", "review")
    for page in (2, 3, 4):
        assert routes[page].action == "blocked"
    source = overridden(source, 2, 3, 4)
    routes = {r.page: r for r in route_pages([replace(result, source=source)],
                                             profile, period=PERIOD)}
    for page in (2, 3, 4):
        assert routes[page].action in ("ready", "review"), routes[page]


def test_near_blank_is_left_out_quietly_unless_reviewed(content):
    source, profile = content[0].source, content[1]
    assert is_near_blank(NEAR_BLANK)
    assert not is_near_blank(TECHNICAL)
    assert 6 not in suggested_pages(source)
    assert 1 in suggested_pages(source)
    # Selected but unreviewed: left out quietly (zero-warning rule), no question.
    selected = replace(source, selected_pages=(6,))
    routes = {r.page: r for r in route_pages([replace(content[0], source=selected)],
                                             profile, period=PERIOD)}
    assert routes[6].action == "excluded"
    assert "almost no content" in routes[6].reason
    # Reviewed: the operator's explicit choice lets it through.
    chosen = reviewed(selected, 6)
    routes = {r.page: r for r in route_pages([replace(content[0], source=chosen)],
                                             profile, period=PERIOD)}
    assert routes[6].action in ("ready", "review")
    assert "almost no content" not in routes[6].reason


def test_section_review_offers_deliberate_override_for_legal_page(monkeypatch, tmp_path):
    from test_monthly_report_section_uploads import button, section_app
    app = section_app(monkeypatch, tmp_path, pdf_bytes(TECHNICAL, LEGAL))
    assert not app.exception
    button(app, "Include page").click().run()
    assert not app.exception
    # Page 2 is legal-only: Include stays disabled until the deliberate
    # override is ticked.
    assert button(app, "Include page").disabled
    override = next(w for w in app.checkbox if "include it despite" in w.label)
    assert "legal" in override.label.casefold() or "Contract" in override.label
    override.check().run()
    assert not app.exception
    assert not button(app, "Include page").disabled
    button(app, "Include page").click().run()
    assert not app.exception
    source = app.session_state["test_sources"][0]
    assert source.selected_pages == (1, 2)
    assert page_include_overridden(source, 2)
    button(app, "Add reviewed pages").click().run()
    assert not app.exception
    assert len(app.session_state["test_blocks"]["vendor_reports"].asset_hashes) == 2


def test_blank_output_page_is_flagged_in_preflight(content):
    result, profile = content
    source = replace(overridden(result.source, 4), selected_pages=(4,))
    blocks = prepare_pages(profile, (replace(result, source=source),),
                           ((source.id, "water_reports"),))
    assert blocks
    from app.monthly_report_model import ReportDraft, SectionSpec
    from app.monthly_report_sections import known_sections
    water = next(b for b in blocks if b.key == "water_reports")
    sections = tuple(SectionSpec(s.key, s.number, s.title, s.blocks, s.divider_asset,
                                 True, s.appendix) for s in known_sections())
    draft = ReportDraft(profile, PERIOD, "Synthetic Editor", sections, (water,),
                        synthetic=True, sources=(source,))
    checks = preflight(draft)
    blank_flags = [c for c in checks if c.code == "blank_output_page"]
    assert blank_flags, [c.code for c in checks]
    assert not blank_flags[0].blocking
    assert "blank" in blank_flags[0].message.casefold()
    assert "4" in blank_flags[0].message
