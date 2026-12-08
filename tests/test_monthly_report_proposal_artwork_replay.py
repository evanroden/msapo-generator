"""F15b: reject priced artwork through reviewed replay and rendered output."""
from collections import Counter
from dataclasses import replace
from io import BytesIO
import re
from zipfile import ZipFile

from docx import Document
from PIL import Image, ImageDraw
import pymupdf as fitz
import pytest

from app import monthly_report_library as library, pdf_converter
from app.monthly_report_docx import assemble_docx
from app.monthly_report_followups import confirmation, report_text
from app.monthly_report_import import inspect_docx, imported_draft
from app.monthly_report_model import ReportPeriod
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_setup import new_month_draft
from app.monthly_report_start_import import (
    analyze_starting_report, automatic_section_plans, build_starting_import,
)
from test_monthly_report_proposal_table_outputs import _priced_picture_source
from tests.conftest import requires_libreoffice


def _marker_pixels(page):
    """Count saturated magenta pixels; source rendering is the positive control."""
    pix = page.get_pixmap(colorspace=fitz.csRGB, alpha=False)
    data = pix.samples
    return sum(r > 230 and g < 40 and b > 230
               for r, g, b in zip(data[0::3], data[1::3], data[2::3]))


def _mark_priced_picture(path):
    # Put the visual canary in the very same priced picture, not a separate
    # attachment. Leave its visible price and alt text intact.
    target = BytesIO()
    with ZipFile(path) as source, ZipFile(target, "w") as out:
        pictures = [n for n in source.namelist() if n.startswith("word/media/")]
        assert len(pictures) == 1
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == pictures[0]:
                with Image.open(BytesIO(data)) as original:
                    picture = original.convert("RGB")
                ImageDraw.Draw(picture).rectangle((20, 10, 300, 55), fill=(255, 0, 255))
                encoded = BytesIO()
                picture.save(encoded, format="PNG")
                data = encoded.getvalue()
            out.writestr(info, data)
    path.write_bytes(target.getvalue())



def _pdf_body_text(pages):
    """Compare complete proposal wording across physical lines and pages.

    Plain output can interpose running chrome at a page boundary. Remove
    only the known synthetic shell header and standalone page-number line
    for wording comparisons; price/artwork checks still scan raw pages.
    A literal hyphen at a line break can split an identifier or date.
    """
    lines = [line.strip() for page in pages for line in page.splitlines()
             if line.strip() and line.strip() != "ENFRA | Operations and Maintenance"
             and not re.fullmatch(r"Page \d+", line.strip())]
    text = "\n".join(lines)
    text = re.sub(r"(?<=SYN-)\n(?=Q714\b)", "", text)
    text = re.sub(r"(?<=2026-)\n(?=09-(?:\n)?0[89]\b)", "", text)
    text = re.sub(r"(?<=2026-09-)\n(?=0[89]\b)", "", text)
    return " ".join(text.split())


def test_pdf_body_text_rejoins_only_expected_layout_breaks():
    pages = ("Declined — Proposal ID: 001; reference SYN-\nPage 3",
             "ENFRA | Operations and Maintenance\nQ714; Submitted: 2026-\n09-\n09;\n"
             "Review note: retain synthetic bracket\nPage 4")
    expected = ("Declined — Proposal ID: 001; reference SYN-Q714; Submitted: "
                "2026-09-09; Review note: retain synthetic bracket")
    assert _pdf_body_text(pages) == expected
    assert expected not in _pdf_body_text((pages[0], pages[1].replace("Q714", "Q715")))
    assert expected not in _pdf_body_text((pages[0], pages[1].replace("retain synthetic bracket", "")))


@requires_libreoffice
@pytest.mark.parametrize("native", [False, True])
def test_reviewed_proposal_replay_excludes_priced_artwork_from_every_pdf_page(
        tmp_path, monkeypatch, native):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    path, profile = _priced_picture_source(tmp_path)
    document = Document(path)
    scope = "Inspect 17 dampers at 83 psi; reference SYN-Q714"
    document.tables[0].rows[2].cells[2].text = scope
    document.save(path)
    _mark_priced_picture(path)
    original = path.read_bytes()

    # Confirm the source contains a detectable raster canary after conversion.
    with fitz.open(pdf_converter.convert_to_pdf(path)) as source_pdf:
        assert sum(_marker_pixels(page) for page in source_pdf) > 100
    inspection = inspect_docx(path)
    september = ReportPeriod(2026, 9)
    analysis = analyze_starting_report(inspection, profile, september, ())
    plans = automatic_section_plans(inspection, analysis)
    picture = next(i for i in inspection.items if i.kind == "image")
    # Proposal artwork is monthly work and starts fresh: the priced
    # picture is recorded as not carried over and can never populate.
    assert picture.id in plans["proposals"]["monthly_not_carried"]
    assert picture.id not in plans["proposals"]["selected"]
    mapped, _ = build_starting_import(path, inspection, plans.values())
    assert not any("$" in str(c) for b in mapped.blocks if b.key == "proposals" for tb in b.extra_tables for r in tb.rows for c in r)  # carried, price column stripped
    # The September draft carries the reviewed proposal table as monthly
    # work (price column stripped, artwork left out).
    from app.monthly_report_import import MappedImport
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_sections import table_without_prices
    item = next(i for i in inspection.items if i.kind == "table")
    table, _ = table_without_prices(item)
    table = replace(table, reference=f"docx:{inspection.sha256}:{item.id}")
    mapped = MappedImport(
        blocks=(ResolvedBlock("proposals", "This month", extra_tables=(table,)),),
        overrides=(), assets=(), mapped_ids=(item.id,))
    prior = imported_draft(profile, september, "Synthetic Reviewer", mapped)
    block = next(b for b in prior.blocks if b.key == "proposals")
    assert len(block.extra_tables) == 1 and not block.asset_hashes
    october = new_month_draft(prior, ReportPeriod(2026, 10))
    assert [item.status for item in october.follow_ups] == ["pending", "declined", "pending"]
    first, declined, third = october.follow_ups
    assert len({first.key, declined.key, third.key}) == 3
    declined = replace(declined, text=declined.text + "; retain synthetic bracket",
                       evidence_note="Reviewed decline")
    october = replace(october, follow_ups=(replace(first, included=False),
                       replace(declined, reviewed_fingerprint=confirmation(declined, october.period)),
                       replace(third, reviewed_fingerprint=confirmation(third, october.period))))
    library.save_snapshot(october, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, october.period).draft
    assert reopened.follow_ups == october.follow_ups

    # Repeat the already-supplied source table on rollover, preserving the
    # deliberate omission and manual correction, then review for this month.
    following = new_month_draft(replace(reopened, blocks=prior.blocks), ReportPeriod(2026, 11))
    assert len(following.follow_ups) == 3
    assert [item.included for item in following.follow_ups] == [False, True, True]
    assert following.follow_ups[1].status == "declined"
    assert "retain synthetic bracket" in following.follow_ups[1].text
    assert not following.follow_ups[1].reviewed_fingerprint
    following = replace(following, follow_ups=tuple(
        replace(item, reviewed_fingerprint=confirmation(item, following.period))
        if item.included else item for item in following.follow_ups))
    expected = Counter(report_text(item) for item in following.follow_ups if item.included)
    plain = assemble_docx(following, acknowledged_fingerprint=following.fingerprint)
    raw = build_native_docx(following, path, section_key="proposals") if native else plain

    with ZipFile(BytesIO(raw)) as package:
        assert not [n for n in package.namelist() if n.startswith("word/media/")]
        for name in package.namelist():
            if name.endswith((".xml", ".rels")):
                data = package.read(name)
                assert b"12,321.98" not in data and b"12321.98" not in data, name
                assert b"$1200" not in data and b"$2500" not in data, name
    body = "\n".join(p.text for p in Document(BytesIO(raw)).paragraphs)
    for value, count in expected.items():
        assert body.count(value) == count
    assert scope in body
    output = tmp_path / "reviewed-proposal-artwork.docx"
    output.write_bytes(raw)
    with fitz.open(pdf_converter.convert_to_pdf(output)) as pdf:
        assert len(pdf) > 0
        text = _pdf_body_text(page.get_text() for page in pdf)
        for value, count in expected.items():
            assert text.count(" ".join(value.split())) == count, text
        assert scope in text
        assert "retain synthetic bracket" in text
        for page in pdf:
            assert not any(price in page.get_text()
                           for price in ("12,321.98", "12321.98", "1200", "2500"))
            assert not page.get_image_info()
            assert _marker_pixels(page) == 0
    assert path.read_bytes() == original
