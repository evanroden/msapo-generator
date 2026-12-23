"""An untitled water treatment service report and a Legionella lab result
are water treatment sources. Synthetic text only."""
from app.monthly_report_model import Facility, ReportProfile, ReportSource
from app.monthly_report_sources import suggest_facts

PROFILE = ReportProfile("Synthetic contract", "synthetic", "North Site",
                        (Facility("north", "North Site", ("NS",)),))


def _facts(*lines):
    return suggest_facts(ReportSource("a" * 64, "upload.pdf", "b" * 64, ".txt",
                                      page_texts=("\n".join(lines),)), PROFILE).classification


def test_untitled_water_service_report_with_a_chemistry_panel_is_water():
    assert _facts("Synthetic Water Co.", "Cooling tower 1", "Parameter (units)",
                  "Conductivity 1200", "Total hardness ppm 300", "M alkalinity 250",
                  "Free chlorine 0.4", "Comments: see attached service report") == "Water treatment"


def test_boiler_water_panel_without_chlorine_is_water():
    assert _facts("Synthetic Water Co.", "Boiler 2", "Parameter (units)", "Conductivity 3100",
                  "Hardness 0", "OH alkalinity 400", "Molybdate 12",
                  "Comments: see attached service report") == "Water treatment"


def test_service_report_with_one_water_reading_is_not_water():
    assert _facts("Synthetic Mechanical", "Site: NS", "Unit: condenser pump 2", "Technician: A. Test",
                  "Visit type: repair", "Replaced the VFD.",
                  "Tower conductivity looked normal.", "Comments: see attached service report") == "Reference only"


def test_legionella_lab_result_is_water():
    assert _facts("Synthetic Labs", "Client: North Site", "Date Collected 11/16/2026",
                  "Sample location: cooling tower basin", "Legionella culture",
                  "Result: not detected CFU/mL") == "Water treatment"


def test_legionella_mention_without_a_lab_record_is_not_water():
    assert _facts("Meeting notes", "We discussed the Legionella plan for next year.") == "Reference only"


def test_titled_service_report_keeps_its_title():
    assert _facts("Service Report", "Vendor: Synthetic Mechanical", "Conductivity 1200",
                  "Hardness 300", "Alkalinity 250", "Replaced the pump seal.") == "Vendor service"
