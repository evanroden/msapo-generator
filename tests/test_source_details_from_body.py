"""A file's own text fills a blank source date and site, quietly and only when unambiguous."""
from dataclasses import replace
from datetime import date

from app import monthly_report_sources as sources
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_source_details import body_dates, establish_from_body

PERIOD = ReportPeriod(2026, 11)


def make(profile, text, name="synthetic-note.txt", **changes):
    content, _ = sources.ingest(profile, name, text.encode())
    return replace(content.source, **{"service_date": "", "facility": "", **changes})


def test_body_dates_read_common_writings_and_default_the_year():
    text = "Visited 11/30 and 11/17/2026, then 2026-11-02, Nov 5 and November 6th, 2026. Ratio 1/2. Cost $11/30"
    assert body_dates(text, PERIOD) >= {date(2026, 11, d) for d in (30, 17, 2, 5, 6)}
    # A bare 1/2 reads as a January date; the in-month filter keeps it out of the field.
    assert date(2026, 11, 30) in body_dates("Done 11/30.", PERIOD)


def test_date_is_filled_from_body_inside_the_report_month_only():
    profile = synthetic_profiles()[0]
    source = establish_from_body(make(profile, "Inspected pump P-1 on 11/17.\nOlder visit 10/15."), profile, PERIOD)
    assert source.service_date == "2026-11-17"
    none = establish_from_body(make(profile, "Only October work, 10/15 and 10/20."), profile, PERIOD)
    assert none.service_date == ""


def test_several_in_month_dates_use_the_latest():
    profile = synthetic_profiles()[0]
    source = establish_from_body(make(profile, "Visits 11/03 and 11/24."), profile, PERIOD)
    assert source.service_date == "2026-11-24"


def test_existing_date_and_unreadable_date_are_never_replaced():
    profile = synthetic_profiles()[0]
    kept = make(profile, "Visit 11/17.", service_date="2026-11-02")
    assert establish_from_body(kept, profile, PERIOD).service_date == "2026-11-02"
    garbled = make(profile, "Visit 11/17.", service_date="sometime")
    assert establish_from_body(garbled, profile, PERIOD).service_date == "sometime"


def test_site_named_once_is_established_and_two_sites_are_not():
    profile = synthetic_profiles()[1]
    first, second = profile.facilities[0], profile.facilities[1]
    one = establish_from_body(make(profile, f"Site visit at {first.title}."), profile, PERIOD)
    assert one.facility == first.key
    both = establish_from_body(make(profile, f"Visited {first.title} and {second.title}."), profile, PERIOD)
    assert both.facility == ""


def test_nothing_changes_returns_the_same_object():
    profile = synthetic_profiles()[0]
    source = make(profile, "No dates or sites here.")
    assert establish_from_body(source, profile, PERIOD) is source
