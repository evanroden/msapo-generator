"""The Sources page asks for decisions, not for rows, and one press leaves the rest of a file out (#1780, point 21)."""
from dataclasses import asdict, replace
from io import BytesIO

from openpyxl import Workbook
import pymupdf as fitz
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_extraction_coverage import all_sources_summary, leave_rest_out, rest_left_out, source_coverage
from app.monthly_report_library import draft_from_dict
from app.monthly_report_model import (
    BlockSpec, Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock, SectionSpec,
)
from app.monthly_report_source_status import source_manager_status

NORTH, SOUTH = Facility("north", "Synthetic North"), Facility("south", "Synthetic South")
PROFILE = ReportProfile("Synthetic contract", "synthetic-sites", "Synthetic sites", (NORTH, SOUTH), "multi_site")


def tracker(sheets=3, rows=40):
    book = Workbook()
    for number in range(1, sheets + 1):
        sheet = book.active if number == 1 else book.create_sheet()
        sheet.title = f"Synthetic sheet {number}"
        sheet.append(["Asset", "Location", "Remarks"])
        for row in range(1, rows + 1):
            sheet.append([f"SYN-{number}-{row:03d}", "Synthetic plant", f"Synthetic remark {number}-{row}"])
    raw = BytesIO()
    book.save(raw)
    return "synthetic-tracker.xlsx", raw.getvalue()


def word():
    from docx import Document
    document = Document()
    for number in range(1, 9):
        document.add_paragraph(f"Synthetic paragraph {number} about the circulating pump.")
    table = document.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text, table.rows[0].cells[1].text = "Asset", "Remarks"
    for number in range(1, 6):
        cells = table.add_row().cells
        cells[0].text, cells[1].text = f"SYN-{number}", f"Synthetic remark {number}"
    raw = BytesIO()
    document.save(raw)
    return "synthetic-service.docx", raw.getvalue()


def pdf(pages=4):
    with fitz.open() as document:
        for number in range(1, pages + 1):
            document.new_page().insert_text((40, 60), f"Synthetic page {number}: the circulating pump was inspected.")
        return "synthetic-vendor.pdf", document.tobytes()


def stored(monkeypatch, tmp_path, file, **details):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    content, _ = sources.ingest(PROFILE, *file)
    content = replace(content, source=replace(content.source, **details))
    draft = ReportDraft(PROFILE, ReportPeriod(2026, 11), "Synthetic Reviewer",
        (SectionSpec("activity", "2", "Monthly Activity Summary", (BlockSpec("activity_summary", "rich_text"),)),),
        (ResolvedBlock("activity_summary", "This month"),), sources=(content.source,), synthetic=True)
    return draft, content


def questions(draft, content, **kwargs):
    return all_sources_summary((source_coverage(draft, draft.sources[0], content, **kwargs),))["issues"]


@pytest.mark.parametrize("file,expected", [(tracker(), 1), (word(), 1), (pdf(), 4)])
def test_a_file_asks_for_decisions_and_not_once_for_every_row(monkeypatch, tmp_path, file, expected):
    draft, content = stored(monkeypatch, tmp_path, file)
    ledger = source_coverage(draft, content.source, content)
    assert ledger.needs_review >= expected
    assert questions(draft, content) == questions(draft, content, include_word_rows=False) == expected
    if not ledger.by_page:
        assert ledger.needs_review > 12, "Every element stays open to inspection."


@pytest.mark.parametrize("file", [tracker(), word()])
def test_one_decision_settles_the_rest_of_a_file_and_can_be_taken_back(monkeypatch, tmp_path, file):
    draft, content = stored(monkeypatch, tmp_path, file)
    decided = draft_from_dict(asdict(leave_rest_out(draft, content.source)))
    ledger = source_coverage(decided, content.source, content)
    assert ledger.needs_review == questions(decided, content, include_word_rows=False) == 0
    assert all(item.state == "excluded" for item in ledger.items) and not ledger.limited
    assert decided.blocks == draft.blocks and decided.sources == draft.sources
    assert questions(leave_rest_out(decided, content.source, undo=True), content) == 1


@pytest.mark.parametrize("change", ["month", "sites", "reading", "original"])
def test_the_decision_is_for_this_report_and_this_reading_only(monkeypatch, tmp_path, change):
    draft, content = stored(monkeypatch, tmp_path, tracker())
    decided = leave_rest_out(draft, content.source)
    if change == "month":
        decided = replace(decided, period=ReportPeriod(2026, 12))
    elif change == "sites":
        decided = replace(decided, profile=replace(PROFILE, facilities=(NORTH,), scope_type="individual"))
    else:
        content = replace(content, source=replace(content.source, **(
            {"page_texts": (*content.source.page_texts[:-1], "A synthetic new reading.")} if change == "reading"
            else {"sha256": "e" * 64})))
        decided = replace(decided, sources=(content.source,))
    assert not rest_left_out(decided, decided.sources[0]) and questions(decided, content) == 1


def test_describing_the_file_later_does_not_ask_again(monkeypatch, tmp_path):
    draft, content = stored(monkeypatch, tmp_path, tracker())
    described = replace(content.source, classification="Vendor service", vendor="Synthetic Vendor", facility="north",
                        service_date="2026-11-03")
    decided = replace(leave_rest_out(draft, content.source), sources=(described,))
    assert questions(decided, replace(content, source=described)) == 0


def status(draft, content):
    value, = source_manager_status(draft, (content,))
    return value


@pytest.mark.parametrize("file", [tracker(), word(), pdf()])
def test_a_file_left_out_altogether_asks_nothing_more(monkeypatch, tmp_path, file):
    """Its type, its site, its date and the reader's notes only matter to what a report shows of it."""
    draft, content = stored(monkeypatch, tmp_path, file, classification="Vendor service",
                            notices=("Source report title indicates September 2026. Confirm the reporting month when saving;"
                                     " unrelated cover or print dates do not decide it.",))
    before = status(draft, content)
    assert not before.resolved and before.reason
    if file[0].endswith(".pdf"):
        from app.monthly_report_page_controls import leave_pages_out
        content = replace(content, source=leave_pages_out(content.source, (1, 2, 3)))
        assert status(replace(draft, sources=(content.source,)), content).reason, "One page is still open."
        content = replace(content, source=leave_pages_out(content.source, (4,)))
        draft = replace(draft, sources=(content.source,))
    else:
        draft = leave_rest_out(draft, content.source)
    after = status(draft, content)
    assert after.resolved and not after.reason and not after.needs_correction and after.summary == "Left out"


@pytest.mark.parametrize("file", [tracker(), pdf()])
def test_what_the_report_shows_of_a_file_keeps_its_own_questions(monkeypatch, tmp_path, file):
    draft, content = stored(monkeypatch, tmp_path, file, classification="Vendor service", notices=(
        "Source report title indicates September 2026. Confirm the reporting month when saving;"
        " unrelated cover or print dates do not decide it.",))
    from app.monthly_report_page_controls import leave_pages_out
    if file[0].endswith(".pdf"):
        content = replace(content, source=leave_pages_out(content.source, (1, 2, 3, 4)))
    block = replace(draft.blocks[0], text="The circulating pump was inspected.",
                    references=(sources.source_reference(content.source, 1),))
    draft = replace(draft, sources=(content.source,), blocks=(block,))
    draft = leave_rest_out(draft, content.source)
    assert status(draft, content).reason and not status(draft, content).resolved
    ledger = source_coverage(draft, content.source, content)
    assert [item.kind for item in ledger.items if item.state == "blocked"] == ["notice"]


PANEL = '''
import streamlit as st
from app.monthly_report_coverage_ui import render_coverage
draft = st.session_state["draft"]
st.session_state["draft"] = render_coverage(draft, st.session_state["panel_evidence"], "panel", {b.key: b for b in draft.blocks})
'''


def panel(draft, content):
    app = AppTest.from_string(PANEL)
    app.session_state["draft"], app.session_state["panel_evidence"] = draft, (content,)
    app.run()
    button(app, "Review extraction coverage").click().run()
    assert not app.exception
    return app


def button(app, label):
    return next(item for item in app.button if item.label == label)


def total(app):
    line, = [item.value for item in app.caption if item.value.startswith("All sources · ")]
    return int(line.split(" issues need review")[0].split(" · ")[-1])


def said(app, filename):
    return [item.value for item in app.markdown if item.value.startswith(filename)]


@pytest.mark.parametrize("file,words", [(tracker(), "120 rows"), (word(), "8 passages and 6 table rows")])
def test_the_press_leaves_the_file_out_and_the_number_falls_at_once(monkeypatch, tmp_path, file, words):
    draft, content = stored(monkeypatch, tmp_path, file)
    app = panel(draft, content)
    assert total(app) == 1 and said(app, file[0]) == [f"{file[0]} · {words} not in this report."]
    button(app, "Leave out").click().run()
    assert total(app) == 0 and not app.exception
    assert app.session_state["draft"].blocks == draft.blocks and app.session_state["draft"].sources == draft.sources
    assert app.session_state["panel_period_editor_refresh"]
    app.run()
    assert total(app) == 0 and said(app, file[0]) == [f"{file[0]} · Everything not in this report is left out."]
    button(app, "Undo").click().run()
    assert total(app) == 1 and app.session_state["draft"].source_coverage_receipts == ()


def test_the_press_leaves_checked_pages_of_a_pdf_alone(monkeypatch, tmp_path):
    draft, content = stored(monkeypatch, tmp_path, pdf(), classification="Vendor service", facility="north",
                            service_date="2026-11-03", selected_pages=(1, 2))
    source = replace(content.source, client_page_reviews=((1, page_fingerprint(content.source, 1)),))
    content, draft = replace(content, source=source), replace(draft, sources=(source,))
    app = panel(draft, content)
    assert total(app) == 4 and said(app, "synthetic-vendor.pdf") == ["synthetic-vendor.pdf · 3 original pages not in this report."]
    button(app, "Leave out").click().run()
    kept = app.session_state["draft"].sources[0]
    assert total(app) == 1 and not app.exception, "The checked page still has to be added."
    assert kept.selected_pages == (1,) and [number for number, _ in kept.client_page_exclusions] == [2, 3, 4]
    assert kept.client_page_reviews == source.client_page_reviews and kept.page_texts == source.page_texts
    assert app.session_state["panel_evidence"][0].source == kept, "The file's own form reads the same decision."
    app.run()
    assert not said(app, "synthetic-vendor.pdf") and not [item for item in app.button if item.label == "Leave out"]


def test_a_reasoned_exclusion_of_one_element_also_falls_at_once(monkeypatch, tmp_path):
    draft, content = stored(monkeypatch, tmp_path, ("synthetic-note.txt", b"Synthetic unaccepted statement."))
    app = panel(draft, content)
    assert total(app) == 1
    next(item for item in app.text_input if item.label.startswith("Reason to exclude")).set_value("Not needed this month.").run()
    button(app, "Record intentional exclusion").click().run()
    assert total(app) == 0 and not app.exception and len(app.session_state["draft"].source_coverage_receipts) == 1


@pytest.mark.parametrize("file,words", [(tracker(), "120 rows"), (pdf(), "4 original pages")])
def test_an_uploaded_file_stays_left_out_while_work_goes_on(monkeypatch, tmp_path, file, words):
    from test_monthly_report_upload_ui import app_with_library, current_draft, upload
    app, _ = app_with_library(monkeypatch, tmp_path)
    upload(monkeypatch, *file)
    app.run()
    app.run()
    assert not app.exception
    button(app, "Review extraction coverage").click().run()
    assert said(app, file[0]) == [f"{file[0]} · {words} not in this report."]
    shown = current_draft(app).blocks
    button(app, "Leave out").click().run()
    for _ in range(3):
        assert total(app) == 0 and not app.exception
        draft = current_draft(app)
        source, = draft.sources
        assert draft.blocks == shown and not [item for item in app.button if item.label == "Leave out"]
        if file[0].endswith(".pdf"):
            assert source.selected_pages == () and [number for number, _ in source.client_page_exclusions] == [1, 2, 3, 4]
        else:
            assert rest_left_out(draft, source)
        app.run()


def word_with_pictures():
    from docx import Document
    from docx.shared import Inches
    from PIL import Image
    document = Document()
    for shade in (40, 120, 200):
        document.add_paragraph(f"Synthetic note {shade} about the circulating pump.")
        picture = BytesIO()
        Image.new("RGB", (300, 200), (shade, 90, 90)).save(picture, "PNG")
        picture.seek(0)
        document.add_picture(picture, width=Inches(3))
    raw = BytesIO()
    document.save(raw)
    return "synthetic-photos.docx", raw.getvalue()


def test_undo_brings_back_the_pictures_that_the_press_left_out(monkeypatch, tmp_path):
    """A picture left out before stays out, and a picture offered for the report is offered again."""
    from app.monthly_report_page_controls import leave_pages_out
    draft, content = stored(monkeypatch, tmp_path, word_with_pictures())
    first, second, third = sources.image_numbers(content)
    source = leave_pages_out(replace(content.source, selected_pages=(second,)), (first,))
    content, draft = replace(content, source=source), replace(draft, sources=(source,))
    app = panel(draft, content)
    asked = total(app)
    assert said(app, source.filename) == [f"{source.filename} · 3 passages and 2 pictures not in this report."]
    button(app, "Leave out").click().run()
    left_out, = app.session_state["draft"].sources
    assert [number for number, _ in left_out.client_page_exclusions] == [first, second, third] and not left_out.selected_pages
    assert total(app) == 0 and not app.exception
    app.run()
    button(app, "Undo").click().run()
    assert app.session_state["draft"] == draft and app.session_state["panel_evidence"][0].source == source
    assert total(app) == asked and not app.exception


def test_pictures_left_out_one_by_one_stay_out_when_the_text_is_taken_back(monkeypatch, tmp_path):
    from app.monthly_report_page_controls import leave_pages_out
    draft, content = stored(monkeypatch, tmp_path, word_with_pictures())
    source = leave_pages_out(content.source, sources.image_numbers(content))
    content, draft = replace(content, source=source), replace(draft, sources=(source,))
    app = panel(draft, content)
    assert said(app, source.filename) == [f"{source.filename} · 3 passages not in this report."]
    button(app, "Leave out").click().run()
    app.run()
    button(app, "Undo").click().run()
    assert app.session_state["draft"] == draft and not app.exception


def test_a_picture_the_report_took_after_the_press_stays_there(monkeypatch, tmp_path):
    draft, content = stored(monkeypatch, tmp_path, word_with_pictures())
    first, second, third = sources.image_numbers(content)
    app = panel(draft, content)
    button(app, "Leave out").click().run()
    decided = app.session_state["draft"]
    source, = decided.sources
    taken = replace(source, selected_pages=(second,), client_page_reviews=((second, page_fingerprint(source, second)),),
                    client_page_exclusions=tuple(item for item in source.client_page_exclusions if item[0] != second))
    app = panel(replace(decided, sources=(taken,)), replace(content, source=taken))
    button(app, "Undo").click().run()
    after, = app.session_state["draft"].sources
    assert after == replace(taken, client_page_exclusions=()) and not app.exception


def test_a_decision_about_very_many_pictures_still_fits_a_saved_report(monkeypatch, tmp_path):
    draft, content = stored(monkeypatch, tmp_path, word_with_pictures())
    for many in (3, 2000):
        decided = leave_rest_out(draft, content.source, before={"left_out": list(range(1, many)), "ticked": []})
        assert draft_from_dict(asdict(decided)) == decided and rest_left_out(decided, content.source)
        assert leave_rest_out(decided, content.source, undo=True) == draft
