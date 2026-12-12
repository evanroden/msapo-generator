"""Plain-language section guidance is available without opening onboarding."""
import ast
from pathlib import Path

from app.monthly_report_section_help import SECTION_HELP, section_help, editor_section_title
from app.monthly_report_model import default_sections


def test_mbcx_and_enfra_connect_defined_where_section_is_edited():
    assert section_help("mbcx").guidance == "Upload this month’s MBCx report."
    guidance = _quiet_help_text()
    assert "MBCx means monitoring-based commissioning" in guidance
    assert "ENFRA Connect" in guidance
    assert "platform" in guidance
    assert "verified" in guidance
    assert "include only verified findings and savings" in guidance
    # The MBCx status box was removed (owner decision, 25 Nov 2026).
    assert "record the current status" not in guidance


def test_rfi_acronym_expanded_with_clear_workflow():
    guidance = section_help("rfi").guidance
    section = next(section for section in default_sections() if section.key == "rfi")
    assert editor_section_title(section) == "Information requests (RFI)"
    assert "facility and status" in guidance
    assert "only when confirmed" in guidance


def test_training_excludes_enfra_staff_without_mislabeling_external_events():
    assert section_help("training").guidance == "Hospital/client staff training."
    # The full scope rule moved into the quiet Help disclosure. Check its
    # actual location and retained consequences, not the superseded paragraph
    # beside every valid training matrix.
    guidance = _quiet_help_text()
    assert "Training covers hospital/client staff" in guidance
    assert "ENFRA employees, asset managers and vendor personnel are outside its scope" in guidance
    assert "only confirmed completed training" in guidance
    assert "hours only when known" in guidance


def _quiet_help_text():
    source = Path(__file__).resolve().parents[1] / "app/monthly_report_guided.py"
    tree = ast.parse(source.read_text())
    help_panels = [node for node in ast.walk(tree) if isinstance(node, ast.With)
                   and any(isinstance(item.context_expr, ast.Call)
                           and isinstance(item.context_expr.func, ast.Attribute)
                           and item.context_expr.func.attr == "expander"
                           and item.context_expr.args
                           and isinstance(item.context_expr.args[0], ast.Constant)
                           and item.context_expr.args[0].value == "Help"
                           for item in node.items)]
    assert len(help_panels) == 1
    context = help_panels[0].items[0].context_expr
    assert not any(keyword.arg == "expanded" and ast.literal_eval(keyword.value)
                   for keyword in context.keywords)
    return " ".join(node.value for node in ast.walk(help_panels[0])
                    if isinstance(node, ast.Constant) and isinstance(node.value, str))


def test_plain_help_is_defined_for_all_standard_report_sections():
    expected = {
        "cover", "organization", "activity", "scorecards", "mbcx",
        "maintenance", "subcontractors", "water", "issues", "capital",
        "proposals", "training", "rfi",
    }
    assert expected <= set(SECTION_HELP)
    assert all(section_help(key).guidance.strip() for key in expected)


def test_onsite_calls_do_not_instruct_vendor_upload_to_maintenance():
    from app.monthly_report_section_uploads import CLASSIFICATION_DESTINATIONS

    help_text = section_help("maintenance").guidance
    assert "ENFRA technicians onsite or hospital staff" in help_text
    assert "[Monthly Activity Summary](#report-section-activity)" in help_text
    # The visible empty state must not describe a facility with no verified
    # technician calls as "not applicable"; absence is not such a claim.
    assert "not applicable" not in help_text.casefold()
    # Check the actual destination, not the presence of a particular vendor
    # name in help text. Trane and all other vendor service reports belong in
    # Activity; onsite service-call rows remain reserved for ENFRA technicians.
    assert CLASSIFICATION_DESTINATIONS["Vendor service"] == "improvements"
    assert CLASSIFICATION_DESTINATIONS["Vendor service"] != "service_calls"
