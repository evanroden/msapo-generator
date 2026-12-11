"""Body dates that all share one month establish the source's month evidence (#1451).

A plain-text or document source with several fully written dates inside one
month and no service-date label used to report "date unknown" and raise a
warning even when every body date fell inside the report month.
"""
from hashlib import sha256

from app import monthly_report_sources as sources
from app.monthly_report_model import ReportSource, synthetic_profiles

PROFILE = synthetic_profiles()[0]


def txt_source(body, name="synthetic-visit log.txt"):
    raw = body.encode()
    digest = sha256(raw).hexdigest()
    return ReportSource(digest, name, digest, ".txt", page_texts=(body,), selected_pages=(1,))


def suggest(body):
    return sources.suggest_facts(txt_source(body), PROFILE)


def test_body_dates_in_one_month_establish_that_month():
    source = suggest("Filter run completed 2026-06-03.\nFollow-up check 06/14/2026.\nFinal reading June 20, 2026.\n")
    assert source.service_month == "2026-06"
    assert source.service_date == ""


def test_body_dates_spanning_two_months_establish_nothing():
    source = suggest("Started 2026-05-28.\nCompleted 2026-06-03.\n")
    assert source.service_month == ""


def test_garbled_service_label_keeps_the_file_with_a_person():
    source = suggest("Service date: sometime next week\nVisit notes 2026-06-03 and 2026-06-10.\n")
    assert source.service_month == ""


def test_year_less_dates_do_not_establish_a_month_without_a_period():
    source = suggest("Checks on 06/03 and 06/14 went well.\n")
    assert source.service_month == ""


def test_explicit_labeled_service_date_still_wins():
    source = suggest("Service date: 2026-06-03\nNotes mention 2026-06-10.\n")
    assert source.service_date == "2026-06-03"
    assert source.service_month == "2026-06"


def test_no_dates_establish_nothing():
    source = suggest("Routine inspection went well; no issues found.\n")
    assert source.service_month == ""
