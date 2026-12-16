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


def test_labeled_service_date_is_not_limited_to_the_selected_month():
    from app.monthly_report_source_details import date_in_period
    profile = synthetic_profiles()[0]
    original = make(profile, "Inspection Date: 10/17/2026\nIssued: 11/03/2026\nDue: 11/30/2026")
    source = establish_from_body(original, profile, PERIOD)
    assert source.service_date == "2026-10-17"
    assert date_in_period(source, PERIOD) is False


def test_unlabelled_or_conflicting_dates_do_not_clear_review():
    profile = synthetic_profiles()[0]
    for text in ("Visits 11/03 and 11/24.",
                 "Inspected 10/17/2026.\nReport issued 11/03/2026.\nDue 11/30/2026.",
                 "Replaced 11/16-inch bolts.",
                 "Service Date: 11/02/2026\nInspection Date: 11/12/2026",
                 "Service Date: 11/02", "Service Date: 11/02/2026 through 11/04/2026"):
        source = make(profile, text)
        assert establish_from_body(source, profile, PERIOD).service_date == ""


def test_explicit_same_day_labels_can_agree():
    profile = synthetic_profiles()[0]
    source = make(profile, "Service Date: November 17, 2026\nInspection Date: 2026-11-17")
    assert establish_from_body(source, profile, PERIOD).service_date == "2026-11-17"


def test_existing_multiple_sites_and_artwork_scope_stay_untouched():
    from app.monthly_report_source_scope import correct_scope, reviewed_scope
    profile = synthetic_profiles()[1]
    original = make(profile, "Service Date: November 17, 2026")
    for scoped in (correct_scope(original, profile, tuple(f.key for f in profile.facilities)),
                   correct_scope(original, profile, contract_artwork=True, artwork_keys=("client_logo",))):
        assert reviewed_scope(scoped, profile)
        assert establish_from_body(scoped, profile, PERIOD) is scoped


def test_existing_date_and_unreadable_date_are_never_replaced():
    profile = synthetic_profiles()[0]
    kept = make(profile, "Visit 11/17.", service_date="2026-11-02")
    assert establish_from_body(kept, profile, PERIOD).service_date == "2026-11-02"
    garbled = make(profile, "Visit 11/17.", service_date="sometime")
    assert establish_from_body(garbled, profile, PERIOD).service_date == "sometime"


def test_native_site_label_is_established_but_mentions_are_not():
    profile = synthetic_profiles()[1]
    first, second = profile.facilities[0], profile.facilities[1]
    one = establish_from_body(make(profile, f"Site visit at {first.title}."), profile, PERIOD)
    assert one.facility == ""
    primary = establish_from_body(make(profile, f"Site: {first.title}"), profile, PERIOD)
    assert primary.facility == first.key
    both = establish_from_body(make(profile, f"Visited {first.title} and {second.title}."), profile, PERIOD)
    assert both.facility == ""


def test_nothing_changes_returns_the_same_object():
    profile = synthetic_profiles()[0]
    source = make(profile, "No dates or sites here.")
    assert establish_from_body(source, profile, PERIOD) is source



def test_uncertain_pdf_geometry_cannot_establish_service_date():
    from app.monthly_report_vendor_passages import passage_notice
    profile = synthetic_profiles()[0]
    source = make(profile, "Service Date: 11/17/2026", suffix=".pdf",
                  notices=(passage_notice(1, reason="geometry"),))
    assert establish_from_body(source, profile, PERIOD).service_date == ""


def test_labeled_rows_in_one_month_establish_that_month_not_a_date():
    from app.monthly_report_source_details import date_in_period, detail_problems
    profile = synthetic_profiles()[0]
    source = establish_from_body(
        make(profile, "Service Date: 11/02/2026\nInspection Date: 11/12/2026"),
        profile, PERIOD)
    assert source.service_date == ""
    assert source.service_month == "2026-11"
    assert date_in_period(source, PERIOD) is True
    assert "date unknown" not in detail_problems(source, profile, PERIOD, in_report=True)


def test_labeled_rows_in_another_month_record_that_month():
    from app.monthly_report_source_details import date_in_period
    profile = synthetic_profiles()[0]
    source = establish_from_body(
        make(profile, "Service Date: 10/17/2026\nInspection Date: 10/24/2026"),
        profile, PERIOD)
    assert source.service_date == ""
    assert source.service_month == "2026-10"
    assert date_in_period(source, PERIOD) is False


def test_garbled_or_cross_month_labels_establish_nothing():
    from app.monthly_report_source_details import date_in_period
    profile = synthetic_profiles()[0]
    for text in ("Service Date: 11/02/2026\nInspection Date: next week",
                 "Service Date: 10/17/2026\nInspection Date: 11/12/2026"):
        source = establish_from_body(make(profile, text), profile, PERIOD)
        assert source.service_date == ""
        assert source.service_month == ""
        assert date_in_period(source, PERIOD) is None


def test_unlabelled_dates_all_in_the_report_month_establish_it():
    from app.monthly_report_source_details import date_in_period, detail_problems
    profile = synthetic_profiles()[0]
    source = establish_from_body(
        make(profile, "Walked the roof 11/03. Follow-up visit 11/12. Punch items closed November 24, 2026."),
        profile, PERIOD)
    assert source.service_date == ""
    assert source.service_month == "2026-11"
    assert date_in_period(source, PERIOD) is True
    assert "date unknown" not in detail_problems(source, profile, PERIOD, in_report=True)


def test_unlabelled_dates_spanning_months_establish_nothing():
    from app.monthly_report_source_details import date_in_period
    profile = synthetic_profiles()[0]
    source = establish_from_body(
        make(profile, "Inspected 10/17/2026.\nReport issued 11/03/2026.\nDue 11/30/2026."),
        profile, PERIOD)
    assert source.service_date == ""
    assert source.service_month == ""
    assert date_in_period(source, PERIOD) is None


def test_measurements_do_not_establish_a_month():
    profile = synthetic_profiles()[0]
    source = establish_from_body(
        make(profile, "Replaced 11/16-inch bolts and set 3/4-inch anchors."),
        profile, PERIOD)
    assert source.service_date == ""
    assert source.service_month == ""
