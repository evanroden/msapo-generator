"""#1245: deliberate-include override for signature/legal/blank pages.

Detection default-deselects signature-only, legal-only and blank pages.
The operator may include one deliberately, with a receipt bound to the
exact page content. Pricing (page or caption) and wrong-site evidence
stay hard-blocked. Near-blank pages are surfaced for an explicit choice
instead of being silently suggested. A selected sheet that prints blank
is kept in the exact original and cannot create a report occurrence.
"""
from dataclasses import replace

import pymupdf as fitz
import pytest

from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_checks import preflight
from app.monthly_report_content_policy import (
    is_near_blank, page_allowed, page_fingerprint, page_include_overridden,
    page_status, source_page_status, suggested_pages,
)
from app.monthly_report_financial_policy import financial_output_gate
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_sources import ingest, prepare_pages
from app.monthly_report_source_details import correct_source_details
from datetime import date


# These tests find each attached page in the output by its automatic label.
pytestmark = pytest.mark.usefixtures("print_source_page_labels")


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
NUMERIC = "12.5    35.2\n100.1  25.6"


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


def test_numeric_only_page_is_visible_in_coverage_but_needs_deliberate_review(monkeypatch, tmp_path):
    from app.monthly_report_model import synthetic_draft
    from app.monthly_report_source_manifest import source_manifest
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = ingest(profile, "synthetic-numbers.pdf", pdf_bytes(NUMERIC))
    source = replace(content.source, classification="Vendor service", facility=profile.facilities[0].key,
                     service_date="2026-09-16")
    content = replace(content, source=source)
    draft = replace(synthetic_draft(profile, PERIOD), sources=(source,))
    item = next(i for i in source_manifest(draft, source, content).items if i.key == "page:1")
    assert item.status == "included"
    unavailable = next(i for i in source_manifest(draft, source).items if i.key == "page:1")
    assert unavailable.status == "blocked" and "re-open" in unavailable.reason.lower()
    assert 1 not in suggested_pages(source)
    source = reviewed(source, 1)
    content = replace(content, source=source)
    assert not page_allowed(source, 1, profile=profile, destination="improvements")
    route, = route_pages((content,), profile, period=PERIOD)
    assert route.action == "review"
    with pytest.raises(ValueError, match="Check page"):
        prepare_pages(profile, (content,), ((source.id, "improvements", 1),))

    approved = overridden(source, 1)
    assert page_include_overridden(approved, 1)
    assert page_allowed(approved, 1, profile=profile, destination="improvements")
    route, = route_pages((replace(content, source=approved),), profile, period=PERIOD)
    assert route.action == "ready" and route.destination == "improvements"
    blocks = prepare_pages(profile, (replace(content, source=approved),),
                           ((source.id, "improvements", 1),))
    assert len(blocks) == 1 and len(blocks[0].asset_hashes) == 1
    stale = replace(approved, client_page_include_overrides=((1, "0" * 64),))
    assert not page_allowed(stale, 1, profile=profile, destination="improvements")
    priced_caption = overridden(replace(source, captions=((1, "Invoice amount $50"),)), 1)
    assert not page_allowed(priced_caption, 1, profile=profile, destination="improvements")


@pytest.mark.parametrize("text,vision", [
    ("Page 2 of 4\n73 81", ()), ("fi 123 456", ()), (NUMERIC, (1,)),
])
def test_existing_numeric_page_reviews_remain_valid_when_prior_policy_allowed_them(monkeypatch, tmp_path, text, vision):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = ingest(profile, "synthetic-formerly-reviewable.pdf", pdf_bytes(text))
    source = replace(content.source, needs_vision=vision)
    source = reviewed(source, 1)
    assert source_page_status(source, 1)[0] == "review"
    assert page_allowed(source, 1, profile=profile, destination="improvements")


def test_numeric_page_with_footer_is_not_bulk_approved_or_suggested(monkeypatch, tmp_path):
    from app.monthly_report_mbcx_pdf import whole_pdf_pages
    from app.monthly_report_section_uploads import automatic_water_upload
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = ingest(profile, "synthetic-numeric-footer.pdf", pdf_bytes("Page 2 of 4\n73 81"))
    source = replace(content.source, classification="Water treatment", facility=profile.facilities[0].key,
                     service_date="2026-09-16", selected_pages=(1,))
    content = replace(content, source=source)
    assert not suggested_pages(source)
    plan = automatic_water_upload(profile, PERIOD, content, {})
    assert not plan.pages and any("numbers" in reason.lower() for reason in plan.exceptions)
    with pytest.raises(ValueError, match="Only numbers"):
        whole_pdf_pages(content, {})


def test_section_review_offers_deliberate_override_for_numeric_page(monkeypatch, tmp_path):
    from test_monthly_report_section_uploads import button, section_app
    app = section_app(monkeypatch, tmp_path, pdf_bytes(TECHNICAL, NUMERIC))
    button(app, "Include page").click().run()
    assert not app.exception
    assert button(app, "Include page").disabled
    override = next(w for w in app.checkbox if "include it despite" in w.label)
    assert "numbers" in override.label.lower()
    override.check().run()
    button(app, "Include page").click().run()
    assert not app.exception
    source = app.session_state["test_sources"][0]
    assert page_include_overridden(source, 2)


def test_source_manager_offers_deliberate_override_for_numeric_page(monkeypatch, tmp_path):
    from test_monthly_report_upload_ui import app_with_library, button, reviewed_source, upload
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, "synthetic-numbers.pdf", pdf_bytes(NUMERIC))
    app.run().run()
    assert not app.exception
    assert button(app, "Include page").disabled
    override = next(w for w in app.checkbox if "include it despite" in w.label)
    assert "numbers" in override.label.lower()
    override.check().run()
    button(app, "Include page").click().run()
    assert not app.exception
    assert page_include_overridden(reviewed_source(app), 1)


def test_deliberately_selected_blank_sheet_stays_reference_only(content):
    from app.monthly_report_sources import source_bytes

    result, profile = content
    raw = source_bytes(profile, result.source)
    source = replace(overridden(result.source, 4), selected_pages=(4,),
                     captions=((4, "THIS CAPTION MUST NOT PRINT"),))
    # Captions are part of exact page identity, so review the final version.
    source = overridden(source, 4)
    retained = []
    blocks = prepare_pages(profile, (replace(result, source=source),),
                           ((source.id, "water_reports"),), blank_references=retained)
    assert blocks == () and retained == [(source.id, 4)]
    assert source.selected_pages == (4,) and page_include_overridden(source, 4)
    assert source_bytes(profile, source) == raw


def test_mixed_deliberate_selection_keeps_printable_pages_and_drops_blank_caption(content):
    from app.monthly_report_page_reference import page_identity

    result, profile = content
    source = replace(result.source, selected_pages=(3, 4, 6),
                     captions=((4, "THIS CAPTION MUST NOT PRINT"),))
    source = reviewed(overridden(source, 3, 4), 6)
    retained = []
    blocks = prepare_pages(profile, (replace(result, source=source),),
                           ((source.id, "water_reports"),), blank_references=retained)
    assert retained == [(source.id, 4)]
    assert len(blocks) == 1 and len(blocks[0].asset_hashes) == 2
    assert [page_identity(ref) for ref in blocks[0].references] == [(source.id, 3), (source.id, 6)]
    assert not any("MUST NOT PRINT" in caption for caption in blocks[0].asset_captions)

    from io import BytesIO
    from zipfile import ZipFile
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import default_sections, synthetic_draft

    sample = synthetic_draft(profile, PERIOD)
    actual_spec = next(spec for section in default_sections() for spec in section.blocks
                       if spec.key == 'water_reports')
    draft = replace(sample, sources=(source,), blocks=(*sample.blocks, blocks[0]),
                    sections=tuple(replace(s, blocks=(*s.blocks, actual_spec)) if s.key == 'water' else s
                                   for s in sample.sections))
    from app.monthly_report_library import read_asset
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=lambda ref: read_asset(profile.contract, profile.key, ref))
    assert package.pdf, package.pdf_error
    with ZipFile(BytesIO(package.docx)) as word:
        rendered = word.read('word/document.xml')
        assert b'MUST NOT PRINT' not in rendered and b'page/item 3' in rendered and b'page/item 6' in rendered
    with fitz.open(stream=package.pdf, filetype='pdf') as pdf:
        pages = [page.get_text() for page in pdf]
        assert not any('MUST NOT PRINT' in text for text in pages)
        assert any('page/item 3' in text for text in pages)
        assert any('page/item 6' in text for text in pages)



def test_automatic_completion_keeps_reviewed_blank_without_retrying(monkeypatch, tmp_path):
    from test_monthly_report_section_uploads import button, section_app
    from app import monthly_report_sources as sources

    calls = []
    original = sources.prepare_pages
    def prepare(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)
    monkeypatch.setattr(sources, 'prepare_pages', prepare)
    app = section_app(monkeypatch, tmp_path, pdf_bytes(''), label='Scorecard files')
    next(w for w in app.radio if w.label == 'Section').set_value('utility_analysis').run()
    next(w for w in app.toggle if w.label == 'Review individual pages').set_value(True).run()
    next(w for w in app.checkbox if 'include it despite' in w.label).check().run()
    button(app, 'Include page').click().run()
    assert not app.exception and not app.error
    assert not app.session_state['test_blocks']
    assert page_include_overridden(app.session_state['test_sources'][0], 1)
    assert len(calls) == 1
    assert 'synthetic_evidence_section_utility_analysis_auto_include' not in app.session_state
    app.run()
    assert len(calls) == 1
