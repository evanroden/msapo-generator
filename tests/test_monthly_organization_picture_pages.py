"""Each organization picture prints once, on its own page with its own title (#1637). Synthetic only."""
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
from typing import NamedTuple

import numpy as np
import pymupdf
import pytest
from docx import Document
from docx.enum.section import WD_SECTION
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from PIL import ImageColor

from app import monthly_report_designs as designs
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_import import inspect_docx
from app.monthly_report_library import draft_from_dict
from app.monthly_report_model import ReportDraft, ResolvedBlock, default_sections
from app.monthly_report_sections import section_reviews
from app.monthly_report_start_import import build_starting_import
from app.monthly_report_visual_preservation import preserve_section_diagrams
from tests.conftest import requires_libreoffice
from tests.test_monthly_organization_picture_titles import (
    CHART, COLOURS, CONTACTS, DAY, NIGHT, PAGES, PERIOD, PROFILE, SITE, TIMES, TITLES,
    add_contacts, add_picture, picture, planned, source, titled,
)

LATER_SECTIONS = (
    "3 Monthly Scorecards", "4 MBCx Reports", "5 Maintenance Schedule / In-House Maintenance",
    "6 Sub-Contractor Status", "7 Water Treatment Reports", "8 Equipment Performance Issues",
    "9 Priority Capital Renewal List", "10 Pending & Declined Proposals", "11 Training Summary")


class Page(NamedTuple):
    landscape: bool
    pictures: tuple
    text: tuple


class Printed(NamedTuple):
    pages: list  # The organization section's pages.
    used: dict  # {page: how often the Word body uses each approved picture}
    docx: bytes


def organization_pages(draft, loader):
    assert not [check.message for check in preflight(draft) if check.blocking]
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
    assert package.pdf, package.pdf_error
    pages = []
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        for page in pdf:
            text = tuple(line.strip() for line in page.get_text().splitlines() if line.strip())
            pixels = np.frombuffer(page.get_pixmap(alpha=False).samples, dtype=np.uint8).reshape(-1, 3).astype(np.int16)
            found = tuple(name for name, colour in COLOURS.items()
                          if int(np.all(np.abs(pixels - ImageColor.getrgb(colour)) < 20, axis=1).sum()) > 500)
            pages.append(Page(page.rect.width > page.rect.height, found, text))
    first = next(n for n, page in enumerate(pages) if page.pictures)
    last = max(n for n, page in enumerate(pages) if page.pictures or "Synthetic Contact" in page.text)
    # The next section follows on the same page or the next: no blank page stands between them.
    assert any("Monthly Activity Summary" in line for page in pages[last:last + 2] for line in page.text)
    word = Document(BytesIO(package.docx))
    assert word.element.body.find(".//" + qn("w:txbxContent")) is None  # No emptied drawing.
    # A procedure's times stay in its picture: the report never states them itself.
    written = " ".join([*(line for page in pages for line in page.text), *word.element.body.itertext()])
    assert not any(time in written for shown in TIMES.values() for time in shown.split(" to "))
    used = [word.part.rels[node.get(qn("r:embed"))].target_part.blob
            for node in word.element.body.iter(qn("a:blip")) if node.get(qn("r:embed"))]
    return Printed(pages[first:last + 1], {
        block.key: [used.count(loader(ref)) for ref in block.asset_hashes]
        for block in draft.blocks if block.key in PAGES and block.asset_hashes}, package.docx)


def printed(path, uploaded, drawings=False):
    """The organization pages of the report made from this uploaded one, in its own or the built-in design."""
    document = Document(path)
    if LATER_SECTIONS[-1] not in [paragraph.text for paragraph in document.paragraphs]:
        for title in LATER_SECTIONS:
            document.add_heading(title, 1)
            document.add_paragraph("Synthetic layout line for this section.")
        document.save(path)
    raw = path.read_bytes()
    profile = replace(PROFILE, template="enfra_builtin:standard")
    if uploaded:
        folder = designs._directory(PROFILE.contract)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / (sha256(raw).hexdigest() + ".docx")).write_bytes(raw)
        profile = replace(PROFILE, template=designs.PREFIX + sha256(raw).hexdigest())
    inspection, plans = planned(path, profile)
    if drawings:
        # What the review card does once a person has checked the captured pages.
        plan = plans["organization"]
        section = next(section for section in section_reviews(inspection) if section.key == "organization")
        plan.update(preserve_section_diagrams(path, inspection, section), unsupported_reviewed=True)
        plan["questions"] = tuple(question for question in plan["questions"]
                                  if not question.startswith("A Word diagram or image"))
        plan["approved"] = not plan["questions"]
    assert all(plan["approved"] for plan in plans.values())
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=PERIOD)
    assets = dict(mapped.assets)
    blocks = {block.key: approve_all_assets(replace(block, source="This month")) for block in mapped.blocks}
    if not blocks.get(CHART, ResolvedBlock(CHART, "This month")).asset_hashes:
        ref = sha256(picture(CHART)).hexdigest() + ".png"
        assets[ref] = picture(CHART)
        blocks[CHART] = approve_all_assets(ResolvedBlock(
            CHART, "This month", asset_hashes=(ref,), asset_provenance=((ref, ()),)))
    for key in ("activity_summary", "training_summary", "equipment_issues"):
        blocks[key] = ResolvedBlock(key, "This month", text="Synthetic review is complete.")
    draft = ReportDraft(profile, PERIOD, "Synthetic Editor", default_sections(), tuple(blocks.values()))
    draft = replace(draft, sections=tuple(replace(section, included=True) for section in draft.sections))
    return organization_pages(draft_from_dict(asdict(draft)), assets.__getitem__)


@requires_libreoffice
@pytest.mark.parametrize("uploaded", [False, True])
@pytest.mark.parametrize("how", ["above", "below"])
def test_every_picture_prints_once_with_its_title(tmp_path, monkeypatch, uploaded, how):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    pages, used, _ = printed(source(tmp_path, titled(PAGES, how)), uploaded)
    assert [page.pictures for page in pages] == [(name,) for name in PAGES]
    assert [page.landscape for page in pages] == [False, True, True, False]
    for page, name in zip(pages, PAGES):
        titles = [line for line in page.text if line in TITLES.values()]
        assert titles == [TITLES[name]]
    assert used == {name: [1] for name in PAGES}  # The approved bytes, unchanged.


@requires_libreoffice
@pytest.mark.parametrize("uploaded", [False, True])
def test_a_contact_table_prints_once_under_its_own_title(tmp_path, monkeypatch, uploaded):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))

    def fill(document):
        add_picture(document, CHART, "above", TITLES[CHART])
        titled((DAY, NIGHT), "above")(document)
        add_contacts(document)
    pages, _, _ = printed(source(tmp_path, fill), uploaded)
    assert [page.pictures for page in pages] == [(CHART,), (DAY,), (NIGHT,), ()]
    assert [page.landscape for page in pages] == [False, True, True, False]
    lines = [line for page in pages for line in page.text]
    assert all(lines.count(title) == 1 for title in TITLES.values())
    assert not any("Facility contacts" in line for line in lines)  # The standard heading makes way.
    contacts = pages[-1].text
    assert contacts.index(TITLES[CONTACTS]) < contacts.index("Site lead")


@requires_libreoffice
@pytest.mark.parametrize("contact_table", [False, True])
def test_a_finished_report_uploaded_back_prints_the_same_pages(tmp_path, monkeypatch, contact_table):
    """The tool's own report can be a later starting report and its design, without questions or repeats."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))

    def fill(document):
        titled((CHART, DAY, NIGHT) if contact_table else PAGES, "above")(document)
        if contact_table:
            add_contacts(document)
    first = printed(source(tmp_path, fill), uploaded=False)
    own = tmp_path / "finished.docx"
    own.write_bytes(first.docx)
    again = printed(own, uploaded=True)
    assert [page[:2] for page in again.pages] == [page[:2] for page in first.pages]
    assert again.used == first.used == {name: [1] for name in PAGES if name != CONTACTS or not contact_table}
    lines = [line for page in again.pages for line in page.text]
    assert all(lines.count(title) == 1 for title in TITLES.values())


def drawing(colour, label):
    """A procedure drawn in Word: a coloured box and a labelled text box."""
    return parse_xml(
        '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml">'
        '<w:r><w:pict><v:group style="width:400pt;height:220pt" coordorigin="0,0" coordsize="4000,2200">'
        f'<v:rect style="position:absolute;left:100;top:100;width:3500;height:900" fillcolor="{colour}"/>'
        '<v:rect style="position:absolute;left:2200;top:1200;width:1500;height:600" fillcolor="#dddddd"><v:textbox>'
        f'<w:txbxContent><w:p><w:r><w:t>{label}</w:t></w:r></w:p></w:txbxContent></v:textbox></v:rect>'
        '</v:group></w:pict></w:r></w:p>')


def drawn_report(tmp_path, chart_picture):
    """The chart as a picture or a drawing, then both procedures drawn in Word, each on its own page."""
    document = Document()
    document.add_heading(SITE.title, 0)
    document.add_paragraph("Monthly Report September 2026")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_heading("1 Organizational Chart", 1)
    for page, colour in ((CHART, "#008000"), (DAY, "#0000ff"), (NIGHT, "#ff0000")):
        if page == CHART and chart_picture:
            add_picture(document, CHART, "above", TITLES[CHART])
        else:
            document.add_paragraph(TITLES[page])
            document.element.body.insert(-1, drawing(colour, TIMES.get(page, "Synthetic lead")))
        document.add_section(WD_SECTION.NEW_PAGE)
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic activity.")
    path = tmp_path / "drawn.docx"
    document.save(path)
    return path


@requires_libreoffice
@pytest.mark.parametrize("uploaded,chart_picture", [(False, False), (True, False), (True, True)])
def test_procedures_drawn_in_word_print_once(tmp_path, monkeypatch, uploaded, chart_picture):
    """A drawing is kept as a picture of its page, never again as emptied boxes."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    pages, used, _ = printed(drawn_report(tmp_path, chart_picture), uploaded, drawings=True)
    assert [page.pictures for page in pages] == [(CHART,), (DAY,), (NIGHT,)]
    lines = [line for page in pages for line in page.text]
    # A drawing's title is part of the picture of its page.
    assert [lines.count(TITLES[page]) for page in (CHART, DAY, NIGHT)] == [int(chart_picture), 0, 0]
    assert used == {name: [1] for name in (CHART, DAY, NIGHT)}


@requires_libreoffice
@pytest.mark.parametrize("uploaded", [False, True])
def test_shapes_drawn_over_the_chart_print_with_it_once(tmp_path, monkeypatch, uploaded):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    document = Document()
    document.add_heading(SITE.title, 0)
    document.add_paragraph("Monthly Report September 2026")
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_heading("1 Organizational Chart", 1)
    add_picture(document, CHART, "above", TITLES[CHART])
    document.paragraphs[-1]._p.append(drawing("#ff00ff", "New this month").find(qn("w:r")))
    document.add_section(WD_SECTION.NEW_PAGE)
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic activity.")
    path = tmp_path / "marked-up.docx"
    document.save(path)
    assert [item.kind for item in inspect_docx(path).items if item.kind in ("image", "unsupported")] == [
        "image", "unsupported"]
    pages, used, _ = printed(path, uploaded, drawings=True)
    assert [page.pictures for page in pages] == [(CHART,)]
    assert used == {CHART: [1]}  # The marked-up page, not the bare picture as well.
