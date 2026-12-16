"""Per-page service timing uses synthetic evidence and preserves source dates."""
from dataclasses import replace
from hashlib import sha256

import pytest

from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_checks import preflight
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportSource, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_source_details import page_service_period_conflict
from app.monthly_report_sources import SourceContent, prepare_pages, source_reference


PERIOD = ReportPeriod(2026, 9)


def content(*pages):
    profile = synthetic_profiles()[0]
    digest = sha256('\n'.join(pages).encode()).hexdigest()
    source = ReportSource(digest, 'synthetic.pdf', digest, '.pdf',
        classification='Vendor service', facility=profile.facilities[0].title,
        service_date='2026-09-15', page_texts=tuple(pages),
        selected_pages=tuple(range(1, len(pages) + 1)))
    source = replace(source, client_page_reviews=tuple(
        (number, page_fingerprint(source, number)) for number in source.selected_pages))
    return SourceContent(source)


def test_page_timing_is_independent_of_file_date_and_report_issue_date():
    example = content(
        'SERVICE REPORT\nService date: 2026-09-03\nReport date: 2026-10-02\nInspected pump.',
        'SERVICE REPORT\nService date: 2026-08-29\nInspected pump.',
        'SERVICE REPORT\nService date: 2026-09-03\nService date: 2026-10-01\nInspected pump.',
        'WATER TREATMENT REPORT\nSample date: 2026-08-30\nReport date: 2026-09-02\nSample analyzed.',
    )
    routes = route_pages((example,), synthetic_profiles()[0], period=PERIOD)
    assert [route.action for route in routes] == ['ready', 'blocked', 'blocked', 'blocked']
    assert all('report month' in route.reason for route in routes[1:])
    # A source-level destination is not authority to include an older event.
    override = route_pages((example,), synthetic_profiles()[0], period=PERIOD,
                           overrides={example.source.id: 'improvements'})
    assert [route.action for route in override] == ['ready', 'blocked', 'blocked', 'blocked']
    assert not page_service_period_conflict(example.source.page_texts[1], PERIOD,
                                            'accounts_receivable_pdf')


def test_direct_preparation_rejects_the_wrong_month_before_rasterizing():
    example = content('SERVICE REPORT\nService date: 2026-08-29\nInspected pump.')
    with pytest.raises(ValueError, match='outside the reporting month'):
        prepare_pages(synthetic_profiles()[0], (example,),
                      ((example.source.id, 'improvements', 1),), period=PERIOD)


@pytest.mark.parametrize('text', [
    'SERVICE REPORT\nService date: 2026-08-29\nInspected pump.',
    'SERVICE REPORT\nService date: 2026-09-03 | Service date: 2026-08-29',
])
def test_preflight_checks_already_included_exact_source_page(text):
    example = content(text)
    source = example.source
    ref = source_reference(source, 1)
    asset = 'a' * 64 + '.png'
    block = ResolvedBlock('improvements', 'This month', asset_hashes=(asset,),
        references=(ref,), asset_provenance=((asset, (ref,)),))
    draft = ReportDraft(synthetic_profiles()[0], PERIOD, 'Synthetic editor',
                        default_sections(), (block,), synthetic=True, sources=(source,))
    assert any(check.code == 'source_page_period' and check.blocking
               for check in preflight(draft))
    # Content that is no longer linked to the picture does not acquire a
    # period decision merely because the source exists in the ledger.
    unlinked = replace(block, references=(), asset_provenance=())
    assert not any(check.code == 'source_page_period'
                   for check in preflight(replace(draft, blocks=(unlinked,))))


@pytest.mark.parametrize('text', [
    'Service date: 2026-09-03 | Service date: 2026-08-29',
    'Sample date: 2026-08-30  Report date: 2026-09-02',
    'Facility: Demo North  Service date: 2026-08-29',
    'Inspection date: 08/29/2026  Report date: 09/02/2026',
    'Service date: September 3, 2026 | Service date: August 29, 2026',
    'Service period: 2026-08-30 to 2026-09-03',
    'Sample dates: 2026-09-29 – 2026-10-02',
])
def test_inline_or_range_event_dates_do_not_hide_a_different_month(text):
    assert page_service_period_conflict(text, PERIOD, 'water_reports')
    example = content(text)
    assert route_pages((example,), synthetic_profiles()[0], period=PERIOD)[0].action == 'blocked'
    with pytest.raises(ValueError, match='outside the reporting month'):
        prepare_pages(synthetic_profiles()[0], (example,),
                      ((example.source.id, 'water_reports', 1),), period=PERIOD)


@pytest.mark.parametrize('text', [
    'Service date: 2026-09-03 | Report date: 2026-10-02',
    'Service period: 2026-09-01 to 2026-09-30',
    'Previous service date: 2026-08-29\nService date: 2026-09-03',
    'Service date: 2026-09-03; Previous service date: 2026-08-29',
    'Previous  service date: 2026-08-29\nService date: 2026-09-03',
    'Report date: 2026-10-02\nSample date: 2026-09-30',
])
def test_report_issue_or_explicit_history_does_not_become_an_event_conflict(text):
    assert not page_service_period_conflict(text, PERIOD, 'water_reports')
