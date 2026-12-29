"""Each organization picture goes to the page its own title names (#1637). Synthetic only."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO

import pytest
from docx import Document
from docx.shared import Inches
from PIL import Image, ImageColor, ImageDraw, ImageFont

from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_docx import _build_docx
from app.monthly_report_import import imported_draft, inspect_docx
from app.monthly_report_library import draft_from_dict
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock, default_sections,
)
from app.monthly_report_picture_titles import PICTURE_LABELS, named_hours, title_pages
from app.monthly_report_sections import section_reviews
from app.monthly_report_start_import import (
    analyze_starting_report, automatic_section_plans, build_starting_import,
)

CHART, DAY, NIGHT, CONTACTS = PAGES = (
    "org_chart", "business_hours_workflow", "after_hours_workflow", "contact_matrix")
COLOURS = {CHART: "green", DAY: "blue", NIGHT: "red", CONTACTS: "orange"}
TITLES = {CHART: "Organization chart", DAY: "Business Hours Outage Procedure",
          NIGHT: "After-Hours Outage Procedure", CONTACTS: "Facility Contact Matrix"}
TIMES = {DAY: "7:00 AM to 4:00 PM", NIGHT: "4:00 PM to 7:00 AM"}  # Drawn inside the two procedures.
WORKFLOWS = {DAY: "WORKFLOW 1: Repairs and Outages Business Hours",
             NIGHT: "WORKFLOW 2: Outages Non-Business Hours"}
NOTE = "Reporting lines were confirmed with the site manager."
SITE = Facility("north", "Synthetic North Hospital")
PROFILE = ReportProfile("Synthetic Contract Alpha", "north", SITE.title, (SITE,))
PERIOD = ReportPeriod(2026, 9)
ASKS_PROCEDURE = "Choose which outage procedure this picture shows, or leave it out."
ASKS_PURPOSE = "Choose each organization picture's purpose, or leave it out."


def picture(page):
    image = Image.new("RGB", (1280, 720), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((100, 100, 1100, 600), fill=COLOURS[page])
    draw.text((100, 30), TIMES.get(page, ""), fill="black", font=ImageFont.load_default(size=40))
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def shown(raw):
    """Which synthetic picture these bytes are."""
    image = Image.open(BytesIO(raw)).convert("RGB")
    pixel = image.getpixel((image.width // 2, image.height // 2))
    return next(page for page, colour in COLOURS.items() if ImageColor.getrgb(colour) == pixel)


def add_picture(document, page, how, title):
    """One picture with its title above, below or beside it, or with none."""
    if how == "beside":
        document.add_paragraph(title).add_run().add_picture(BytesIO(picture(page)), width=Inches(6))
        return
    if how == "above":
        document.add_paragraph(title)
    document.add_picture(BytesIO(picture(page)), width=Inches(6))
    if how == "below":
        document.add_paragraph(title)


def add_contacts(document, title="Facility Contact Matrix"):
    document.add_paragraph(title)
    table = document.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, (("Facility", "Role", "Name"), (SITE.title, "Site lead", "Synthetic Contact"))):
        for cell, value in zip(row.cells, values):
            cell.text = value


def source(tmp_path, fill, heading="1 Organizational Chart"):
    """A September report whose organization section is written by fill(document)."""
    document = Document()
    document.add_heading(SITE.title, 0)
    document.add_paragraph("Monthly Report September 2026")
    document.add_heading(heading, 1)
    fill(document)
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic activity.")
    path = tmp_path / "source.docx"
    document.save(path)
    return path


def titled(pages, how, titles=TITLES):
    def fill(document):
        for page in pages:
            add_picture(document, page, how, titles[page])
    return fill


def planned(path, profile=PROFILE, period=PERIOD):
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, period, ())
    return inspection, automatic_section_plans(
        inspection, analysis, source_path=path, profile=profile, period=period)


def imported(path, profile=PROFILE, period=PERIOD):
    """{page: (pictures, captions, text)} after an upload that needs no questions."""
    inspection, plans = planned(path, profile, period)
    assert not [question for plan in plans.values() for question in plan["questions"]]
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=period)
    assets = dict(mapped.assets)
    return {block.key: ([shown(assets[ref]) for ref in block.asset_hashes],
                        [caption for caption in block.asset_captions if caption], block.text)
            for block in mapped.blocks if block.key in PAGES}


@pytest.mark.parametrize("how", ["above", "below", "beside"])
@pytest.mark.parametrize("pages", [PAGES, (DAY, NIGHT, CONTACTS), (NIGHT, DAY), (CONTACTS, CHART), (CHART,)])
def test_each_picture_takes_the_page_and_caption_its_title_gives_it(tmp_path, pages, how):
    path = source(tmp_path, titled(pages, how))
    before = path.read_bytes()
    assert imported(path) == {page: ([page], [TITLES[page]], "") for page in pages}
    assert path.read_bytes() == before


@pytest.mark.parametrize("how", ["above", "below", "beside"])
def test_non_business_hours_is_the_after_hours_procedure(tmp_path, how):
    pages = imported(source(tmp_path, titled((DAY, NIGHT), how, WORKFLOWS)))
    assert pages == {page: ([page], [WORKFLOWS[page]], "") for page in (DAY, NIGHT)}


@pytest.mark.parametrize("text,hours", [
    ("Business Hours", (True, False)), ("Daytime outage plan", (True, False)),
    ("Outage procedure - regular working hours", (True, False)),
    ("After-Hours", (False, True)), ("Non-Business Hours", (False, True)), ("AfterHours", (False, True)),
    ("Outside of normal business hours", (False, True)), ("Off hours outage plan", (False, True)),
    ("Night and weekend outage procedure", (False, True)),
    ("Business and non-business hours", (True, True)), ("Business hours and after-hours outage plan", (True, True)),
    ("Office hours are 8 to 5", (False, False)), ("Overnight lamp replacement", (False, False)),
])
def test_hours_are_read_from_the_whole_wording(text, hours):
    assert named_hours(text) == hours


@pytest.mark.parametrize("title,pages", [
    ("Organizational Chart", (CHART,)), ("Synthetic North Hospital Organization Chart", (CHART,)),
    ("Reporting structure", (CHART,)), ("Facility contacts", (CONTACTS,)), ("Telephone directory", (CONTACTS,)),
    ("Outage (Shut-Down) Plan", (DAY,)), ("Critical Events Protocol", (NIGHT,)),
    ("WORKFLOW 2: Outages Non-Business Hours", (NIGHT,)), ("After Hours", (NIGHT,)),
    ("Outage plan and critical events protocol", (DAY, NIGHT)), ("Organization chart and contact list", (CHART, CONTACTS)),
])
def test_a_short_title_names_its_page(title, pages):
    assert title_pages(title) == pages


@pytest.mark.parametrize("line", [
    "The organization chart was updated in September.", "See the contact list below", "Former organization chart",
    "Insert the after-hours outage procedure here", "After-hours repair of pump 3", "Contacts cleaned on breaker 4",
    "Outage plan approved for $4,500", "Organizational chart and outage procedures", "Outage procedures; call first", "",
])
def test_a_sentence_or_instruction_names_no_page(line):
    assert title_pages(line) == ()


def untitled(document):
    for page in PAGES:
        add_picture(document, page, "none", "")


def shared_title(document):
    paragraph = document.add_paragraph("Business Hours Outage Procedure")
    for page in (DAY, NIGHT):
        paragraph.add_run().add_picture(BytesIO(picture(page)), width=Inches(3))


def two_titles(document):
    add_picture(document, DAY, "above", TITLES[DAY])
    document.add_paragraph(TITLES[NIGHT])


def both_hours(document):
    add_picture(document, DAY, "above", "Business and Non-Business Hours Outage Procedure")


def chart_and_contacts(document):
    add_picture(document, CHART, "above", "Organization chart and contact list")


def under_the_section_title(document):
    """The heading above says chart, the line below says procedure."""
    add_picture(document, NIGHT, "below", TITLES[NIGHT])


@pytest.mark.parametrize("fill,question", [
    (untitled, ASKS_PURPOSE), (shared_title, ASKS_PROCEDURE), (two_titles, ASKS_PROCEDURE),
    (both_hours, ASKS_PROCEDURE), (chart_and_contacts, ASKS_PURPOSE), (under_the_section_title, ASKS_PURPOSE),
])
def test_pictures_their_words_do_not_settle_are_asked_about(tmp_path, fill, question):
    inspection, plans = planned(source(tmp_path, fill))
    plan = plans["organization"]
    assert question in plan["questions"] and not plan["approved"]
    pictures = {item.id for item in inspection.items if item.kind == "image"}
    assert not pictures.intersection(plan["destinations"])


def test_an_untitled_chart_is_asked_about_without_moving_the_titled_pages(tmp_path):
    def fill(document):
        add_picture(document, CHART, "none", "")
        titled((DAY, NIGHT, CONTACTS), "above")(document)
    inspection, plans = planned(source(tmp_path, fill))
    pictures = [item for item in inspection.items if item.kind == "image"]
    plan = plans["organization"]
    assert plan["questions"] == (ASKS_PURPOSE,)
    assert [plan["destinations"].get(item.id) for item in pictures] == [None, DAY, NIGHT, CONTACTS]


@pytest.mark.parametrize("first", [True, False])
def test_a_note_beside_titled_pictures_stays_a_note(tmp_path, first):
    def fill(document):
        if first:
            document.add_paragraph(NOTE)
        titled((DAY, NIGHT), "above")(document)
        if not first:
            document.add_paragraph(NOTE)
    pages = imported(source(tmp_path, fill))
    assert pages == {CHART: ([], [], NOTE), DAY: ([DAY], [TITLES[DAY]], ""), NIGHT: ([NIGHT], [TITLES[NIGHT]], "")}


@pytest.mark.parametrize("pages", [(CHART,), (DAY, NIGHT)])
def test_a_contact_table_keeps_its_own_title(tmp_path, pages):
    def fill(document):
        titled(pages, "above")(document)
        add_contacts(document)
    read = imported(source(tmp_path, fill))
    assert read.pop(CONTACTS) == ([], [], TITLES[CONTACTS])
    assert read == {page: ([page], [TITLES[page]], "") for page in pages}


def test_a_contact_page_used_as_the_chart_keeps_its_own_title_once(tmp_path):
    from app.monthly_report_private_build import private_chart_assignment
    path = source(tmp_path, titled((CONTACTS,), "above"))
    inspection, plans = planned(path)
    contacts = next(item for item in inspection.items if item.kind == "image")
    moved = private_chart_assignment(section_reviews(inspection), tuple(plans.values()), inspection,
                                     (inspection.sha256, contacts.id))
    mapped, _ = build_starting_import(path, inspection, moved, profile=PROFILE, period=PERIOD)
    blocks = {block.key: block for block in mapped.blocks}
    assert blocks[CHART].asset_captions == (TITLES[CONTACTS],) and not blocks[CHART].text
    assert CONTACTS not in blocks


@pytest.mark.parametrize("heading,line,kept", [
    ("5 Maintenance Schedule / In-House Maintenance", "After-hours repair of pump 3", "vendor_reports"),
    ("8 Equipment Performance Issues", "Chiller outage during business hours", "equipment_issues_evidence"),
    ("2 Monthly Activity Summary", "Non-business hours lamp replacement", "improvements"),
])
def test_work_photos_elsewhere_are_not_taken_for_procedures(tmp_path, heading, line, kept):
    document = Document()
    document.add_heading(SITE.title, 0)
    document.add_paragraph("Monthly Report September 2026")
    document.add_heading("1 Organizational Chart", 1)
    add_picture(document, CHART, "beside", TITLES[CHART])
    document.add_heading(heading, 1)
    add_picture(document, DAY, "beside", line)
    path = tmp_path / "photos.docx"
    document.save(path)
    inspection, plans = planned(path)
    chart, photo = (item for item in inspection.items if item.kind == "image")
    assert (chart.suggested_slot, photo.suggested_slot) == (CHART, kept)
    assert DAY not in plans["organization"]["destinations"].values()
    assert NIGHT not in plans["organization"]["destinations"].values()


def own_report(captions):
    """The tool's built-in Word report with all four organization pictures."""
    assets, blocks = {}, []
    for page in PAGES:
        ref = sha256(picture(page)).hexdigest() + ".png"
        assets[ref] = picture(page)
        blocks.append(approve_all_assets(ResolvedBlock(
            page, "This month", asset_hashes=(ref,), asset_captions=((captions[page],) if captions else ()),
            asset_provenance=((ref, ()),))))
    blocks += [ResolvedBlock(key, "This month", text="Synthetic review is complete.")
               for key in ("activity_summary", "training_summary", "equipment_issues")]
    profile = replace(PROFILE, template="enfra_builtin:standard")
    draft = ReportDraft(profile, PERIOD, "Synthetic Editor", default_sections(), tuple(blocks))
    draft = replace(draft, sections=tuple(replace(section, included=True) for section in draft.sections))
    return _build_docx(draft_from_dict(asdict(draft)), asset_loader=assets.__getitem__)


@pytest.mark.parametrize("captions", [TITLES, None])
def test_the_tools_own_report_comes_back_with_every_picture_in_place(tmp_path, captions):
    path = tmp_path / "own.docx"
    path.write_bytes(own_report(captions))
    inspection, plans = planned(path, period=ReportPeriod(2026, 10))
    plan = plans["organization"]
    assert not plan["questions"]
    pictures = [item for item in inspection.items if item.kind == "image" and item.section == "organization"]
    assert [plan["destinations"][item.id] for item in pictures] == list(PAGES)
    assert [item.image_role for item in pictures] == list(PAGES)


def test_a_hidden_label_never_outranks_the_visible_title(tmp_path):
    def fill(document):
        add_picture(document, DAY, "above", TITLES[DAY])
        document.inline_shapes[-1]._inline.docPr.set("descr", PICTURE_LABELS[NIGHT])
    _, plans = planned(source(tmp_path, fill))
    assert plans["organization"]["questions"] == (ASKS_PROCEDURE,)


CARD = """
import streamlit as st
from app.monthly_report_model import ReportPeriod
from app.monthly_report_section_ui import _section_card
from app.monthly_report_ui import _field
_section_card(st.session_state["section"], st.session_state["path"], st.session_state["inspection"],
              ReportPeriod(2026, 9), "titles", _field, st.session_state["plans"], True)
"""


def card(path):
    from streamlit.testing.v1 import AppTest
    inspection, plans = planned(path)
    app = AppTest.from_string(CARD, default_timeout=60)
    organization = next(section for section in section_reviews(inspection) if section.key == "organization")
    for key, value in {"plans": plans, "section": organization, "path": path, "inspection": inspection}.items():
        app.session_state[key] = value
    app.run()
    assert not app.exception
    return app, inspection


def built(app, path, inspection):
    plans = app.session_state["plans"]
    assert plans["organization"]["approved"]
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=PROFILE, period=PERIOD)
    return {block.key: block for block in imported_draft(PROFILE, PERIOD, "Synthetic Editor", mapped).blocks}


def title_fields(app):
    return [field for field in app.text_input if field.label.startswith("Title printed with this")]


def test_titles_are_kept_corrected_and_dropped_with_their_pictures(tmp_path):
    def fill(document):
        titled((DAY, NIGHT), "above")(document)
        add_contacts(document)
    path = source(tmp_path, fill)
    app, inspection = card(path)

    def merged():
        """Titles mixed into the section's own text box, away from their pictures."""
        return [area.value for area in app.text_area if "Outage" in (area.value or "") or "Contact" in (area.value or "")]
    assert not merged() and not title_fields(app)
    blocks = built(app, path, inspection)
    assert [blocks[page].asset_captions for page in (DAY, NIGHT)] == [(TITLES[DAY],), (TITLES[NIGHT],)]

    app.radio[0].set_value("Edit text or change pictures").run()
    assert not app.exception and not merged()
    assert {field.label: field.value for field in title_fields(app)} == {
        "Title printed with this picture": TITLES[NIGHT], "Title printed with this table": TITLES[CONTACTS]}
    assert len(title_fields(app)) == 3
    for field in title_fields(app):
        field.set_value(field.value + " (Building A)")
    app.run()
    app.radio[0].set_value("Keep and review").run()  # A correction is not lost on the way back.
    blocks = built(app, path, inspection)
    assert [blocks[page].asset_captions for page in (DAY, NIGHT)] == [
        (TITLES[DAY] + " (Building A)",), (TITLES[NIGHT] + " (Building A)",)]
    assert blocks[CONTACTS].text == TITLES[CONTACTS] + " (Building A)"

    left_out = next(choice for choice in app.radio if choice.label == "Use this picture")
    left_out.set_value("").run()
    assert not app.exception
    blocks = built(app, path, inspection)
    assert DAY not in blocks and blocks[NIGHT].asset_hashes
    assert not any(TITLES[DAY] in block.text for block in blocks.values())


def test_a_price_typed_into_a_title_holds_the_section(tmp_path):
    app, _ = card(source(tmp_path, titled((DAY,), "above")))
    app.radio[0].set_value("Edit text or change pictures").run()
    title_fields(app)[0].set_value("Outage plan $4,500").run()
    assert not app.session_state["plans"]["organization"]["approved"]
    assert any("Remove the pricing from this picture's title" in message.value
               for message in (*app.caption, *app.warning, *app.error, *app.info, *app.markdown))
