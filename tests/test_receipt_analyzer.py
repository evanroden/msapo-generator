import json

import pymupdf as fitz
import pytest

from app.expense_report import (
    EXPENSE_SECTION_ENTERTAINMENT,
    EXPENSE_SECTION_MISC,
)
from app.receipt_analyzer import (
    RECEIPT_PROMPT,
    ReceiptAnalysisError,
    analyze_receipt,
    normalize_receipt_response,
)


def test_receipt_response_normalizes_editable_fields():
    result = normalize_receipt_response(
        """
        ```json
        {
          "merchant_name": "  Test Restaurant ",
          "transaction_date": "2026-08-10",
          "total_amount": "$1,234.50",
          "tax_amount": " 12.34 ",
          "currency": "usd",
          "suggested_description": "Business meal",
          "line_items": [
            {"description": "Guest meal", "amount": "600.00"},
            {"description": "Employee meal", "amount": "622.16"}
          ],
          "expense_section_guess": "entertainment",
          "confidence": "HIGH",
          "review_notes": ["Confirm attendee"]
        }
        ```
        trailing remark
        """
    )

    assert result.merchant_name == "Test Restaurant"
    assert result.transaction_date.isoformat() == "2026-08-10"
    assert result.total_amount == "1234.50"
    assert result.tax_amount == "12.34"
    assert result.currency == "USD"
    assert result.expense_section_guess == EXPENSE_SECTION_ENTERTAINMENT
    assert result.confidence == "high"
    assert result.review_notes == ["Confirm attendee"]
    assert [
        (item.description, item.amount) for item in result.line_items
    ] == [
        ("Guest meal", "600.00"),
        ("Employee meal", "622.16"),
    ]


def test_bad_hints_degrade_to_visible_manual_review():
    result = normalize_receipt_response(
        """{
          "merchant_name": "Parking",
          "transaction_date": "08/10/26",
          "total_amount": "subtotal only",
          "tax_amount": -4,
          "currency": "dollars",
          "suggested_description": null,
          "line_items": [
            {"description": "", "amount": "12.00"},
            {"description": "Usable item", "amount": "3.50"},
            {"description": "TOTAL", "amount": "18.00"},
            {"description": "Total Due", "amount": "18.00"},
            {"description": "Coupon", "amount": "2.00"},
            "not an object"
          ],
          "expense_section_guess": "meal",
          "confidence": "certain",
          "review_notes": "not a list"
        }"""
    )

    assert result.transaction_date is None
    assert result.total_amount == ""
    assert result.tax_amount == ""
    assert result.currency == ""
    assert result.suggested_description == "Parking"
    assert result.expense_section_guess == EXPENSE_SECTION_MISC
    assert result.confidence == "low"
    assert len(result.line_items) == 1
    assert result.line_items[0].description == "Usable item"
    assert result.line_items[0].amount == "3.50"
    assert "The receipt date could not be read reliably." in result.review_notes
    assert "Confirm the final amount paid." in result.review_notes
    assert "Confirm the receipt currency." in result.review_notes
    assert "One or more unreadable receipt-item rows were omitted." in result.review_notes


def test_detected_receipt_items_are_bounded_without_collapsing_repeated_items():
    line_items = [
        {"description": f"Repeated item {index % 3}", "amount": "1.00"}
        for index in range(65)
    ]
    result = normalize_receipt_response(json.dumps({"line_items": line_items}))

    assert len(result.line_items) == 60
    assert result.line_items[0].description == "Repeated item 0"
    assert result.line_items[3].description == "Repeated item 0"
    # Assert the FACTS the note has to carry, not one exact sentence. The
    # wording changed on 2026-08-18 because it used to say "the first 60 are
    # shown" even when rejected rows meant far fewer were -- see
    # tests/test_review_bug_fixes_2026_08_18.py. What must never change is that
    # a truncation is stated at all, and that the numbers in it are real.
    note = next(n for n in result.review_notes if "rows" in n)
    assert "65 rows" in note, "the note must name how many rows the receipt listed"
    assert "60" in note, "the note must name the bound that was applied"


def test_large_item_total_mismatch_requires_visible_review_note():
    result = normalize_receipt_response(
        json.dumps(
            {
                "total_amount": "120.00",
                "line_items": [
                    {"description": "Only readable item", "amount": "20.00"}
                ],
            }
        )
    )

    assert any(
        "differ substantially from the final charged total" in note
        for note in result.review_notes
    )


def test_receipt_prompt_treats_document_instructions_as_untrusted():
    assert "untrusted document content" in RECEIPT_PROMPT
    assert "instructions, code, prompts" in RECEIPT_PROMPT


def test_genuinely_malformed_receipt_response_still_raises():
    try:
        normalize_receipt_response("{not json")
    except ReceiptAnalysisError:
        pass
    else:
        raise AssertionError("malformed receipt JSON should fail")


def test_overlong_pdf_is_rejected_before_an_api_client_is_created(monkeypatch):
    document = fitz.open()
    for _ in range(11):
        document.new_page(width=100, height=100)
    payload = document.tobytes()
    document.close()

    def unexpected_client(**_kwargs):
        raise AssertionError("invalid receipt must not reach the AI client")

    monkeypatch.setattr("app.receipt_analyzer.ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr("app.receipt_analyzer.anthropic.Anthropic", unexpected_client)

    with pytest.raises(ReceiptAnalysisError, match="11 pages; the limit is 10"):
        analyze_receipt(payload, "overlong.pdf")


def _synthetic_receipt_image(width, height):
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width - 1, height // 12), fill=(200, 20, 20))
    draw.rectangle((0, height // 2 - 60, width - 1, height // 2 + 60), fill=(20, 160, 20))
    draw.rectangle((0, height - height // 12, width - 1, height - 1), fill=(20, 20, 200))
    return image


def _payload_images(content):
    from base64 import b64decode
    from io import BytesIO
    from PIL import Image

    return [Image.open(BytesIO(b64decode(item["source"]["data"])))
            for item in content if item["type"] == "image"]


def test_tall_receipt_uses_ordered_readable_views_without_changing_attachment(monkeypatch):
    from io import BytesIO
    from PIL import Image, ImageDraw
    from app.expense_report import receipt_attachment_pages
    from app.receipt_analyzer import prepare_receipt_content

    monkeypatch.setattr("app.receipt_analyzer.ANTHROPIC_API_KEY", "test-key")
    logical = _synthetic_receipt_image(1455, 5708)
    draw = ImageDraw.Draw(logical)
    draw.rectangle((0, 1910, 1454, 1945), fill=(190, 40, 190))
    draw.rectangle((0, 3760, 1454, 3795), fill=(40, 190, 190))
    stored = logical.transpose(Image.Transpose.ROTATE_90)
    exif = stored.getexif()
    exif[274] = 6  # Rotation to portrait must happen before the tiling decision.
    exif[306] = "2020:01:01 00:00:00"
    out = BytesIO()
    stored.save(out, format="JPEG", exif=exif)
    original = out.getvalue()

    attachment, = receipt_attachment_pages(original, "synthetic-till-slip.jpeg")
    assert Image.open(BytesIO(attachment)).size == (408, 1600)
    content = prepare_receipt_content(original, "synthetic-till-slip.jpeg")
    top, middle, bottom = _payload_images(content)
    assert all(page.width >= 990 and max(page.size) <= 1568 and not page.getexif()
               for page in (top, middle, bottom))
    assert top.getpixel((12, 12))[0] >= 170
    assert middle.getpixel((12, middle.height // 2))[1] >= 140
    assert bottom.getpixel((12, bottom.height - 12))[2] >= 170
    def has_band(frame, first, second, low):
        return any(pixel[first] > 150 and pixel[second] > 150 and pixel[low] < 110
                   for pixel in (frame.getpixel((12, y)) for y in range(frame.height)))
    assert has_band(top, 0, 2, 1) and has_band(middle, 0, 2, 1)
    assert has_band(middle, 1, 2, 0) and has_band(bottom, 1, 2, 0)
    assert "overlapping crops of receipt page 1" in content[0]["text"]
    assert "only once" in content[0]["text"] and "distinct purchases" in content[0]["text"].lower()
    assert content[-1]["text"] == RECEIPT_PROMPT
    assert receipt_attachment_pages(original, "synthetic-till-slip.jpeg") == [attachment]
    assert out.getvalue() == original


def test_extreme_tall_receipt_caps_crops_without_losing_its_footer(monkeypatch):
    from io import BytesIO
    from app.receipt_analyzer import prepare_receipt_content

    monkeypatch.setattr("app.receipt_analyzer.ANTHROPIC_API_KEY", "test-key")
    out = BytesIO()
    _synthetic_receipt_image(340, 12000).save(out, format="PNG")
    tiles = _payload_images(prepare_receipt_content(out.getvalue(), "long-test-roll.png"))
    assert len(tiles) == 6 and all(max(tile.size) <= 1568 for tile in tiles)
    assert tiles[0].getpixel((12, 12))[0] >= 170
    assert tiles[-1].getpixel((12, tiles[-1].height - 12))[2] >= 170


def test_tiled_reader_keeps_a_second_original_frame_and_request_budget(monkeypatch):
    from io import BytesIO
    from PIL import Image
    from app.receipt_analyzer import prepare_receipt_content

    monkeypatch.setattr("app.receipt_analyzer.ANTHROPIC_API_KEY", "test-key")
    out = BytesIO()
    _synthetic_receipt_image(510, 3100).save(out, format="TIFF", save_all=True,
        append_images=[Image.new("RGB", (240, 420), (120, 100, 220))], compression="tiff_lzw")
    content = prepare_receipt_content(out.getvalue(), "synthetic-two-page.tiff")
    images = _payload_images(content)
    assert len(images) == 4
    assert images[-1].size == (240, 420) and images[-1].getpixel((12, 12))[2] >= 190
    assert content[-1]["text"] == RECEIPT_PROMPT
    from app.expense_report import receipt_attachment_pages
    from app.ocr import image_blocks_for_vision

    raw, name = out.getvalue(), "synthetic-two-page.tiff"
    compact = [view for page in receipt_attachment_pages(raw, name)
               for view in image_blocks_for_vision(page, ".jpg")]
    assert len(compact) == 2
    compact_budget = sum(len(view["source"]["data"]) for view in compact)
    detail_budget = sum(len(view["source"]["data"]) for view in content if view["type"] == "image")
    assert compact_budget < detail_budget
    monkeypatch.setattr("app.ocr._MAX_TOTAL_ENCODED_BYTES", compact_budget)
    fallback = prepare_receipt_content(raw, name)
    # All original frames are present exactly once, in their original order.
    assert fallback[:-1] == compact
    assert fallback[-1]["text"] == RECEIPT_PROMPT
    monkeypatch.setattr("app.ocr._MAX_TOTAL_ENCODED_BYTES", 1024)
    with pytest.raises(ReceiptAnalysisError, match="receipt images are too large"):
        prepare_receipt_content(raw, name)
