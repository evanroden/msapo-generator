"""A title printed inside an organization picture suggests its page (#1780). Synthetic only."""
from io import BytesIO
from pathlib import Path
import shutil

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw, ImageFont

from app import monthly_report_workflow_picture_reader as reader
from app.monthly_report_asset_review import pending_asset_indexes
from app.monthly_report_import import imported_draft, inspect_docx
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans, build_starting_import

CHART, DAY, NIGHT, CONTACTS = "org_chart", "business_hours_workflow", "after_hours_workflow", "contact_matrix"
SITE, OTHER = Facility("north", "Synthetic North Hospital"), Facility("south", "Synthetic South Hospital")
PROFILE = ReportProfile("Synthetic Contract Alpha", "north", SITE.title, (SITE,))
PERIOD = ReportPeriod(2026, 11)
BOLD = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
ASKS = "Choose each organization picture's purpose, or leave it out."
WORKFLOW_1 = "WORKFLOW 1 | Repairs + Outages During Business Hours"
WORKFLOW_2 = "WORKFLOW 2 | Outages During Non-Business Hours"
TEAM = "\n".join(("Synthetic Person A", "Account Director", "Synthetic Person B", "Chief Engineer",
                  "Synthetic Person C", "Plant Technician"))


def drawn(lines, shade="white"):
    """Lines of (x, y, size, text) on one picture, as an office program exports them."""
    image = Image.new("RGB", (1500, 1000), shade)
    draw = ImageDraw.Draw(image)
    for x, y, size, text in lines:
        draw.text((x, y), text, font=ImageFont.truetype(str(BOLD), size), fill="black")
    data = BytesIO()
    image.save(data, "PNG")
    return data.getvalue()


def plain(shade):
    data = BytesIO()
    Image.new("RGB", (1280, 720), shade).save(data, "PNG")
    return data.getvalue()


def read(tmp_path, pictures, *, site=SITE, heading="1 Organizational Chart", beside=()):
    """The plan for a starting report with these pictures, and each picture's page in document order."""
    document = Document()
    document.add_heading(site.title, 0)
    document.add_paragraph("Monthly Report October 2026")
    document.add_heading(heading, 1)
    for number, raw in enumerate(pictures):
        if number < len(beside) and beside[number]:
            document.add_paragraph(beside[number])
        document.add_picture(BytesIO(raw), width=Inches(6))
        document.add_page_break()
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("October 2026 pump repair completed.")
    path = tmp_path / "hand-made.docx"
    document.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, PROFILE, PERIOD, (SITE, OTHER))
    plans = automatic_section_plans(inspection, analysis, source_path=path, profile=PROFILE, period=PERIOD)
    images = [item for item in inspection.items if item.kind == "image"]
    pages = [next((plan["destinations"][item.id] for plan in plans.values() if item.id in plan["selected"]), None)
             for item in images]
    return path, inspection, plans, pages


@pytest.fixture
def printed(monkeypatch):
    """What each picture's top strip, or the whole of it, would read as."""
    words, asked = {}, []

    def stub(raw, *, whole=False):
        asked.append(whole)
        top, everything = words.get(raw, ("", ""))
        return everything if whole else top

    monkeypatch.setattr(reader, "_words", stub)
    reader._read_pages.cache_clear()
    yield words, asked
    reader._read_pages.cache_clear()


@pytest.mark.skipif(not (shutil.which("tesseract") and BOLD.exists()), reason="Local OCR or its test font is unavailable")
def test_hand_made_pictures_go_to_the_pages_their_own_titles_name(tmp_path):
    team = [(90 + 460 * (n % 3), 380 + 90 * (n // 3), 22, text) for n, text in enumerate(TEAM.splitlines())]
    steps = [(90, 250 + 90 * n, 24, text) for n, text in enumerate(("Client reports an outage", "Call the plant operator"))]
    people = [(x, 120 + 70 * n, 22, text) for n in range(4) for x, text in (
        (60, "Synthetic North"), (420, "Plant Technician"), (760, f"Synthetic Person {n}"), (1120, f"202-555-01{n}0"))]
    path, inspection, plans, pages = read(tmp_path, (
        drawn([(60, 40, 40, "ORGANIZATIONAL CHART"), *team]),
        drawn([(50, 30, 38, WORKFLOW_1), *steps]),
        drawn([(50, 30, 38, WORKFLOW_2), *steps]),
        drawn([(60, 30, 28, "FACILITY"), (420, 30, 28, "ROLE"), (760, 30, 28, "NAME"), (1120, 30, 28, "PHONE"), *people])))
    plan = plans["organization"]
    assert pages == [CHART, DAY, NIGHT, CONTACTS]
    assert plan["questions"] == () and not plan.get("ambiguous_workflow_pictures")
    # A suggestion never publishes a contract's default, and every picture still gets a person's look.
    assert not plan.get("automatic_workflow_pictures")
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=PROFILE, period=PERIOD)
    blocks = {block.key: block for block in imported_draft(PROFILE, PERIOD, "Synthetic Editor", mapped).blocks}
    # Each goes to its page. From last month's report for the same sites it
    # needs no look (owner decision, 1 Jan 2027); from another month it does.
    from app.monthly_report_start_import import _last_months_report
    assert all(len(blocks[page].asset_hashes) == 1 and bool(pending_asset_indexes(blocks[page]))
               != _last_months_report(inspection, PERIOD) for page in pages)


def test_the_picture_cards_open_with_the_suggested_pages(tmp_path, printed):
    from streamlit.testing.v1 import AppTest

    from app.monthly_report_sections import section_reviews
    words, _ = printed
    day, night, unknown = plain("blue"), plain("red"), plain("gray")
    words.update({day: (WORKFLOW_1, ""), night: (WORKFLOW_2, "")})
    path, inspection, plans, pages = read(tmp_path, (day, night, unknown))
    assert pages == [DAY, NIGHT, None]
    card = AppTest.from_string("""
import streamlit as st
from app.monthly_report_model import ReportPeriod
from app.monthly_report_section_ui import _section_card
from app.monthly_report_ui import _field
state = st.session_state
_section_card(state["section"], state["path"], state["inspection"], ReportPeriod(2026, 11), "printed", _field, state["plans"], True)
""", default_timeout=30)
    section = next(section for section in section_reviews(inspection) if section.key == "organization")
    for key, value in {"section": section, "path": path, "inspection": inspection, "plans": plans}.items():
        card.session_state[key] = value
    card.run()
    assert not card.exception
    roles = [radio for radio in card.radio if radio.label == "Use this picture"]
    assert [radio.value for radio in roles[:2]] == [DAY, NIGHT]
    assert ["Not reviewed yet" in radio.options for radio in roles] == [False, False, True]


def test_two_pictures_with_one_title_and_a_title_with_both_hours_stay_a_choice(tmp_path, printed):
    words, _ = printed
    first, second, both, chart = (plain(shade) for shade in ("blue", "navy", "purple", "green"))
    words.update({first: (WORKFLOW_1, ""), second: (WORKFLOW_1, ""),
                  both: ("Outage Procedure: Business Hours and After Hours", ""), chart: ("Organizational Chart", "")})
    *_, plans, pages = read(tmp_path, (first, second, both, chart))
    assert pages == [None, None, None, CHART]
    assert len(plans["organization"]["ambiguous_workflow_pictures"]) == 3
    assert plans["organization"]["questions"] == (ASKS,)


@pytest.mark.parametrize(("beside", "inside", "page"), (
    ("After-Hours Outage Procedure", WORKFLOW_1, NIGHT),        # Word text that says which one it is decides.
    ("Facility Contact Matrix", WORKFLOW_1, CONTACTS),
    ("Outage Procedure", WORKFLOW_2, NIGHT),                    # It names no hours; the picture does.
    ("Outage Procedure", "", DAY),
    ("Outage Procedure", "ORGANIZATIONAL CHART", DAY),
    ("Business Hours and After-Hours Outage Procedures", WORKFLOW_2, NIGHT),
    ("Business Hours and After-Hours Outage Procedures", "ORGANIZATIONAL CHART", None),
    ("Business Hours and After-Hours Outage Procedures", "", None),
))
def test_words_inside_a_picture_settle_only_what_the_word_text_leaves_open(tmp_path, printed, beside, inside, page):
    words, _ = printed
    picture = plain("blue")
    words[picture] = (inside, "")
    assert read(tmp_path, (picture,), beside=(beside,))[-1] == [page]


def test_a_chart_without_a_title_is_known_by_its_job_titles(tmp_path, printed):
    words, asked = printed
    chart, day, photo = plain("green"), plain("blue"), plain("gray")
    opening = "\n".join(TEAM.splitlines()[:2])
    words.update({chart: (opening, TEAM), day: (WORKFLOW_1, "")})
    assert read(tmp_path, (chart, day, photo))[-1] == [CHART, DAY, None]
    assert asked.count(True) == 2  # Only the pictures whose opening said nothing are read whole.
    # Steps, phone numbers and a second chart like it are no proof.
    for other in (TEAM + "\nCall the operator\nIf the repair fails", TEAM + "\n202-555-0100", TEAM):
        reader._read_pages.cache_clear()
        words[photo] = (opening, other) if other == TEAM else ("", "")
        words[chart] = (opening, other)
        assert read(tmp_path, (chart, day, photo))[-1] == [None, DAY, None]


def test_elsewhere_in_the_report_only_a_procedure_is_recognized(tmp_path, printed):
    words, asked = printed
    photo, night, people = plain("gray"), plain("red"), plain("orange")
    words.update({night: (WORKFLOW_2, ""), people: ("FACILITY ROLE NAME PHONE EMAIL", TEAM)})
    *_, pages = read(tmp_path, (photo, night, people), heading="Appendix C")
    assert pages == [None, NIGHT, None]
    assert not any(asked)  # No whole picture is read for a chart there.


def test_pictures_of_another_site_are_not_read(tmp_path, printed):
    words, asked = printed
    day = plain("blue")
    words[day] = (WORKFLOW_1, "")
    assert read(tmp_path, (day,), site=OTHER)[-1] == [None]
    assert asked == []


@pytest.mark.parametrize(("opening", "page"), (
    ("ORGANIZATIONAL CHART\nAccount Director", CHART),
    ("Synthetic North Hospital\nFacility Contact Matrix", CONTACTS),
    ("Outage Procedure\nAfter Hours", NIGHT),
    ("OUTAGE PROCEDURE\nClient reports an outage", None),          # Its hours may stand further down.
    ("ORGANIZATIONAL CHART\nFacility Contact Matrix", ""),
    ("WORKFLOW 1 | Outages During Non-Business Hours", ""),        # Its number and its hours disagree.
    ("WORKFLOW 3 | Outages During Non-Business Hours", NIGHT),
    ("Site Address Phone", None),
    ("", None),
))
def test_what_the_first_printed_lines_name(opening, page):
    assert reader.printed_page(opening) == page
