"""Actual synthetic output preserves proposal decision and scope separately."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import zipfile

from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw
import pymupdf as fitz
import pytest

from app.monthly_report_docx import assemble_docx
from app.monthly_report_followups import confirmation, report_text
from app.monthly_report_import import inspect_docx, imported_draft
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_setup import new_month_draft
from app.monthly_report_start_import import (
    analyze_starting_report, automatic_section_plans, build_starting_import,
)
from tests.conftest import requires_libreoffice
from test_monthly_report_proposal_table_carryover import imported_proposals

PRICE_CANARIES = ("$12,321.98", "12,321.98", "$1200", "1200", "$2500", "2500")

# Content-bearing package parts. Theme/style parts are excluded: the stock
# Word theme itself contains "1200" as a substring (a:rot rev="1200000").
_CONTENT_PARTS = ("word/document.xml", "word/header", "word/footer",
                  "word/footnotes.xml", "word/comments.xml", "word/endnotes.xml")


def _package_text_canaries(raw):
    """Price canaries found in the emitted package's content-bearing XML."""
    hits = {}
    with zipfile.ZipFile(BytesIO(raw)) as package:
        for name in package.namelist():
            if not any(name == part or name.startswith(part) for part in _CONTENT_PARTS):
                continue
            text = package.read(name).decode("utf-8", "replace")
            found = tuple(canary for canary in PRICE_CANARIES if canary in text)
            if found:
                hits[name] = found
    return hits


def _package_media_names(raw):
    with zipfile.ZipFile(BytesIO(raw)) as package:
        return [name for name in package.namelist() if name.startswith("word/media/")]


def _priced_picture_source(tmp_path):
    """The imported_proposals source plus a priced picture in its section.

    The picture carries the price twice: as pixels (a vendor-quote image) and
    as alt text (descr/title). Same proposal table as imported_proposals.
    """
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · September 2026")
    doc.add_heading("11 Pending & Declined Proposals", 1)
    columns = ("Proposal ID", "Vendor", "Scope", "Status", "Submitted", "Review note", "Amount")
    pending = ("001", "Synthetic Controls", "Replace actuator; Status: Approved", "Pending",
               "2026-09-08", "Retain spare", "$1200")
    declined = ("001", "Synthetic Airflow", "Inspect damper\nDecision: Pending", "Declined",
                "2026-09-09", "Retain wiring", "$2500")
    rows = (pending, declined, pending)
    table = doc.add_table(rows=len(rows) + 1, cols=len(columns))
    for target, values in zip(table.rows, (columns, *rows)):
        for cell, value in zip(target.cells, values):
            cell.text = value
    image = Image.new("RGB", (600, 200), "white")
    ImageDraw.Draw(image).text((20, 80), "Vendor quote $12,321.98", fill="black")
    picture_bytes = BytesIO()
    image.save(picture_bytes, "PNG")
    picture_bytes.seek(0)
    picture = doc.add_picture(picture_bytes, width=Inches(4))
    picture._inline.docPr.set("descr", "Vendor quote $12,321.98")
    picture._inline.docPr.set("title", "Vendor quote $12,321.98")
    path = tmp_path / "synthetic-proposals-priced-picture.docx"
    doc.save(path)
    return path, profile


@requires_libreoffice
@pytest.mark.parametrize("native", [False, True])
def test_imported_proposals_keep_cells_and_decisions_in_word_pdf(tmp_path, monkeypatch, native):
    from app import pdf_converter
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    source, original, prior = imported_proposals(tmp_path)
    current = new_month_draft(prior, ReportPeriod(2026, 10))
    current = replace(current, follow_ups=tuple(replace(item,
        reviewed_fingerprint=confirmation(item, current.period)) for item in current.follow_ups))
    # Full deterministic validation stays mandatory for both output paths.
    plain = assemble_docx(current, acknowledged_fingerprint=current.fingerprint)
    raw = build_native_docx(current, source, section_key="proposals") if native else plain
    document = Document(BytesIO(raw))
    paragraphs = [p.text for p in document.paragraphs]
    expected = Counter(report_text(item) for item in current.follow_ups)
    # The existing renderer expresses a cell's newline as consecutive Word
    # paragraphs; its complete wording and occurrence count must still match.
    body_text = "\n".join(paragraphs)
    for text, count in expected.items():
        assert body_text.count(text) == count
    assert [item.status for item in current.follow_ups] == ["pending", "declined", "pending"]
    assert all("$1200" not in p and "$2500" not in p for p in paragraphs)
    assert not any("1200" in cell.text or "2500" in cell.text
                   for table in document.tables for row in table.rows for cell in row.cells)
    path = tmp_path / "proposals.docx"
    path.write_bytes(raw)
    pdf_path = pdf_converter.convert_to_pdf(path)
    pdf_bytes = pdf_path.read_bytes()
    label = "native" if native else "plain"
    target = Path(os.environ.get("INDEPENDENT_OUTPUT", str(tmp_path))) / "proposal-table-carryover"
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{label}.docx").write_bytes(raw)
    (target / f"{label}.pdf").write_bytes(pdf_bytes)
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        text = " ".join(" ".join(page.get_text().split()) for page in pdf)
        for value, count in expected.items():
            assert text.count(" ".join(value.split())) == count
        assert "1200" not in text and "2500" not in text
        for n, page in enumerate(pdf, 1):
            page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5)).save(target / f"{label}-page-{n}.png")
        pages = len(pdf)
    (target / f"{label}-manifest.json").write_text(json.dumps({
        "docx_sha256": sha256(raw).hexdigest(), "pdf_sha256": sha256(pdf_bytes).hexdigest(),
        "pages": pages, "proposal_occurrences": len(current.follow_ups),
        "source_unchanged": source.read_bytes() == original,
    }, indent=2))
    assert source.read_bytes() == original


@requires_libreoffice
@pytest.mark.parametrize("native", [False, True])
def test_priced_source_picture_stays_out_of_declined_proposal_output(tmp_path, monkeypatch, native):
    """#1170 gap (a): a priced source picture must not reach proposal output.

    The picture carries its price as image pixels and as alt text. Proposal
    artwork is monthly work and starts fresh, so the starting report never
    populates it; neither the plain nor the native renderer may reproduce
    it — or any price text — in the emitted package, even though the
    native renderer replays the same priced file.
    """
    from app import pdf_converter
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    priced_path, profile = _priced_picture_source(tmp_path)
    inspection = inspect_docx(priced_path)
    analysis = analyze_starting_report(inspection, profile, ReportPeriod(2026, 9), ())
    plans = automatic_section_plans(inspection, analysis)
    picture = next(i for i in inspection.items if i.kind == "image")
    # Proposal artwork is monthly work and starts fresh: the priced
    # picture is recorded as not carried over and can never populate.
    assert picture.id in plans["proposals"]["monthly_not_carried"]
    assert picture.id not in plans["proposals"]["selected"]
    mapped, _ = build_starting_import(priced_path, inspection, plans.values())
    assert not any("$" in str(c) for b in mapped.blocks if b.key == "proposals" for tb in b.extra_tables for r in tb.rows for c in r)  # carried, price column stripped
    # The September draft carries the reviewed proposal table as monthly
    # work (price column stripped, picture left out), as the monthly
    # editors would hold it.
    from app.monthly_report_import import MappedImport
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_sections import table_without_prices
    item = next(i for i in inspection.items if i.kind == "table")
    table, _ = table_without_prices(item)
    table = replace(table, reference=f"docx:{inspection.sha256}:{item.id}")
    mapped = MappedImport(
        blocks=(ResolvedBlock("proposals", "This month", extra_tables=(table,)),),
        overrides=(), assets=(), mapped_ids=(item.id,))
    draft = imported_draft(profile, ReportPeriod(2026, 9), "Synthetic Reviewer", mapped)
    block = next(b for b in draft.blocks if b.key == "proposals")
    assert len(block.extra_tables) == 1 and not block.asset_instances and not block.asset_hashes
    current = new_month_draft(draft, ReportPeriod(2026, 10))
    current = replace(current, follow_ups=tuple(replace(item,
        reviewed_fingerprint=confirmation(item, current.period)) for item in current.follow_ups))
    assert [item.status for item in current.follow_ups] == ["pending", "declined", "pending"]
    # Full deterministic validation stays mandatory for both output paths.
    plain = assemble_docx(current, acknowledged_fingerprint=current.fingerprint)
    raw = build_native_docx(current, priced_path, section_key="proposals") if native else plain
    assert _package_media_names(raw) == []
    assert _package_text_canaries(raw) == {}
    document = Document(BytesIO(raw))
    paragraphs = [p.text for p in document.paragraphs]
    expected = Counter(report_text(item) for item in current.follow_ups)
    body_text = "\n".join(paragraphs)
    for text, count in expected.items():
        assert body_text.count(text) == count
    assert all("$1200" not in p and "$2500" not in p for p in paragraphs)
    assert not any("1200" in cell.text or "2500" in cell.text
                   for table in document.tables for row in table.rows for cell in row.cells)
    path = tmp_path / "proposals-priced-picture.docx"
    path.write_bytes(raw)
    pdf_bytes = pdf_converter.convert_to_pdf(path).read_bytes()
    with fitz.open(stream=pdf_bytes, filetype="pdf") as pdf:
        text = " ".join(" ".join(page.get_text().split()) for page in pdf)
        for value, count in expected.items():
            assert text.count(" ".join(value.split())) == count
        assert not any(canary in text for canary in PRICE_CANARIES)
