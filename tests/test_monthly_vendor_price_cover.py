"""A vendor's priced page prints with its prices covered; ENFRA's own pages keep them (#1780)."""
from dataclasses import replace
from io import BytesIO
import shutil
import subprocess
from zipfile import ZipFile

import pymupdf as fitz
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_price_cover import (
    cover_boxes, covers_prices, keeps_prices, needs_cover, paint_boxes, uncovered_price_assets,
)

PROFILE = synthetic_profiles()[0]
LINES = (
    "SYNTHETIC SERVICE REPORT",
    "Replaced the pump seal and tested the pump at 80 psi.",
    "Labor 3.0 hrs @ $95.00 $285.00",
    "Invoice total: 1,234.00",
)


def _pdf(lines=LINES, *, rotate=0, table=False):
    with fitz.open() as pdf:
        page = pdf.new_page()
        for number, line in enumerate(lines):
            page.insert_text((40, 60 + 20 * number), line)
        if table:
            page.insert_text((40, 200), "Part")
            page.insert_text((300, 200), "Unit Price")
            page.insert_text((40, 220), "Filter element")
            page.insert_text((300, 220), "45.00")
        page.set_rotation(rotate)
        return pdf.tobytes()


def _content(monkeypatch, tmp_path, raw, name="synthetic-vendor.pdf"):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    content, _ = sources.ingest(PROFILE, name, raw)
    source = replace(content.source, facility=PROFILE.facilities[0].title, selected_pages=(1,),
                     classification="Vendor service")
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    return replace(content, source=source)


def test_sections_that_cover_and_sections_that_keep_prices():
    # Section 5 is ENFRA's own in-house work; Accounts Receivable is billed to the client.
    assert keeps_prices("vendor_reports") and keeps_prices("accounts_receivable_pdf")
    # The asset tracker's replacement values are ENFRA's own figures.
    assert keeps_prices("end_of_life") and not covers_prices("end_of_life")
    for destination in ("improvements", "water_reports", "utility_analysis", "training_summary"):
        assert covers_prices(destination)
    assert not covers_prices("activity_summary")  # typed text keeps its own price rules


def test_every_price_on_the_page_gets_a_box_and_nothing_priced_is_left():
    with fitz.open(stream=_pdf(table=True), filetype="pdf") as pdf:
        page = pdf[0]
        boxes = cover_boxes(page, page.get_text())
        words = {word: fitz.Rect(w[:4]) for w in page.get_text("words") for word in (w[4],)}
    assert boxes
    covered = [fitz.Rect(box) for box in boxes]
    for price in ("$95.00", "$285.00", "1,234.00", "45.00"):
        assert any(box.contains(words[price]) for box in covered), price
    for kept in ("80", "pump", "seal", "Filter"):
        assert not any(box.intersects(words[kept]) for box in covered), kept


def test_the_box_is_solid_in_the_raster_itself():
    with fitz.open(stream=_pdf(), filetype="pdf") as pdf:
        page = pdf[0]
        boxes = cover_boxes(page, page.get_text())
        matrix = page.rotation_matrix * fitz.Matrix(2, 2)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        paint_boxes(pixmap, boxes, matrix)
        for box in boxes:
            rect = (fitz.Rect(box) * matrix).irect
            for x in range(rect.x0 + 1, rect.x1 - 1, 3):
                for y in range(rect.y0 + 1, rect.y1 - 1, 3):
                    assert pixmap.pixel(x, y) == (0, 0, 0)


def test_a_rotated_page_is_covered_where_the_price_prints():
    with fitz.open(stream=_pdf(rotate=90), filetype="pdf") as pdf:
        page = pdf[0]
        boxes = cover_boxes(page, page.get_text())
        matrix = page.rotation_matrix * fitz.Matrix(2, 2)
        pixmap = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        plain = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
        paint_boxes(pixmap, boxes, matrix)
        for box in boxes:
            rect = (fitz.Rect(box) * matrix).irect
            # The ink of the price sat inside the box before covering.
            assert any(plain.pixel(x, y) != (255, 255, 255)
                       for x in range(rect.x0, rect.x1) for y in range(rect.y0, rect.y1))
            assert pixmap.pixel((rect.x0 + rect.x1) // 2, (rect.y0 + rect.y1) // 2) == (0, 0, 0)


def test_a_price_the_page_does_not_show_in_its_text_cannot_be_covered():
    with fitz.open(stream=_pdf(LINES[:2]), filetype="pdf") as pdf:
        page = pdf[0]
        # The saved reading names a price that no printed word carries, as when
        # it came from a picture without line boxes.
        assert cover_boxes(page, page.get_text() + "\nInvoice total: $500.00") is None
        # With the picture's line and its box, that line is covered.
        box = (40, 300, 200, 320)
        assert box[0] - 1.5 == cover_boxes(page, page.get_text() + "\nInvoice total: $500.00",
                                           (("Invoice total: $500.00", box),))[-1][0]


def test_vendor_page_prepares_covered_and_enfra_page_keeps_its_prices(monkeypatch, tmp_path):
    raw = _pdf(table=True)
    content = _content(monkeypatch, tmp_path, raw)
    source = content.source
    reference = sources.source_reference(source, 1)
    activity, = sources.prepare_pages(PROFILE, (content,), ((source.id, "improvements", 1),))
    maintenance, = sources.prepare_pages(PROFILE, (content,), ((source.id, "vendor_reports", 1),))
    assert activity.asset_hashes == (sources.covered_page_asset(PROFILE, source, 1),)
    assert activity.asset_hashes != maintenance.asset_hashes
    assert needs_cover(source, 1, "improvements") and not needs_cover(source, 1, "vendor_reports")
    assert not uncovered_price_assets(PROFILE, source, 1, activity, reference)
    assert not uncovered_price_assets(PROFILE, source, 1, maintenance, reference)
    # The uncovered picture cannot stand in for the covered one in a vendor section.
    swapped = replace(activity, asset_hashes=maintenance.asset_hashes,
                      asset_provenance=((maintenance.asset_hashes[0], (reference,)),))
    assert uncovered_price_assets(PROFILE, source, 1, swapped, reference) == (0,)
    # The saved original is unchanged.
    assert sources.source_bytes(PROFILE, source) == raw


def test_uncovered_vendor_picture_blocks_the_report(monkeypatch, tmp_path):
    from app.monthly_report_asset_review import approve_all_assets
    from app.monthly_report_checks import preflight
    from app.monthly_report_model import BlockSpec, ReportDraft, SectionSpec

    content = _content(monkeypatch, tmp_path, _pdf())
    source = content.source
    reference = sources.source_reference(source, 1)
    kept, = sources.prepare_pages(PROFILE, (content,), ((source.id, "vendor_reports", 1),))
    covered, = sources.prepare_pages(PROFILE, (content,), ((source.id, "improvements", 1),))
    section = SectionSpec("activity", "2", "Monthly Activity", (BlockSpec("improvements", "pdf_pages"),))

    def draft(asset):
        block = approve_all_assets(replace(covered, asset_hashes=(asset,),
                                           asset_provenance=((asset, (reference,)),)))
        return ReportDraft(PROFILE, ReportPeriod(2026, 9), "Synthetic Editor", (section,), (block,),
                           sources=(source,))

    def priced(checks):
        return [check for check in checks if check.code == "pricing" and check.blocking]

    assert not priced(preflight(draft(covered.asset_hashes[0])))
    assert priced(preflight(draft(kept.asset_hashes[0])))


def test_word_file_holds_only_the_covered_picture_and_no_price_text(monkeypatch, tmp_path):
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import BlockSpec, ReportDraft, SectionSpec
    from app import monthly_report_library as library

    content = _content(monkeypatch, tmp_path, _pdf(table=True))
    source = content.source
    block, = sources.prepare_pages(PROFILE, (content,), ((source.id, "improvements", 1),))
    section = SectionSpec("activity", "2", "Monthly Activity", (BlockSpec("improvements", "pdf_pages"),))
    draft = ReportDraft(PROFILE, ReportPeriod(2026, 9), "Synthetic Editor", (section,), (block,),
                        sources=(source,))
    word = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                         asset_loader=lambda ref: library.read_asset(PROFILE.contract, PROFILE.key, ref))
    with ZipFile(BytesIO(word)) as package:
        media = [name for name in package.namelist() if name.startswith("word/media/")]
        assert len(media) == 1
        for name in package.namelist():
            if not name.startswith("word/media/"):
                part = package.read(name)
                for price in (b"95.00", b"285.00", b"1,234.00", b"45.00"):
                    assert price not in part, (name, price)
        picture = package.read(media[0])
    if shutil.which("tesseract"):
        read = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "6"],
                              input=picture, stdout=subprocess.PIPE, check=True).stdout.decode()
        assert "pump" in read.casefold()
        for price in ("95.00", "285.00", "1,234.00", "45.00"):
            assert price not in read


def _page(items):
    pdf = fitz.open()
    page = pdf.new_page()
    for x, y, text in items:
        page.insert_text((x, y), text)
    return pdf, page


def test_a_page_is_refused_when_any_price_in_its_text_has_no_box():
    """One placed price is not enough: every amount the text shows must be covered."""
    pdf, page = _page([(40, 60, "Invoice total: $95.00")])
    with pdf:
        assert cover_boxes(page, "Invoice total: $95.00\nInvoice total: $500.00") is None
        assert cover_boxes(page, page.get_text())


def test_an_amount_in_the_cell_after_its_currency_sign_is_covered():
    pdf, page = _page([(40, 60, "Total due"), (300, 60, "$"), (320, 60, "500")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        amount = next(word for word in page.get_text("words") if word[4] == "500")
        assert boxes and any(box[0] <= amount[0] and box[2] >= amount[2] for box in boxes)


def test_an_amount_on_the_line_after_its_currency_sign_is_covered():
    pdf, page = _page([(40, 60, "Balance $"), (40, 80, "500")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        amount = next(word for word in page.get_text("words") if word[4] == "500")
        assert boxes and any(box[1] <= amount[1] and box[3] >= amount[3] for box in boxes)


def test_a_currency_sign_whose_amount_cannot_be_placed_keeps_the_page_out():
    pdf, page = _page([(40, 60, "Balance"), (300, 60, "CAD"), (40, 100, "("), (40, 140, "500"),
                       (40, 180, ")")])
    with pdf:
        text = "Balance\nCAD\n(\n500\n)"
        assert cover_boxes(page, text) is None


def test_pictures_covered_under_an_older_rule_are_made_again():
    assert sources.COVERED_PURPOSE.endswith("-prices-covered-v3")


def test_the_asset_trackers_replacement_values_stay_visible(monkeypatch, tmp_path):
    from app.monthly_report_content_policy import page_allowed
    tracker = ("SYNTHETIC ASSET TRACKER - FOCUS CAMPUS", "Synthetic chiller  Replacement value: $250,000")
    content = _content(monkeypatch, tmp_path, _pdf(tracker), name="synthetic-tracker.pdf")
    assert not needs_cover(content.source, 1, "end_of_life")
    assert page_allowed(content.source, 1, profile=PROFILE, destination="end_of_life")
