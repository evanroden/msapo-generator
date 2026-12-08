"""Several pictures suggested for one section-title picture (#1275).

Synthetic only. Two pictures suggested for the same section divider must not
both default onto that single-picture slot: the Continue merge rejects the
whole import. Only the first may default; the other waits for a choice.
"""

from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.shared import Inches

from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
from tests.test_start_import_one_picture_pages import chart


def divider_plan(tmp_path, count):
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title)
    doc.add_paragraph("November 2026")
    doc.add_heading("Monthly Activity Summary", 1)
    for number in range(count):
        doc.add_picture(BytesIO(chart(40 + 60 * number)), width=Inches(6))
    path = tmp_path / "source.docx"
    doc.save(path)
    inspection = inspect_docx(path)
    pictures = [i.id for i in inspection.items if i.kind == "image" and i.section == "activity"]
    inspection = replace(inspection, items=tuple(
        replace(i, suggested_slot="divider_activity") if i.id in pictures else i for i in inspection.items))
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 11))
    return pictures, automatic_section_plans(inspection, analysis)["activity"]


def test_two_divider_pictures_only_one_defaults(tmp_path):
    pictures, plan = divider_plan(tmp_path, 2)
    assert len(pictures) == 2
    onto_divider = [i for i in plan["selected"] if plan["destinations"].get(i) == "divider_activity"]
    assert len(onto_divider) == 1
    assert plan["approved"] and not plan["questions"]
    assert plan["auto_notes"]


def test_one_divider_picture_still_defaults(tmp_path):
    pictures, plan = divider_plan(tmp_path, 1)
    assert plan["destinations"].get(pictures[0]) == "divider_activity"
