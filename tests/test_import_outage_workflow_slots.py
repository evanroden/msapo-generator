"""Outage procedure diagrams are offered for the workflow slots (#1260). Synthetic only."""

from io import BytesIO

from PIL import Image, ImageDraw
from docx import Document
from docx.shared import Inches

from app.monthly_report_import import inspect_docx


def chart(shade):
    image = Image.new("RGB", (1280, 720), (250, 250, 250))
    ImageDraw.Draw(image).rectangle((200, 150, 1000, 550), outline=(shade, 60, 60), width=12)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def slots(tmp_path, captions):
    doc = Document()
    doc.add_paragraph("Example Facility")
    doc.add_paragraph("November 2026")
    doc.add_heading("Organizational Chart", 1)
    for number, caption in enumerate(captions):
        paragraph = doc.add_paragraph(caption)
        paragraph.add_run().add_picture(BytesIO(chart(40 + 60 * number)), width=Inches(6))
    path = tmp_path / "source.docx"
    doc.save(path)
    return [i.suggested_slot for i in inspect_docx(path).items if i.kind == "image"]


def test_outage_and_critical_events_titles_get_workflow_slots(tmp_path):
    assert slots(tmp_path, ["Outage (Shut-Down) Plan", "Critical Events Protocol"]) == [
        "business_hours_workflow", "after_hours_workflow"]


def test_explicit_hours_wording_still_wins(tmp_path):
    assert slots(tmp_path, ["After-hours outage plan"]) == ["after_hours_workflow"]


def test_plain_organization_chart_is_unchanged(tmp_path):
    assert slots(tmp_path, [""]) == ["org_chart"]


def test_starting_review_keeps_day_and_after_hours_destinations_consistent(tmp_path):
    from app.monthly_report_model import ReportPeriod, synthetic_profiles
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans

    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title + " — November 2026")
    doc.add_heading("Organizational Chart", 1)
    for n, title in enumerate(("Outage (Shut-Down) Plan", "Critical Events Protocol")):
        doc.add_paragraph(title)
        doc.add_picture(BytesIO(chart(40 + 60 * n)), width=Inches(6))
    path = tmp_path / "workflows.docx"
    doc.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 12),
                                       confirmed_sites=profile.facilities)
    assert analysis.site_relation == "same"
    images = [i for i in inspection.items if i.kind == "image"]
    assert len(images) == 2
    planned = automatic_section_plans(inspection, analysis)["organization"]["destinations"]
    assert [planned.get(image.id) for image in images] == [
        "business_hours_workflow", "after_hours_workflow"]
