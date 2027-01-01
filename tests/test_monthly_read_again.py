"""A scan of the report whose pages once ran out of time is read when a person adds the file again (#1780)."""
from dataclasses import replace
import csv
import io
import json
import subprocess

import pymupdf as fitz
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_pdf_reader as reader
from app import monthly_report_sources as sources
from app import monthly_report_upload_ui as ui
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock
from app.monthly_report_page_controls import leave_pages_out
from app.monthly_report_read_again import readable_again
from app.monthly_report_source_scope import contribution_receipt, correct_scope, recorded_sites, reviewed_scope
from tests.test_monthly_report_pdf_hybrid_reader import as_read_before, synthetic_image
from tests.test_monthly_report_section_uploads import APP as SECTION

NORTH, SOUTH = Facility("north", "Synthetic North"), Facility("south", "Synthetic South")
PROFILE = ReportProfile("Synthetic contract", "synthetic-sites", "Synthetic sites", (NORTH, SOUTH), "multi_site")
PERIOD = ReportPeriod(2026, 11)
LINES = ("Service report", "Vendor: Synthetic Pump Service", "Service date: 2026-11-03", "Replaced the circulating pump seal.")
NAME = "synthetic-scan.pdf"


def scan():
    """A page with its own text, and then two scanned pages."""
    with fitz.open() as document:
        document.new_page().insert_text((40, 60), "Synthetic cover sheet of the November visit.")
        for _ in range(2):
            page = document.new_page()
            page.insert_image(page.rect, stream=synthetic_image())
        return document.tobytes()


SCAN = scan()


def read_as(*lines):
    output = io.StringIO()
    writer = csv.writer(output, delimiter="\t", lineterminator="\n")
    writer.writerow(["level", "page_num", "block_num", "par_num", "line_num", "word_num",
                     "left", "top", "width", "height", "conf", "text"])
    for line, text in enumerate(lines, 1):
        for number, word in enumerate(text.split(), 1):
            writer.writerow([5, 1, 1, 1, line, number, 10 + number * 60, 40 * line, 50, 20, 92, word])
    return output.getvalue()


@pytest.fixture
def before(monkeypatch, tmp_path):
    """The file as a report holds it from the time when its scanned pages ran out of time."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(reader.shutil, "which", lambda _: "/usr/bin/tesseract")

    def slow(data, *, timeout):
        raise subprocess.TimeoutExpired("tesseract", timeout)

    monkeypatch.setattr(reader, "_ocr_image", slow)
    (content,), messages = sources.ingest_batch(PROFILE, ((NAME, SCAN),))
    assert not messages and content.source.page_texts[1:] == ("", "") and reader.unread_pages(content.source.notices) == {2, 3}
    as_read_before(PROFILE, content.source)
    monkeypatch.setattr(reader, "_ocr_image", lambda data, *, timeout: read_as(*LINES))
    return content


def add_again(content, *, readable=True):
    (result,), messages = sources.ingest_batch(PROFILE, ((NAME, SCAN),), (content,),
                                               readable={content.source.id} if readable else frozenset())
    return result, messages


def test_the_pages_and_what_they_say_come_into_the_report(before):
    after, messages = add_again(before)
    source = after.source
    assert messages == (f"Read again: {NAME}. 2 pages that could not be read before now have their text.",)
    assert source.page_texts == (before.source.page_texts[0], "\n".join(LINES), "\n".join(LINES))
    assert not reader.unread_pages(source.notices) and source.needs_vision == (2, 3), "A person still looks at each page."
    assert (source.classification, source.vendor, source.service_date) == (
        "Vendor service", "Synthetic Pump Service", "2026-11-03")
    assert {page for page, *_ in after.ocr_spans} == {2, 3}
    fresh, _ = sources.ingest(PROFILE, NAME, SCAN)
    assert after == fresh, "Nobody had decided anything, so the file is as if it were new."
    again, messages = add_again(after)
    assert again == after and messages == (f"Duplicate skipped: {NAME}",)


def test_what_a_person_entered_and_decided_stays(before):
    source = replace(before.source, classification="Reference only", confidence="low", vendor="Synthetic Chiller Service",
                     actions="The night shift checked the pump.")
    source = correct_scope(leave_pages_out(source, (3,)), PROFILE, ("south",))
    after, messages = add_again(replace(before, source=source))
    source, old = after.source, source
    assert messages == (f"Read again: {NAME}. 1 page that could not be read before now has its text.",)
    assert source.page_texts == (old.page_texts[0], "\n".join(LINES), "")
    assert source.client_page_exclusions == old.client_page_exclusions == ((3, page_fingerprint(source, 3)),)
    assert reader.unread_pages(source.notices) == {3}
    assert (source.vendor, source.actions) == ("Synthetic Chiller Service", "The night shift checked the pump.")
    assert source.service_date == "2026-11-03", "Nobody had entered a date."
    assert recorded_sites(source, PROFILE) == ("south",) and reviewed_scope(source, PROFILE)


@pytest.mark.parametrize("decision", ["client_page_reviews", "client_page_include_overrides"])
def test_a_page_a_person_looked_at_keeps_what_they_saw(before, decision):
    source = replace(before.source, selected_pages=(2,), **{decision: ((2, page_fingerprint(before.source, 2)),)})
    after, _ = add_again(replace(before, source=source))
    assert after.source.page_texts[1] == "" and after.source.page_texts[2] == "\n".join(LINES)
    assert getattr(after.source, decision) == getattr(source, decision) and after.source.selected_pages == (2,)


def test_a_file_whose_rows_or_pictures_are_in_the_report_is_left_alone(before):
    after, messages = add_again(before, readable=False)
    assert after == before and messages == (f"Duplicate skipped: {NAME}",)


def test_a_reading_that_still_fails_changes_nothing(monkeypatch, before):
    def broken(data, *, timeout):
        raise subprocess.TimeoutExpired("tesseract", timeout)
    monkeypatch.setattr(reader, "_ocr_image", broken)
    after, messages = add_again(before)
    assert after == before and messages == (f"Duplicate skipped: {NAME}",)


def test_a_stored_reading_another_report_already_renewed_is_used(monkeypatch, before):
    sources.ingest_batch(PROFILE, ((NAME, SCAN),))
    record = json.loads(sources._path(PROFILE, before.source.sha256, ".json").read_text())
    assert record["local_ocr_policy"] == 1
    monkeypatch.setattr(reader, "_ocr_image", lambda data, *, timeout: pytest.fail("The stored reading is complete."))
    after, messages = add_again(before)
    assert after.source.page_texts[1] == "\n".join(LINES) and messages[0].startswith("Read again: ")


def test_only_wording_of_single_pages_leaves_a_file_open_for_another_reading(before):
    source, other = before.source, "b" * 64
    page = sources.source_reference(source, 1)

    def readable(**block):
        return readable_again((before,), {"activity_summary": ResolvedBlock("activity_summary", **block)}) == {source.id}

    table = ReportTable(("Asset",), (("Synthetic pump",),))
    accepted = contribution_receipt(page, PROFILE, PERIOD, "activity_summary", text="One pump.", source=source)
    assert readable(source="This month") and readable(source="This month", text="One pump.", references=(page,))
    assert readable(source="This month", rows=(("Synthetic pump",),), references=(f"{other}:1:{other}",))
    for bound in ({"rows": (("Synthetic pump",),), "references": (page,)},
                  {"extra_tables": (table,), "references": (page,)},
                  {"extra_tables": (replace(table, reference=page),)},
                  {"asset_hashes": ("a" * 64,), "asset_captions": ("",), "asset_provenance": (("a" * 64, (page,)),)},
                  {"text": "One pump.", "references": (page, accepted)}):
        assert not readable(source="This month", **bound) and not readable(source="Omit", **bound)


PAGE = """
import streamlit as st
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup_intake import render
from app.monthly_report_upload_ui import render_uploads
def field(key, value):
    st.session_state.setdefault(key, value)
    return key
profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
"""


def sources_page(monkeypatch, tmp_path):
    from test_monthly_report_upload_ui import app_with_library
    return app_with_library(monkeypatch, tmp_path)[0]


def page(script):
    def start(monkeypatch, tmp_path):
        monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
        return AppTest.from_string(script, default_timeout=20).run()
    return start


@pytest.fixture
def slow(monkeypatch):
    """Scanned pages run out of time until `faster` is called."""
    monkeypatch.setattr(reader.shutil, "which", lambda _: "/usr/bin/tesseract")

    def too_slow(data, *, timeout):
        raise subprocess.TimeoutExpired("tesseract", timeout)

    def faster(tmp_path, source):
        record, = tmp_path.rglob(source.sha256 + ".json")
        record.write_text(json.dumps({name: value for name, value in json.loads(record.read_text()).items()
                                      if name != "local_ocr_policy"}))
        monkeypatch.setattr(reader, "_ocr_image", lambda data, *, timeout: read_as(*LINES))

    monkeypatch.setattr(reader, "_ocr_image", too_slow)
    return faster


def chooser(monkeypatch, app):
    """choose(field) empties an upload field, chooses the scan in it and returns the file as the report then holds it."""
    chosen, original = {}, ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda name, *args, **kwargs: (
        [chosen[name]] if name in chosen else original(name, *args, **kwargs)))

    def choose(field, press=""):
        chosen.clear()
        app.run()
        file = chosen[field] = io.BytesIO(SCAN)
        file.name, file.size, file.file_id = NAME, len(SCAN), str(id(file))
        app.run()
        if press:
            next(button for button in app.button if button.label == press).click().run()
        assert not app.exception
        content, = next(value for key, value in app.session_state.filtered_state.items()
                        if key.endswith(("_evidence", "_contents")) and isinstance(value, tuple) and value)
        return content.source

    return choose


def report(app):
    return next((value for key, value in app.session_state.filtered_state.items()
                 if key.startswith("report_guided_") and key.endswith("_draft") and hasattr(value, "blocks")), None)


TOLD = f"Read again: {NAME}. 2 pages that could not be read before now have their text."


@pytest.mark.parametrize("field, start, press", [
    ("Add source files", sources_page, ""),
    ("Monthly source files", page(PAGE + "render_uploads(profile, period, 'synthetic', field, attached_blocks={})"),
     "Read monthly files"),
    ("Service report files", page(SECTION), ""),
    ("Supporting files", page(PAGE + "render(profile, period)"), "")])
def test_each_upload_field_reads_the_scan_when_it_is_chosen_again(monkeypatch, tmp_path, slow, field, start, press):
    app = start(monkeypatch, tmp_path)
    choose = chooser(monkeypatch, app)

    def wording():
        return next((block.text for block in getattr(report(app), "blocks", ()) if block.key == "activity_summary"), "")

    source, written = choose(field, press), wording()
    assert source.page_texts[1:] == ("", "")
    slow(tmp_path, source)
    source = choose(field, press)
    assert source.page_texts[1:] == ("\n".join(LINES),) * 2
    assert (source.vendor, source.service_date, source.classification) == (
        "Synthetic Pump Service", "2026-11-03", "Vendor service"), "Blank fields from before do not win over the new reading."
    assert [item.value for item in (*app.success, *app.caption) if item.value == TOLD] == [TOLD]
    assert not [item.value for item in app.warning if item.value.startswith(("Read again", "Duplicate"))]
    assert wording() == written and ("November visit." in written) == (field == "Add source files")
    assert choose(field, press) == source and not [item.value for item in app.success if item.value == TOLD]


@pytest.mark.parametrize("section, field", [("water", "Water-treatment files"), ("capital", "Add capital renewal file")])
@pytest.mark.parametrize("one_page_per_section", [True, False])
def test_a_section_reads_it_too_while_the_form_of_the_file_is_on_the_page(
        monkeypatch, tmp_path, slow, one_page_per_section, section, field):
    app = sources_page(monkeypatch, tmp_path)
    choose = chooser(monkeypatch, app)
    slow(tmp_path, choose("Add source files"))
    if one_page_per_section:
        monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
        app.run()
        app.button(key="monthly_page_jump_" + section).click().run()
    source = choose(field)
    assert source.page_texts[1:] == ("\n".join(LINES),) * 2 and source.vendor == "Synthetic Pump Service"
    app.run()
    assert report(app).sources == (source,) and TOLD in [item.value for item in app.success] and not app.exception
