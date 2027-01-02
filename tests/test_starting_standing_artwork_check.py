"""Pictures carried from last month's report skip the picture check (#1780 item 16).

Owner decisions: 31 Dec 2026, "Yes, drop it", for dividers and logos; 1 Jan
2027, "I can't think of a picture that would have a relevant price to be
checked and/or covered?", for every carried picture.
"""
from io import BytesIO

from docx import Document
from docx.shared import Inches
from PIL import Image

from app.monthly_report_asset_review import asset_fingerprint
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_start_import import (analyze_starting_report, automatic_section_plans,
                                             build_starting_import, is_standing_artwork)


def picture(colour, size):
    data = BytesIO()
    Image.new("RGB", size, colour).save(data, "PNG")
    return BytesIO(data.getvalue())


def source(tmp_path, month):
    document = Document()
    document.add_heading(synthetic_profiles()[0].facilities[0].title, 0)
    document.add_paragraph(month)
    document.add_picture(picture("navy", (600, 400)), width=Inches(4))
    shape = document.sections[0].header.paragraphs[0].add_run().add_picture(
        picture("green", (450, 70)), width=Inches(2))
    shape._inline.docPr.set("descr", "ENFRA company logo")
    document.add_heading("Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic inspection completed.")
    path = tmp_path / "synthetic-starting-report.docx"
    document.save(path)
    return path


def imported(tmp_path, month, period):
    path = source(tmp_path, month)
    inspection = inspect_docx(path)
    profile = synthetic_profiles()[0]
    analysis = analyze_starting_report(inspection, profile, period)
    plans = automatic_section_plans(inspection, analysis, profile=profile, period=period)
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=period)
    return {block.key: block for block in mapped.blocks}


def checked(block):
    return all(asset_fingerprint(block, index) in block.client_asset_reviews
               for index in range(len(block.asset_hashes)))


def test_every_picture_carried_from_last_month_skips_the_check(tmp_path):
    blocks = imported(tmp_path, "August 2026", ReportPeriod(2026, 9))
    assert blocks["brand_logo"].asset_hashes and checked(blocks["brand_logo"])
    assert blocks["cover_photo"].asset_hashes and checked(blocks["cover_photo"])


def test_another_months_report_keeps_the_check_except_for_dividers_and_logos(tmp_path):
    blocks = imported(tmp_path, "June 2026", ReportPeriod(2026, 9))
    assert checked(blocks["brand_logo"])
    assert blocks["cover_photo"].asset_hashes and not checked(blocks["cover_photo"])


def test_only_dividers_and_logos_count_as_standing_artwork():
    assert is_standing_artwork("divider_organization")
    assert is_standing_artwork("brand_logo") and is_standing_artwork("client_logo")
    for key in ("cover_photo", "org_chart", "business_hours_workflow", "contact_matrix"):
        assert not is_standing_artwork(key)
