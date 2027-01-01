"""One file for several of the report's sites counts for all of them (#1780, point 18).

Before, such a file stayed "facility not established" with both sites chosen and
cleared only with one of them. All files and site names are synthetic.
"""
from dataclasses import replace
from datetime import date
from io import BytesIO

from docx import Document
from openpyxl import Workbook
import pymupdf as fitz
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app import monthly_report_upload_ui as upload_ui
from app.monthly_report_checks import preflight
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, default_sections, synthetic_profiles,
)
from app.monthly_report_section_uploads import automatic_water_upload
from app.monthly_report_source_card_summary import source_card_evidence
from app.monthly_report_source_details import (
    correct_source_details, detail_problems, establish_from_body, source_month,
)
from app.monthly_report_source_scope import MULTIPLE_FACILITIES, recorded_sites, reviewed_scope
from app.monthly_report_source_status import source_manager_status

PROFILE = synthetic_profiles()[1]
PERIOD = ReportPeriod(2026, 9)
NORTH, SOUTH = (site.title for site in PROFILE.facilities)
EAST = "Demonstration East Facility"


@pytest.fixture(autouse=True)
def storage(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


def text_file(sites, kind):
    """One visit per site, each under that site's own label."""
    visits = [f"Service report\nSite: {site}\nInspected synthetic pump P-{n}." for n, site in enumerate(sites, 1)]
    if kind == "txt":
        return "\n\n".join(visits).encode()
    stream = BytesIO()
    if kind == "docx":
        document = Document()
        for line in "\n".join(visits).splitlines():
            document.add_paragraph(line)
        document.save(stream)
    else:
        with fitz.open() as pdf:
            for visit in visits:
                pdf.new_page().insert_text((50, 60), visit)
            stream.write(pdf.tobytes())
    return stream.getvalue()


def sheet(sites, kind):
    rows = [["Work order", "Finished", "Site", "Type"],
            *(["%03d" % n, "2026-09-0%d" % n, site, "PM"] for n, site in enumerate(sites, 1))]
    if kind == "csv":
        return "\n".join(",".join(row) for row in rows).encode()
    book, stream = Workbook(), BytesIO()
    for row in rows:
        book.active.append(row)
    book.save(stream)
    return stream.getvalue()


def stored(kind, raw, profile=PROFILE, name="synthetic-visits"):
    """An uploaded vendor file with its first page chosen for the report."""
    content, _ = sources.ingest(profile, f"{name}.{kind}", raw)
    return replace(content, source=replace(content.source, classification="Vendor service", selected_pages=(1,)))


def report(source, profile=PROFILE):
    return ReportDraft(profile, PERIOD, "Synthetic Editor", default_sections(), (), sources=(source,), synthetic=True)


def site_questions(source, profile=PROFILE):
    return [check.message for check in preflight(report(source, profile)) if check.code == "source_facility"]


@pytest.mark.parametrize("kind", ["txt", "docx", "pdf", "csv", "xlsx"])
def test_a_file_that_names_both_sites_is_recorded_for_both(kind):
    make = sheet if kind in ("csv", "xlsx") else text_file
    content = stored(kind, make((NORTH, SOUTH), kind))
    assert content.source.facility == "" and site_questions(content.source)
    source = establish_from_body(content.source, PROFILE, PERIOD, tables=content.tables)
    # No single site is ever made up for it.
    assert source.facility == "" and recorded_sites(source, PROFILE) == ("north", "south")
    assert not site_questions(source)
    assert not [p for p in detail_problems(source, PROFILE, PERIOD, in_report=True) if "site" in p]
    card = source_card_evidence(source, source_manager_status(report(source), (replace(content, source=source),))[0],
                                report(source))
    assert card.site == f"{NORTH}, {SOUTH}"
    # Once recorded, the next page load leaves it exactly as it is.
    assert establish_from_body(source, PROFILE, PERIOD, tables=content.tables) is source


@pytest.mark.parametrize("kind, raw", [
    ("txt", text_file((NORTH, EAST), "txt")),
    ("pdf", text_file((NORTH, SOUTH, EAST), "pdf")),
    ("csv", sheet((NORTH, EAST), "csv")),
    ("xlsx", sheet((NORTH, "", SOUTH), "xlsx")),                     # one row belongs to no site
    ("txt", f"Visited {NORTH} and {SOUTH}.".encode()),              # a mention is no label
], ids=["another site", "a third site", "another site in a row", "a row without a site", "only mentioned"])
def test_any_other_place_or_gap_stays_a_question(kind, raw):
    content = stored(kind, raw)
    source = establish_from_body(content.source, PROFILE, PERIOD, tables=content.tables)
    assert not recorded_sites(source, PROFILE) and not source.scope_review
    assert site_questions(source)


def test_a_name_two_sites_share_stays_a_question():
    shared = replace(PROFILE, facilities=(Facility("north", NORTH, ("Main Campus",)), Facility("south", SOUTH)))
    both = replace(shared, facilities=(shared.facilities[0], Facility("south", SOUTH, ("Campus Main",))))
    content = stored("txt", text_file((NORTH, "Campus Main"), "txt"), both)
    assert recorded_sites(establish_from_body(content.source, both, PERIOD), both) == ("north", "south")
    assert not recorded_sites(establish_from_body(content.source, shared, PERIOD), shared)


def test_both_sites_chosen_by_hand_settle_a_file_that_is_not_in_the_report():
    source = stored("txt", b"Inspected a synthetic pump.").source
    assert site_questions(source)
    chosen = correct_source_details(source, PROFILE, date(2026, 9, 14), MULTIPLE_FACILITIES,
                                    chosen_facilities=("north", "south"))
    assert not site_questions(chosen)
    # Other content, or another report's sites, is asked about again.
    assert site_questions(replace(chosen, page_texts=("Inspected another synthetic pump.",)))
    assert site_questions(chosen, replace(PROFILE, facilities=PROFILE.facilities[:1], scope_type="individual"))


@pytest.mark.parametrize("sites, recorded", [((NORTH,), ("north",)), ((NORTH, SOUTH), ("north", "south"))])
def test_the_files_month_does_not_void_its_recorded_sites(sites, recorded):
    content = stored("txt", text_file(sites, "txt") + b"\nVisits on 09/03 and 09/17.")
    blank = replace(content.source, service_date="", service_month="", facility="")
    source = establish_from_body(blank, PROFILE, PERIOD)
    assert source.service_date == "" and source_month(source) == (2026, 9)
    assert reviewed_scope(source, PROFILE)["facilities"] == list(recorded)
    assert detail_problems(source, PROFILE, PERIOD, in_report=True) == ()


def water(pages):
    with fitz.open() as pdf:
        for site, day in pages:
            pdf.new_page().insert_text((42, 55), f"Water Treatment Results\nFacility: {site}\nDate: {day}\n"
                                                 "Conductivity stable; performed water sample checks.")
        return pdf.tobytes()


@pytest.mark.parametrize("pages, added", [
    (((NORTH, "2026-09-14"), (SOUTH, "2026-09-15")), (1, 2)),
    (((NORTH, "2026-09-14"), (EAST, "2026-09-15")), ()),
    (((NORTH, "2026-09-14"), (SOUTH, "2026-08-15")), ()),
])
def test_water_results_for_both_sites_are_added_on_upload(pages, added):
    content, _ = sources.ingest(PROFILE, "water-results.pdf", water(pages))
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert plan.pages == added
    assert bool(plan.exceptions) is not bool(added)


WATER_PAGE = '''
import streamlit as st
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_setup import merge_blocks
from app.monthly_report_ui import _field
from app.monthly_report_upload_ui import render_section_uploads
blocks = st.session_state.setdefault("synthetic_blocks", {})
sources, additions, _ = render_section_uploads(synthetic_profiles()[1], ReportPeriod(2026, 9),
    "synthetic", _field, "water_reports", blocks=blocks)
st.session_state["synthetic_sources"] = sources
for key, block in additions.items():
    blocks[key] = merge_blocks(blocks.get(key), block)
'''


def test_the_water_section_adds_a_two_site_file_without_asking_for_its_site(monkeypatch):
    stream = BytesIO(water(((NORTH, "2026-09-14"), (SOUTH, "2026-09-15"))))
    stream.name = "water-results.pdf"
    monkeypatch.setattr(upload_ui.st, "file_uploader",
                        lambda label, **kwargs: [stream] if label == "Water-treatment files" else [])
    app = AppTest.from_string(WATER_PAGE, default_timeout=30).run()
    assert not app.exception
    app.run()
    assert len(app.session_state["synthetic_blocks"]["water_reports"].asset_hashes) == 2
    assert recorded_sites(app.session_state["synthetic_sources"][0], PROFILE) == ("north", "south")
    assert not [w.value for w in app.warning if "site" in w.value]


WRITING_PANEL = '''
import streamlit as st
from app.monthly_report_ai_ui import render_drafting
from app.monthly_report_ui import _field
render_drafting(st.session_state["synthetic_draft"], {}, "synthetic", _field, allowed_keys={"activity_summary"})
'''


def test_finding_facts_reads_files_recorded_for_both_sites():
    visits = stored("txt", text_file((NORTH, SOUTH), "txt"))
    visits = replace(visits, source=establish_from_body(visits.source, PROFILE, PERIOD))
    other = stored("txt", b"Inspected a synthetic boiler.", name="synthetic-unknown")
    app = AppTest.from_string(WRITING_PANEL, default_timeout=30)
    app.session_state["synthetic_draft"] = replace(report(visits.source), sources=(visits.source, other.source))
    app.session_state["synthetic_evidence"] = (visits, other)
    app.run()
    assert not app.exception
    assert any(c.value.startswith("1 of 2 uploaded sources are eligible") for c in app.caption)
    assert not next(b for b in app.button if b.label == "Find facts across eligible uploaded files").disabled


def test_the_report_page_records_both_sites_of_an_uploaded_spreadsheet(monkeypatch, tmp_path):
    """The whole page, one section at a time as in production."""
    import test_monthly_report_ui as pages
    from test_monthly_report_source_workspace_ui import uploads
    from test_monthly_report_upload_ui import current_draft
    monkeypatch.setenv("EPC_MONTHLY_PAGED_EDITOR", "1")
    monkeypatch.setattr(pages, "synthetic_profiles", lambda: (PROFILE,))
    app = pages.monthly(monkeypatch, tmp_path)
    second = next(box for box in app.checkbox if box.label == SOUTH)
    if not second.value:
        second.check().run()
    assert {site.title for site in current_draft(app).profile.facilities} == {NORTH, SOUTH}
    next(b for b in app.button if b.key == "monthly_page_jump_sources").click().run()
    uploads(monkeypatch, (("synthetic-orders.csv", sheet((NORTH, SOUTH), "csv")),))
    app.run()
    app.run()
    assert not app.exception
    draft = current_draft(app)
    source, = draft.sources
    assert source.facility == "" and recorded_sites(source, draft.profile) == ("north", "south")
    assert not [check for check in preflight(draft) if check.code == "source_facility"]
