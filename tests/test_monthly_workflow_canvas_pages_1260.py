"""Outage procedure drawing canvases reach the workflow slots (#1260).

Only invented drawings and wording. A flowchart drawn as a Word canvas is
an unsupported item; its rendered page is routed by the page's own text.
"""
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from app import monthly_report_visual_preservation as visuals
from app.monthly_report_import import DocxInspection, ImportItem
from app.monthly_report_sections import ImportSection
from app.monthly_report_start_import import (
    StartingReportAnalysis, automatic_section_plans, build_starting_import,
)
from app.monthly_report_word_pages import WordPage
from tests.conftest import requires_libreoffice

SOURCE = "b" * 64


def _png(colour):
    output = BytesIO()
    Image.new("RGB", (640, 480), colour).save(output, "PNG")
    return output.getvalue()


@pytest.mark.parametrize("text,slot", [
    ("Outage (Shut-Down) Plan\\nCall the chief engineer, isolate, notify the hospital", "business_hours_workflow"),
    ("Critical Events Protocol\\nOn-call technician responds within 30 minutes", "after_hours_workflow"),
    ("After-hours outage procedure\\nPage the on-call lead", "after_hours_workflow"),
    ("Business hours outage procedure\\nNotify facilities", "business_hours_workflow"),
    ("Organization and Outage Procedures\\nOrganizational Chart\\nSite lead, technicians", "org_chart"),
    ("Synthetic staff roles and reporting lines", "org_chart"),
    ("Daytime outage procedure\\nNotify facilities", "business_hours_workflow"),
    ("Business hours and after-hours outage procedures\\nNotify, then page on-call", ""),
    ("After-hours response\\nBusiness hours response", ""),
    ("Outage (Shut-Down) Plan\\nCritical Events Protocol", ""),
    ("Critical Events Protocol\\nOutage (Shut-Down) Plan", ""),
])
def test_page_text_names_its_organization_slot(text, slot):
    assert visuals.organization_page_slot(text.replace("\\\\n", "\\n")) == slot


@pytest.mark.parametrize('text,slot', [
    ('Organizational Chart\nContact Matrix\nSynthetic contacts', 'contact_matrix'),
    ('Facility Contacts\nAfter-hours escalation contacts', 'contact_matrix'),
    ('Contact Matrix\nAfter-hours outage procedure', ''),
])
def test_contact_headings_are_distinct_from_workflow_roles(text, slot):
    assert visuals.organization_page_slot(text) == slot


def test_outage_canvas_page_is_imported_into_the_workflow_block(monkeypatch):
    chart = ImportItem("chart-canvas", "unsupported", "word/document.xml", 8, 2, "organization",
                       note="Native Word drawing: preserve and review its complete page layout")
    outage = ImportItem("outage-canvas", "unsupported", "word/document.xml", 12, 3, "organization",
                        note="Native Word drawing: preserve and review its complete page layout")
    critical = ImportItem("critical-canvas", "unsupported", "word/document.xml", 16, 4, "organization",
                          note="Native Word drawing: preserve and review its complete page layout")
    inspection = DocxInspection(SOURCE, (chart, outage, critical), (), (), 4)
    section = ImportSection("organization", "Organization", (chart, outage, critical))
    pages = (
        WordPage(1, _png("navy"), 640, 480, "Organizational Chart\nSite lead and technicians", False),
        WordPage(2, _png("teal"), 640, 480, "Outage (Shut-Down) Plan\nIsolate and notify", False),
        WordPage(3, _png("maroon"), 640, 480, "Critical Events Protocol\nOn-call response", False),
    )
    monkeypatch.setattr(visuals, "preserve_word_pages", lambda _path, numbers: pages)
    preserved = visuals.preserve_section_diagrams(Path("not-opened.docx"), inspection, section)
    assert [slot for slot, _ in preserved["preserved_assets"]] == [
        "org_chart", "business_hours_workflow", "after_hours_workflow"]
    assert [r["slot"] for r in preserved["word_page_records"]] == [
        "org_chart", "business_hours_workflow", "after_hours_workflow"]
    assert not any(r["reviewed"] for r in preserved["word_page_records"])

    plan = automatic_section_plans(inspection, StartingReportAnalysis((), "same", (), (), ()))["organization"]
    plan.update(preserved)
    plan.update(unsupported_reviewed=True, approved=True, questions=())
    mapped, _ = build_starting_import(Path("not-opened.docx"), inspection, (plan,))
    blocks = {block.key: block for block in mapped.blocks}
    assets = dict(mapped.assets)
    for key, page in (("org_chart", pages[0]), ("business_hours_workflow", pages[1]),
                      ("after_hours_workflow", pages[2])):
        assert len(blocks[key].asset_hashes) == 1, key
        assert assets[blocks[key].asset_hashes[0]] == page.data, key
        assert blocks[key].references[0] == f"docx:{SOURCE}:word-sections:2,3,4:page:{page.number}"
        assert not blocks[key].client_reviewed_fingerprint, "Still needs the ordinary picture review."


def test_contact_matrix_canvas_stays_in_its_own_slot(monkeypatch):
    canvas = ImportItem("contact-canvas", "unsupported", "word/document.xml", 8, 2, "organization",
                        note="Native Word drawing: preserve and review its complete page layout")
    inspection = DocxInspection(SOURCE, (canvas,), (), (), 2)
    section = ImportSection("organization", "Organization", (canvas,))
    page = WordPage(1, _png("teal"), 640, 480, "Contact Matrix\nSynthetic roles and contacts", False)
    monkeypatch.setattr(visuals, "preserve_word_pages", lambda _path, numbers: (page,))
    preserved = visuals.preserve_section_diagrams(Path("not-opened.docx"), inspection, section)
    assert [slot for slot, _ in preserved["preserved_assets"]] == ["contact_matrix"]
    plan = automatic_section_plans(inspection, StartingReportAnalysis((), "same", (), (), ()))["organization"]
    plan.update(preserved)
    plan.update(unsupported_reviewed=True, approved=True, questions=())
    mapped, _ = build_starting_import(Path("not-opened.docx"), inspection, (plan,))
    blocks = {block.key: block for block in mapped.blocks}
    assert len(blocks["contact_matrix"].asset_hashes) == 1
    assert "org_chart" not in blocks or not blocks["org_chart"].asset_hashes
    assert not blocks["contact_matrix"].client_reviewed_fingerprint


def test_automatic_page_cannot_be_routed_against_its_text(monkeypatch):
    chart = ImportItem("chart-canvas", "unsupported", "word/document.xml", 8, 2, "organization",
                       note="Native Word drawing: preserve and review its complete page layout")
    inspection = DocxInspection(SOURCE, (chart,), (), (), 2)
    section = ImportSection("organization", "Organization", (chart,))
    page = WordPage(1, _png("navy"), 640, 480, "Synthetic staff roles and reporting lines", False)
    monkeypatch.setattr(visuals, "preserve_word_pages", lambda _path, numbers: (page,))
    preserved = visuals.preserve_section_diagrams(Path("not-opened.docx"), inspection, section)
    image = preserved["preserved_assets"][0][1]
    preserved["preserved_assets"] = [("after_hours_workflow", image)]
    preserved["word_page_records"][0]["slot"] = "after_hours_workflow"
    plan = automatic_section_plans(inspection, StartingReportAnalysis((), "same", (), (), ()))["organization"]
    plan.update(preserved)
    plan.update(unsupported_reviewed=True, approved=True, questions=())
    with pytest.raises(ValueError, match="not safely preserved"):
        build_starting_import(Path("not-opened.docx"), inspection, (plan,))


def test_combined_procedure_page_is_never_assigned_automatically(monkeypatch):
    """Lane 11 on #1392: a page naming both outage procedures belongs to
    neither contract standard; it needs an explicit choice and its original
    stays available."""
    canvas = ImportItem("combined-canvas", "unsupported", "word/document.xml", 8, 2, "organization",
                        note="Native Word drawing: preserve and review its complete page layout")
    inspection = DocxInspection(SOURCE, (canvas,), (), (), 2)
    section = ImportSection("organization", "Organization", (canvas,))
    for text in ("Business hours outage procedure\nAfter-hours outage procedure",
                 "Critical Events Protocol\nOutage (Shut-Down) Plan"):
        page = WordPage(1, _png("olive"), 640, 480, text, False)
        monkeypatch.setattr(visuals, "preserve_word_pages", lambda _path, numbers: (page,))
        with pytest.raises(visuals.DiagramPreservationError, match="names multiple organization roles"):
            visuals.preserve_section_diagrams(Path("not-opened.docx"), inspection, section)


def _procedure_drawing_report(tmp_path, titles):
    """A synthetic Organization section whose pages are native VML drawings,
    one per Word section, each carrying its own invented title."""
    from docx import Document
    from docx.enum.section import WD_SECTION_START
    from docx.oxml import parse_xml
    from app.monthly_report_import import W
    doc = Document()
    doc.add_heading("Synthetic cover", 0)
    doc.add_section(WD_SECTION_START.NEW_PAGE)
    doc.add_heading("1 Organization and Outage Procedures", 1)
    for number, lines in enumerate(titles):
        if number:
            doc.add_section(WD_SECTION_START.NEW_PAGE)
        boxes = "".join(
            f'<v:rect style="position:absolute;left:40;top:{20 + 90 * row};width:360;height:70" '
            f'fillcolor="#D9EFDF"><v:textbox><w:txbxContent><w:p><w:r><w:t>{line}</w:t></w:r></w:p>'
            f'</w:txbxContent></v:textbox></v:rect>' for row, line in enumerate(lines))
        doc._element.body.insert(-1, parse_xml(
            f'<w:p xmlns:w="{W[1:-1]}" xmlns:v="urn:schemas-microsoft-com:vml"><w:r><w:pict>'
            f'<v:group style="position:relative;width:450pt;height:220pt" coordsize="450,220">'
            f'{boxes}</v:group></w:pict></w:r></w:p>'))
    doc.add_section(WD_SECTION_START.NEW_PAGE)
    doc.add_heading("2 Monthly Activity Summary", 1)
    doc.add_paragraph("UNSELECTED MONTHLY TEXT")
    path = tmp_path / "synthetic-procedure-drawings.docx"
    doc.save(path)
    return path


def _organization_section(path):
    from app.monthly_report_import import inspect_docx
    from app.monthly_report_sections import section_reviews
    inspection = inspect_docx(path)
    return inspection, next(s for s in section_reviews(inspection) if s.key == "organization")


@requires_libreoffice
def test_real_rendered_procedure_canvases_route_by_their_own_text(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    path = _procedure_drawing_report(tmp_path, (
        ("Critical Events Protocol", "On-call technician responds"),
        ("Organizational Chart", "Synthetic site lead"),
        ("Outage (Shut-Down) Plan", "Isolate and notify facilities"),
    ))
    before = path.read_bytes()
    inspection, section = _organization_section(path)
    preserved = visuals.preserve_section_diagrams(path, inspection, section)
    assert [r["slot"] for r in preserved["word_page_records"]] == [
        "after_hours_workflow", "org_chart", "business_hours_workflow"]
    assert all(Image.open(BytesIO(image.data)).width > 1000 for _, image in preserved["preserved_assets"])
    assert not any(r["reviewed"] for r in preserved["word_page_records"])
    assert path.read_bytes() == before


@requires_libreoffice
def test_real_rendered_combined_procedure_page_needs_a_choice(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    path = _procedure_drawing_report(tmp_path, (
        ("Organizational Chart", "Synthetic site lead"),
        ("Business hours outage procedure", "After-hours outage procedure"),
    ))
    before = path.read_bytes()
    inspection, section = _organization_section(path)
    with pytest.raises(visuals.DiagramPreservationError, match="names multiple organization roles"):
        visuals.preserve_section_diagrams(path, inspection, section)
    assert path.read_bytes() == before


@requires_libreoffice
def test_real_rendered_contact_canvas_keeps_contact_role(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    path = _procedure_drawing_report(tmp_path, (("Contact Matrix", "Synthetic site contacts"),))
    before = path.read_bytes()
    inspection, section = _organization_section(path)
    preserved = visuals.preserve_section_diagrams(path, inspection, section)
    assert [record["slot"] for record in preserved["word_page_records"]] == ["contact_matrix"]
    assert not preserved["word_page_records"][0]["reviewed"]
    assert path.read_bytes() == before


CHART_REVIEW_APP = """
import streamlit as st
from pathlib import Path
from app import monthly_report_word_pages_ui as ui
from app.monthly_report_import import ImportItem
from app.monthly_report_model import ReportPeriod
from app.monthly_report_sections import ImportSection
from app.monthly_report_ui import _field
canvas = ImportItem("combined-canvas", "unsupported", "word/document.xml", 8, 2, "organization",
                    note="Native Word drawing")
section = ImportSection("organization", "Organization", (canvas,))
plan, blocking = {"source_sha256": "b" * 64}, []
ui.chart_page_review(section, Path("not-opened.docx"), ReportPeriod(2026, 9), "t", _field, {}, plan, blocking)
st.session_state["blocking"] = blocking
st.session_state["kept_slots"] = [slot for slot, _ in plan.get("preserved_assets", ())]
st.session_state["review_plan"] = plan
"""


def test_combined_page_review_has_no_default_destination(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_word_pages_ui as ui
    page = WordPage(1, _png("olive"), 640, 480,
                    "Business hours outage procedure\nAfter-hours outage procedure", False)
    monkeypatch.setattr(ui, "preserve_word_pages", lambda _path, sections: (page,))
    app = AppTest.from_string(CHART_REVIEW_APP, default_timeout=60)
    app.run()
    next(b for b in app.button if b.label == "Show original chart pages").click().run()
    next(c for c in app.checkbox if c.label == "Use complete pages for this section").check().run()
    next(c for c in app.checkbox if c.label == "Include page 1").check().run()
    assert not app.exception
    radio = next(r for r in app.radio if r.label == "Use this page as")
    assert radio.value is None
    assert "Choose what page 1 is used as before including it." in app.session_state["blocking"]
    assert app.session_state["kept_slots"] == []
    radio.set_value("after_hours_workflow").run()
    assert not app.exception
    assert app.session_state["kept_slots"] == ["after_hours_workflow"]
    assert any("Check page 1" in item for item in app.session_state["blocking"])


def test_unlabelled_page_is_retained_for_explicit_role_choice(monkeypatch):
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_word_pages_ui as ui
    page = WordPage(1, _png("teal"), 640, 480, "", False)
    monkeypatch.setattr(ui, "preserve_word_pages", lambda _path, sections: (page,))
    app = AppTest.from_string(CHART_REVIEW_APP, default_timeout=60)
    app.run()
    next(b for b in app.button if b.label == "Show original chart pages").click().run()
    next(c for c in app.checkbox if c.label == "Use complete pages for this section").check().run()
    next(c for c in app.checkbox if c.label == "Include page 1").check().run()
    assert not app.exception
    radio = next(r for r in app.radio if r.label == "Use this page as")
    assert radio.value is None
    assert "Choose what page 1 is used as before including it." in app.session_state["blocking"]
    assert app.session_state["kept_slots"] == []
    radio.set_value("business_hours_workflow").run()
    assert app.session_state["kept_slots"] == ["business_hours_workflow"]
    assert any("Check page 1" in message for message in app.session_state["blocking"])
    next(c for c in app.checkbox if c.label.startswith("Page 1 matches the original")).check().run()
    assert not app.exception and not app.session_state["blocking"]
    reviewed = app.session_state["review_plan"]
    assert reviewed["word_page_records"][0]["reviewed"] is True
    assert reviewed["word_page_records"][0]["slot"] == "business_hours_workflow"
    canvas = ImportItem("combined-canvas", "unsupported", "word/document.xml", 8, 2, "organization",
                        note="Native Word drawing")
    inspection = DocxInspection(SOURCE, (canvas,), (), (), 2)
    plan = automatic_section_plans(inspection, StartingReportAnalysis((), "same", (), (), ()))["organization"]
    plan.update(reviewed)
    plan.update(approved=True, questions=())
    mapped, _ = build_starting_import(Path("not-opened.docx"), inspection, (plan,))
    blocks = {block.key: block for block in mapped.blocks}
    selected = blocks["business_hours_workflow"]
    assert len(selected.asset_hashes) == 1 and dict(mapped.assets)[selected.asset_hashes[0]] == page.data
    assert "org_chart" not in blocks or not blocks["org_chart"].asset_hashes
    from app.monthly_report_asset_review import pending_asset_indexes
    assert not pending_asset_indexes(selected), "The explicit visual review binds this exact picture."
    for changes in ({"reviewed": False}, {"reviewed": "yes"},
                    {"text": "Vendor quote: Price $1,234.56"},
                    # A payment block no longer holds a page (#1780); prices still do.
                    {"sha256": "0" * 64}, {"source_sha256": "0" * 64},
                    {"sections": (99,)}, {"page": 0}):
        bad = {**plan, "word_page_records": [{**plan["word_page_records"][0], **changes}]}
        with pytest.raises(ValueError, match="not safely preserved"):
            build_starting_import(Path("not-opened.docx"), inspection, (bad,))


@pytest.mark.parametrize('text,expected', [
    ('', ''),
    ('Synthetic unlabeled process diagram', ''),
    ('Synthetic organization chart', 'org_chart'),
    ('Synthetic staff roles and reporting lines', 'org_chart'),
    ('Contact Matrix\nSynthetic contacts', 'contact_matrix'),
    ('Business hours outage procedure\nSynthetic steps', 'business_hours_workflow'),
    ('After-hours outage procedure\nSynthetic steps', 'after_hours_workflow'),
])
def test_new_automatic_role_suggestions_require_page_evidence(text, expected):
    assert visuals.organization_page_slot(text, require_evidence=True) == expected


@requires_libreoffice
def test_explicit_image_only_workflow_reaches_word_and_pdf_once(tmp_path, monkeypatch):
    from hashlib import sha256
    from zipfile import ZipFile
    import pymupdf
    from app.monthly_report_docx import ReportImage, generate_report
    from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, SectionSpec, synthetic_profiles

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    canvas = ImportItem('canvas', 'unsupported', 'word/document.xml', 8, 2, 'organization',
                        note='Native Word drawing')
    inspection = DocxInspection(SOURCE, (canvas,), (), (), 2)
    raw = _png('teal')
    expected_pixels = Image.open(BytesIO(raw)).convert('RGB').tobytes()
    record = {'page': 1, 'slot': 'business_hours_workflow', 'sections': (2,),
              'sha256': sha256(raw).hexdigest(), 'text': '', 'blank': False, 'reviewed': True,
              'source_sha256': SOURCE}
    plan = automatic_section_plans(inspection, StartingReportAnalysis((), 'same', (), (), ()))['organization']
    plan.update(page_layout=True, preserved_assets=[('business_hours_workflow', ReportImage(raw, 'png', 640, 480))],
                word_page_records=[record], unsupported_reviewed=True, approved=True, questions=())
    mapped, _ = build_starting_import(Path('not-opened.docx'), inspection, (plan,))
    section = SectionSpec('organization', '1', 'Organization', (BlockSpec('business_hours_workflow', 'image_page'),))
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), 'Synthetic reviewer',
                        (section,), mapped.blocks, synthetic=True)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=dict(mapped.assets).__getitem__)
    assert package.docx and package.pdf, package.pdf_error
    with ZipFile(BytesIO(package.docx)) as archive:
        assert any(archive.read(name) == raw for name in archive.namelist() if name.startswith('word/media/'))
    placements = []
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        for page in pdf:
            for image in page.get_images():
                rectangles = page.get_image_rects(image[0])
                if not rectangles:
                    continue
                decoded = Image.open(BytesIO(pdf.extract_image(image[0])['image'])).convert('RGB')
                if decoded.size == (640, 480) and decoded.tobytes() == expected_pixels:
                    placements.extend((page.rect, rect) for rect in rectangles)
    assert len(placements) == 1
    assert placements[0][0].width > placements[0][0].height
