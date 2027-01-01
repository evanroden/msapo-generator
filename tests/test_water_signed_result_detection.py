"""Signed pages with a measurable result are not signature-only pages."""
from dataclasses import replace
from hashlib import sha256

import pymupdf
import pytest

from app.monthly_report_content_policy import (
    page_allowed, page_fingerprint, page_requires_deliberate_include, page_status,
    source_page_status, suggested_pages,
)
from app.monthly_report_model import ReportPeriod, ReportSource, synthetic_profiles
from app.monthly_report_section_uploads import automatic_water_upload


def test_signed_ph_result_is_offered_for_review_without_automatic_approval():
    profile = synthetic_profiles()[0]
    text = 'Laboratory sample\npH: 7.4\nSigned by: Synthetic Reviewer'
    digest = sha256(text.encode()).hexdigest()
    source = ReportSource(digest, 'synthetic-water.pdf', digest, '.pdf',
                          classification='Water treatment', facility=profile.facilities[0].title,
                          page_texts=(text,), selected_pages=(1,))
    assert page_status(text)[0] == 'review'
    assert suggested_pages(source) == (1,)
    assert not page_allowed(source, 1, profile=profile, destination='water_reports')
    reviewed = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    assert page_allowed(reviewed, 1, profile=profile, destination='water_reports')


@pytest.mark.parametrize('phone_text', [
    'PH: 000-000-0000\nSigned by: Synthetic Reviewer',
    'PH: 1 800 555 0100\nSigned by: Synthetic Reviewer',
    'PH: 1 (800) 555-0100\nSigned by: Synthetic Reviewer',
    'PH: 1\n800 555 0100\nSigned by: Synthetic Reviewer',
    'PH:\n1\n800 555 0100\nSigned by: Synthetic Reviewer',
    'pH: 14.001\nSigned by: Synthetic Reviewer',
])
def test_signature_only_and_phone_number_do_not_become_a_lab_result(phone_text):
    assert page_status('Signed by: Synthetic Reviewer\nDate: 2026-09-02')[0] == 'signature'
    assert page_status(phone_text)[0] == 'signature'
    digest = sha256(phone_text.encode()).hexdigest()
    for classification in ('Water treatment', 'Vendor service'):
        source = ReportSource(digest, 'synthetic.pdf', digest, '.pdf',
                              classification=classification, page_texts=(phone_text,))
        assert source_page_status(source, 1)[0] == 'signature'
        assert suggested_pages(source) == ()
    result = 'Laboratory sample\npH: 7.4\nSigned by: Synthetic Reviewer'
    assert page_status(result, unreadable=True)[0] == 'review'
    assert page_status(result + '\nPrice: $125.00')[0] == 'pricing'
    # A vendor's payment block no longer holds the page (#1780).
    assert page_status(result + '\nBank account: 000000000')[0] == 'review'


@pytest.mark.parametrize('reading', ['Conductivity: 1200 uS/cm', 'Chlorides: 175 mg/L'])
def test_signed_water_non_ph_result_reports_review_status_while_keeping_deliberate_gate(reading):
    text = f'Signed by: Synthetic Reviewer\n{reading}'
    digest = sha256(text.encode()).hexdigest()
    water = ReportSource(digest, 'synthetic-water.pdf', digest, '.pdf',
                         classification='Water treatment', page_texts=(text,))
    vendor = replace(water, classification='Vendor service')
    assert source_page_status(water, 1)[0] == 'review'
    assert suggested_pages(water) == (1,)
    assert page_requires_deliberate_include(water, 1)
    assert source_page_status(vendor, 1)[0] == 'signature'
    assert suggested_pages(vendor) == ()


@pytest.mark.parametrize('with_picture', [False, True])
def test_signed_result_goes_in_on_upload_with_or_without_a_picture(monkeypatch, tmp_path, with_picture):
    from app import monthly_report_sources as sources

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as image_pdf:
        image_page = image_pdf.new_page(width=80, height=80)
        image_page.draw_rect(image_page.rect, fill=(0.2, 0.4, 0.6))
        image = image_page.get_pixmap().tobytes('png')
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 60), 'Laboratory sample')
        page.insert_text((40, 80), 'pH: 7.4')
        page.insert_text((40, 100), 'Signed by: Synthetic Reviewer')
        if with_picture:
            page.insert_image(pymupdf.Rect(40, 130, 120, 210), stream=image)
        raw = pdf.tobytes()
    content, _ = sources.ingest(profile, 'synthetic-water.pdf', raw)
    assert content.source.selected_pages == (1,)
    source = replace(content.source, classification='Water treatment',
                     facility=profile.facilities[0].title, service_date='2026-09-02')
    decision = automatic_water_upload(profile, ReportPeriod(2026, 9), replace(content, source=source), {})
    # Its text was read, so it goes in with no look by a person (#1780).
    assert decision.pages == (1,), decision.exceptions
    assert decision.content.source.client_page_reviews
