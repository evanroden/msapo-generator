"""A private build keeps the same page timing and blank-page safeguards."""
from dataclasses import replace
from io import BytesIO

import pymupdf
import pytest

from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_model import (BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock,
                                      SectionSpec, synthetic_profiles)
from app.monthly_report_private_build import generate_reviewed, inspect_sources, review_prepared


def _prepared(tmp_path, monkeypatch, text):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = replace(synthetic_profiles()[0], template=BUILTIN_PREFIX + 'standard')
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        if text:
            page.insert_text((45, 90), text)
        raw = pdf.tobytes()

    def upload():
        value = BytesIO(raw)
        value.name = 'synthetic-source.pdf'
        return value

    inspected, errors, _ = inspect_sources(profile, (upload(),))
    assert not errors
    source = replace(inspected[0].source, classification='Vendor service',
                     facility=profile.facilities[0].title, service_date='2026-09-15',
                     selected_pages=(1,))
    page_digest = page_fingerprint(source, 1)
    source = replace(source, client_page_reviews=((1, page_digest),),
                     client_page_include_overrides=((1, page_digest),) if not text else ())
    section = SectionSpec('activity', '2', 'Activity', (BlockSpec('improvements', 'image_grid'),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic reviewer', (section,),
                        (ResolvedBlock('improvements', 'This month'),), sources=(source,))
    return draft, upload, ((source.id, 'improvements', 1),)


def test_private_staged_page_checks_its_own_service_month(tmp_path, monkeypatch):
    draft, upload, route = _prepared(tmp_path, monkeypatch,
        'Service date: 2026-08-15\nInspected the synthetic pump.')
    for action in (review_prepared, generate_reviewed):
        with pytest.raises(ValueError, match='outside the reporting month'):
            action(draft, (upload(),), page_destinations=route)


def test_private_staged_blank_override_is_not_silently_dropped(tmp_path, monkeypatch):
    draft, upload, route = _prepared(tmp_path, monkeypatch, '')
    for action in (review_prepared, generate_reviewed):
        with pytest.raises(ValueError, match='visually blank.*original file'):
            action(draft, (upload(),), page_destinations=route)
