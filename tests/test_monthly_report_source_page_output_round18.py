"""F15c: reviewed mixed service/chemical page evidence survives native output.

Synthetic, deterministic intake and actual DOCX/LibreOffice PDF; no paid reader,
hosted journey, or claim about authentic files or Microsoft Word layout.
"""
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path

from docx import Document
from PIL import Image, ImageChops, ImageStat
import pymupdf as fitz
import pytest

from app import monthly_report_ai as ai
from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import pdf_converter
from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec,
    synthetic_profiles,
)
from app.monthly_report_render_compat import rendering_docx
from app.monthly_report_source_details import correct_source_details


PAGES = (
    ("SERVICE REPORT", "Valve inspected. Pressure 25.1 PSID; no repair approved."),
    ("SERVICE REPORT", "Fan tested. Vibration 2.4 mm/s; replacement pending."),
    ("WATER TREATMENT REPORT", "Chlorides 340 ppm. Correction pending."),
    ("WATER TREATMENT REPORT", "Conductivity 250 uS/cm. No chemical correction completed."),
    ("QUOTE TOTAL: $76543.21", "PRIVATE-CANARY-OMEGA; proposed replacement."),
)
CAPTIONS = tuple(
    f"Mixed evidence page {number} - 2026-09-12" for number in range(1, 5)
)


def _original():
    with fitz.open() as document:
        for index, (heading, text) in enumerate(PAGES):
            width, height = (612, 792) if index % 2 == 0 else (792, 612)
            page = document.new_page(width=width, height=height)
            page.insert_text((42, 48), heading, fontsize=18)
            page.insert_text((42, 82), text, fontsize=13)
            # Distinct large visual identity on each page, not just a caption.
            # Four corner markers also make gross cropping detectable.
            for x, y in ((24, 24), (width - 36, 24),
                         (24, height - 36), (width - 36, height - 36)):
                page.draw_rect(fitz.Rect(x, y, x + 12, y + 12), fill=(0, 0, 0))
            x = width * (.10 + (index % 3) * .28)
            y = height * (.26 + (index // 3) * .35)
            page.draw_rect(fitz.Rect(x, y, x + width * .19, y + height * .22),
                           fill=(0, 0, 0))
        return document.tobytes()


def _thumbnail(raw):
    with Image.open(BytesIO(raw)) as image:
        return image.convert("L").resize((96, 96), Image.Resampling.LANCZOS)


def _distance(left, right):
    return ImageStat.Stat(ImageChops.difference(left, right)).mean[0] / 255


@pytest.fixture
def reviewed_output(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "library"))

    def deny_paid(*args, **kwargs):
        pytest.fail("Deterministic page intake must not reserve paid reads")

    monkeypatch.setattr(ai, "reserve_call", deny_paid)
    profile = synthetic_profiles()[0]
    period = ReportPeriod(2026, 9)
    raw = _original()
    content, _ = sources.ingest(profile, "synthetic-mixed-evidence.pdf", raw)
    source = correct_source_details(
        content.source, profile, date(2026, 9, 12), profile.facilities[0].key)
    source = replace(source, classification="Reference only",
                     selected_pages=(1, 2, 3, 4),
                     captions=tuple(enumerate(CAPTIONS, 1)))
    source = replace(source, client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in (1, 2, 3, 4)))
    reviewed = replace(content, source=source)
    decisions = route_pages((reviewed, reviewed), profile, period=period)
    assert [(d.page, d.destination, d.action) for d in decisions] == [
        (1, "improvements", "ready"), (2, "improvements", "ready"),
        (3, "water_reports", "ready"), (4, "water_reports", "ready"),
        # A priced page is no longer blocked outright: it is simply not
        # selected here, and would print covered in a vendor section (#1780).
        (5, None, "excluded"),
    ]
    routes = tuple((d.source_id, d.destination, d.page)
                   for d in decisions if d.action == "ready")
    blocks = sources.prepare_pages(profile, (reviewed,), routes)
    assert tuple(b.key for b in blocks) == ("improvements", "water_reports")
    for block, numbers in zip(blocks, ((1, 2), (3, 4))):
        assert block.references == tuple(sources.source_reference(source, n) for n in numbers)
        assert block.asset_captions == tuple(CAPTIONS[n - 1] for n in numbers)
        assert len(block.asset_instances) == len(numbers)
        for ref, number in zip(block.asset_hashes, numbers):
            assert library.read_asset(profile.contract, profile.key, ref) == (
                sources.page_image(profile, reviewed, number).data)

    manual = "Independent manual note: no repair approved; correction remains pending."
    draft = ReportDraft(
        profile, period, "Synthetic Reviewer",
        (SectionSpec("activity", "2", "Monthly Activity", (
            BlockSpec("activity_summary", "rich_text", True),
            BlockSpec("improvements", "image_grid"))),
         SectionSpec("water", "3", "Water Treatment",
                     (BlockSpec("water_reports", "pdf_pages"),))),
        (ResolvedBlock("activity_summary", "This month", text=manual), *blocks),
        sources=(source,), synthetic=True,
    )
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, period).draft
    assert reopened == draft
    assert sources.source_bytes(profile, reopened.sources[0]) == raw
    original_images = [sources.page_image(profile, reviewed, n).data for n in range(1, 5)]
    excluded_image = sources.page_image(profile, reviewed, 5).data
    # Original identities are distinguishable even at thumbnail resolution.
    thumbnails = [_thumbnail(image) for image in (*original_images, excluded_image)]
    assert min(_distance(a, b) for i, a in enumerate(thumbnails)
               for b in thumbnails[i + 1:]) > .045
    docx = assemble_docx(
        reopened, acknowledged_fingerprint=reopened.fingerprint,
        asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref),
    )
    return raw, docx, original_images, thumbnails, manual


def test_reviewed_service_chemical_pages_survive_reopen_and_word(reviewed_output):
    raw, docx, images, thumbnails, manual = reviewed_output
    word = Document(BytesIO(docx))
    texts = ["".join(p.xpath(".//w:t/text()")) for p in word.element.body.xpath(".//w:p")]
    assert manual in texts
    assert [t for t in texts if t in CAPTIONS] == list(CAPTIONS)
    assert not any("PRIVATE-CANARY-OMEGA" in t or "76543.21" in t for t in texts)
    assert len(word.inline_shapes) == 4
    with fitz.open(stream=raw, filetype="pdf") as original:
        for index, shape in enumerate(word.inline_shapes):
            relationship = shape._inline.graphic.graphicData.pic.blipFill.blip.embed
            embedded = word.part.related_parts[relationship].blob
            # Compare the decoded raster identity, not an arbitrary relationship ID.
            assert _distance(_thumbnail(embedded), thumbnails[index]) < .005
            expected = original[index].rect
            assert shape.width / shape.height == pytest.approx(
                expected.width / expected.height, rel=.025)


def test_reviewed_service_chemical_pages_survive_ordinary_pdf(
        reviewed_output, monkeypatch, tmp_path):
    raw, docx, images, thumbnails, manual = reviewed_output
    path = tmp_path / "mixed-evidence.docx"
    path.write_bytes(rendering_docx(docx))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    converted = Path(pdf_converter.convert_to_pdf(path)).read_bytes()
    with fitz.open(stream=converted, filetype="pdf") as result, fitz.open(
            stream=raw, filetype="pdf") as original:
        texts = [" ".join(p.get_text().split()) for p in result]
        all_text = " ".join(texts)
        assert manual in all_text
        assert "PRIVATE-CANARY-OMEGA" not in all_text and "76543.21" not in all_text
        positions = [all_text.index(caption) for caption in CAPTIONS]
        assert all(all_text.count(caption) == 1 for caption in CAPTIONS)
        assert positions == sorted(positions)

        matched = {i: [] for i in range(5)}
        for page in result:
            for info in page.get_image_info(xrefs=True):
                if not info["xref"]:
                    continue
                picture = result.extract_image(info["xref"])
                thumb = _thumbnail(picture["image"])
                distances = [_distance(thumb, expected) for expected in thumbnails]
                index = min(range(5), key=distances.__getitem__)
                if distances[index] < .025:
                    matched[index].append((page.number, fitz.Rect(info["bbox"])))
        assert matched[4] == [], "Excluded priced/private source page leaked"
        for index, caption in enumerate(CAPTIONS):
            assert len(matched[index]) == 1, (caption, matched[index])
            number, rect = matched[index][0]
            assert caption in texts[number]
            assert result[number].rect.contains(rect)
            expected = original[index].rect
            assert rect.width / rect.height == pytest.approx(
                expected.width / expected.height, rel=.025)
