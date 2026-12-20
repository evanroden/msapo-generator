"""Signed synthetic lab PDFs suggest review without issuing an upload receipt."""
from dataclasses import replace

import pymupdf as fitz
import pytest

from app import monthly_report_content_policy as policy, monthly_report_sources as sources
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_uploads import automatic_water_upload, prepare_section_pages

PERIOD = ReportPeriod(2026, 11)
PROFILE = synthetic_profiles()[0]
SITE = PROFILE.facilities[0].title


def _pdf(*rows, title="Water Treatment", signed=True):
    with fitz.open() as pdf:
        page = pdf.new_page()
        lines = (title, f"Facility: {SITE}", "Service date: 2026-11-12", *rows)
        if signed:
            lines += ("Signed by: Synthetic Reviewer",)
        for i, text in enumerate(lines):
            page.insert_text((45, 60 + 17 * i), text, fontsize=11)
        return pdf.tobytes()


def _ingest(raw):
    return sources.ingest(PROFILE, "synthetic.pdf", raw)[0]


@pytest.fixture(autouse=True)
def _local_root(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


@pytest.mark.parametrize("reading", ("pH: 7.4", "Conductivity: 1200 uS/cm", "Colony count: 0 CFU"))
def test_clean_signed_lab_result_is_suggested_and_prepared_only_after_existing_review(reading):
    raw = _pdf(reading)
    content = _ingest(raw)
    source = content.source
    assert source.classification == "Water treatment"
    assert source.selected_pages == (1,)
    assert _ingest(raw).source.selected_pages == (1,)  # Disposable warm cache agrees.
    assert not source.client_page_reviews
    assert not policy.page_allowed(source, 1, profile=PROFILE, destination="water_reports")
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert not plan.pages and not plan.content.source.client_page_reviews
    assert "visual review" in plan.exceptions[0]
    fingerprint = policy.page_fingerprint(source, 1)
    reviewed = replace(source, client_page_reviews=((1, fingerprint),))
    if policy.page_requires_deliberate_include(source, 1):
        assert not policy.page_allowed(reviewed, 1, profile=PROFILE, destination="water_reports")
        reviewed = replace(reviewed, client_page_include_overrides=((1, fingerprint),))
    prepared = prepare_section_pages(PROFILE, (replace(content, source=reviewed),),
                                     "water_reports", {}, only_pages={(source.id, 1)}, period=PERIOD)
    assert len(prepared["water_reports"].asset_hashes) == 1
    assert sources.source_bytes(PROFILE, source) == raw


@pytest.mark.parametrize("rows", (
    ("Equipment: TEST motor", "PH: 1 800 555 0100"),
    ("Equipment: TEST pump", "pH: 7.4 at 22 C"),
    ("Equipment: TEST motor", "PH: 1", "800 555 0100"),
    ("Equipment: TEST motor", "PH:", "1", "800 555 0100"),
))
def test_invalid_or_ambiguous_signed_rows_do_not_get_suggested_or_auto_approved(rows):
    raw = _pdf(*rows)
    content = _ingest(raw)
    assert content.source.classification == "Water treatment"
    assert not content.source.selected_pages
    assert not _ingest(raw).source.selected_pages
    # Fail closed even when restoring an old suggestion or forcing selection.
    stale = replace(content, source=replace(content.source, selected_pages=(1,)))
    plan = automatic_water_upload(PROFILE, PERIOD, stale, {})
    assert not plan.pages and not plan.content.source.client_page_reviews
    assert "visual review" in plan.exceptions[0]
    assert sources.source_bytes(PROFILE, content.source) == raw


@pytest.mark.parametrize("reading", ("Conductivity: 1200 uS/cm", "HPC: 2 CFU/mL"))
def test_new_suggestions_never_relax_the_deliberate_gate_in_vendor_slot(reading):
    for title, expected_selection in (("Service Report", ()), ("Water Treatment", (1,))):
        content = _ingest(_pdf(reading, title=title))
        source = content.source
        assert source.classification == ("Water treatment" if expected_selection else "Vendor service")
        assert source.selected_pages == expected_selection
        assert policy.page_requires_deliberate_include(source, 1)
        ordinary = replace(source, selected_pages=(1,), client_page_reviews=((1, policy.page_fingerprint(source, 1)),))
        assert not policy.page_allowed(ordinary, 1, profile=PROFILE, destination="vendor_reports")
        with pytest.raises(ValueError, match="Check page 1 .* before including it"):
            prepare_section_pages(PROFILE, (replace(content, source=ordinary),),
                                  "vendor_reports", {}, only_pages={(source.id, 1)}, period=PERIOD)


@pytest.mark.parametrize("rows,kind", (
    (("pH: 7.4", "Bank account: 000000000"), "pricing"),
    (("pH: 7.4", "Warranty disclaimer. Governing law applies."), "legal"),
))
def test_valid_signed_measurement_cannot_weaken_financial_or_legal_gate(rows, kind):
    content = _ingest(_pdf(*rows))
    assert policy.source_page_status(content.source, 1)[0] == kind
    assert not content.source.selected_pages
    assert not automatic_water_upload(PROFILE, PERIOD, content, {}).pages


def test_ordinary_clean_unsigned_water_page_keeps_the_existing_auto_path():
    content = _ingest(_pdf("Equipment: TEST pump", "Inspected the pump and replaced the filter.", signed=False))
    assert content.source.selected_pages == (1,)
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert plan.pages == (1,)
    assert plan.content.source.client_page_reviews == ((1, policy.page_fingerprint(content.source, 1)),)
