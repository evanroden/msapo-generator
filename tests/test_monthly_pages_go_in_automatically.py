"""Each month's pages go into their section without a person picking them (#1780)."""
from dataclasses import replace

import pymupdf as fitz
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_allowed, suggested_pages
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_uploads import automatic_section_upload, automatic_water_upload

PROFILE = synthetic_profiles()[0]
PERIOD = ReportPeriod(2026, 11)
SITE = PROFILE.facilities[0].title


def _pdf(*pages):
    with fitz.open() as pdf:
        for lines in pages:
            page = pdf.new_page()
            for number, line in enumerate(lines):
                page.insert_text((40, 60 + 20 * number), line)
        return pdf.tobytes()


def _ingest(monkeypatch, tmp_path, raw, classification="Vendor service", name="synthetic.pdf"):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    content, _ = sources.ingest(PROFILE, name, raw)
    source = replace(content.source, facility=SITE, service_date="2026-11-17",
                     classification=classification)
    return replace(content, source=source)


TECH = ("SYNTHETIC SERVICE REPORT", "Replaced the pump seal and tested the pump at 80 psi.")
PRICED = ("SYNTHETIC SERVICE REPORT", "Rebuilt the valve actuator.", "Labor total: $420.00")
TERMS = ("Terms and conditions. Limitation of liability. Governing law applies.",)
SIGNED = ("SYNTHETIC WATER TREATMENT", "Chlorides: 175 mg/L", "ORP: 310 mV",
          "Inspection result recorded.", "Signed by: Synthetic Technician")


def test_read_pages_need_no_look_and_unread_pages_still_wait(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH))
    source = content.source
    assert not source.client_page_reviews
    assert page_allowed(source, 1, profile=PROFILE, destination="improvements")
    # Text read by OCR counts as read; a page with no text at all does not.
    ocr_read = replace(source, needs_vision=(1,))
    assert page_allowed(ocr_read, 1, profile=PROFILE, destination="improvements")
    unread = replace(source, needs_vision=(1,), page_texts=("",))
    assert not page_allowed(unread, 1, profile=PROFILE, destination="improvements")


def test_every_read_page_is_picked_except_terms_and_blank(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH, PRICED, TERMS, SIGNED, ("",)))
    assert suggested_pages(content.source) == (1, 2, 4)


def test_a_new_file_goes_into_its_section_with_prices_covered(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH, PRICED, TERMS))
    content = replace(content, source=replace(content.source,
                                              selected_pages=suggested_pages(content.source)))
    plan = automatic_section_upload(PROFILE, PERIOD, content, {}, "improvements")
    assert plan.pages == (1, 2)
    assert any(reason.startswith("Page 3:") for reason in plan.exceptions)
    from app.monthly_report_section_uploads import prepare_section_pages
    prepared = prepare_section_pages(PROFILE, (plan.content,), "improvements", {},
                                     only_pages=frozenset((content.source.id, n) for n in plan.pages),
                                     period=PERIOD)["improvements"]
    assert len(prepared.asset_hashes) == 2
    assert prepared.asset_hashes[1] == sources.covered_page_asset(PROFILE, content.source, 2)


def test_signed_water_results_go_in_without_a_look(monkeypatch, tmp_path):
    content = _ingest(monkeypatch, tmp_path, _pdf(SIGNED, TECH), classification="Water treatment")
    content = replace(content, source=replace(content.source,
                                              selected_pages=suggested_pages(content.source)))
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert plan.pages == (1, 2)


@pytest.mark.parametrize("change", ["month", "site"])
def test_another_month_or_site_stays_out_with_its_reason(monkeypatch, tmp_path, change):
    content = _ingest(monkeypatch, tmp_path, _pdf(TECH))
    source = (replace(content.source, service_date="2026-10-12") if change == "month"
              else replace(content.source, facility="Unrelated synthetic site"))
    plan = automatic_section_upload(PROFILE, PERIOD, replace(content, source=source), {}, "improvements")
    assert not plan.pages and plan.exceptions


def _scanned(monkeypatch, tmp_path):
    with fitz.open() as drawing:
        page = drawing.new_page()
        page.insert_text((50, 70), "Synthetic scanned boiler log", fontsize=11)
        picture = page.get_pixmap().tobytes("png")
    with fitz.open() as scan:
        page = scan.new_page()
        page.insert_image(page.rect, stream=picture)
        raw = scan.tobytes()
    from app import monthly_report_pdf_reader as pdf_reader
    monkeypatch.setattr(pdf_reader.shutil, "which", lambda name, *a, **k: None)  # no local OCR
    content = _ingest(monkeypatch, tmp_path, raw)
    assert not content.source.page_texts[0].strip()
    return content


def test_a_page_with_no_text_goes_to_the_ai_reader(monkeypatch, tmp_path):
    from app import monthly_report_ai as reader
    from app.monthly_report_page_ai_read import read_unread_pages

    content = _scanned(monkeypatch, tmp_path)
    monkeypatch.setattr(reader, "configured", lambda: True)
    sent = []

    def ask(data, suffix):
        sent.append(suffix)
        return "Synthetic scanned boiler log\nBoiler pressure 12 psi."

    filled, notes = read_unread_pages(PROFILE, content, ask=ask)
    assert len(sent) == 1
    assert "Boiler pressure 12 psi." in filled.source.page_texts[0]
    assert 1 in filled.source.selected_pages
    assert page_allowed(filled.source, 1, profile=PROFILE, destination="improvements")
    assert notes == ("Page 1: read by the AI reader.",)
    assert sources.source_bytes(PROFILE, filled.source) == sources.source_bytes(PROFILE, content.source)


def test_an_unreachable_ai_reader_is_tried_twice_then_the_page_stays_out(monkeypatch, tmp_path):
    from app import monthly_report_ai as reader
    from app.monthly_report_page_ai_read import read_unread_pages

    content = _scanned(monkeypatch, tmp_path)
    monkeypatch.setattr(reader, "configured", lambda: True)
    calls = []

    def ask(data, suffix):
        calls.append(1)
        raise RuntimeError("synthetic outage")

    filled, notes = read_unread_pages(PROFILE, content, ask=ask)
    assert len(calls) == 2 and filled == content
    assert "stays out" in notes[0]


def test_no_workbook_or_spreadsheet_is_ever_sent(monkeypatch, tmp_path):
    from app.monthly_report_page_ai_read import unread_pages
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    content, _ = sources.ingest(PROFILE, "synthetic.csv", b"Asset,Site\nPump,North\n")
    assert unread_pages(content) == ()
