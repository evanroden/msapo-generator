from types import SimpleNamespace

from app.monthly_report_source_details import title_page_month


def src(text):
    return SimpleNamespace(page_texts=(text,))


def test_title_page_month_is_read_when_unambiguous():
    assert title_page_month(src("Monthly Report\nOctober 2026\nPrepared for the owner")) == (2026, 10)
    assert title_page_month(src("Report dated October 31, 2026")) == (2026, 10)


def test_ranges_and_missing_months_establish_nothing():
    assert title_page_month(src("September 2026 to October 2026")) is None
    assert title_page_month(src("Monthly Report")) is None
    assert title_page_month(SimpleNamespace(page_texts=())) is None


def test_month_only_satisfies_the_period_check_without_a_day():
    from app.monthly_report_model import ReportPeriod, ReportSource
    from app.monthly_report_source_details import date_in_period, source_month
    s = ReportSource("s", "f.docx", "a" * 64, ".docx", service_month="2026-10")
    assert source_month(s) == (2026, 10)
    assert date_in_period(s, ReportPeriod(2026, 10)) is True
    assert date_in_period(s, ReportPeriod(2026, 11)) is False
    assert date_in_period(ReportSource("s", "f.docx", "a" * 64, ".docx"), ReportPeriod(2026, 10)) is None
    assert date_in_period(ReportSource("s", "f.docx", "a" * 64, ".docx", service_date="bad"), ReportPeriod(2026, 10)) is None


def test_empty_month_leaves_fingerprints_unchanged():
    from dataclasses import fields
    from app.monthly_report_model import ReportSource
    a = ReportSource("s", "f.docx", "a" * 64, ".docx")
    assert a.fingerprint == ReportSource("s", "f.docx", "a" * 64, ".docx", service_month="").fingerprint
    assert a.fingerprint != ReportSource("s", "f.docx", "a" * 64, ".docx", service_month="2026-10").fingerprint
