"""Signed pages with a measurable result are not signature-only pages."""
from dataclasses import replace
from hashlib import sha256

import pymupdf
import pytest

from app.monthly_report_content_policy import page_allowed, page_fingerprint, page_status, suggested_pages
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


def test_signature_only_and_phone_number_do_not_become_a_lab_result():
    assert page_status('Signed by: Synthetic Reviewer\nDate: 2026-09-02')[0] == 'signature'
    assert page_status('PH: 000-000-0000\nSigned by: Synthetic Reviewer')[0] == 'signature'
    result = 'Laboratory sample\npH: 7.4\nSigned by: Synthetic Reviewer'
    assert page_status(result, unreadable=True)[0] == 'review'
    assert page_status(result + '\nBank account: 000000000')[0] == 'pricing'


@pytest.mark.parametrize('with_picture', [False, True])
def test_signed_result_still_needs_visual_review(monkeypatch, tmp_path, with_picture):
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
    assert not decision.pages
    assert any('visual' in reason for reason in decision.exceptions), decision.exceptions
    assert not decision.content.source.client_page_reviews
