"""Issue #1634: one two-site synthetic for Activity/Maintenance assembly.

Invented data only. October reference rolls into November; November records
cover Example Alpha only. Example Beta has no input, which must stay explicit
and distinct from a confirmed covered month with zero work orders.
"""
from dataclasses import replace
from datetime import date
from io import BytesIO
import re

from docx import Document
from openpyxl import Workbook
from PIL import Image, ImageDraw
import pymupdf
import pytest

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import monthly_report_work_order_review_flow as flow
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import generate_report
from app.monthly_report_maintenance_workflow import check_binding, publish as publish_maintenance
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable,
    ResolvedBlock, default_sections,
)
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_setup import start_report_month
from app.monthly_report_source_scope import contribution_receipt
from app.monthly_report_source_status import source_manager_status
from app.monthly_report_vendor_excerpt import reviewed_excerpt_candidates
from app.monthly_report_work_order_counts import count_reviewed_work_orders
from app.monthly_report_work_order_coverage import restore_decision, summarize_coverage
from app.monthly_report_work_order_csv import work_order_evidence
from conftest import requires_libreoffice
from test_monthly_inspection_report_section import only_in, pdf_sections, word_sections

PROFILE = ReportProfile(
    "Invented two-site contract", "two-site-1634", "Example Alpha and Example Beta",
    (Facility("alpha", "Example Alpha", ("Alpha",)),
     Facility("beta", "Example Beta", ("Beta",))), scope_type="multi_site")
PERIOD = ReportPeriod(2026, 11)
CAPTION = "A-102 feed pump after repair, Example Alpha, 2026-11-06"
MANUAL = "Editor note: Alpha pump work was reviewed with the November records."
INCIDENT = ("Findings: The synthetic feed pump stalled on November 12. "
            "Operational impact was not recorded.")
VENDOR = "Actions: Replaced the synthetic October gasket."
CSV = (
    b"Work Order,Site,Received Date,Closed Date,Status,Type,Area,Description,Asset Tag,Performed By\n"
    b"A-101,Alpha,2026-11-03,2026-11-05,Closed,PM,Plant,Inspect air handler,AHU-1,ENFRA\n"
    b"A-102,Alpha,2026-11-04,2026-11-06,Closed,Repair,Plant,Repair feed pump,P-1,ENFRA\n"
    b"A-102,Alpha,2026-11-04,2026-11-06,Closed,Repair,Plant,Repair feed pump,P-1,ENFRA\n"
    b"A-103,Alpha,2026-11-10,,Open,Repair,Roof,Check roof drain,D-1,ENFRA\n"
    b"A-105,Alpha,2026-11-15,2026-11-16,Closed,Repair,Plant,Vendor chiller service,CH-1,Leased staff\n"
    b"A-106,Alpha,2026-11-20,,Open,PM,Plant,Inspect generator,G-1,ENFRA\n"
    b"A-090,Alpha,2026-10-20,2026-10-22,Closed,Repair,Plant,October lookalike pump,P-9,ENFRA\n"
)


def _photo(name, color):
    image = Image.new("RGB", (480, 300), color)
    ImageDraw.Draw(image).rectangle((23, 38, 275, 180), fill="gold")
    out = BytesIO()
    image.save(out, format="PNG")
    content, _ = sources.ingest(PROFILE, name, out.getvalue())
    assert content.source.classification == "Improvement / training photo"
    return content


def _reviewed_photo(content, *, facility, service_date, caption):
    source = replace(content.source, facility=facility, service_date=service_date,
                     selected_pages=(1,), captions=((1, caption),))
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    return replace(content, source=source)


def _incident():
    with pymupdf.open() as pdf:
        for day, lines in (
                ("2026-11-12", ("Findings: The synthetic feed pump stalled on November 12.",
                                "Operational impact was not recorded.")),
                ("2026-10-30", ("Findings: October stale incident canary.",))):
            page = pdf.new_page()
            for index, line in enumerate(
                    ("Equipment Incident Technical Record", f"Service date: {day}",
                     "Facility: Example Alpha")):
                page.insert_text((40, 45 + 18 * index), line, fontsize=10)
            page.insert_text((40, 125), "\n".join(lines), fontsize=10)
        raw = pdf.tobytes()
    content, _ = sources.ingest(PROFILE, "synthetic-incident.pdf", raw)
    source = replace(content.source, classification="Reference only",
                     service_date="2026-11-12", facility="Example Alpha",
                     selected_pages=())
    return replace(content, source=source)


def _october_vendor():
    """Last month's held vendor page, which has one passage a person may use."""
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        for index, line in enumerate(("Vendor service report", "Service date: 2026-10-14",
                                      "Facility: Example Alpha", VENDOR, "Bank account: 000000000")):
            page.insert_text((40, 45 + 18 * index), line, fontsize=10)
        raw = pdf.tobytes()
    content, _ = sources.ingest(PROFILE, "synthetic-october-vendor.pdf", raw)
    return replace(content, source=replace(
        content.source, classification="Vendor service", service_date="2026-10-14",
        facility="Example Alpha", selected_pages=()))


def _compact(text):
    return re.sub(r"\s+", "", text)


@requires_libreoffice
@pytest.mark.parametrize("incident_section", ("activity_summary", "equipment_issues"))
def test_two_site_november_assembly_from_october_reference(tmp_path, monkeypatch, incident_section):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app import pdf_converter
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(pdf_converter, "PDF_BACKEND", "libreoffice")

    # October reference: prior prose, count placeholders and an accepted
    # vendor passage never promote, nor does re-supplying the same page.
    vendor, prior = _october_vendor(), ReportPeriod(2026, 10)
    passage, = reviewed_excerpt_candidates(vendor.source, PROFILE, prior)
    assert passage.text == VENDOR and not reviewed_excerpt_candidates(vendor.source, PROFILE, PERIOD)
    october = ReportDraft(PROFILE, prior, "Synthetic AM",
                          default_sections(), (
        ResolvedBlock("work_orders", "This month", extra_tables=(
            ReportTable(("Work order", "Site"), (("OCT-1", "alpha"),), "october-ref"),)),
        ResolvedBlock("activity_summary", "This month",
                      text="October prose placeholder: [insert count] 99 total, 98 completed.\n\n" + VENDOR,
                      references=(passage.reference, contribution_receipt(
                          passage.reference, PROFILE, prior, "activity_summary",
                          text=VENDOR, source=vendor.source))),
        ResolvedBlock("service_calls", "This month", text="October maintenance prose."),
    ), sources=(vendor.source,), synthetic=True)
    rolled = start_report_month(october, PERIOD)
    rolled_blocks = {block.key: block for block in rolled.blocks}
    assert rolled_blocks["activity_summary"].text == ""
    assert not rolled_blocks["activity_summary"].references and not rolled.sources
    assert rolled_blocks["service_calls"].text == ""
    assert all(not table.rows for table in rolled_blocks["work_orders"].extra_tables)

    # November evidence: Alpha records only, plus held photo/incident controls.
    records, _ = sources.ingest(PROFILE, "synthetic-november-alpha.csv", CSV)
    incident = _incident()
    proposal, = reviewed_excerpt_candidates(incident.source, PROFILE, PERIOD)
    assert proposal.text == INCIDENT and "not recorded" in proposal.text
    approved_photo = _reviewed_photo(
        _photo("synthetic-a102-photo.png", "navy"),
        facility="Example Alpha", service_date="2026-11-06", caption=CAPTION)
    unscoped_photo = _reviewed_photo(
        _photo("synthetic-unscoped-photo.png", "purple"),
        facility="", service_date="2026-11-07", caption="Unscoped photo canary")
    wrong_month_photo = _reviewed_photo(
        _photo("synthetic-october-photo.png", "teal"),
        facility="Example Alpha", service_date="2026-10-06",
        caption="October photo canary")
    with pytest.raises(ValueError, match="confirm the photo site"):
        prepare_section_pages(PROFILE, (unscoped_photo,), "improvements", {}, period=PERIOD)
    with pytest.raises(ValueError, match="outside this report month"):
        prepare_section_pages(PROFILE, (wrong_month_photo,), "improvements", {}, period=PERIOD)
    photo_block = prepare_section_pages(
        PROFILE, (approved_photo,), "improvements", {}, period=PERIOD)["improvements"]
    assert len(photo_block.asset_hashes) == 1
    assert photo_block.asset_captions == (CAPTION,)
    assert not prepare_section_pages(
        PROFILE, (approved_photo,), "improvements",
        {"improvements": photo_block}, period=PERIOD)

    contents = (records, incident, approved_photo, unscoped_photo, wrong_month_photo, vendor)
    printed = {"activity", "maintenance"} | ({"issues"} if incident_section == "equipment_issues" else set())
    draft = replace(
        rolled, sections=tuple(section for section in default_sections() if section.key in printed),
        blocks=(rolled_blocks["work_orders"], rolled_blocks["activity_summary"],
                photo_block, rolled_blocks["service_calls"],
                ResolvedBlock("equipment_issues", "This month")),
        sources=tuple(content.source for content in contents))

    # Review only eligible Alpha rows: exclude the exact duplicate copy and
    # the October lookalike; the remaining A-102 is the one counted job.
    bundle = flow.prepare_bundle(draft, records)
    draft = flow.store_bundle(draft, bundle)
    review = flow.restored_group(bundle, bundle["groups"][0])
    duplicate = [row for row in review.rows if row.work_order == "A-102"][1]
    lookalike = next(row for row in review.rows if row.work_order == "A-090")
    bundle = flow.change_row(bundle, 0, duplicate.key, {}, excluded=True)
    bundle = flow.change_row(bundle, 0, lookalike.key, {}, excluded=True)
    draft = flow.store_bundle(draft, bundle, expected_revision=flow.revision(
        flow.saved_bundle(draft, records.source.id, "workorders")))
    bundle = flow.confirm_coverage(
        draft, bundle, table_number=1, site="alpha", start_month="2026-11",
        end_month="2026-11", confirmed=True,
        evidence="Synthetic AM confirmed this export is complete for Example Alpha in November 2026.")
    draft = flow.store_bundle(draft, bundle, expected_revision=flow.revision(
        flow.saved_bundle(draft, records.source.id, "workorders")))
    review = flow.restored_group(bundle, bundle["groups"][0])

    counts = count_reviewed_work_orders(
        review, approved_revision=review.revision, period=PERIOD,
        selected_sites=("alpha", "beta"))
    assert (counts.overall.total, counts.overall.completed, counts.overall.open) == (5, 3, 2)
    assert [(group.key, group.total, group.completed, group.open)
            for group in counts.work_types] == [
        ("PM", 2, 1, 1), ("Non-PM", 3, 2, 1), ("unknown", 0, 0, 0)]
    assert [(group.key, group.total) for group in counts.sites] == [("alpha", 5), ("beta", 0)]
    assert [item.disposition for item in counts.dispositions] == [
        "counted", "counted", "excluded", "counted", "counted", "counted", "excluded"]
    summary_rows = counts.summary_table().rows
    assert summary_rows[0] == ("All reviewed rows in scope", "5", "3", "2")
    assert all("Beta" not in row[0] and "beta" not in row[0] for row in summary_rows)

    evidence, = work_order_evidence(records, PERIOD, PROFILE)
    assert (evidence.total, evidence.completed, evidence.open) == (5, 3, 2)
    assert [row[0] for row in evidence.rows] == ["A-101", "A-102", "A-103", "A-105", "A-106"]
    # Beta is explicitly incomplete in the cited Activity sentence, not zero.
    assert "Example Beta" in evidence.text
    assert "incomplete, not confirmed zero" in evidence.text

    # Coverage: Alpha confirmed complete; Beta no-input is unknown, while a
    # separate affirmative Beta confirmation is a real covered zero.
    decisions = tuple(restore_decision(item) for item in bundle["coverage"])
    alpha_coverage, = summarize_coverage(
        review, decisions, contract=PROFILE.contract, profile_key=PROFILE.key,
        site="alpha", months=("2026-11",), as_of=date(2026, 12, 1))
    assert alpha_coverage.covered
    assert (alpha_coverage.total, alpha_coverage.completed, alpha_coverage.open,
            alpha_coverage.pm, alpha_coverage.non_pm) == (5, 3, 2, 2, 3)
    beta_coverage, = summarize_coverage(
        review, (), contract=PROFILE.contract, profile_key=PROFILE.key,
        site="beta", months=("2026-11",), as_of=date(2026, 12, 1))
    assert not beta_coverage.covered and beta_coverage.total is None
    confirmed_bundle = flow.confirm_coverage(
        draft, bundle, table_number=1, site="beta", start_month="2026-11",
        end_month="2026-11", confirmed=True,
        evidence="Synthetic AM confirmed a complete Example Beta export with no November work orders.")
    beta_decisions = tuple(restore_decision(item) for item in confirmed_bundle["coverage"]
                           if item["site"] == "beta")
    confirmed_beta, = summarize_coverage(
        review, beta_decisions, contract=PROFILE.contract, profile_key=PROFILE.key,
        site="beta", months=("2026-11",), as_of=date(2026, 12, 1))
    assert confirmed_beta.covered
    assert (confirmed_beta.total, confirmed_beta.completed, confirmed_beta.open,
            confirmed_beta.pm, confirmed_beta.non_pm) == (0, 0, 0, 0, 0)

    # Assembly model: the accepted summary goes to Activity, in-house jobs to
    # Maintenance, and vendor work to its own Activity table. The row-sample
    # publication of the same IDs would double-count them and stays blocked.
    blocks = {block.key: block for block in draft.blocks}
    draft = publish_maintenance(
        draft, bundle, expected_revision=flow.revision(bundle), index=0, confirmed=True,
        expected_blocks={key: blocks[key].fingerprint
                         for key in ("work_orders", "service_calls")})
    assert check_binding(draft) is None
    saved = flow.saved_bundle(draft, records.source.id, "workorders")
    before = draft.fingerprint
    with pytest.raises(ValueError, match="same site and work-order ID"):
        flow.publish_bundle(
            draft, saved, expected_revision=flow.revision(saved),
            expected_block=next(block for block in draft.blocks
                                if block.key == "work_orders").fingerprint)
    assert draft.fingerprint == before
    blocks = {block.key: block for block in draft.blocks}
    activity_tables = blocks["work_orders"].extra_tables
    assert all(not table.rows for table in activity_tables
               if table.columns[:2] == ("Work order", "Site")
               and len(table.columns) == 2)
    vendor_table = next(table for table in activity_tables
                        if "Performer category" in table.columns)
    assert [row[0] for row in vendor_table.rows] == ["A-105"]
    assert vendor_table.rows[0][1] == "Example Alpha"
    maintenance_rows = [row for table in blocks["service_calls"].extra_tables
                        for row in table.rows]
    assert [row[0] for row in maintenance_rows] == ["A-102"]
    assert maintenance_rows[0][2].startswith("Example Alpha")
    assert all("Beta" not in cell for block in blocks.values()
               for table in block.extra_tables for row in table.rows for cell in row)

    # Editable, cited Activity: totals + edited manual sentence, with the
    # tentative incident paragraph in the section the reviewer chose. Each is
    # source-bound; refresh/reopen preserve wording.
    summary = blocks["activity_summary"]
    totals_receipt = contribution_receipt(
        evidence.reference, PROFILE, PERIOD, "activity_summary",
        text=evidence.text, source=records.source, prior_block=summary)
    summary = replace(
        summary, text="\n\n".join((evidence.text, MANUAL)),
        references=(evidence.reference, totals_receipt))
    chosen = summary if incident_section == "activity_summary" else blocks["equipment_issues"]
    incident_receipt = contribution_receipt(
        proposal.reference, PROFILE, PERIOD, incident_section,
        text=proposal.text, source=incident.source, prior_block=chosen,
        purpose="incident-excerpt-v1")
    chosen = replace(chosen, text="\n\n".join(filter(None, (chosen.text, INCIDENT))),
                     references=(*chosen.references, proposal.reference, incident_receipt))
    written = {"activity_summary": summary, chosen.key: chosen}
    draft = replace(draft, blocks=tuple(written.get(block.key, block) for block in draft.blocks))
    summary = written["activity_summary"]

    library.save_profile(PROFILE, expected_revision=0,
                         actor="Synthetic AM", confirmed=True)
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(PROFILE.contract, PROFILE.key, PERIOD).draft
    assert reopened == draft
    saved = flow.saved_bundle(reopened, records.source.id, "workorders")
    blocks = {block.key: block for block in reopened.blocks}
    refreshed = publish_maintenance(
        reopened, saved, expected_revision=flow.revision(saved), index=0,
        confirmed=True,
        expected_blocks={key: blocks[key].fingerprint
                         for key in ("work_orders", "service_calls")})
    assert refreshed == reopened
    assert next(block for block in refreshed.blocks
                if block.key == "activity_summary").text == summary.text
    assert summary.text.count(evidence.text) == 1
    assert sources.source_bytes(PROFILE, records.source) == CSV

    # Every file was received; being placed is a separate state for each, and
    # the ones that were not placed say why or stay simply not included.
    states = {item.source_id: item for item in source_manager_status(reopened, contents)}
    placed = {content.source.id: set(states[content.source.id].destinations) for content in contents}
    assert placed == {
        records.source.id: {"activity_summary", "work_orders", "service_calls"},
        incident.source.id: {incident_section}, approved_photo.source.id: {"improvements"},
        unscoped_photo.source.id: set(), wrong_month_photo.source.id: set(), vendor.source.id: set()}
    assert states[unscoped_photo.source.id].reason == "Check the source facility."
    assert states[wrong_month_photo.source.id].reason == "Check the source reporting date."
    assert states[vendor.source.id].summary == "Not included"

    # Actual previews, Word and PDF match the accepted data, once per placement.
    load = lambda ref: library.read_asset(PROFILE.contract, PROFILE.key, ref)  # noqa: E731
    package = generate_report(
        reopened, acknowledged_fingerprint=reopened.fingerprint, asset_loader=load)
    assert package.docx and package.pdf and not package.pdf_error
    word = Document(BytesIO(package.docx))
    assert len(word.inline_shapes) == 1
    # The caption is baked into the single photo-page raster; the extracted
    # Word image is exactly that captioned render, not a bare photo.
    from app.monthly_report_asset_layout import photo_run
    from app.monthly_report_visuals import photo_page
    improvements = next(block for block in reopened.blocks
                        if block.key == "improvements")
    captioned = photo_page(
        photo_run(improvements, (0,)),
        lambda ref: library.read_asset(PROFILE.contract, PROFILE.key, ref), 0)
    from zipfile import ZipFile
    with ZipFile(BytesIO(package.docx)) as archive:
        media = [name for name in archive.namelist()
                 if name.startswith("word/media/")]
        assert len(media) == 1
        assert archive.read(media[0]) == captioned
    previews = {key: "\n".join(word_sections(section_preview_docx(reopened, key, asset_loader=load)).values())
                for key in printed}
    homes = (("maintenance", "Maintenance", "Repair feed pump"), ("activity", "Activity", "Vendor chiller service"),
             ("activity", "Activity", MANUAL),
             ("issues", "Equipment Performance Issues", INCIDENT) if "issues" in printed
             else ("activity", "Activity", INCIDENT))
    for key, title, phrase in homes:
        only_in(word_sections(package.docx), title, phrase)
        only_in(pdf_sections(package.pdf), title, phrase)
        assert {name for name, text in previews.items() if phrase in text} == {key}
    word_text = "\n".join(
        [paragraph.text for paragraph in word.paragraphs]
        + [cell.text for table in word.tables for row in table.rows for cell in row.cells])
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
        pdf_images = [image for page in pdf for image in page.get_image_info()]
    assert len(pdf_images) == 1
    for label, text in (("Word", word_text), ("PDF", pdf_text)):
        compact = _compact(text)
        # A-102 appears once as text in Maintenance (its caption is in the
        # photo raster above); counted PM/open jobs are in the totals, not
        # duplicated as rows.
        for identity, expected in (("A-101", 0), ("A-102", 1), ("A-103", 0),
                                   ("A-105", 1), ("A-106", 0), ("A-090", 0),
                                   ("OCT-1", 0)):
            assert compact.count(identity) == expected, (label, identity)
        for phrase, expected in (
                ("5 total, 3 completed, 2 open", 1),
                ("No matching rows were counted for Example Beta from this upload", 1),
                ("incomplete, not confirmed zero", 1),
                (MANUAL, 1), (INCIDENT, 1),
                ("Repair feed pump", 1), ("Vendor chiller service", 1),
                ("Inspect air handler", 0), ("October prose", 0),
                ("99 total", 0), (VENDOR, 0), ("Unscoped photo canary", 0),
                ("October photo canary", 0), ("October stale incident canary", 0),
                ("October lookalike pump", 0)):
            assert compact.count(_compact(phrase)) == expected, (label, phrase)


HEADER = ("Work Order", "Site", "Received Date", "Status")
ALPHA = (("A-1", "Alpha", "2026-11-03", "Closed"), ("A-2", "Alpha", "2026-11-04", "Open"))
BETA = (("B-1", "Beta", "2026-11-05", "Closed"),)
BETA_ELSEWHERE = "Rows for Example Beta are on another worksheet of this file and are counted separately."
BETA_MISSING = ("No matching rows were counted for Example Beta from this upload; "
                "that site's activity is incomplete, not confirmed zero.")


def _workbook(*sheets):
    book = Workbook()
    book.remove(book.active)
    for number, (header, rows, hidden) in enumerate(sheets, 1):
        sheet = book.create_sheet(f"Invented {number}")
        for row in (header, *rows):
            sheet.append(row)
        sheet.sheet_state = "hidden" if hidden else "visible"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def _site_notes(tmp_path, monkeypatch, *sheets):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    content, _ = sources.ingest(PROFILE, "synthetic-november.xlsx", _workbook(*sheets))
    return [(item.total, item.text.split("Counts cover matching uploaded rows only.")[1].strip())
            for item in work_order_evidence(content, PERIOD, PROFILE)]


def test_each_site_on_its_own_worksheet_is_not_reported_missing(tmp_path, monkeypatch):
    assert _site_notes(tmp_path, monkeypatch, (HEADER, ALPHA, False), (HEADER, BETA, False)) == [
        (2, BETA_ELSEWHERE), (1, BETA_ELSEWHERE.replace("Beta", "Alpha"))]
    # Both sites on one worksheet need no site note at all.
    assert _site_notes(tmp_path, monkeypatch, (HEADER, ALPHA + BETA, False)) == [(3, "")]


@pytest.mark.parametrize("sheets", (
    pytest.param(((HEADER, ALPHA, False),), id="no-rows"),
    pytest.param(((HEADER, ALPHA + (("B-9", "Beta", "2026-11-06", "Open"),
                                    ("B-9", "Beta", "2026-11-07", "Closed")), False),),
                 id="conflicting-rows"),
    pytest.param(((HEADER, ALPHA, False), (HEADER, BETA, True)), id="hidden-worksheet"),
    pytest.param(((HEADER, ALPHA, False),
                  (("Work Order", "Received Date", "Status"),
                   (("X-1", "2026-11-06", "Open"),), False)), id="no-site-column"),
))
def test_site_without_counted_rows_stays_incomplete(tmp_path, monkeypatch, sheets):
    # The rows may exist but be held back, so the note never says they are
    # absent from the file, only that none were counted for the site.
    assert _site_notes(tmp_path, monkeypatch, *sheets)[0] == (2, BETA_MISSING)
