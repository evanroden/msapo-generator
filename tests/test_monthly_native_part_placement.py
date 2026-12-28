"""Every reviewed part reaches a saved design's file once and in order (#1637).

A saved design is an earlier report. This month's report can hold parts that the
earlier one never had, and it can replace the picture which marked where a part
went. All designs, words and pictures here are synthetic.
"""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from PIL import Image
import pymupdf
import pytest

from app import pdf_converter
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_import import (
    ImportMapping, _is_native_divider_background, _text, inspect_docx, map_items, read_import_image,
)
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock, default_sections,
)
from app.monthly_report_native_layout import NativeLayoutError, build_native_docx
from app.monthly_report_native_placement import PartPlaces
from conftest import requires_libreoffice
from test_monthly_issue_evidence_emission import _setup as issue_pages
from test_monthly_report_native_art_lifecycle import save_sample
from test_monthly_report_native_art_review import setup as review_artwork
from test_monthly_report_native_note_preservation import NOTE as FOOTNOTE, scene as footnoted
from test_monthly_report_source_frame_logo_role import raster, source as artwork_design

SITE = Facility("north", "Synthetic North Hospital")
PROFILE = ReportProfile("Synthetic Contract", "north", SITE.title, (SITE,))
PERIOD = ReportPeriod(2026, 9)
TITLES = {
    "organization": "1 Organizational Chart", "activity": "2 Monthly Activity Summary",
    "scorecards": "3 Monthly Scorecards", "mbcx": "4 MBCx Reports",
    "maintenance": "5 Maintenance Schedule / In-House Maintenance", "water": "7 Water Treatment Reports",
    "issues": "8 Equipment Performance Issues", "capital": "9 Priority Capital Renewal List",
    "training": "11 Training Summary",
}
# The part whose picture is replaced, and another part of the section with words.
PICTURED = {
    "organization": ("org_chart", None), "activity": ("improvements", "activity_summary"),
    "water": ("water_reports", "water_monthly_update"), "training": ("training_summary", None),
    "issues": ("equipment_issues_evidence", "equipment_issues"),
}
LAYOUTS = (("beside",), ("words", "picture"), ("picture",), ("beside", "words"), ("words", "beside"))
ORGANIZATION = ("org_chart", "business_hours_workflow", "after_hours_workflow", "contact_matrix")
NOTE = "Synthetic reviewed note that must print."


def drawing(color, size=(900, 600)):
    output = BytesIO()
    Image.new("RGB", size, color).save(output, "PNG")
    return output.getvalue()


def add(document, line):
    """One line of an earlier report."""
    kind, _, value = line.partition(":")
    if kind == "words":
        document.add_paragraph(value or "Earlier month's words.")
    elif kind == "picture":
        document.add_picture(BytesIO(drawing(value or "green")), width=Inches(4))
    elif kind == "beside":
        document.add_paragraph("Earlier picture title ").add_run().add_picture(
            BytesIO(drawing(value or "green")), width=Inches(4))
    elif kind == "contacts":
        table = document.add_table(2, 3)
        for cell, text in zip(table.rows[0].cells, ("Name", "Role", "Phone")):
            cell.text = text
        for cell, text in zip(table.rows[1].cells, ("Synthetic Lead", "Manager", "202-555-0100")):
            cell.text = text
    elif kind == "break":
        document.add_section()
    elif kind == "page break":
        document.add_page_break()
    elif kind == "empty":
        document.add_paragraph()


def saved_design(tmp_path, section, lines, *, close=False):
    document = Document()
    document.add_heading(SITE.title, 0)
    document.add_paragraph("Monthly Report September 2026")
    for key, title in TITLES.items():
        document.add_heading(title, 1)
        for line in lines if key == section else ("words:Synthetic layout line.",):
            add(document, line)
        if close:
            document.add_section()
    path = tmp_path / "design.docx"
    document.save(path)
    return path


def pictured(key, raw, *, text="", caption=""):
    reference = sha256(raw).hexdigest() + ".png"
    return approve_all_assets(ResolvedBlock(
        key, "This month", text=text, asset_hashes=(reference,), asset_captions=(caption,) if caption else (),
        asset_provenance=((reference, ()),)))


def report(*blocks, **changes):
    sections = tuple(replace(section, blocks=tuple(replace(part, required=False) for part in section.blocks))
                     for section in default_sections())
    return ReportDraft(PROFILE, PERIOD, "Synthetic Editor", sections, blocks, **changes)


def written(draft, path, assets, *, names=None, loader=None, **options):
    """The finished body as marks: text, each picture by its exact bytes, "/" for a new page, "|" for a Word section."""
    document = Document(BytesIO(build_native_docx(draft, path, asset_loader=loader or assets.__getitem__, **options)))
    names = names or {sha256(raw).hexdigest(): name for name, raw in assets.items()}
    marks = []
    for element in document.element.body:
        if (any(flag.get(qn("w:val")) != "0" for flag in element.iter(qn("w:pageBreakBefore")))
                or any(br.get(qn("w:type")) == "page" for br in element.iter(qn("w:br")))):
            marks.append("/")
        text = "".join(node.text or "" for node in element.iter(qn("w:t"))).strip()
        if text:
            marks.append(text)
        for blip in element.iter(qn("a:blip")):
            blob = document.part.rels[blip.get(qn("r:embed"))].target_part.blob
            marks.append(names.get(sha256(blob).hexdigest(), "earlier picture"))
        if element.tag == qn("w:tbl"):
            marks.append("table")
        if element.tag == qn("w:sectPr") or element.find(".//" + qn("w:sectPr")) is not None:
            marks.append("|")
    return marks


@pytest.mark.parametrize("layout", LAYOUTS, ids=" then ".join)
@pytest.mark.parametrize("section", PICTURED)
def test_words_are_not_lost_when_the_picture_beside_them_is_replaced(tmp_path, section, layout):
    path = saved_design(tmp_path, section, layout)
    key, other = PICTURED[section]
    raw = drawing("blue")
    assets = {sha256(raw).hexdigest() + ".png": raw}
    choices = [(pictured(key, raw, text=NOTE, caption="Synthetic caption"),)]
    if other is not None:
        words = ResolvedBlock(other, "This month", text=NOTE)
        choices += [(pictured(key, raw, caption="Synthetic caption"), words),
                    (words, pictured(key, raw, caption="Synthetic caption"))]
    for blocks in choices:
        marks = written(report(*blocks), path, assets)
        assert marks.count(NOTE) == marks.count("Synthetic caption") == 1
        assert marks.index(NOTE) < marks.index("Synthetic caption") or section == "issues" and other is None


@pytest.mark.parametrize("layout", (("beside",), ("words", "beside"), ("beside", "words")), ids=" then ".join)
@pytest.mark.parametrize("picture", ("kept", "replaced", "left out"))
@pytest.mark.parametrize("section", ("activity", "water", "issues"))
def test_words_kept_from_the_design_outlive_the_picture_beside_them(tmp_path, section, picture, layout):
    path = saved_design(tmp_path, section, layout)
    key, other = PICTURED[section]
    original = inspect_docx(path)
    lines = [item for item in original.items if item.section == section and item.text.startswith("Earlier")]
    chosen = [ImportMapping(item.id, other) for item in lines]
    if picture == "kept":
        chosen += [ImportMapping(item.id, key) for item in original.items
                   if item.section == section and item.kind == "image"]
    blocks = [approve_all_assets(block) for block in map_items(path, original, tuple(chosen)).blocks]
    pictures = {"kept": drawing("green"), "new": drawing("blue")}
    if picture == "replaced":
        blocks.append(pictured(key, pictures["new"]))
    marks = written(report(*blocks), path, {}, names={sha256(raw).hexdigest(): name for name, raw in pictures.items()},
                    loader=lambda reference: pictures["new"])
    words = [item.text for item in lines]
    assert [mark for mark in marks if mark in words] == words
    assert [mark for mark in marks if mark in (*pictures, "earlier picture")] == {
        "kept": ["kept"], "replaced": ["new"], "left out": []}[picture]


@pytest.mark.parametrize("stored", ("in order", "added last"))
@pytest.mark.parametrize("beside", (False, True), ids=("plain pictures", "titled pictures"))
@pytest.mark.parametrize("held", (
    (), ("org_chart",), ("contact_matrix",), ("contacts",), ("business_hours_workflow", "after_hours_workflow"),
    ("org_chart", "contacts"), ("business_hours_workflow", "after_hours_workflow", "contacts"),
), ids=lambda held: " + ".join(held) or "none")
def test_added_organization_pages_print_once_in_the_approved_order(tmp_path, held, beside, stored):
    colors = dict(zip(ORGANIZATION, ("darkgreen", "navy", "maroon", "orange")))
    lines = ["contacts" if part == "contacts" else f"{'beside' if beside else 'picture'}:{colors[part]}"
             for part in held] or ["words"]
    path = saved_design(tmp_path, "organization", lines)
    original, digest = inspect_docx(path), sha256(path.read_bytes()).hexdigest()
    pictures = [item for item in original.items if item.kind == "image"]
    blocks, assets, names = {}, {}, {}
    # Parts this design holds keep their exact original picture or table.
    for part, item in zip((part for part in held if part != "contacts"), pictures):
        image = read_import_image(path, item, line_art=True)
        reference = sha256(image.data).hexdigest() + "." + image.extension
        source = f"docx:{digest}:{item.id}"
        assets[reference] = image.data
        for raw in (drawing(colors[part]), image.data):  # As the design holds it, or as the import saved it.
            names[sha256(raw).hexdigest()] = part
        blocks[part] = approve_all_assets(ResolvedBlock(
            part, "Last month", asset_hashes=(reference,), references=(source,), asset_provenance=((reference, (source,)),)))
    if "contacts" in held:
        item = next(item for item in original.items if item.kind == "table")
        source = f"docx:{digest}:{item.id}"
        blocks["contact_matrix"] = ResolvedBlock("contact_matrix", "Last month", references=(source,), extra_tables=(
            ReportTable(("Name", "Role", "Phone"), (("Synthetic Lead", "Manager", "202-555-0100"),), source),))
    for part in ORGANIZATION:
        if part not in blocks:
            raw = drawing(colors[part], (1000, 700))
            blocks[part] = pictured(part, raw)
            assets[blocks[part].asset_hashes[0]], names[sha256(raw).hexdigest()] = raw, part
    order = ORGANIZATION if stored == "in order" else tuple(blocks)
    marks = written(report(*(blocks[part] for part in order)), path, assets, names=names)
    marks = marks[:marks.index(TITLES["activity"])]
    printed = ["contact_matrix" if mark == "table" else mark for mark in marks if mark in (*ORGANIZATION, "table")]
    assert printed == list(ORGANIZATION)
    assert "earlier picture" not in marks


@pytest.mark.parametrize("close", (False, True), ids=("shared pages", "own pages"))
@pytest.mark.parametrize("layout", (
    (), ("words",), ("picture",), ("words", "picture"), ("beside",), ("words", "picture", "words"),
), ids=lambda layout: " then ".join(layout) or "heading only")
def test_issue_pages_follow_everything_else_in_their_section(monkeypatch, tmp_path, layout, close):
    draft, _ = issue_pages(monkeypatch, tmp_path)
    path = saved_design(tmp_path, "issues", layout, close=close)
    raw = drawing("blue")
    block = pictured("equipment_issues_evidence", raw)
    assets = {block.asset_hashes[0]: raw}
    words = ResolvedBlock("equipment_issues", "This month", text=NOTE)
    others = tuple(item for item in draft.blocks if item.key not in ("equipment_issues", "equipment_issues_evidence"))
    for blocks, first in (((words,), [NOTE]), ((words, block), [NOTE, *assets]), ((), [])):
        marks = written(replace(draft, blocks=(*others, *blocks)), path, assets)
        marks = marks[marks.index(TITLES["issues"]) + 1:marks.index(TITLES["training"])]
        marks = [mark for mark in marks if mark not in ("|", "/")]
        pump, valve = (marks.index("Evidence for issue: Synthetic " + name) for name in ("pump incident", "valve incident"))
        assert marks[:pump] == [*first, "Ongoing — Synthetic pump incident", "Synthetic survey.",
                                "Ongoing — Synthetic valve incident", "Synthetic inspection."]
        # Three pages for each issue; "earlier picture" here is any picture but the new one.
        assert marks[pump:valve].count("earlier picture") == marks[valve:].count("earlier picture") == 3


FIRST_LINE = ("a setting of the first line", "a break in the first line")  # Neither is part of the divider.


def divider(document, title, close):
    """A full-page section divider in the shape and colours the importer recognizes."""
    paragraph = document.add_paragraph(title)
    picture = paragraph.add_run().add_picture(BytesIO(drawing("slategray", (800, 950))),
                                              width=Pt(692.1), height=Pt(624.45))._inline
    picture.tag = qn("wp:anchor")
    for name, value in {"simplePos": "0", "relativeHeight": "2", "behindDoc": "1", "locked": "0",
                        "layoutInCell": "1", "allowOverlap": "1"}.items():
        picture.set(name, value)
    start = OxmlElement("wp:simplePos")
    start.set("x", "0")
    start.set("y", "0")
    picture.insert(0, start)
    for index, name in enumerate(("wp:positionH", "wp:positionV"), 1):
        position, offset = OxmlElement(name), OxmlElement("wp:posOffset")
        position.set("relativeFrom", "page")
        offset.text = "0"
        position.append(offset)
        picture.insert(index, position)
    picture.find(qn("wp:extent")).addnext(OxmlElement("wp:wrapNone"))
    for color in ("D6EF4B", "547E7E"):
        line, fill, node = OxmlElement("a:ln"), OxmlElement("a:solidFill"), OxmlElement("a:srgbClr")
        node.set("val", color)
        fill.append(node)
        line.append(fill)
        picture.find(".//" + qn("pic:spPr")).append(line)
    assert _is_native_divider_background(paragraph._p, _text(paragraph._p))
    if close in FIRST_LINE:
        return
    if close == "page break":
        document.add_page_break()
        return
    document.add_section()
    if close == "its own section break":
        holder = document.paragraphs[-1]._p
        paragraph._p.get_or_add_pPr().append(holder.find(".//" + qn("w:sectPr")))
        holder.getparent().remove(holder)


DIVIDERS = {"activity": "MONTHLY ACTIVITY SUMMARY", "water": "WATER TREATMENT REPORTS",
            "issues": "EQUIPMENT PERFORMANCE ISSUES", "training": "TRAINING SUMMARY"}


def divided_design(tmp_path, empty, close):
    """Divider pages between ordinary ones; ``empty`` holds only its divider."""
    document = Document()
    document.sections[0].footer.paragraphs[0].text = "ENFRA | enfrasolutions.com"
    document.add_paragraph(SITE.title)
    document.add_paragraph("Monthly Report September 2026")
    document.add_section()
    for key, title in DIVIDERS.items():
        divider(document, title, close)
        if key != empty:
            document.add_paragraph(f"Earlier month's words for {key}.")
            if key != "training" and close == "page break":
                document.add_page_break()
            elif key != "training":
                document.add_section()
    path = tmp_path / "divided.docx"
    document.save(path)
    return path


@pytest.mark.parametrize("close", ("its own section break", "a section break after it", "page break"))
@pytest.mark.parametrize("empty", ("water", "training"))
def test_a_section_with_only_a_divider_gets_its_own_page_after_it(tmp_path, empty, close):
    path = divided_design(tmp_path, empty, close)
    ready = {"activity_summary": "Synthetic activity.", "water_monthly_update": "Synthetic water.",
             "equipment_issues": "Synthetic issue.", "training_summary": "Synthetic training."}
    blocks = [ResolvedBlock(key, "This month", text=text) for key, text in ready.items()]
    raw, assets = drawing("blue"), {}
    if empty == "water":
        blocks.append(pictured("water_reports", raw))
        assets[blocks[-1].asset_hashes[0]] = raw
    turn = "/" if close == "page break" else "|"
    pages = {key: [title, "earlier picture", turn, text, *(assets if key == empty else ()), turn]
             for (key, title), text in zip(DIVIDERS.items(), ready.values())}
    pages["training"][-1] = "|"  # The end of the document.

    def printed(**options):
        omitted = options.pop("omitted_sections", ())
        marks = written(report(*blocks, omitted_sections=omitted), path, assets, **options)
        return marks[marks.index(next(title for key, title in DIVIDERS.items()
                                      if key not in omitted and options.get("section_key", key) == key)):]

    assert printed() == [mark for page in pages.values() for mark in page]
    # The new page looks like the design's other pages, not like its divider.
    document = Document(BytesIO(build_native_docx(report(*blocks), path, asset_loader=assets.__getitem__)))
    assert {section.footer.paragraphs[0].text for section in document.sections} == {"ENFRA | enfrasolutions.com"}
    # A preview of that section shows the same two pages.
    assert printed(section_key=empty)[:len(pages[empty]) - 1] == pages[empty][:-1]
    # Leaving out a neighbour, or the section itself, moves nothing else.
    for omitted in ("issues", empty):
        kept = [mark for key, page in pages.items() if key != omitted for mark in page][:-1]
        assert printed(omitted_sections=(omitted,))[:len(kept)] == kept


def paged_design(tmp_path, pages):
    """For each section: what starts the page after its divider, and the lines from there on."""
    document = Document()
    document.add_paragraph(SITE.title)
    document.add_paragraph("Monthly Report September 2026")
    document.add_section()
    for key, (start, *lines) in pages.items():
        if start == "a plain heading":
            document.add_heading(TITLES[key], 1)
        else:
            divider(document, DIVIDERS[key], start)
        first = len(document.paragraphs)
        for line in lines:
            add(document, line)
        if start == "a setting of the first line":
            document.paragraphs[first].paragraph_format.page_break_before = True
        elif start == "a break in the first line":
            opening = document.paragraphs[first]
            turn = opening.add_run()
            turn.add_break(WD_BREAK.PAGE)
            opening._p.insert(opening._p.index(opening.runs[0]._r), turn._r)
    path = tmp_path / "paged.docx"
    document.save(path)
    return path


def kept(path, key):
    """A part mapped from the design itself, which the report prints unchanged."""
    original = inspect_docx(path)
    item = next(item for item in original.items if item.suggested_slot == key)
    return approve_all_assets(map_items(path, original, (ImportMapping(item.id, key),)).blocks[0])


WATER = ResolvedBlock("water_monthly_update", "This month", text="First line.\nSecond line.")
TRAINING = ResolvedBlock("training_summary", "This month", text="Synthetic training.")


def after_water(draft, path, assets, **options):
    marks = written(draft, path, assets, **options)
    return marks[marks.index(DIVIDERS["water"]):]


@pytest.mark.parametrize("start", ("page break", *FIRST_LINE))
@pytest.mark.parametrize("first", ("words", "picture", "beside"))
def test_new_content_after_a_divider_starts_one_page_and_goes_on(tmp_path, first, start):
    raw = drawing("blue")
    picture = pictured("water_reports", raw)
    name = picture.asset_hashes[0]
    for close, turn in (("page break", "/"), ("a section break after it", "|")):
        path = paged_design(tmp_path, {"water": (start, first, "words:Synthetic layout line.", "page break"),
                                       "training": (close, "words:Earlier month's training.")})
        for blocks, lines in (((WATER, TRAINING), ()), ((picture, WATER, TRAINING), (name,)),
                              ((picture, WATER, kept(path, "training_summary")), (name,))):
            # Rewritten pages of its own let the design's Word section end before the next divider.
            ending = turn if blocks[-1] is TRAINING else "/"
            assert after_water(report(*blocks), path, {name: raw}) == [
                DIVIDERS["water"], "earlier picture", "/", "First line.", "Second line.", *lines, ending,
                DIVIDERS["training"], "earlier picture", turn, blocks[-1].text, "|"]


@pytest.mark.parametrize("start", FIRST_LINE)
def test_new_words_before_a_kept_page_get_their_own(tmp_path, start):
    path = paged_design(tmp_path, {"water": (start, "picture", "page break"),
                                   "training": ("page break", "words:Earlier month's training.")})
    picture, raw = kept(path, "water_reports"), drawing("green")
    marks = after_water(report(WATER, picture, TRAINING), path, {picture.asset_hashes[0]: raw},
                        names={sha256(raw).hexdigest(): "kept picture"})
    assert marks == [DIVIDERS["water"], "earlier picture", "/", "First line.", "Second line.", "/", "kept picture", "/",
                     DIVIDERS["training"], "earlier picture", "/", "Synthetic training.", "|"]


def test_an_empty_line_before_a_divider_gets_no_page(tmp_path):
    for lines in (("empty",), ("words", "break", "empty")):
        path = paged_design(tmp_path, {"water": ("its own section break", *lines),
                                       "training": ("a section break after it", "words:Earlier month's training.")})
        assert after_water(report(WATER, TRAINING), path, {}) == [
            DIVIDERS["water"], "earlier picture", "|", "First line.", "Second line.", "|",
            DIVIDERS["training"], "earlier picture", "|", "Synthetic training.", "|"]


def test_a_plain_heading_after_a_divider_page_keeps_its_content(tmp_path):
    path = paged_design(tmp_path, {"water": ("page break", "words", "page break"),
                                   "training": ("a plain heading", "words")})
    assert after_water(report(WATER, TRAINING), path, {}) == [
        DIVIDERS["water"], "earlier picture", "/", "First line.", "Second line.", "|",
        TITLES["training"], "Synthetic training.", "|"]


@requires_libreoffice
def test_pictures_that_fill_their_pages_leave_no_empty_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    path = paged_design(tmp_path, {
        "activity": ("page break", "words", "page break"),
        "water": ("a setting of the first line", "words", "break"),
        "issues": ("a break in the first line", "beside", "words", "page break"),
        "training": ("a section break after it", "words")})
    raw = drawing("blue", (900, 1600))
    keys = ("improvements", "water_reports", "equipment_issues_evidence", "training_summary")
    word = tmp_path / "report.docx"
    word.write_bytes(build_native_docx(report(*(pictured(key, raw) for key in keys)), path, asset_loader=lambda _: raw))
    with pymupdf.open(pdf_converter.convert_to_pdf(word)) as pdf:
        pages = [(" ".join(page.get_text().split()), len(page.get_image_info())) for page in pdf]
    assert pages[1:] == [page for title in DIVIDERS.values() for page in ((title, 1), ("", 1))]


@pytest.mark.parametrize("close", ("its own section break", "page break"))
def test_new_pages_after_a_divider_keep_a_verified_design_as_it_was(tmp_path, monkeypatch, close):
    """Reviewed header artwork is only accepted in exactly the design's own Word sections."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
    path = artwork_design(tmp_path, divergent=True)
    document = Document(path)
    document.sections[0].header.paragraphs[0].add_run().add_picture(BytesIO(raster("orange")), width=Inches(1))
    document.add_section()
    divider(document, DIVIDERS["water"], close)
    divider(document, DIVIDERS["training"], close)
    document.add_paragraph("Earlier month's training.")
    document.save(path)
    sample = review_artwork(path)
    draft, saved = save_sample(sample)
    raw = drawing("blue")
    picture = pictured("water_reports", raw)
    name = picture.asset_hashes[0]
    replaced = ("water_monthly_update", "water_reports", "training_summary")
    draft = replace(draft, blocks=(
        *(block for block in draft.blocks if block.key not in replaced), picture,
        ResolvedBlock("water_monthly_update", "This month", text="Synthetic water."),
        ResolvedBlock("training_summary", "This month", text="Synthetic training.")))
    turn = "/" if close == "page break" else "|"
    water = [DIVIDERS["water"], "earlier picture", "/", "Synthetic water.", name, turn]
    training = [DIVIDERS["training"], "earlier picture", turn, "Synthetic training."]
    for omitted, expected in (((), water + training), (("training",), water)):
        marks = written(replace(draft, omitted_sections=omitted), path, {name: raw}, source_view=sample[1],
                        loader=lambda reference: raw if reference == name else saved(reference))
        start = marks.index(DIVIDERS["water"])
        assert marks[start:start + len(expected)] == expected
        assert (DIVIDERS["training"] in marks) == (not omitted)


@pytest.mark.parametrize("kind", ("footnote", "endnote"))
@pytest.mark.parametrize("picture_first", (False, True))
@pytest.mark.parametrize("edited", (True, False), ids=("edited words", "kept words"))
def test_a_note_stays_with_the_words_beside_a_replaced_picture(tmp_path, kind, picture_first, edited):
    path, _ = footnoted(tmp_path, kind)
    document = Document(path)
    line = next(paragraph for paragraph in document.paragraphs if paragraph.text.startswith("Previous substantive"))
    line.add_run().add_picture(BytesIO(drawing("green")), width=Inches(3))
    document.save(path)
    original = inspect_docx(path)
    chosen = [item for item in original.items if item.note == kind + ":1"
              or not edited and item.text.startswith("Previous substantive")]
    words = map_items(path, original, tuple(ImportMapping(item.id, "activity_summary") for item in chosen)).blocks[0]
    if edited:
        words = replace(words, text="Current words.\n" + FOOTNOTE)
    raw = drawing("blue")
    blocks = [words, pictured("improvements", raw)]
    draft = report(*(reversed(blocks) if picture_first else blocks))
    result = Document(BytesIO(build_native_docx(draft, path, asset_loader=lambda _: raw)))
    marked = [paragraph.text for paragraph in result.paragraphs if paragraph._p.findall(".//" + qn(f"w:{kind}Reference"))]
    assert marked == words.text.splitlines()[:1]
    assert [relation.target_part.blob for blip in result.element.body.iter(qn("a:blip"))
            for relation in (result.part.rels[blip.get(qn("r:embed"))],)] == [raw]


def test_content_without_a_place_is_refused_not_dropped(tmp_path, monkeypatch):
    path = saved_design(tmp_path, "organization", ("picture",))
    raw = drawing("blue")
    block = pictured("org_chart", raw)
    draft = report(block, pictured("contact_matrix", drawing("orange")))
    assets = {asset: data for item, data in zip(draft.blocks, (raw, drawing("orange"))) for asset in item.asset_hashes}
    assert written(draft, path, assets).count(block.asset_hashes[0]) == 1
    detached = OxmlElement("w:body")
    detached.append(OxmlElement("w:p"))
    monkeypatch.setattr(PartPlaces, "at", lambda *_: detached[0])
    with pytest.raises(NativeLayoutError, match="Organizational Chart has no safe place in this saved design"):
        written(draft, path, assets)
