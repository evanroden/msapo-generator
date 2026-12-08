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


def test_two_charts_one_defaults_with_a_quiet_note(tmp_path):
    pictures, plan = organization_plan(tmp_path, 2)
    assert len(pictures) == 2
    # Only the best match (document order, neither chart suggested) may
    # default to the single-picture org chart page; the other stays
    # unassigned, and the question names the actual conflict.
    assert plan["destinations"].get(pictures[0]) == "org_chart"
    assert pictures[1] not in plan["selected"]
    assert "Two pictures are set as organization chart; the first is used. You can swap it in the picture choices." in plan["auto_notes"]
    assert "A picture's purpose is not clear." not in plan["questions"]
    assert plan["approved"] and not plan["questions"]


def test_three_charts_still_default_exactly_one(tmp_path):
    pictures, plan = organization_plan(tmp_path, 3)
    assert len(pictures) == 3
    defaulted = [item_id for item_id in plan["selected"] if plan["destinations"].get(item_id) == "org_chart"]
    assert defaulted == [pictures[0]]
    assert not set(pictures[1:]) & set(plan["selected"])
    assert "3 pictures are set as organization chart; the first is used. You can swap it in the picture choices." in plan["auto_notes"]
    assert plan["approved"] and not plan["questions"]


def test_one_chart_still_goes_to_the_org_chart_page(tmp_path):
    pictures, plan = organization_plan(tmp_path, 1)
    assert len(pictures) == 1
    assert plan["destinations"][pictures[0]] == "org_chart"
    assert plan["approved"]


def test_native_team_chart_sends_two_unlabeled_pictures_to_the_outage_workflows(tmp_path):
    pictures, plan = organization_plan(tmp_path, 2, native_chart=True)
    assert len(pictures) == 2
    assert plan["destinations"][pictures[0]] == "business_hours_workflow"
    assert plan["destinations"][pictures[1]] == "after_hours_workflow"
    assert set(pictures) <= set(plan["selected"])
    assert not any("organization chart" in q for q in plan["questions"])
    assert plan["approved"]


def test_native_team_chart_with_three_unlabeled_pictures_uses_first_with_a_note(tmp_path):
    pictures, plan = organization_plan(tmp_path, 3, native_chart=True)
    assert len(pictures) == 3
    assert "3 pictures are set as organization chart; the first is used. You can swap it in the picture choices." in plan["auto_notes"]
    assert not any(plan["destinations"].get(p, "").endswith("_workflow") for p in pictures)
    assert plan["approved"] and not plan["questions"]


def test_two_unlabeled_pictures_without_a_native_chart_still_conflict(tmp_path):
    pictures, plan = organization_plan(tmp_path, 2, native_chart=False)
    assert plan["destinations"].get(pictures[0]) == "org_chart"
    assert pictures[1] not in plan["selected"]
    assert "Two pictures are set as organization chart; the first is used. You can swap it in the picture choices." in plan["auto_notes"]
