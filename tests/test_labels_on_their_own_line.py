"""Form PDFs print a field label on one line and its value on the next.
Synthetic text only."""
from app.monthly_report_model import Facility, ReportProfile, ReportSource
from app.monthly_report_sources import suggest_facts

PROFILE = ReportProfile("Synthetic contract", "synthetic", "North Site",
                        (Facility("north", "North Site", ("North Hospital",)),))


def _facts(*lines):
    return suggest_facts(ReportSource("a" * 64, "upload.pdf", "b" * 64, ".txt",
                                      page_texts=("\n".join(lines),)), PROFILE)


def test_service_date_and_location_on_the_next_line():
    facts = _facts("Synthetic Water Co.", "Customer", "Location", "NORTH HOSPITAL",
                   "Service Date", "11/16/2026 8:30 AM", "Report Date", "11/17/2026")
    assert facts.service_date == "2026-11-16"
    assert facts.facility == "North Site"


def test_collection_date_is_the_service_date_of_a_lab_result():
    facts = _facts("Synthetic Labs", "Date Collected", "11/16/2026",
                   "Date Analyzed", "11/17/2026")
    assert facts.service_date == "2026-11-16"


def test_bare_label_followed_by_another_field_is_ignored():
    facts = _facts("Date", "Time", "Service date: 11/04/2026")
    assert facts.service_date == "2026-11-04"


def test_unknown_name_after_a_bare_location_label_is_not_a_site():
    facts = _facts("Location", "Mechanical room B", "Service date: 11/04/2026")
    assert facts.facility == ""


def test_same_line_labels_still_win():
    facts = _facts("Site: North Site", "Service date: 11/04/2026")
    assert facts.facility == "North Site"
    assert facts.service_date == "2026-11-04"


def test_an_unreadable_date_field_keeps_the_form_dates_unresolved():
    facts = _facts("Facility", "North Site", "Service Date", "2026-09-18",
                   "Completion Date", "Invalid date")
    assert facts.service_date == ""
