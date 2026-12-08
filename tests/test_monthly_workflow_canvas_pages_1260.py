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
])
def test_page_text_names_its_organization_slot(text, slot):
    assert visuals.organization_page_slot(text.replace("\\\\n", "\\n")) == slot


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
