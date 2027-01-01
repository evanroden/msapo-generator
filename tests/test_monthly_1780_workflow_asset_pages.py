"""#1780 items 7-8: outage workflows each own a page; asset tracker
screenshot pages print before the Contract Asset List. Synthetic only."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pymupdf
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import assemble_docx
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import (ReportDraft, ReportPeriod, ReportTable, ResolvedBlock,
                                      known_sections, synthetic_profiles)
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_organization_page_policy import separate_current_diagrams
from app.monthly_report_section_uploads import SECTION_UPLOADS, prepare_section_pages
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans


def _breaks(paragraph):
    return bool(paragraph._p.xpath("./w:pPr/w:pageBreakBefore"))


def test_each_outage_workflow_starts_its_own_page_after_the_chart():
    document = Document()
    chart = document.add_paragraph("Synthetic chart")
    day_title = document.add_paragraph("Business-hours outage procedure")
    day = document.add_paragraph("Synthetic daytime diagram")
    night_title = document.add_paragraph("After-hours outage procedure")
    night = document.add_paragraph("Synthetic after-hours diagram")
    separate_current_diagrams(document.element.body, [chart._p], [day._p, night._p])
    assert _breaks(day_title) and not _breaks(day)
    assert _breaks(night_title) and not _breaks(night)


def test_untitled_consecutive_diagrams_each_start_a_page():
    document = Document()
    chart = document.add_paragraph("Synthetic chart")
    day = document.add_paragraph("Synthetic daytime diagram")
    night = document.add_paragraph("Synthetic after-hours diagram")
    separate_current_diagrams(document.element.body, [chart._p], [day._p, night._p])
    assert _breaks(day) and _breaks(night)


def test_workflows_separate_without_a_chart_and_keep_existing_boundaries():
    document = Document()
    document.add_paragraph("Synthetic organization heading")
    day = document.add_paragraph("Synthetic daytime diagram")
    night = document.add_paragraph("Synthetic after-hours diagram")
    separate_current_diagrams(document.element.body, [], [day._p, night._p])
    assert not _breaks(day)  # first diagram may share the heading page
    assert _breaks(night)

    document = Document()
    chart = document.add_paragraph("Synthetic chart")
    day = document.add_paragraph("Synthetic daytime diagram")
    day._p.get_or_add_pPr().append(OxmlElement("w:sectPr"))
    night = document.add_paragraph("Synthetic after-hours diagram")
    separate_current_diagrams(document.element.body, [chart._p], [day._p, night._p])
    assert not _breaks(day) and not _breaks(night)


def _png(color):
    raw = BytesIO()
    Image.new("RGB", (1600, 1000), color).save(raw, "PNG")
    return raw.getvalue()


def test_starting_report_asset_screenshots_route_before_the_asset_list(tmp_path):
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph(profile.facilities[0].title)
    document.add_paragraph("Operations and Maintenance Monthly Review")
    document.add_paragraph("October 2026")
    document.add_heading("9. Priority Capital Renewal List", 1)
    capital = document.add_table(rows=2, cols=3)
    for cell, value in zip(capital.rows[0].cells,
                           ["Equipment Description", "End of Useful Life", "Summary"]):
        cell.text = value
    for cell, value in zip(capital.rows[1].cells,
                           ["Synthetic renewal item", "2030", "Synthetic note"]):
        cell.text = value
    document.add_paragraph("Contract Asset List")
    document.add_picture(BytesIO(_png("blue")), width=Inches(6))
    document.add_picture(BytesIO(_png("green")), width=Inches(6))
    assets = document.add_table(rows=2, cols=4)
    for cell, value in zip(assets.rows[0].cells,
                           ["Campus", "Description", "Designation", "End of Useful Life"]):
        cell.text = value
    for cell, value in zip(assets.rows[1].cells,
                           ["North Campus", "Synthetic pump", "P-1", "2031"]):
        cell.text = value
    path = tmp_path / "synthetic-starting.docx"
    document.save(path)
    inspection = inspect_docx(Path(path))
    pictures = [item for item in inspection.items if item.kind == "image"]
    assert [item.suggested_slot for item in pictures] == ["end_of_life", "end_of_life"]
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 11))
    assert analysis.site_relation == "same"
    plans = automatic_section_plans(inspection, analysis, profile=profile,
                                    period=ReportPeriod(2026, 11))
    plan = plans["capital"]
    assert all(plan["destinations"][item.id] == "end_of_life" for item in pictures)
    assert all(item.id in plan["selected"] for item in pictures)


def _tracker_pdf():
    with pymupdf.open() as doc:
        page = doc.new_page()
        for line, text in enumerate(("Asset Tracker", "Contract asset list",
                                     "Synthetic pump P-1", "Status: Active")):
            page.insert_text((50, 60 + 18 * line), text, fontsize=11)
        return doc.tobytes()


def test_uploaded_asset_tracker_pages_print_before_the_asset_list(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "asset-tracker.pdf", _tracker_pdf())
    assert "end_of_life" in SECTION_UPLOADS and "end_of_life" in sources.PAGE_DESTINATIONS
    source = replace(content.source, facility=profile.facilities[0].title,
                     client_page_reviews=((1, page_fingerprint(content.source, 1)),))
    content = replace(content, source=source)
    decision, = route_pages((content,), profile)
    assert (decision.section, decision.destination, decision.action) == (
        "capital", "end_of_life", "ready")
    block = prepare_section_pages(profile, (content,), "end_of_life", {})["end_of_life"]
    assert len(block.asset_hashes) == 1
    table = ReportTable(("Campus", "Description", "End of Useful Life"),
                        ((profile.facilities[0].title, "Synthetic pump", "2031"),), "synthetic:assets")
    block = approve_all_assets(refresh_asset_source_context(
        replace(block, extra_tables=(table,)), (source,)))
    section = next(s for s in known_sections() if s.key == "capital")
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Editor", (section,),
                        (ResolvedBlock("capital_renewal", "This month"), block),
                        sources=(source,))
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, draft.period).draft
    output = assemble_docx(reopened, acknowledged_fingerprint=reopened.fingerprint,
                           asset_loader=lambda ref: library.read_asset(
                               profile.contract, profile.key, ref))
    body = list(Document(BytesIO(output)).element.body.iterchildren())
    pictures = [i for i, node in enumerate(body) if node.findall(".//" + qn("w:drawing"))]
    tables = [i for i, node in enumerate(body) if node.tag == qn("w:tbl")]
    assert pictures and tables and pictures[-1] < tables[-1]


def test_uploaded_asset_pages_print_before_the_list_in_a_saved_design(tmp_path):
    """Native export: the design holds the list table but no picture frame.

    The uploaded asset page must still print before the list (#1780), not
    after the table the design already had.
    """
    profile = synthetic_profiles()[0]
    raw = _png("blue")
    reference = sha256(raw).hexdigest() + ".png"
    table = ReportTable(("Campus", "Description", "Designation", "End of Useful Life"),
                        ((profile.facilities[0].title, "Synthetic pump", "P-1", "2031"),),
                        "synthetic:assets")
    block = approve_all_assets(ResolvedBlock(
        "end_of_life", "This month", asset_hashes=(reference,),
        asset_captions=("Asset tracker page",), asset_provenance=((reference, ()),),
        extra_tables=(table,)))
    sections = tuple(replace(section, blocks=tuple(
        replace(part, required=False) for part in section.blocks))
        for section in known_sections())
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Editor", sections,
                        (ResolvedBlock("capital_renewal", "This month",
                                       text="Synthetic renewal note."), block))
    for label in ("Contract Asset List", "Contract asset end of useful life schedule"):
        document = Document()
        document.add_heading(profile.facilities[0].title, 0)
        document.add_paragraph("Operations and Maintenance Monthly Review")
        document.add_paragraph("October 2026")
        document.add_heading("9. Priority Capital Renewal List", 1)
        document.add_paragraph(label)
        design_table = document.add_table(rows=2, cols=4)
        for cell, value in zip(design_table.rows[0].cells, table.columns):
            cell.text = value
        for cell, value in zip(design_table.rows[1].cells, table.rows[0]):
            cell.text = value
        document.add_heading("10. Pending & Declined Proposals", 1)
        document.add_paragraph("Synthetic proposals line.")
        path = tmp_path / "saved-design.docx"
        document.save(path)
        output = build_native_docx(draft, path, asset_loader=lambda ref: raw)
        body = list(Document(BytesIO(output)).element.body.iterchildren())
        texts = ["".join(node.text or "" for node in element.iter(qn("w:t"))).strip()
                 for element in body]
        pictures = [i for i, node in enumerate(body) if node.findall(".//" + qn("w:drawing"))]
        tables = [i for i, node in enumerate(body) if node.tag == qn("w:tbl")]
        assert len(pictures) == len(tables) == 1
        assert texts.index(label) < pictures[0] < tables[0]
        assert "Synthetic pump" in texts[tables[0]]


def _training_with_asset_list(tmp_path, profile):
    document = Document()
    document.add_paragraph(profile.facilities[0].title)
    document.add_paragraph("Operations and Maintenance Monthly Review")
    document.add_paragraph("October 2026")
    document.add_heading("11. Training Summary", 1)
    document.add_paragraph("A synthetic operator completed a synthetic course in October 2026.")
    document.add_paragraph("Contract Asset List – Synthetic Exhibit, Covered Equipment")
    assets = document.add_table(rows=2, cols=4)
    for row, values in zip(assets.rows, (["Description", "Campus", "Designation", "End of Useful Life"],
                                         ["Synthetic pump", profile.facilities[0].title, "P-1", "2031"])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    continuation = document.add_table(rows=1, cols=4)
    for cell, value in zip(continuation.rows[0].cells,
                           ["Synthetic fan", profile.facilities[0].title, "F-1", "2033"]):
        cell.text = value
    document.add_paragraph("Contract Asset End of Useful Life Schedule")
    schedule = document.add_table(rows=2, cols=4)
    for row, values in zip(schedule.rows, (["Description", "Campus", "Designation", "End of Useful Life"],
                                           ["Synthetic boiler", profile.facilities[0].title, "B-1", "1999"])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "synthetic-training-assets.docx"
    document.save(path)
    return path


CARD = """
from pathlib import Path
import streamlit as st
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_ui import _section_card
from app.monthly_report_sections import section_reviews
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
period = ReportPeriod(2026, 11)
profile = synthetic_profiles()[0]
path = Path(st.session_state.path)
inspection = inspect_docx(path)
if "plans" not in st.session_state:
    st.session_state.plans = automatic_section_plans(
        inspection, analyze_starting_report(inspection, profile, period), profile=profile, period=period)
def field(key, default):
    st.session_state.setdefault(key, default)
    return key
training = next(s for s in section_reviews(inspection) if s.key == "training")
_section_card(training, path, inspection, period, "assets-test", field, st.session_state.plans,
              True, profile=profile)
"""


def test_opening_the_training_card_keeps_the_carried_asset_list(tmp_path):
    from streamlit.testing.v1 import AppTest
    profile = synthetic_profiles()[0]
    path = _training_with_asset_list(tmp_path, profile)
    inspection = inspect_docx(Path(path))
    tables = [item for item in inspection.items if item.kind == "table"]
    # A table without a list header ends the list; the next title starts it again.
    continuation = tables[1]
    ids = {item.id for item in inspection.items
           if item.kind == "table" and item is not continuation or item.text.startswith("Contract Asset")}
    app = AppTest.from_string(CARD, default_timeout=30)
    app.session_state.path = str(path)
    app.run()
    assert not app.exception
    plan = app.session_state.plans["training"]
    assert ids <= set(plan["selected"]) and ids <= set(plan["standing_asset_list"])
    assert not ids & set(plan.get("monthly_not_carried", ()))
    assert continuation.id not in plan["selected"]
    order = [item.id for item in inspection.items]
    assert plan["selected"] == sorted(plan["selected"], key=order.index)
    # Built from the reviewed card, each table keeps its own title.
    from app.monthly_report_start_import import build_starting_import
    mapped, _ = build_starting_import(path, inspection, (plan,), profile=profile,
                                      period=ReportPeriod(2026, 11))
    block = next(b for b in mapped.blocks if b.key == "training_summary")
    assert [(t.anchor, [r[0] for r in t.rows]) for t in block.extra_tables] == [
        ("Contract Asset List – Synthetic Exhibit, Covered Equipment", ["Synthetic pump"]),
        ("Contract Asset End of Useful Life Schedule", ["Synthetic boiler"])]


def test_asset_list_after_training_carries_as_the_standing_list(tmp_path):
    """A covered-asset list that follows the training notes is the contract's
    standing list: it carries filled, after fresh training (#1780)."""
    from app.monthly_report_start_import import build_starting_import
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph(profile.facilities[0].title)
    document.add_paragraph("Operations and Maintenance Monthly Review")
    document.add_paragraph("October 2026")
    document.add_heading("9. Priority Capital Renewal List", 1)
    capital = document.add_table(rows=2, cols=3)
    for row, values in zip(capital.rows, (["Equipment Description", "End of Useful Life", "Summary"],
                                          ["Synthetic renewal item", "2030", "Synthetic note"])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.add_paragraph("Contract Asset End of Useful Life Schedule")
    document.add_paragraph("Synthetic covered assets sorted by year; 1 of 1 is past its life as of October 2026.")
    schedule = document.add_table(rows=2, cols=4)
    for row, values in zip(schedule.rows, (["Facility", "Asset", "Designation", "End of Useful Life"],
                                           [profile.facilities[0].title, "Synthetic boiler", "B-1", "1999"])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    document.add_heading("11. Training Summary", 1)
    document.add_paragraph("Training provided")
    document.add_paragraph("A synthetic operator completed a synthetic course in October 2026.")
    document.add_paragraph("Contract Asset List was reviewed during synthetic operator training.")
    document.add_paragraph("Contract Asset List – Synthetic Exhibit, Covered Equipment")
    assets = document.add_table(rows=2, cols=5)
    for row, values in zip(assets.rows, (["#", "Description", "Campus", "Designation", "End of Useful Life"],
                                         ["1", "Synthetic pump", profile.facilities[0].title, "P-1", "2031"])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    roster = document.add_table(rows=2, cols=3)
    for row, values in zip(roster.rows, (["Attendee", "Course", "Completed"],
                                         ["Synthetic operator", "Synthetic course", "2026-10-20"])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "synthetic-starting.docx"
    document.save(path)
    inspection = inspect_docx(Path(path))
    table = next(item for item in inspection.items if item.kind == "table" and item.rows[0][0] == "#")
    attendance = next(item for item in inspection.items if item.kind == "table" and item.rows[0][0] == "Attendee")
    texts = {item.text: item.id for item in inspection.items if item.kind == "text"}
    heading = texts["Contract Asset List – Synthetic Exhibit, Covered Equipment"]
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 11))
    plans = automatic_section_plans(inspection, analysis, profile=profile, period=ReportPeriod(2026, 11))
    training = plans["training"]
    assert training["approved"]
    assert {table.id, heading} <= set(training["selected"])
    assert attendance.id not in training["selected"]  # Monthly work after the list starts fresh.
    # Training prose, including prose that names the list, still starts fresh.
    for prose in ("A synthetic operator completed a synthetic course in October 2026.",
                  "Contract Asset List was reviewed during synthetic operator training."):
        assert texts[prose] not in training["selected"]
    # The covered-asset schedule keeps its standing title; a caption holding
    # a month's count stays with the earlier report.
    title = texts["Contract Asset End of Useful Life Schedule"]
    assert plans["capital"]["destinations"][title] == "end_of_life" and title in plans["capital"]["selected"]
    caption = next(i for t, i in texts.items() if t.startswith("Synthetic covered assets"))
    assert caption not in plans["capital"]["selected"]
    mapped, _ = build_starting_import(path, inspection, (p for p in plans.values() if p["approved"]),
                                      profile=profile, period=ReportPeriod(2026, 11))
    block = next(b for b in mapped.blocks if b.key == "training_summary")
    assert [t.rows for t in block.extra_tables] == [(("1", "Synthetic pump", profile.facilities[0].title,
                                                      "P-1", "2031"),)]
    assert block.text == "Contract Asset List – Synthetic Exhibit, Covered Equipment"
    assert block.extra_tables[0].lead == block.text  # It follows this month's training pages.
    # Rolling the saved report into the next month keeps the list and title.
    from app.monthly_report_model import ReportDraft, known_sections
    from app.monthly_report_setup import new_month_draft
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Editor", known_sections(), (block,))
    rolled = next(b for b in new_month_draft(draft, ReportPeriod(2026, 12)).blocks if b.key == "training_summary")
    assert [t.rows for t in rolled.extra_tables] == [t.rows for t in block.extra_tables]
    assert rolled.text == block.text


def test_a_split_list_follows_the_pictures_as_one_piece():
    from app.monthly_report_docx import _after_pictures, _follow_anchors
    document = Document()
    picture = document.add_paragraph("Synthetic training page")
    title = document.add_paragraph("Contract Asset List")
    first, second = document.add_table(rows=1, cols=1), document.add_table(rows=1, cols=1)
    body = document.element.body
    body.remove(title._p); body.remove(first._tbl); body.remove(second._tbl)
    picture._p.addprevious(title._p)
    body.append(first._tbl); body.append(second._tbl)
    tables = [ReportTable(("A",), (), "one"), ReportTable(("A",), (), "two")]
    from app.monthly_report_model import AnchoredTable
    tables = [AnchoredTable(t.columns, t.rows, t.reference, "Contract Asset List", "Contract Asset List")
              for t in tables]
    placed = [(("Contract Asset List", [first._tbl]), tables[0]), (("Contract Asset List", [second._tbl]), tables[1])]
    _follow_anchors([title._p], placed)
    _after_pictures([title._p], [picture._p], placed)
    order = list(body)
    assert order.index(picture._p) < order.index(title._p) < order.index(first._tbl) < order.index(second._tbl)


def test_titled_asset_tables_follow_the_pictures_in_source_order():
    from app.monthly_report_docx import _after_pictures, _follow_anchors
    from app.monthly_report_model import AnchoredTable
    document = Document()
    body = document.element.body
    first_title = document.add_paragraph("Contract Asset List")
    second_title = document.add_paragraph("Contract Asset End of Useful Life Schedule")
    picture = document.add_paragraph("Synthetic training page")
    first, second = document.add_table(rows=1, cols=1), document.add_table(rows=1, cols=1)
    placed = [(("Contract Asset List", [first._tbl]),
               AnchoredTable(("A",), (), "one", "Contract Asset List", "Contract Asset List")),
              (("Contract Asset End of Useful Life Schedule", [second._tbl]),
               AnchoredTable(("A",), (), "two", "Contract Asset End of Useful Life Schedule",
                             "Contract Asset End of Useful Life Schedule"))]
    texts = [first_title._p, second_title._p]
    _follow_anchors(texts, placed)
    _after_pictures(texts, [picture._p], placed)
    order = list(body)
    assert (order.index(picture._p) < order.index(first_title._p) < order.index(first._tbl)
            < order.index(second_title._p) < order.index(second._tbl))


def test_a_table_moved_under_its_heading_keeps_with_it():
    from app.monthly_report_docx import _follow_anchors
    document = Document()
    heading = document.add_paragraph("Synthetic list title")
    table = document.add_table(rows=1, cols=1)
    _follow_anchors([heading._p], [(("Synthetic list title", [table._tbl]), None)])
    assert heading._p.pPr.find(qn("w:keepNext")) is not None
    assert heading._p.getnext() is table._tbl


def test_a_list_title_whose_table_does_not_carry_starts_fresh(tmp_path):
    """A title carries only with the asset table it heads; alone it would print as an orphan."""
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_paragraph(profile.facilities[0].title)
    document.add_paragraph("Operations and Maintenance Monthly Review")
    document.add_paragraph("October 2026")
    document.add_heading("11. Training Summary", 1)
    document.add_paragraph("A synthetic operator completed a synthetic course in October 2026.")
    document.add_paragraph("Contract Asset List – Synthetic Exhibit, Covered Equipment")
    table = document.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, (["Description", "Campus"], ["Synthetic pump", profile.facilities[0].title])):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "synthetic-starting.docx"
    document.save(path)
    inspection = inspect_docx(Path(path))
    heading = next(item.id for item in inspection.items
                   if item.kind == "text" and item.text.startswith("Contract Asset List"))
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 11))
    training = automatic_section_plans(inspection, analysis, profile=profile,
                                       period=ReportPeriod(2026, 11))["training"]
    assert heading not in training["selected"]
    assert "standing_asset_list" not in training
