"""Findings from the automated review of the automatic-page and price-cover changes (#1780)."""
from dataclasses import replace

import pymupdf as fitz
import pytest

from app import monthly_report_ai as reader
from app import monthly_report_page_ai_read as ai_read
from app import monthly_report_sources as sources
from app.monthly_report_content_policy import read_pages
from app.monthly_report_price_cover import cover_boxes
from app.monthly_report_section_uploads import automatic_section_upload, automatic_water_upload
from app.monthly_report_source_readiness import unresolved_reading_notices
from test_monthly_pages_go_in_automatically import PERIOD, PROFILE, SITE, TECH, _ingest, _pdf


def _page(items):
    pdf = fitz.open()
    page = pdf.new_page()
    for x, y, text in items:
        page.insert_text((x, y), text)
    return pdf, page


def _word(page, text):
    return next(word for word in page.get_text("words") if word[4] == text)


def _boxed(boxes, word):
    return any(box[0] <= word[0] and box[2] >= word[2] and box[1] <= word[1] and box[3] >= word[3]
               for box in boxes)


def test_contract_terms_with_an_amount_stay_out(monkeypatch, tmp_path):
    terms = ("Terms and conditions. Limitation of liability. Governing law applies.",
             "Liability limit: $10,000.00")
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH, terms))
    assert read_pages(content.source) == (1,)


def test_footer_only_text_is_not_a_read_page_and_goes_to_the_reader(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH, ("Page 2 of 2",)))
    assert read_pages(content.source) == (1,)
    assert ai_read.unread_pages(content) == (2,)


def test_the_ai_readers_notes_ask_nothing_of_a_person(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH))
    notes = (ai_read.AI_READ_NOTE.format(number=1), ai_read.AI_UNREAD_NOTE.format(number=1),
             ai_read.AI_LIMIT_NOTE.format(count=3, s="s", limit=30),
             ai_read.AI_IMAGE_NOTE.format(number=1))
    source = replace(content.source, notices=notes)
    assert all(ai_read.is_reader_note(note) for note in notes)
    assert not unresolved_reading_notices(source)


def test_isolated_testing_sends_nothing_to_the_reader(monkeypatch, tmp_path):
    from app import monthly_report_testing as testing
    content = _ingest(monkeypatch, tmp_path, _pdf(("",)))
    monkeypatch.setattr(reader, "configured", lambda: True)
    monkeypatch.setattr(testing, "scope", lambda: "synthetic-scope")
    filled, notes = ai_read.read_unread_pages(
        PROFILE, content, ask=lambda *a: pytest.fail("no page may be sent in isolated testing"))
    assert filled == content and notes == (ai_read.AI_UNREAD_NOTE.format(number=1),)


def test_a_page_whose_picture_fails_does_not_stop_the_others(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(("",), ("",)))
    monkeypatch.setattr(reader, "configured", lambda: True)
    real = sources.page_image

    def page_image(profile, content, number, **kwargs):
        if number == 1:
            raise ValueError("synthetic page too large")
        return real(profile, content, number, **kwargs)

    monkeypatch.setattr(sources, "page_image", page_image)
    filled, notes = ai_read.read_unread_pages(PROFILE, content, ask=lambda *a: "Synthetic boiler log")
    assert notes == (ai_read.AI_IMAGE_NOTE.format(number=1), ai_read.AI_READ_NOTE.format(number=2))
    assert filled.source.page_texts[1] == "Synthetic boiler log"


def test_a_read_scan_gets_the_site_and_date_it_shows(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(("",)))
    content = replace(content, source=replace(content.source, facility="", service_date="", service_month=""))
    monkeypatch.setattr(reader, "configured", lambda: True)
    text = f"SYNTHETIC SERVICE REPORT\nFacility: {SITE}\nService date: 11/17/2026\nReplaced a pump seal."
    filled, _ = ai_read.read_unread_pages(PROFILE, content, ask=lambda *a: text)
    assert filled.source.facility and filled.source.service_date == "2026-11-17"


@pytest.mark.parametrize("label", ["Date: 10/02/2026", "Report date: 10/02/2026", "Service date: 10/02/2026"])
def test_a_later_page_dated_another_month_stays_out(monkeypatch, tmp_path, label):
    later = ("SYNTHETIC WATER TREATMENT", label, "Chlorides: 175 mg/L")
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH, later), classification="Water treatment")
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert plan.pages == (1,)
    assert any(reason.startswith("Page 2:") and "month" in reason for reason in plan.exceptions)
    training = _ingest(monkeypatch, tmp_path, _pdf(TECH, ("Synthetic course", label)),
                       classification="Training", name="synthetic-training.pdf")
    assert automatic_section_upload(PROFILE, PERIOD, training, {}, "training_summary").pages == (1,)


def test_a_reading_on_a_priced_line_stays_visible():
    pdf, page = _page([(40, 60, "Tested at 80.00 psi. Invoice total: $500.00")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$500.00"))
        assert not _boxed(boxes, _word(page, "80.00"))


def test_a_reading_below_a_price_column_stays_visible():
    pdf, page = _page([(40, 60, "Part"), (300, 60, "Amount"), (40, 80, "Filter"), (300, 80, "$95.00"),
                       (300, 200, "80 psi after repair")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$95.00"))
        assert not _boxed(boxes, _word(page, "80"))


def test_a_price_further_down_a_tall_table_is_still_covered():
    pdf, page = _page([(40, 60, "Part"), (300, 60, "Amount"), (40, 80, "Filter"), (300, 80, "$100.00"),
                       (40, 100, "Long synthetic description"), (40, 160, "Seal"), (300, 160, "200")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$100.00")) and _boxed(boxes, _word(page, "200"))


def test_a_covered_picture_shrunk_to_fit_still_counts_as_covered(monkeypatch, tmp_path):
    priced = ("SYNTHETIC SERVICE REPORT", "Rebuilt the valve actuator.", "Labor total: $420.00")
    content = _ingest(monkeypatch, tmp_path, _pdf(priced))
    sources.page_image(PROFILE, content, 1, cover_prices=True)
    original = sources.covered_page_asset(PROFILE, content.source, 1)
    sources._remember_smaller_cover(PROFILE, content.source, 1, original, "smaller-synthetic.jpg")
    # A second session's smaller copy is kept beside the first, never over it.
    sources._remember_smaller_cover(PROFILE, content.source, 1, original, "other-synthetic.jpg")
    assert sources.covered_page_assets(PROFILE, content.source, 1) == {
        original, "smaller-synthetic.jpg", "other-synthetic.jpg"}


def test_amounts_after_a_placeholder_in_a_price_column_are_covered():
    pdf, page = _page([(300, 60, "Amount"), (300, 80, "100"), (300, 100, "-"), (300, 120, "200")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "100")) and _boxed(boxes, _word(page, "200"))


def test_a_report_issued_next_month_is_judged_by_its_service_date(monkeypatch, tmp_path):
    issued = ("SYNTHETIC WATER TREATMENT", "Service date: 11/20/2026", "Report date: 12/02/2026",
              "Chlorides: 175 mg/L")
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH, issued), classification="Water treatment")
    assert automatic_water_upload(PROFILE, PERIOD, content, {}).pages == (1, 2)


def test_a_priced_page_included_by_hand_counts_as_decided_in_a_covering_section(monkeypatch, tmp_path):
    from app.monthly_report_content_policy import admit_read_pages
    from app.monthly_report_upload_ui import _undecided_pages
    priced = ("SYNTHETIC WATER TREATMENT", "Chemical service.", "Invoice amount: $1,250.00")
    content = _ingest(monkeypatch, tmp_path, _pdf(priced), classification="Water treatment")
    source = admit_read_pages(content.source)
    assert _undecided_pages(content, source, "water_reports") == []


def test_a_price_beside_a_unit_of_measure_column_is_still_covered():
    pdf, page = _page([(40, 60, "Item"), (200, 60, "Unit price"), (320, 60, "UOM"),
                       (40, 80, "Valve"), (200, 80, "$100.00"), (320, 80, "ea"),
                       (40, 100, "Pipe"), (200, 100, "200.00"), (320, 100, "ft")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$100.00")) and _boxed(boxes, _word(page, "200.00"))


def test_amounts_under_a_price_heading_with_other_cells_between_are_covered():
    """The text reads "Unit price", "UOM", "Valve", "100.00", ...: still a priced page."""
    from app.monthly_report_price_cover import page_has_price
    pdf, page = _page([(40, 60, "Item"), (200, 60, "Unit price"), (320, 60, "UOM"),
                       (40, 80, "Valve"), (200, 80, "100.00"), (320, 80, "ea"),
                       (40, 100, "Pipe"), (200, 100, "200.00"), (320, 100, "ft")])
    with pdf:
        assert page_has_price(page.get_text())
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "100.00")) and _boxed(boxes, _word(page, "200.00"))


def test_a_reading_elsewhere_on_a_priced_table_page_stays_visible():
    pdf, page = _page([(40, 60, "Part"), (300, 60, "Amount"), (40, 80, "Filter"), (300, 80, "$95.00"),
                       (40, 200, "Pressure 80.00 psi")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$95.00"))
        assert not _boxed(boxes, _word(page, "80.00"))


def test_a_page_the_ai_reader_read_gives_its_site_even_when_it_was_a_scan(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(("",)))
    content = replace(content, source=replace(content.source, facility="", service_date="",
                                              service_month="", needs_vision=(1,)))
    monkeypatch.setattr(reader, "configured", lambda: True)
    text = f"SYNTHETIC SERVICE REPORT\nFacility: {SITE}\nService date: 11/17/2026\nReplaced a pump seal."
    filled, _ = ai_read.read_unread_pages(PROFILE, content, ask=lambda *a: text)
    assert filled.source.facility and filled.source.needs_vision == (1,)


def test_readings_in_every_technical_unit_stay_visible_on_a_priced_page():
    pdf, page = _page([(40, 60, "Invoice total: $500.00"), (40, 200, "Pressure 80.00 kPa"),
                       (40, 220, "Loop 2.50 bar"), (40, 240, "Salt 12.00 kg"), (40, 260, "Volume 3.25 m³")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$500.00"))
        for reading in ("80.00", "2.50", "12.00", "3.25"):
            assert not _boxed(boxes, _word(page, reading)), reading


def test_an_amount_in_millions_is_covered_not_read_as_metres():
    pdf, page = _page([(40, 60, "Invoice total: 2.00 M"), (40, 100, "Budget $ 3.50 m")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert boxes
        assert _boxed(boxes, _word(page, "2.00")) and _boxed(boxes, _word(page, "3.50"))


def test_an_amount_that_names_its_currency_is_covered():
    pdf, page = _page([(40, 60, "Invoice total: 500.00 in USD"), (40, 100, "Fee 75.00 ft USD")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "500.00")) and _boxed(boxes, _word(page, "75.00"))


def test_old_ocr_boxes_go_when_the_ai_reader_reads_a_footer_only_page(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(("Page 1 of 1", "Other page text that was read")))
    content = replace(content, source=replace(content.source, page_texts=("Page 1 of 1", "Other page text that was read")),
                      ocr_spans=((1, 0, 11, 0.9, (0.0, 0.0, 50.0, 10.0)), (2, 0, 5, 0.9, (0.0, 0.0, 50.0, 10.0))))
    monkeypatch.setattr(reader, "configured", lambda: True)
    filled, _ = ai_read.read_unread_pages(PROFILE, content, ask=lambda *a: "USD 500.00\nService report")
    assert filled.source.page_texts[0].startswith("USD 500.00")
    assert [span[0] for span in filled.ocr_spans] == [2]


def test_a_version_number_below_a_covered_total_stays_visible():
    pdf, page = _page([(40, 60, "Invoice total: $500.00"), (40, 200, "Firmware version: 2.00")])
    with pdf:
        boxes = cover_boxes(page, page.get_text())
        assert _boxed(boxes, _word(page, "$500.00"))
        assert not _boxed(boxes, _word(page, "2.00"))
