"""#304: finished files say which page design they were made with, and each design prints what it promises.

Two separately labeled cases on one build: the built-in layout, which never passes for a Word design, and an
installed company master, which records the exact files behind it. The synthetic master holds the cover's two
logos and photograph, a contents page, section dividers and sideways pages for the outage procedures.
"""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image, ImageColor
import pymupdf
import pytest

from app import monthly_report_designs as designs, monthly_report_docx as output, monthly_report_guided as guided
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_checks import preflight
from app.monthly_report_guided import complete_guided_sections
from app.monthly_report_model import (
    ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, default_sections, synthetic_profiles,
)
from conftest import requires_libreoffice
from test_monthly_native_part_placement import WATER, divider, drawing, reviewed_design, reviewed_report
from test_monthly_organization_picture_titles import CHART, CONTACTS, DAY, NIGHT, picture
from test_monthly_report_designs import master_reference
from test_monthly_report_master_install_compat import alternate, edit_package
from test_monthly_report_native_all_section_journey import TABLES, TEXT
from test_monthly_report_output_status_ui import create, widget
from test_monthly_report_ui import monthly

SECTIONS = default_sections()
NUMBERED = [section.title for section in SECTIONS if not section.appendix]
# Every picture has its own color, so it is recognized in Word and in the PDF.
COVER = {"brand_logo": ("crimson", (600, 100)), "client_logo": ("purple", (300, 110)), "cover_photo": ("gold", (1200, 800))}
PROCEDURES = {DAY: "blue", NIGHT: "red"}
ORGANIZATION = {CHART: "green", CONTACTS: "orange", **PROCEDURES}
EARLIER = ("navy", "olive", "teal")  # The master's own logos and photograph.
COLORS = {(125, 125, 125): "divider", **{ImageColor.getrgb(color): color for color in (  # Dividers print in gray.
    *(color for color, _ in COVER.values()), *ORGANIZATION.values(), *EARLIER)}}


def company_master(path):
    """An earlier report in the shape of the company's own design."""
    document = Document()
    for color, (_, size), label, width in zip(EARLIER, COVER.values(), ("ENFRA company logo", "Client logo", ""), (3, 2, 6)):
        shape = document.add_picture(BytesIO(drawing(color, size)), width=Inches(width))
        if label:
            shape._inline.docPr.set("descr", label)
    for line in ("Operations and Maintenance Monthly Review", "Synthetic Earlier Hospital", "August 2026"):
        document.add_paragraph(line)
    document.add_section()
    for line in ("Table of Contents", *(f"Section {n}: {title}" for n, title in enumerate(NUMBERED, 1))):
        document.add_paragraph(line)
    for number, section in enumerate(SECTIONS, 1):
        document.add_section()
        divider(document, section.title if section.appendix else f"{number} {section.title}", "a section break after it")
        if section.key == "organization":
            turn(document, WD_ORIENT.LANDSCAPE)
        document.add_heading(section.title, 1)
        if section.key == "organization":
            document.add_picture(BytesIO(picture(DAY)), width=Inches(8.5))
            document.add_section()
            turn(document, WD_ORIENT.PORTRAIT)
        document.add_paragraph("Earlier month's words.")
        if section.key == "scorecards":
            document.add_table(rows=2, cols=4)
    document.save(path)
    return path


def turn(document, orientation):
    page = document.sections[-1]
    page.orientation, page.page_width, page.page_height = orientation, page.page_height, page.page_width


def installed(path, revision=0):
    designs.install_master(path, actor="Synthetic Editor", expected_revision=revision)
    return designs.pin(synthetic_profiles()[0], latest_master=True)


def digest(raw):
    return sha256(raw).hexdigest()


def full_report(profile):
    """This month's report with something in every section, and all of its pictures."""
    assets, blocks = {}, []
    for key, raw in (*((key, drawing(*look)) for key, look in COVER.items()), *((key, picture(key)) for key in ORGANIZATION)):
        reference = digest(raw) + ".png"
        assets[reference] = raw
        blocks.append(approve_all_assets(ResolvedBlock(
            key, "This month", asset_hashes=(reference,), asset_provenance=((reference, ()),))))
    blocks += [ResolvedBlock(key, "This month", text=words) for key, (_, words) in TEXT.items()]
    blocks += [ResolvedBlock(key, "This month", extra_tables=(ReportTable(columns, (row,)),))
               for owner, (key, columns, row, _) in TABLES.items() if owner in {section.key for section in SECTIONS}]
    draft = complete_guided_sections(ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", tuple(
        replace(section, included=True) for section in SECTIONS), tuple(blocks)))
    assert not [check.message for check in preflight(draft) if check.blocking]
    return draft, assets


def color_of(raw):
    image = Image.open(BytesIO(raw)).convert("RGB")
    return COLORS[image.getpixel((image.width // 2, image.height // 2))]


def in_word(raw):
    """Each line of text or picture of the body in order: (what, page size, drawn size)."""
    document = Document(BytesIO(raw))
    marks, waiting = [], []
    for element in document.element.body:
        for node in element.iter(qn("w:p"), qn("a:blip"), qn("w:pgSz")):
            if node.tag == qn("w:p"):
                waiting.append(("".join(text.text or "" for text in node.iter(qn("w:t"))), None))
            elif node.tag == qn("a:blip"):
                size = next(node.iterancestors(qn("wp:inline"), qn("wp:anchor"))).find(qn("wp:extent"))
                waiting.append((color_of(document.part.rels[node.get(qn("r:embed"))].target_part.blob),
                                (int(size.get("cx")) / 12700, int(size.get("cy")) / 12700)))
            else:  # A Word section names its page size where it ends.
                page = (int(node.get(qn("w:w"))) / 20, int(node.get(qn("w:h"))) / 20)
                marks += [(what, page, drawn) for what, drawn in waiting]
                waiting = []
    assert not waiting
    return marks


def in_pdf(raw):
    """The same from the printed pages, each with its page number."""
    marks = []
    with pymupdf.open(stream=raw, filetype="pdf") as document:
        for number, page in enumerate(document, 1):
            found = [(line["bbox"][1], "".join(span["text"] for span in line["spans"]).strip(), None)
                     for block in page.get_text("dict")["blocks"] for line in block.get("lines", ())]
            for image in page.get_image_info(xrefs=True):
                left, top, right, bottom = image["bbox"]
                found.append((top, color_of(document.extract_image(image["xref"])["image"]), (right - left, bottom - top)))
            marks += [(what, tuple(page.rect[2:]), drawn, number) for _, what, drawn in sorted(found, key=lambda mark: mark[0])]
    return marks


@requires_libreoffice
@pytest.mark.parametrize("case", ("built-in layout", "company master"))
def test_word_and_pdf_agree_and_name_the_design_they_were_made_with(tmp_path, monkeypatch, case):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
    master = company_master(tmp_path / "master.docx") if case == "company master" else None
    draft, assets = full_report(installed(master) if master else designs.pin(synthetic_profiles()[0]))
    package = output.generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=assets.__getitem__)
    assert package.pdf, package.pdf_error
    assert package.design == (designs.UsedDesign("Built-in report design") if master is None else designs.UsedDesign(
        "ENFRA master, version 1", (("Design's original Word file", digest(master.read_bytes())),)))
    word, pdf = in_word(package.docx), in_pdf(package.pdf)

    # Every picture is drawn once, on the same page shape and at the same size in both files.
    pictures = {color for color, _ in COVER.values()} | set(ORGANIZATION.values())
    if master is None:  # This layout carries the company logo in the header of every page after the cover.
        assert sorted(page for what, _, _, page in pdf if what == "crimson") == list(range(2, pdf[-1][3] + 1))
        pictures.remove("crimson")
    for color in pictures:
        (_, page, drawn), = (mark for mark in word if mark[0] == color)
        (_, printed_page, printed, _), = (mark for mark in pdf if mark[0] == color)
        assert (*printed_page, *printed) == pytest.approx((*page, *drawn), abs=2), color
    assert not {what for what, *_ in (*word, *pdf)} & set(EARLIER)
    # The procedures lie sideways and stay readable: their 40-pixel lettering prints at 14 points or more.
    for color in PROCEDURES.values():
        (_, (width, height), (drawn, _), _), = (mark for mark in pdf if mark[0] == color)
        assert width > height and drawn * 40 / 1280 >= 14

    # Both files hold the same section titles in the same order, and each section starts on a page of its own.
    titles = ([f"{number} {title}" for number, title in enumerate(NUMBERED, 1)] + ["RFI Matrix"] if master else
              [f"{number}. {title}" for number, title in enumerate(("Organization and outage procedures", *NUMBERED[1:]), 1)]
              + ["G. RFI Matrix"])
    found = [(what, page) for what, _, _, page in pdf if what in titles]
    assert [what for what, _ in found] == [what for what, *_ in word if what in titles]
    assert list(dict.fromkeys(what for what, _ in found)) == titles
    starts = [next(page for what, page in found if what == title) for title in titles]
    assert starts == sorted(set(starts)) and starts[0] == 3
    contents = {"organization": "green", **dict(TEXT.values()), **{owner: words for owner, (*_, words) in TABLES.items()}}
    written, title = {}, None
    for what, *_ in word:
        title = what if what in titles else title
        written.setdefault(title, set()).update(what.split())
    for section, title, first, after in zip(SECTIONS, titles, starts, [*starts[1:], pdf[-1][3] + 1]):
        printed = {part for what, _, _, page in pdf if first <= page < after for part in what.split()}
        assert set(contents[section.key].split()) <= written[title] & printed, section.key

    # The contents page leads to where the sections really start, and nothing on it can be out of date.
    assert package.contents_notice == ""
    lines = [what for what, _, _, page in pdf if page == 2]
    if master:
        assert lines == ["Table of Contents", *(f"Section {number}: {title}" for number, title in enumerate(NUMBERED, 1))]
        return
    assert [(line.split("...")[0], int(line.rsplit(".", 1)[1])) for line in lines if "...." in line] == list(zip(titles, starts))
    with pymupdf.open(stream=package.pdf, filetype="pdf") as document:
        links = sorted((round(link["from"].y0), link["page"] + 1) for link in document[1].get_links())
    assert [page for _, page in sorted(set(links))] == starts


def test_a_master_is_recorded_with_its_version_and_prepared_copy(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
    first = master_reference(tmp_path)
    edit_package(first, lambda root, parts: alternate(root))  # Word's two forms of one drawing need a prepared copy.
    earlier = installed(first)
    prepared = designs.render_source_for(earlier).read_bytes()
    files = (("Design's original Word file", digest(first.read_bytes())), ("Design's prepared copy", digest(prepared)))
    assert files[0][1] != files[1][1]
    assert designs.used_design(earlier) == designs.UsedDesign("ENFRA master, version 1", files)
    # A newer master changes nothing for a report that keeps its own.
    second = master_reference(tmp_path, "second", "Second design")
    assert designs.used_design(installed(second, 1)) == designs.UsedDesign(
        "ENFRA master, version 2", (("Design's original Word file", digest(second.read_bytes())),))
    assert designs.used_design(earlier) == designs.UsedDesign("ENFRA master, version 1", files)
    # Without its list of versions the report still prints in its own design, and only the number is unknown.
    (designs.library._root() / "designs" / "master" / "manifest.json").write_text("damaged")
    assert designs.used_design(earlier) == designs.UsedDesign("ENFRA master", files)


def test_a_reviewed_upload_is_recorded_with_its_prepared_copy_and_receipt(tmp_path, monkeypatch):
    path, draft, _, view = reviewed_design(tmp_path, monkeypatch, {"water": ("a plain heading", "words")})
    monkeypatch.setattr(output, "_convert_report_pdf", lambda *args: (None, "Synthetic: not converted."))
    draft = reviewed_report(draft, WATER)
    draft = replace(draft, blocks=tuple(approve_all_assets(block) for block in draft.blocks))
    package = output.generate_report(draft, acknowledged_fingerprint=draft.fingerprint, source_view=view, asset_loader=(
        lambda reference: designs.library.read_asset(draft.profile.contract, draft.profile.key, reference)))
    assert package.source_view_art_digest
    assert package.design == designs.UsedDesign("Report-specific design", (
        ("Design's original Word file", digest(path.read_bytes())),
        ("Design's prepared copy", digest(view.rendition_bytes)),
        ("Design's review receipt", digest(view.receipt_bytes)),
        ("Design's reviewed artwork", package.source_view_art_digest)))


@pytest.mark.parametrize("used, line", (
    (designs.UsedDesign("Built-in report design"),
     "Design used: Built-in report design, not a company or uploaded Word design."),
    (designs.UsedDesign("ENFRA master, version 3", (("Design's original Word file", "a" * 64), ("Design's prepared copy", "b" * 64))),
     "Design used: ENFRA master, version 3."),
), ids=("built-in layout", "company master"))
def test_the_finish_page_names_the_design_beside_the_files(tmp_path, monkeypatch, used, line):
    monkeypatch.setattr(guided, "generate_report", lambda draft, **kwargs: output.ReportPackage(
        b"synthetic-finished-word", b"%PDF-synthetic", "synthetic.docx", "synthetic.pdf", draft.fingerprint, design=used))
    app = monthly(monkeypatch, tmp_path)
    widget(app, "text_input", "Prepared by").set_value("Synthetic output editor").run()
    widget(app, "text_area", "Activity summary").set_value("Completed synthetic monthly repair.").run()
    assert not any("Design used" in caption.value for caption in app.caption)
    create(app)
    assert [caption.value for caption in app.caption if "Design used" in caption.value] == [line]
    checks = widget(app, "expander", "File verification")
    assert [caption.value for caption in checks.caption][2:] == [what + " SHA-256" for what, _ in used.files]
    assert [code.value for code in checks.code][2:] == [value for _, value in used.files]
