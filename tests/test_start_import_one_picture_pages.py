"""Two pictures must not be stacked on one single-picture page.

Synthetic only: two uncaptioned charts in the Organizational Chart section
used to both land on the org chart page (one picture per page).
"""

from io import BytesIO

from PIL import Image, ImageDraw
from docx import Document
from docx.shared import Inches
from docx.oxml import parse_xml

from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans


NATIVE_CHART = (
    '''<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    xmlns:v="urn:schemas-microsoft-com:vml"><w:r><w:pict><v:shape id="native-team-chart"
    style="width:180pt;height:40pt"><v:textbox><w:txbxContent><w:p><w:r><w:t>ORGANIZATIONAL CHART</w:t>
    </w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>''')


def chart(shade):
    image = Image.new("RGB", (1280, 720), (250, 250, 250))
    ImageDraw.Draw(image).rectangle((200, 150, 1000, 550), outline=(shade, 60, 60), width=12)
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def organization_plan(tmp_path, count, native_chart=False):
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title)
    doc.add_paragraph("November 2026")
    doc.add_heading("Organizational Chart", 1)
    if native_chart:
        # A text-bearing drawing stands in for the report's native team chart.
        doc.element.body.insert(len(doc.element.body) - 1, parse_xml(NATIVE_CHART))
    for number in range(count):
        doc.add_picture(BytesIO(chart(40 + 60 * number)), width=Inches(6))
    path = tmp_path / "source.docx"
    doc.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 11))
    pictures = [i.id for i in inspection.items if i.kind == "image" and i.section == "organization"]
    return pictures, automatic_section_plans(inspection, analysis)["organization"]


def test_two_unlabeled_pictures_require_a_role_choice(tmp_path):
    pictures, plan = organization_plan(tmp_path, 2)
    assert len(pictures) == 2
    assert not set(pictures) & set(plan["selected"])
    assert set(plan["ambiguous_workflow_pictures"]) == set(pictures)
    assert not plan["approved"] and plan["questions"]


def test_three_unlabeled_pictures_do_not_guess_a_chart(tmp_path):
    pictures, plan = organization_plan(tmp_path, 3)
    assert len(pictures) == 3
    assert not set(pictures) & set(plan["selected"])
    assert set(plan["ambiguous_workflow_pictures"]) == set(pictures)
    assert not plan["approved"] and plan["questions"]


def test_one_unlabeled_picture_also_requires_a_role_choice(tmp_path):
    pictures, plan = organization_plan(tmp_path, 1)
    assert len(pictures) == 1
    assert pictures[0] not in plan["selected"]
    assert plan["ambiguous_workflow_pictures"] == pictures
    assert not plan["approved"] and plan["questions"]


def test_picture_with_its_own_explicit_chart_caption_keeps_chart_role(tmp_path):
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_paragraph(profile.facilities[0].title)
    doc.add_paragraph("November 2026")
    doc.add_heading("Organizational Chart", 1)
    caption = doc.add_paragraph("Organization chart")
    caption.add_run().add_picture(BytesIO(chart(40)), width=Inches(6))
    path = tmp_path / "labeled-chart.docx"
    doc.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 11))
    picture, = (item for item in inspection.items if item.kind == "image")
    plan = automatic_section_plans(inspection, analysis)["organization"]
    assert plan["destinations"][picture.id] == "org_chart"
    assert picture.id in plan["selected"]


def test_native_team_chart_does_not_assign_unlabeled_workflows_by_order(tmp_path):
    pictures, plan = organization_plan(tmp_path, 2, native_chart=True)
    assert len(pictures) == 2
    assert not set(pictures) & set(plan["selected"])
    assert set(plan["ambiguous_workflow_pictures"]) == set(pictures)
    assert not plan["approved"] and plan["questions"]


def test_native_team_chart_with_three_unlabeled_pictures_needs_review(tmp_path):
    pictures, plan = organization_plan(tmp_path, 3, native_chart=True)
    assert len(pictures) == 3
    assert not set(pictures) & set(plan["selected"])
    assert set(plan["ambiguous_workflow_pictures"]) == set(pictures)
    assert not plan["approved"] and plan["questions"]


def test_two_unlabeled_pictures_without_a_native_chart_still_conflict(tmp_path):
    pictures, plan = organization_plan(tmp_path, 2, native_chart=False)
    assert not set(pictures) & set(plan["selected"])
    assert set(plan["ambiguous_workflow_pictures"]) == set(pictures)
