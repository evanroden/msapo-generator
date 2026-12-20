"""Outage procedure diagrams are offered for the workflow slots (#1260). Synthetic only."""

from io import BytesIO

import pytest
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


@pytest.mark.parametrize("labels,expected", [
    (("Outage (Shut-Down) Plan", "Critical Events Protocol"),
     ("business_hours_workflow", "after_hours_workflow")),
    (("Critical Events Protocol", "Outage (Shut-Down) Plan"),
     ("after_hours_workflow", "business_hours_workflow")),
    (("After-hours outage procedure", "Business hours critical events protocol"),
     ("after_hours_workflow", "business_hours_workflow")),
    (("Daytime outage plan",), ("business_hours_workflow",)),
])
@pytest.mark.parametrize("same_paragraph", [False, True])
def test_starting_review_keeps_day_and_after_hours_destinations_consistent(
        tmp_path, labels, expected, same_paragraph):
    from app.monthly_report_model import ReportPeriod, synthetic_profiles
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans

    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title + " — November 2026")
    doc.add_heading("Organizational Chart", 1)
    # Deliberately use equal bytes: slot identity belongs to the occurrence.
    raw = chart(40)
    for title in labels:
        caption = doc.add_paragraph(title)
        if same_paragraph:
            caption.add_run().add_picture(BytesIO(raw), width=Inches(6))
        else:
            doc.add_picture(BytesIO(raw), width=Inches(6))
    path = tmp_path / "workflows.docx"
    doc.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 12),
                                       confirmed_sites=profile.facilities)
    assert analysis.site_relation == "same"
    images = [i for i in inspection.items if i.kind == "image"]
    assert len(images) == len(expected)
    assert len({image.id for image in images}) == len(expected)
    assert tuple(image.suggested_slot for image in images) == expected
    planned = automatic_section_plans(inspection, analysis)["organization"]["destinations"]
    assert tuple(planned.get(image.id) for image in images) == expected


@pytest.mark.parametrize("caption", [
    "Business hours and after-hours outage procedure",
    "Outage (Shut-Down) Plan and Critical Events Protocol",
])
def test_ambiguous_label_stays_unassigned_in_both_routes(tmp_path, caption):
    from app.monthly_report_model import ReportPeriod, synthetic_profiles
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans

    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title + " — November 2026")
    doc.add_heading("Organizational Chart", 1)
    doc.add_paragraph(caption)
    doc.add_picture(BytesIO(chart(40)), width=Inches(6))
    path = tmp_path / "ambiguous.docx"
    doc.save(path)
    inspection = inspect_docx(path)
    image, = (i for i in inspection.items if i.kind == "image")
    assert image.suggested_slot == ""
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 12),
                                       confirmed_sites=profile.facilities)
    plan = automatic_section_plans(inspection, analysis)["organization"]
    assert image.id not in plan["selected"]
    assert image.id not in plan["destinations"]
    assert plan["ambiguous_workflow_pictures"] == [image.id]
    assert not plan["approved"]
    assert any("Choose which outage procedure" in question for question in plan["questions"])


def test_separate_workflow_captions_do_not_displace_chart_or_contacts(tmp_path):
    from app.monthly_report_model import ReportPeriod, synthetic_profiles
    from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans

    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title + " — November 2026")
    doc.add_heading("Organizational Chart", 1)
    raw = chart(40)
    doc.add_picture(BytesIO(raw), width=Inches(6))
    doc.add_paragraph("Facility contact matrix").add_run().add_picture(BytesIO(raw), width=Inches(6))
    for title in ("Critical Events Protocol", "Outage (Shut-Down) Plan"):
        doc.add_paragraph(title)
        doc.add_picture(BytesIO(raw), width=Inches(6))
    path = tmp_path / "four-slots.docx"
    doc.save(path)
    before = path.read_bytes()
    inspection = inspect_docx(path)
    images = [i for i in inspection.items if i.kind == "image"]
    expected = ("org_chart", "contact_matrix", "after_hours_workflow", "business_hours_workflow")
    assert tuple(image.suggested_slot for image in images) == expected
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 12),
                                       confirmed_sites=profile.facilities)
    plan = automatic_section_plans(inspection, analysis)["organization"]
    assert tuple(plan["destinations"].get(image.id) for image in images) == (None, *expected[1:])
    assert images[0].id in plan["ambiguous_workflow_pictures"]
    assert all(image.id in plan["selected"] for image in images[1:])
    assert path.read_bytes() == before


def test_shared_caption_cannot_leak_past_multiple_picture_occurrences(tmp_path):
    doc = Document()
    doc.add_heading("Organizational Chart", 1)
    paragraph = doc.add_paragraph("Business hours outage procedure")
    for _ in range(2):
        paragraph.add_run().add_picture(BytesIO(chart(40)), width=Inches(3))
    doc.add_picture(BytesIO(chart(40)), width=Inches(6))
    path = tmp_path / "shared-caption.docx"
    doc.save(path)
    images = [i for i in inspect_docx(path).items if i.kind == "image"]
    assert len({image.id for image in images}) == 3
    assert [image.suggested_slot for image in images] == ["", "", "org_chart"]
