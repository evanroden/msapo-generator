"""Uploaded Activity photos need source scope before any prepared occurrence."""
from dataclasses import replace
from io import BytesIO

from PIL import Image, ImageDraw
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_uploads import included_pages, prepare_section_pages
from app.monthly_report_source_scope import correct_scope

PROFILE = synthetic_profiles()[0]
FACILITY = PROFILE.facilities[0]
PERIOD = ReportPeriod(2026, 11)


@pytest.fixture
def photo(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    img = Image.new("RGB", (480, 300), "navy")
    ImageDraw.Draw(img).rectangle((23, 38, 275, 180), fill="gold")
    out = BytesIO()
    img.save(out, format="PNG")
    raw = out.getvalue()
    content, _ = sources.ingest(PROFILE, "synthetic-progress-photo.png", raw)
    assert content.source.classification == "Improvement / training photo"
    assert not content.source.facility and not content.source.service_date
    assert content.source.needs_vision == (1,)
    return content, raw


def _image_review(content, site, date, *, client_review=True, scope=False):
    source = replace(content.source, facility=site, service_date=date, selected_pages=(1,),
                     captions=((1, "TEST: pump casing after inspection"),))
    if scope:
        source = correct_scope(source, PROFILE, (FACILITY.key,))
    if client_review:
        source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    return replace(content, source=source)


@pytest.mark.parametrize("site,date,problem", (
    (FACILITY.title, "2026-10-12", "outside this report month"),
    (FACILITY.title, "", "confirm the photo date"),
    ("", "2026-11-12", "confirm the photo site"),
    ("Other Synthetic Facility", "2026-11-12", "confirm the photo site"),
))
def test_photo_cannot_prepare_with_only_a_visual_receipt_when_scope_is_missing_or_wrong(photo, site, date, problem):
    content, raw = photo
    reviewed = _image_review(content, site, date)
    pair = (reviewed.source.id, 1)
    with pytest.raises(ValueError, match=problem):
        prepare_section_pages(PROFILE, (reviewed,), "improvements", {}, only_pages={pair}, period=PERIOD)
    assert sources.source_bytes(PROFILE, content.source) == raw


def test_editable_classification_cannot_bypass_activity_raster_scope(photo):
    content, _ = photo
    reviewed = _image_review(content, "", "2026-10-12")
    reclassified = replace(reviewed, source=replace(reviewed.source, classification="Vendor service"))
    with pytest.raises(ValueError, match="confirm the photo site"):
        prepare_section_pages(PROFILE, (reclassified,), "improvements", {}, period=PERIOD)
    wrong_month = _image_review(content, FACILITY.title, "2026-10-12")
    reclassified = replace(wrong_month, source=replace(wrong_month.source, classification="Vendor service"))
    with pytest.raises(ValueError, match="outside this report month"):
        prepare_section_pages(PROFILE, (reclassified,), "improvements", {}, period=PERIOD)


@pytest.mark.parametrize("explicit_scope", (False, True))
def test_current_exact_photo_and_caption_prepare_once_but_visual_receipt_still_required(photo, explicit_scope):
    content, raw = photo
    site = "" if explicit_scope else FACILITY.title
    no_receipt = _image_review(content, site, "2026-11-12", client_review=False, scope=explicit_scope)
    with pytest.raises(ValueError, match="Check page 1"):
        prepare_section_pages(PROFILE, (no_receipt,), "improvements", {}, period=PERIOD)
    reviewed = _image_review(content, site, "2026-11-12", scope=explicit_scope)
    result = prepare_section_pages(PROFILE, (reviewed,), "improvements", {}, period=PERIOD)
    block = result["improvements"]
    assert len(block.asset_hashes) == 1
    assert block.asset_captions == ("TEST: pump casing after inspection",)
    assert included_pages(result) == {(content.source.id, 1): {"improvements"}}
    assert not prepare_section_pages(PROFILE, (reviewed,), "improvements", result, period=PERIOD)
    assert sources.source_bytes(PROFILE, content.source) == raw


def test_reviewed_activity_photo_carries_its_caption_through_actual_word_and_pdf(photo, tmp_path):
    import shutil
    from docx import Document
    import pymupdf
    from app import monthly_report_library as library
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import BlockSpec, ReportDraft, SectionSpec

    if not (shutil.which("libreoffice") or shutil.which("soffice")):
        pytest.skip("Actual PDF conversion requires LibreOffice")
    content, _ = photo
    reviewed = _image_review(content, FACILITY.title, "2026-11-12")
    block = prepare_section_pages(PROFILE, (reviewed,), "improvements", {}, period=PERIOD)["improvements"]
    section = SectionSpec("activity", "2", "Monthly Activity", (BlockSpec("improvements", "pdf_pages"),))
    draft = ReportDraft(PROFILE, PERIOD, "Synthetic Reviewer", (section,), (block,), sources=(reviewed.source,))
    report = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                             asset_loader=lambda ref: library.read_asset(PROFILE.contract, PROFILE.key, ref))
    assert report.pdf, report.pdf_error
    word = Document(BytesIO(report.docx))
    assert len(word.inline_shapes) == 1
    assert sum("pump casing after inspection" in p.text for p in word.paragraphs) == 1
    with pymupdf.open(stream=report.pdf, filetype="pdf") as pdf:
        layout_occurrences = [(page.number, image) for page in pdf for image in page.get_image_info()
                              if image["width"] == 480 and image["height"] == 300]
        assert len(layout_occurrences) == 1
        page_index, image = layout_occurrences[0]
        page = pdf[page_index]
        assert "pump casing after inspection" in page.get_text()
        # The review keeps the whole original's 8:5 framing.
        rect = pymupdf.Rect(image["bbox"])
        assert rect.width / rect.height == pytest.approx(8 / 5, rel=0.02)
        page.get_pixmap(matrix=pymupdf.Matrix(1.15, 1.15), alpha=False).save(tmp_path / "synthetic-photo-output.png")
