"""#450: one MBCx packet from the upload to the finished report, on the built-in layout and on an uploaded design.

The pages that belong to this month's report print once and in order in the MBCx section of the preview,
Word and PDF, also after the report was saved and opened again. A page that stays out is named, and an
earlier month's pages never stand in for missing ones. Invented content only.
"""
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace

from docx import Document
from docx.oxml.ns import qn
import numpy as np
from PIL import Image
import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library, monthly_report_sources as sources, monthly_report_upload_ui as upload_ui
from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
from app.monthly_report_checks import preflight
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import assemble_docx, generate_report
from app.monthly_report_mbcx_pdf import batch_pdf_plan, prepare_whole_pdf
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_preview import preview_section, section_preview_docx
from app.monthly_report_saved_pictures_ui import remove_saved_picture
from app.monthly_report_section_uploads import page_identity, prepare_section_pages
from app.monthly_report_setup import new_month_draft
from app.monthly_report_source_scope import correct_scope
from conftest import requires_libreoffice
from test_monthly_native_part_placement import reviewed_design, reviewed_report
from test_monthly_report_mbcx_pdf import APP

PERIOD, EARLIER = ReportPeriod(2026, 9), ReportPeriod(2026, 8)
NOW, BEFORE = "09/14/2026", "08/11/2026"
TITLE, NEXT_TITLE = "MBCx Reports", "Water Treatment Reports"
# Every page has its own color, so it is recognized in Word, in the PDF and in the preview.
COLORS = {1: (210, 26, 43), 2: (32, 147, 229), 3: (227, 121, 16), "earlier": (16, 160, 48)}
ACTIVITY = ResolvedBlock("activity_summary", "This month", text="Synthetic completed inspection.")
WATER = ResolvedBlock("water_monthly_update", "This month", text="Synthetic water update.")


def packet(site, dates=(NOW, NOW, NOW), sites=None):
    """Three pages, each with its site, its service date and its own color."""
    with pymupdf.open() as document:
        for number, (day, name) in enumerate(zip(dates, sites or (site,) * 3), 1):
            page = document.new_page(width=612, height=792)
            lines = ("MBCx inspection report", f"Facility: {name}" if name else "", f"Service date: {day}",
                     "The pump was inspected, the damper was tested and the measured airflow matched its schedule.",
                     f"Packet page {number}")
            for index, line in enumerate(lines):
                page.insert_text((60, 70 + 20 * index), line, fontsize=11)
            page.draw_rect(pymupdf.Rect(60, 200, 550, 700), color=None, fill=tuple(value / 255 for value in COLORS[number]))
        return document.tobytes()


def shown(picture):
    """Which packet page this picture or printed page shows."""
    frame = np.asarray(picture.convert("RGB").resize((120, 120)), dtype=np.int16)
    return [name for name, color in COLORS.items()
            if (np.abs(frame - np.asarray(color, dtype=np.int16)).max(axis=2) <= 24).sum() > 600]


def in_word(raw):
    """The packet pages in the MBCx section, in order. None may be anywhere else."""
    document = Document(BytesIO(raw))
    marks = []
    for element in document.element.body:
        marks.append("".join(node.text or "" for node in element.iter(qn("w:t"))))
        for blip in element.iter(qn("a:blip")):
            marks.append(shown(Image.open(BytesIO(document.part.rels[blip.get(qn("r:embed"))].target_part.blob))))
    return _in_section(marks, marks)


def in_pdf(raw):
    """The packet pages on each printed page of the MBCx section, in order. None may be anywhere else."""
    with pymupdf.open(stream=raw, filetype="pdf") as document:
        frames = [page.get_pixmap(matrix=pymupdf.Matrix(0.5, 0.5), alpha=False) for page in document]
        pictures = [shown(Image.frombytes("RGB", (frame.width, frame.height), frame.samples)) for frame in frames]
        return _in_section([" ".join(page.get_text().split()) for page in document], pictures)


def _in_section(words, pictures):
    first, after = (max((n for n, text in enumerate(words) if title in str(text)), default=len(words))
                    for title in (TITLE, NEXT_TITLE))  # The contents list names both earlier.
    assert first < len(words)
    found = [[name for name in marks if name in COLORS] if isinstance(marks, list) else [] for marks in pictures]
    assert not any(found[:first] + found[after:])
    return [names[0] if len(names) == 1 else names for names in found[first:after] if names]


@pytest.fixture(params=("built-in layout", "uploaded design"))
def report(request, monkeypatch, tmp_path):
    """This month's report with an update before and after its MBCx section."""
    if request.param == "built-in layout":
        monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
        profile, view = synthetic_profiles()[0], None
        draft = ReportDraft(profile, PERIOD, "Synthetic Editor", tuple(
            section for section in default_sections() if section.key in ("activity", "mbcx", "water")), ())
    else:
        # The uploaded report is an earlier one: its MBCx section still holds a page of its own month.
        _, draft, _, view = reviewed_design(tmp_path, monkeypatch, {
            "mbcx": ("a plain heading", "picture:#10A030", "page break"), "water": ("a plain heading", "words")})
        draft = reviewed_report(draft, ResolvedBlock("mbcx_report", "This month"), WATER)
        draft = replace(draft, blocks=tuple(approve_all_assets(block) for block in draft.blocks))
    draft = holding(draft, ACTIVITY, WATER)
    profile = draft.profile
    return SimpleNamespace(draft=draft, profile=profile, site=profile.facilities[0], options=dict(
        asset_loader=lambda reference: library.read_asset(profile.contract, profile.key, reference), source_view=view))


def holding(draft, *blocks, **changes):
    keys = {block.key for block in blocks}
    return replace(draft, blocks=(*(block for block in draft.blocks if block.key not in keys), *blocks), **changes)


def uploaded(report, raw):
    content, notices = sources.ingest(report.profile, "synthetic-mbcx.pdf", raw)
    assert content is not None and not notices
    return content


def including(draft, content, additions):
    """The report with these pages after the operator's ordinary picture check."""
    return holding(draft, approve_all_assets(refresh_asset_source_context(additions["mbcx_report"], (content.source,))),
                   sources=(content.source,))


def with_whole_packet(draft, content):
    return including(draft, *prepare_whole_pdf(draft.profile, content, {}, period=draft.period))


def reopened(draft):
    library.save_snapshot(draft, expected_revision=0)
    saved = library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period).draft
    assert saved == draft
    return saved


def pages_of(draft):
    """The original page that each picture names as its source."""
    source, = draft.sources
    block = next(block for block in draft.blocks if block.key == "mbcx_report")
    pages = [page_identity(reference) for reference in block.references]
    assert len(pages) == len(block.asset_hashes) and {identity for identity, _ in pages} == {source.id}
    return [number for _, number in pages]


def word(report, draft):
    """The finished Word report. The section preview must hold the same packet pages."""
    finished = in_word(assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, **report.options))
    assert in_word(section_preview_docx(draft, "mbcx", **report.options)) == finished
    return finished


def messages(draft, code):
    return [check.message for check in preflight(draft) if check.code == code]


@requires_libreoffice
def test_a_packet_prints_once_and_in_order_in_preview_word_and_pdf(report):
    raw = packet(report.site.title)
    draft = reopened(with_whole_packet(report.draft, uploaded(report, raw)))
    assert pages_of(draft) == [1, 2, 3]
    assert sources.source_bytes(report.profile, draft.sources[0]) == raw
    assert not [check for check in preflight(draft) if check.blocking]
    assert in_pdf(preview_section(draft, "mbcx", **report.options).pdf) == [1, 2, 3]
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, **report.options)
    assert package.docx and package.pdf, package.pdf_error
    assert in_word(package.docx) == in_pdf(package.pdf) == [1, 2, 3]


def test_missing_pages_are_named_and_an_earlier_month_never_stands_in(report):
    earlier = with_whole_packet(replace(report.draft, period=EARLIER), uploaded(report, packet(report.site.title, (BEFORE,) * 3)))
    assert pages_of(earlier) == [1, 2, 3]
    draft = holding(new_month_draft(earlier, PERIOD), ACTIVITY, WATER)
    assert not draft.sources
    assert messages(draft, "empty") == [f"{TITLE} is included but empty."]
    assert word(report, draft) == []
    # Nor can the earlier packet itself be added again as this month's.
    content = uploaded(report, packet(report.site.title, (BEFORE,) * 3))
    with pytest.raises(ValueError, match="page 1. The service date is not in September 2026"):
        with_whole_packet(draft, content)


def test_a_page_from_another_month_or_site_is_named_and_stays_out(report):
    dates = (NOW, BEFORE, NOW)
    plan = batch_pdf_plan(uploaded(report, packet(report.site.title, dates)), {}, profile=report.profile, period=PERIOD)
    assert plan.ready == (1, 3)
    assert [(item.number, item.reason) for item in plan.blocked] == [(2, "The service date is not in September 2026")]
    draft = reopened(with_whole_packet(report.draft, uploaded(report, packet(report.site.title, dates))))
    assert pages_of(draft) == word(report, draft) == [1, 3]
    # A page that names another site stays out too, and the file then still needs its sites from a person.
    elsewhere = uploaded(report, packet("", sites=(report.site.title, "Synthetic Elsewhere Hospital", report.site.title)))
    draft = with_whole_packet(report.draft, elsewhere)
    assert pages_of(draft) == [1, 3]
    assert len(messages(draft, "source_facility")) == 1


def test_a_packet_without_a_site_waits_for_a_person(report):
    draft = with_whole_packet(report.draft, uploaded(report, packet("")))
    needed = "Establish the site scope of synthetic-mbcx.pdf before including its content."
    assert [message.startswith(needed) for message in messages(draft, "source_facility")] == [True]
    with pytest.raises(ValueError, match=needed):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, **report.options)
    draft = reopened(replace(draft, sources=(correct_scope(draft.sources[0], report.profile, (report.site.key,)),)))
    assert not messages(draft, "source_facility")
    assert pages_of(draft) == word(report, draft) == [1, 2, 3]


@pytest.mark.parametrize("how", ("left out in the page review", "removed from the section"))
def test_a_page_a_person_took_out_stays_out(report, how):
    content = uploaded(report, packet(report.site.title))
    if how == "removed from the section":
        draft = with_whole_packet(report.draft, content)
        block = next(block for block in draft.blocks if block.key == "mbcx_report")
        draft = holding(draft, approve_all_assets(remove_saved_picture(block, 1)))
    else:
        checked = [(number, page_fingerprint(content.source, number)) for number in (1, 2, 3)]
        content = replace(content, source=replace(content.source, selected_pages=(1, 3), client_page_reviews=(
            checked[0], checked[2]), client_page_exclusions=(checked[1],)))
        draft = including(report.draft, content, prepare_section_pages(
            report.profile, (content,), "mbcx_report", {}, period=PERIOD))
    draft = reopened(draft)
    assert pages_of(draft) == word(report, draft) == [1, 3]
    # The one-click button for the whole PDF never brings the page back.
    with pytest.raises(ValueError, match="saved page decisions"):
        prepare_whole_pdf(report.profile, replace(content, source=draft.sources[0]),
                          {block.key: block for block in draft.blocks}, period=PERIOD)


@pytest.mark.parametrize("dates, named, button, added", (
    ((NOW, BEFORE, NOW), "Page 2 stays out", "Include 2 of 3 PDF pages", [1, 3]),
    ((NOW, BEFORE, BEFORE), "Pages 2–3 stay out", "Include 1 of 3 PDF pages", [1]),
    ((BEFORE, BEFORE, BEFORE), "Pages 1–3 stay out", "Include 0 of 3 PDF pages", None),
), ids=("one page", "two pages", "every page"))
def test_the_upload_names_pages_from_another_month_before_adding_any(monkeypatch, tmp_path, dates, named, button, added):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    file = BytesIO(packet(synthetic_profiles()[0].facilities[0].title, dates))
    file.name = "synthetic-mbcx.pdf"
    monkeypatch.setattr(upload_ui.st, "file_uploader", lambda *args, **kwargs: [file])
    app = AppTest.from_string(APP, default_timeout=60).run()
    assert not app.exception
    assert [warning.value for warning in app.warning] == [f"{named}: The service date is not in September 2026"]
    include, = (choice for choice in app.button if choice.label.startswith("Include "))
    assert (include.label, include.disabled) == (button, added is None)
    if added is not None:
        include.click().run()
        assert not app.exception
        block = app.session_state["blocks"]["mbcx_report"]
        assert [page_identity(reference)[1] for reference in block.references] == added
