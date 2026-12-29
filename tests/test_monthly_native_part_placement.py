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

from app import monthly_report_sources as sources, pdf_converter
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_import import (
    ImportMapping, _is_native_divider_background, _text, inspect_docx, map_items, read_import_image,
)
from app.monthly_report_model import (
    Facility, ReportDraft, ReportFollowUp, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock, default_sections,
)
from app.monthly_report_native_layout import NativeLayoutError, build_native_docx
from app.monthly_report_native_placement import PartPlaces
from conftest import requires_libreoffice
from test_monthly_issue_evidence_emission import _reviewed as reviewed_source, _setup as issue_pages
from test_monthly_issue_page_gallery import synthetic_pdf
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
    elif kind == "break inside":
        document.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)
    elif kind == "empty":
        document.add_paragraph()
    elif kind == "bookmark":
        for tag in ("w:bookmarkStart", "w:bookmarkEnd"):
            mark = OxmlElement(tag)
            mark.set(qn("w:id"), "7")
            mark.set(qn("w:name"), "Synthetic")
            document.element.body[-1].addprevious(mark)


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


def word_pages(draft, path, loader=None, **options):
    """What each page prints by Word's own rules. LibreOffice hides some of the empty pages that Word shows."""
    pages, begun = [[]], False  # ``begun``: this page has a line, if only an empty one.
    body = Document(BytesIO(build_native_docx(draft, path, asset_loader=loader, **options))).element.body
    for node in body[:-1]:
        broken = False
        for child in node.iter():
            if (child.tag == qn("w:br") and child.get(qn("w:type")) == "page"
                    or child.tag == qn("w:pageBreakBefore") and child.get(qn("w:val")) != "0" and begun):
                pages.append([])
                begun, broken = False, child.tag == qn("w:br")
            elif child.tag == qn("a:blip") or child.tag == qn("w:t") and (child.text or "").strip():
                pages[-1].append("picture" if child.tag == qn("a:blip") else child.text.strip())
                begun = True
        begun = begun or not broken
        if node.find(".//" + qn("w:sectPr")) is not None:
            pages.append([])
            begun = False
    return pages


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
    choices = [((words,), [NOTE]), ((words, block), [NOTE, *assets]), ((), [])]
    original = inspect_docx(path)
    own = [item for item in original.items if item.section == "issues" and item.text.startswith("Earlier")]
    if own:
        same = map_items(path, original, tuple(ImportMapping(item.id, "equipment_issues") for item in own)).blocks[0]
        choices.append(((same,), [item.text for item in own]))
    for blocks, first in choices:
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
    add_pages(document, pages)
    path = tmp_path / "paged.docx"
    document.save(path)
    return path


def add_pages(document, pages):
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


def reviewed_design(tmp_path, monkeypatch, pages):
    """Reviewed header artwork is only accepted in exactly the design's own Word sections."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
    path = artwork_design(tmp_path, divergent=True)
    document = Document(path)
    document.sections[0].header.paragraphs[0].add_run().add_picture(BytesIO(raster("orange")), width=Inches(1))
    document.add_section()
    add_pages(document, pages)
    document.save(path)
    sample = review_artwork(path)
    draft, saved = save_sample(sample)
    return path, draft, saved, sample[1]


def reviewed_report(draft, *blocks, **changes):
    """This month's report in that design, with these parts."""
    keys = {block.key for block in blocks}
    owners = {part.key: section.key for section in draft.sections for part in section.blocks}
    sections = tuple(replace(section, included=section.included or section.key in {owners[key] for key in keys},
                             blocks=tuple(replace(part, required=False) for part in section.blocks))
                     for section in draft.sections)
    return replace(draft, sections=sections, blocks=(*(b for b in draft.blocks if b.key not in keys), *blocks), **changes)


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


@pytest.mark.parametrize("turn", (("page break", "bookmark"), ("break",), ("break inside",)), ids=" then ".join)
@pytest.mark.parametrize("old", ("words", "picture", "beside"))
def test_a_shorter_month_leaves_no_empty_page(tmp_path, old, turn):
    """What filled three pages in the earlier report is one line now."""
    activity = ResolvedBlock("activity_summary", "This month", text="Synthetic activity.")
    for start in ("page break", "a section break after it", *FIRST_LINE):
        for key, words in (("activity", activity), ("water", replace(WATER, text="Synthetic water."))):
            path = paged_design(tmp_path, {key: (start, *(old, *turn) * 3), "training": (start, "words")})
            assert word_pages(report(words, TRAINING), path)[1:] == [
                [DIVIDERS[key], "picture"], [words.text], [DIVIDERS["training"], "picture"], [TRAINING.text]]


@pytest.mark.parametrize("last", (False, True), ids=("in the middle", "at the end"))
@pytest.mark.parametrize("ending", (
    ("page break",), ("break inside",), ("empty", "page break"), ("page break", "empty"),
    ("break",), ("page break", "break"), ("break", "empty"), ("break", "page break"),
), ids=" then ".join)
@pytest.mark.parametrize("start", ("page break", "a section break after it", *FIRST_LINE))
def test_a_left_out_section_leaves_no_empty_page(tmp_path, start, ending, last):
    lines = (start, "beside", *ending)
    pages = {"activity": lines, "water": lines[:2]} if last else {
        "activity": lines, "water": lines, "training": (start, "words")}
    path = paged_design(tmp_path, pages)
    picture = kept(path, "improvements")
    words = ResolvedBlock("activity_summary", "This month", text="Synthetic activity.")
    raw = drawing("green")
    for blocks, page in (((words,), ["Synthetic activity."]), ((kept(path, "activity_summary"),), ["Earlier picture title"]),
                         ((kept(path, "activity_summary"), picture), ["Earlier picture title", "picture"])):
        found = word_pages(report(*blocks, TRAINING, omitted_sections=("water",)) if not last else
                           report(*blocks, omitted_sections=("water",)), path, lambda _: raw)
        assert found[1:] == [[DIVIDERS["activity"], "picture"], page,
                             *([] if last else [[DIVIDERS["training"], "picture"], ["Synthetic training."]])]


def test_a_title_keeps_its_page_when_the_section_before_it_is_left_out(tmp_path):
    path = paged_design(tmp_path, {"activity": ("a setting of the first line", "words"),
                                   "water": ("page break", "words", "page break"), "training": ("page break", "words")})
    document = Document(path)
    next(line for line in document.paragraphs if line.text == DIVIDERS["water"]).paragraph_format.page_break_before = True
    document.save(path)
    for activity in (ResolvedBlock("activity_summary", "This month", text="Synthetic activity."),
                     kept(path, "activity_summary")):
        assert word_pages(report(activity, TRAINING, omitted_sections=("water",)), path)[1:] == [
            [DIVIDERS["activity"], "picture"], [activity.text], [DIVIDERS["training"], "picture"], ["Synthetic training."]]


@pytest.mark.parametrize("close", ("its own section break", "page break"))
def test_new_pages_after_a_divider_keep_a_verified_design_as_it_was(tmp_path, monkeypatch, close):
    path, draft, saved, view = reviewed_design(tmp_path, monkeypatch, {"water": (close,), "training": (close, "words")})
    raw = drawing("blue")
    picture = pictured("water_reports", raw)
    name = picture.asset_hashes[0]
    draft = reviewed_report(draft, picture, replace(WATER, text="Synthetic water."), TRAINING)
    turn = "/" if close == "page break" else "|"
    water = [DIVIDERS["water"], "earlier picture", "/", "Synthetic water.", name, turn]
    training = [DIVIDERS["training"], "earlier picture", turn, "Synthetic training."]
    for omitted, expected in (((), water + training), (("training",), [*water[:-1], "|"])):
        marks = written(replace(draft, omitted_sections=omitted), path, {name: raw}, source_view=view,
                        loader=lambda reference: raw if reference == name else saved(reference))
        start = marks.index(DIVIDERS["water"])
        assert marks[start:start + len(expected)] == expected
        assert (DIVIDERS["training"] in marks) == (not omitted)


@pytest.mark.parametrize("ending", (
    ("page break",), ("break",), ("break", "empty"), ("page break", "empty"), ("break", "page break"), ("break", "empty", "empty"),
), ids=" then ".join)
@pytest.mark.parametrize("start", ("page break", "its own section break", "a section break after it"))
def test_a_verified_design_gets_no_empty_page(tmp_path, monkeypatch, start, ending):
    path, draft, saved, view = reviewed_design(tmp_path, monkeypatch, {
        "water": (start, "words", *ending), "issues": (start, "words", "page break"), "training": (start, "words")})
    words = {"water": replace(WATER, text="Synthetic water."), "training": TRAINING,
             "issues": ResolvedBlock("equipment_issues", "This month", text="Synthetic issue.")}
    draft = reviewed_report(draft, *words.values())
    for omitted in ((), ("issues",), ("training",), ("issues", "training")):
        pages = word_pages(replace(draft, omitted_sections=omitted), path, saved, source_view=view)
        assert pages[pages.index([DIVIDERS["water"], "picture"]):] == [
            page for key in ("water", "issues", "training") if key not in omitted
            for page in ([DIVIDERS[key], "picture"], [words[key].text])]


@pytest.mark.parametrize("close", ("page break", "a section break after it"))
def test_issue_pages_print_in_a_verified_design(tmp_path, monkeypatch, close):
    path, draft, saved, view = reviewed_design(tmp_path, monkeypatch, {
        "issues": (close, "words", "page break"), "training": (close, "words")})
    added, _ = sources.ingest(draft.profile, "survey.pdf", synthetic_pdf("A", pages=2))
    survey = reviewed_source(added.source, (1, 2))
    pump = ReportFollowUp("pump", "issue", "Synthetic pump incident", "2026-09", update="Synthetic survey.",
                          references=tuple(sources.source_reference(survey, page) for page in (1, 2)))
    draft = reviewed_report(draft, ResolvedBlock("equipment_issues", "This month", text=pump.text), TRAINING,
                            sources=(survey,), follow_ups=(pump,))
    for omitted in ((), ("training",)):
        pages = word_pages(replace(draft, omitted_sections=omitted), path, saved, source_view=view)
        pages = pages[pages.index([DIVIDERS["issues"], "picture"]) + 1:]
        assert pages[0][0] == pump.text and pages[1][0] == "Evidence for issue: " + pump.text
        assert ["picture" in page for page in pages[:3]] == [False, True, True]
        assert pages[3:] == ([] if omitted else [[DIVIDERS["training"], "picture"], [TRAINING.text]])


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
