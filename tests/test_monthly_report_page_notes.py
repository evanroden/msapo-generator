"""A reader's note about a page is settled by the person's own decision on that page.

An ordinary vendor service report has a photo on every page, so the PDF reader
asks for a look at each of them. Putting the page in the report or leaving it
out is that look. Before, the file still said "Resolve the source reading
notices" afterwards and nothing in the app could clear it. Synthetic files only.
"""
from dataclasses import replace
from io import BytesIO

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw

from app import monthly_report_pdf_reader as reader, monthly_report_sources as sources, ocr
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_extraction_coverage import source_coverage
from app.monthly_report_model import EvidenceFact, ReportPeriod, ReportSource, synthetic_draft, synthetic_profiles
from app.monthly_report_source_manifest import source_manifest
from app.monthly_report_source_readiness import (
    gating_reading_notices, noted_page, quiet_notes_caption, unresolved_reading_notices,
)
from app.monthly_report_source_scope import page_site_conflicts
from app.monthly_report_source_status import source_manager_status
from app.monthly_report_sources import SourceContent
from test_monthly_report_pdf_hybrid_reader import mock_tsv, synthetic_pdf
from test_monthly_report_upload_ui import app_with_library, button, current_draft, select, upload
from test_pdf_scan_visual_guard_a37 import _synthetic_pages

PERIOD = ReportPeriod(2026, 9)


def photo(size=(640, 480)):
    image = Image.new("RGB", size, "navy")
    ImageDraw.Draw(image).rectangle((size[0] // 6, size[1] // 6, size[0] // 2, size[1] // 2), fill="orange")
    output = BytesIO()
    image.save(output, "PNG")
    return output.getvalue()


def vendor_report(site, *, pages=2):
    """Enough text for a readable page, and one photo below it."""
    words = (f"Synthetic vendor service report.\nFacility: {site}\nService date: 2026-09-15\n"
             "The technician inspected the circulating pump, replaced the shaft seal, checked alignment and vibration, "
             "cleaned the strainer and returned the unit to normal operation without further findings on this visit.")
    with fitz.open() as pdf:
        for number in range(1, pages + 1):
            page = pdf.new_page()
            page.insert_textbox(fitz.Rect(50, 50, 550, 200), f"Sheet {number}.\n{words}", fontsize=11)
            page.insert_image(fitz.Rect(100, 250, 450, 550), stream=photo())
        return pdf.tobytes()


def ingested(monkeypatch, tmp_path, data):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-vendor-photos.pdf", data)
    return profile, content


def decide(source, *, included=(), left_out=()):
    source = replace(source, selected_pages=tuple(included))
    return replace(source,
                   client_page_reviews=tuple((page, page_fingerprint(source, page)) for page in included),
                   client_page_exclusions=tuple((page, page_fingerprint(source, page)) for page in left_out))


def test_every_note_of_the_page_reader_names_its_page(monkeypatch):
    monkeypatch.setattr(reader.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(reader, "_ocr_image", lambda data, *, timeout: mock_tsv())

    def notice(page, **options):
        text = page.get_text().strip()
        return reader.read_page(page, 2, native_text=text, needs_ocr=False, may_ocr=options.pop("may_ocr", True), **options).notice

    with fitz.open(stream=synthetic_pdf(), filetype="pdf") as pdf, fitz.open(
            stream=vendor_report("Synthetic Hospital", pages=1), filetype="pdf") as vendor:
        mixed, columns = pdf[1], pdf[4]
        notes = [notice(columns), notice(vendor[0]), notice(mixed), notice(mixed, may_ocr=False), notice(mixed, deadline=0)]
        with monkeypatch.context() as patch:
            patch.setattr(reader, "MAX_OCR_PIXELS", 1)
            patch.setattr(reader, "MAX_OCR_PIXELS_LOW_MEMORY", 1)
            notes.append(notice(mixed))
        with monkeypatch.context() as patch:
            patch.setattr(reader, "_ocr_image", lambda data, *, timeout: "")
            notes.append(notice(mixed))
        with monkeypatch.context() as patch:
            patch.setattr(reader, "_ocr_image", lambda data, *, timeout: (_ for _ in ()).throw(OSError("synthetic")))
            notes.append(notice(mixed))
        with monkeypatch.context() as patch:
            patch.setattr(reader.shutil, "which", lambda name: None)
            notes.append(notice(mixed))

    assert "mean confidence 90%" in notes[2]
    # Every wording the reader knows was really produced, and each is recognized.
    assert {note.removeprefix("Page 2: ") for note in notes} - {notes[2].removeprefix("Page 2: ")} == reader._FIXED_NOTES
    assert [noted_page(note, 2) for note in notes] == [2] * 9


def test_every_picture_notice_names_its_page():
    with fitz.open(stream=_synthetic_pages(), filetype="pdf") as pdf:
        small = pdf.new_page(width=612, height=792)
        small.insert_image(fitz.Rect(200, 300, 280, 380), stream=photo((90, 90)))
        found = {ocr._page_visual_decision(page)[1] for page in pdf} - {""}
    assert found == set(ocr.PAGE_REVIEW_NOTICES)
    # The reader stores each of them as one sentence about its page.
    assert {noted_page(f"Page 3: {notice}.", 3) for notice in found} == {3}


@pytest.mark.parametrize("notice", (
    "Page 3: " + reader._PICTURE_NOTE,  # this file has two pages
    "Page 02: " + reader._PICTURE_NOTE,
    "page 2: " + reader._PICTURE_NOTE,
    "Item 2: " + reader._PICTURE_NOTE,
    "Page 2: " + reader._PICTURE_NOTE + " One appendix was not read.",
    "Page 2: One appendix was not read. " + reader._PICTURE_NOTE,
    "Page 2: unread/needs visual review.",
    "Page 2: unread/needs visual review (the page is damaged).",
    "Page 2: " + reader._OCR_NOTE.format(confidence=120),
    "Page 2: " + reader._OCR_NOTE.format(confidence=90) + "\nPage 3 is missing.",
    "Page 2: " + ocr.PAGE_REVIEW_NOTICES[0],
))
def test_a_note_with_anything_unknown_in_it_keeps_asking(monkeypatch, tmp_path, notice):
    profile, content = ingested(monkeypatch, tmp_path, vendor_report("Synthetic Hospital"))
    source = decide(replace(content.source, notices=(notice,)), included=(1,), left_out=(2,))
    assert noted_page(notice, 2) is None
    assert unresolved_reading_notices(source) == gating_reading_notices(profile, source) == (notice,)


def test_only_a_current_decision_about_the_page_settles_its_notes(monkeypatch, tmp_path):
    profile, content = ingested(monkeypatch, tmp_path, vendor_report("Synthetic Hospital"))
    source = content.source
    first = tuple(note for note in source.notices if note.startswith("Page 1: "))
    second = tuple(note for note in source.notices if note.startswith("Page 2: "))
    assert first and second and source.notices == first + second

    # Nothing is settled by the upload, by choosing pages or by naming the file's kind.
    for untouched in (source, replace(source, selected_pages=(1, 2)), replace(source, selected_pages=()),
                      replace(source, classification="Vendor service", actions="Typed by a person.")):
        assert unresolved_reading_notices(untouched) == source.notices

    assert unresolved_reading_notices(decide(source, included=(1,))) == second
    assert unresolved_reading_notices(decide(source, left_out=(2,))) == first
    done = decide(source, included=(1,), left_out=(2,))
    assert unresolved_reading_notices(done) == gating_reading_notices(profile, done) == ()
    assert done.notices == source.notices  # the notes stay with the original

    # A decision belongs to the page as it was looked at.
    assert unresolved_reading_notices(replace(done, captions=((1, "Another caption"),))) == first
    assert unresolved_reading_notices(replace(done, page_texts=(source.page_texts[0], "Another reading."))) == second
    assert unresolved_reading_notices(replace(done, selected_pages=(1, 2))) == second
    assert unresolved_reading_notices(replace(done, selected_pages=())) == first
    missing = "One attachment could not be read."
    assert unresolved_reading_notices(replace(done, notices=(*done.notices, missing))) == (missing,)


def test_both_counters_follow_the_same_decision(monkeypatch, tmp_path):
    profile, content = ingested(monkeypatch, tmp_path, vendor_report("Synthetic Hospital"))

    def counted(source):
        draft = replace(synthetic_draft(profile, PERIOD), sources=(source,))
        current = replace(content, source=source)
        line = [item.state for item in source_coverage(draft, source, current).items if item.kind == "notice"]
        listed = [item.status for item in source_manifest(draft, source, current).items if item.kind == "drawing_or_notice"]
        return set(line), set(listed)

    assert counted(content.source) == ({"blocked"}, {"blocked"})
    assert counted(decide(content.source, left_out=(1, 2))) == ({"excluded"}, {"excluded"})
    assert counted(decide(content.source, left_out=(1,))) == ({"blocked", "excluded"}, {"blocked", "excluded"})


@pytest.mark.parametrize("notice, limited", (
    ("Item 3: Native divider artwork", False),
    ("Item 4: Unplaced package asset; confirm whether it belongs in this report.", False),
    ("DOCX selections are extracted items, not Word page numbers.", False),
    ("Item 9: This original item could not be read.", True),
))
def test_the_line_counts_the_same_word_notes_as_the_file_itself(notice, limited):
    profile = synthetic_profiles()[0]
    source = ReportSource("synthetic-word", "synthetic.docx", "a" * 64, ".docx",
                          page_texts=("Synthetic Word text.",), notices=(notice,))
    draft = replace(synthetic_draft(profile, PERIOD), sources=(source,))
    assert bool(gating_reading_notices(profile, source)) is limited
    assert source_coverage(draft, source, SourceContent(source)).limited is limited


def test_a_page_of_another_site_keeps_the_file_limited(monkeypatch, tmp_path):
    profile, content = ingested(monkeypatch, tmp_path, vendor_report("Different Hospital", pages=1))
    source = decide(content.source, included=(1,))
    draft = replace(synthetic_draft(profile, PERIOD), sources=(source,))
    assert page_site_conflicts(source.page_texts[0], profile)
    assert source_coverage(draft, source, replace(content, source=source)).limited


def test_quiet_notes_say_what_settled_them(monkeypatch, tmp_path):
    profile, content = ingested(monkeypatch, tmp_path, vendor_report("Synthetic Hospital", pages=1))
    ordinary = "DOCX selections are extracted items, not Word page numbers."
    source = replace(content.source, notices=(ordinary, *content.source.notices))
    assert quiet_notes_caption(source, gating_reading_notices(profile, source)) == (
        "1 stored reading note(s) describe normal extraction; they never block review.")
    decided = decide(source, included=(1,))
    settled = len(content.source.notices)
    assert quiet_notes_caption(decided, gating_reading_notices(profile, decided)) == (
        "1 stored reading note(s) describe normal extraction; they never block review. "
        f"Your page decisions settled {settled} reading note{'' if settled == 1 else 's'}.")
    assert quiet_notes_caption(replace(source, notices=()), ()) == ""


def test_a_vendor_report_with_photos_can_be_finished(monkeypatch, tmp_path):
    """The whole way in the page: the site confirmed, one page in, one left out, nothing left to do."""
    app, _ = app_with_library(monkeypatch, tmp_path)
    site = current_draft(app).profile.facilities[0].title
    upload(monkeypatch, "synthetic-vendor-photos.pdf", vendor_report(site))
    app.run()
    app.run()  # Upload performs the free native read.
    assert not app.exception
    noted = [item.value for item in app.warning if item.value.startswith("Page ")]
    assert {value[:6] for value in noted} == {"Page 1", "Page 2"}

    def state():
        draft = current_draft(app)
        contents = next(value for key, value in app.session_state.filtered_state.items()
                        if key.endswith("_evidence") and isinstance(value, tuple) and value)
        return source_manager_status(draft, contents)[0]

    def step():
        return next(item.value for item in app.markdown if 'aria-label="Monthly report steps"' in item.value)

    assert state().reason == "Resolve the source reading notices."
    assert "Step 2: Sources. Current." in step()
    select(app, "Classification").set_value("Vendor service").run()
    # A photo page does not set the file's site by itself; the page offers it for one press.
    assert select(app, "Source facility").value == current_draft(app).profile.facilities[0].key
    button(app, "Use these source details").click().run()
    select(app, "Preview page / item").set_value(1).run()
    button(app, "Include page").click().run()
    assert state().reason == "Resolve the source reading notices."  # page 2 still needs a look
    select(app, "Preview page / item").set_value(2).run()
    button(app, "Exclude page").click().run()
    button(app, "Add selected pages and tables to report").click().run()
    assert not app.exception
    assert not [item.value for item in app.warning if item.value.startswith("Page ")]
    assert any(item.value == f"Your page decisions settled {len(noted)} reading notes." for item in app.caption)
    assert not state().reason
    assert "Step 2: Sources. Complete." in step()
    line = next(item.value for item in app.caption if item.value.startswith("All sources"))
    assert " · 0 issues need review · 0 files limited · 0 pages unread · " in line

    # What the document reader noted about these pages is settled with them, in both counters.
    draft = current_draft(app)
    source = replace(draft.sources[0], facts=tuple(
        EvidenceFact(f"synthetic-{page}", draft.sources[0].id, page, "completed", "Replaced the shaft seal.",
                     "replaced the shaft seal") for page in (1, 2)))
    draft = replace(draft, sources=(source,))
    lines = {item.item_id: (item.state, item.destination) for item in source_coverage(draft, source, SourceContent(source)).items}
    section = next(block.key for block in draft.blocks if block.asset_hashes)
    assert lines["page:1:text"] == lines["fact:synthetic-1"] == ("applied", section)
    assert lines["page:2:text"] == lines["fact:synthetic-2"] == ("excluded", "")
    listed = {item.key: item.status for item in source_manifest(draft, source, SourceContent(source)).items}
    assert listed["page:2"] == "excluded" and "included" not in listed.values(), listed
