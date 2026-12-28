"""Reviewed equipment readings print in the section the reviewer chose, once."""
from dataclasses import replace
from io import BytesIO
import json

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
import pymupdf
import pytest

from app import monthly_report_inspection_review as review, monthly_report_library as library
from app import monthly_report_sources as sources, monthly_report_training_review_flow as training_review
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_inspection_measurements import prepare
from app.monthly_report_issues import canonical_issues
from app.monthly_report_model import (
    ReportPeriod, ReportTable, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles)
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_setup import new_month_draft
from app.monthly_report_source_scope import correct_scope, source_uses
from app.monthly_report_training import EVENT_REF
from app.monthly_report_training_import import restore_training_review
from tests.conftest import requires_libreoffice
from test_monthly_capital_replacement import case  # noqa: F401 - fixture
from test_monthly_inspection_measurements import pdf_table, workbook
from test_monthly_inspection_review import row_values
from test_monthly_inspection_review_ui import APP, button
from test_monthly_report_asset_site_scope import NORTH, draft_for, sites  # noqa: F401 - fixture

SITE = "North Campus"
AGREED = (SITE, "AHU-14", "2026-11-12", "54", "Hz", "Belt tension checked")
CHOSEN = (SITE, "CH-02", "2026-11-13", "41", "psi", "Head pressure steady")
UNCHOSEN = (*CHOSEN[:3], "47", "psi", "Superseded reading")
FOREIGN = ("South Campus", "PUMP-9", "2026-11-13", "12", "gpm", "Other site")
TRAINING = (b"Topic,Date,Method,Participants,Hours,Status,Site\n"
            b"Synthetic lockout drill,2026-11-15,In person,North staff,,Completed,North Campus\n"
            b"Synthetic planned agenda,2026-11-17,Virtual,North staff,,Scheduled,North Campus\n"
            b"Synthetic foreign drill,2026-11-18,Virtual,South staff,2,Completed,South Campus\n"
            b"Synthetic prior drill,2026-10-12,Virtual,North staff,1,Completed,North Campus\n")
STANDING = "Standing requirement: annual arc flash refresher."
ISSUE = "Condensate pump alarm under observation."
RFI = ("Facility", "Requested item", "Status")
RFI_ROW = (SITE, "Synthetic valve schedule", "Open")


def report(*keys):
    """A single-site November report printing only the named sections."""
    base = draft_for((NORTH,), ResolvedBlock("activity_summary", "This month", text="Synthetic activity."))
    sections = tuple(replace(section, included=section.key in keys) for section in default_sections())
    blocks = [*base.blocks,
              ResolvedBlock("training_summary", "This month", text=STANDING),
              ResolvedBlock("equipment_issues", "This month", text=ISSUE),
              ResolvedBlock("rfi_matrix", "This month", extra_tables=(ReportTable(RFI, (RFI_ROW,)),))]
    used = {spec.key for section in sections if section.included for spec in section.blocks}
    return replace(base, sections=sections, blocks=tuple(block for block in blocks if block.key in used))


def block(draft, key):
    return next(item for item in draft.blocks if item.key == key)


def add_training(draft):
    content, _ = sources.ingest(draft.profile, "synthetic-training.csv", TRAINING)
    source = correct_scope(content.source, draft.profile, (NORTH.key,))
    draft = replace(draft, sources=(*draft.sources, source))
    value = training_review.prepare_review(draft, source, 1)
    draft = training_review.store_review(draft, value)
    previous = training_review.revision(value)
    for row in restore_training_review(value["record"]).rows[1:]:
        value = training_review.change_row(draft, value, row.key, {"Training": row.values[0]}, excluded=True)
    draft = training_review.store_review(draft, value, previous)
    return training_review.publish_review(draft, value, expected_revision=training_review.revision(value),
                                          expected_block=block(draft, "training_summary").fingerprint)


def reviewed(draft, rows=(AGREED, CHOSEN, FOREIGN), pdf_rows=(AGREED, UNCHOSEN)):
    """Upload both formats, then decide every reading. Nothing is included yet."""
    contents = tuple(sources.ingest(draft.profile, name, raw)[0] for name, raw in (
        ("synthetic-readings.xlsx", workbook(rows)), ("synthetic-readings.pdf", pdf_table(pdf_rows))))
    contents = tuple(replace(item, source=correct_scope(item.source, draft.profile, (NORTH.key,)))
                     for item in contents)
    draft = replace(draft, sources=(*draft.sources, *(item.source for item in contents)))
    proposal, value = prepare(draft, contents), review.begin(draft, contents)
    for group in proposal.groups:
        # The workbook reading is the reviewer's choice where the two differ.
        row = next(row for option in group.options for row in option if row.source_id == contents[0].source.id)
        value = review.decide(draft, contents, value, group=review.group_key(group), choice=row.key,
                              included=True, values=row_values(row), confirmed=True)
    for row in proposal.needs_review:
        value = review.decide(draft, contents, value, group=review.unresolved_key(row), choice=row.key,
                              included=False, values=row_values(row), confirmed=True)
    return review.save(draft, contents, value), contents, value, proposal


def include(draft, contents, value, name):
    return review.publish(draft, contents, value, expected_revision=review.revision(value),
                          expected_block=block(draft, name).fingerprint, confirmed=True, destination=name)


def reopened(draft):
    return library.draft_from_dict(json.loads(json.dumps(library.shared_draft_dict(draft))))


def word_sections(raw):
    """Text of each Heading 1 section, tables included, in document order."""
    document = Document(BytesIO(raw))
    result, title = {}, ""
    for element in document.element.body.iterchildren():
        if element.tag.endswith("}p"):
            paragraph = Paragraph(element, document)
            if paragraph.style.name == "Heading 1":
                title = paragraph.text
            text = paragraph.text
        elif element.tag.endswith("}tbl"):
            text = "\n".join(cell.text for row in Table(element, document).rows for cell in row.cells)
        else:
            continue
        result[title] = result.get(title, "") + "\n" + text
    return result


def pdf_sections(raw):
    """Text of each section's own pages, using the PDF's own bookmarks."""
    with pymupdf.open(stream=raw, filetype="pdf") as pdf:
        marks = [(title, page - 1) for level, title, page in pdf.get_toc() if level == 1]
        pages = [" ".join(page.get_text().split()) for page in pdf]
    ends = [start for _, start in marks[1:]] + [len(pages)]
    return {title: " ".join(pages[start:max(end, start + 1)]) for (title, start), end in zip(marks, ends)}


def only_in(sections, wanted, text):
    counts = {title: value.count(text) for title, value in sections.items() if text in value}
    assert list(counts.values()) == [1] and wanted in next(iter(counts)), (text, counts)


@requires_libreoffice
def test_training_and_equipment_readings_each_print_once_in_their_own_section(sites, tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft = add_training(report("activity", "issues", "training", "rfi"))
    draft, contents, value, proposal = reviewed(draft)
    assert {group.identity[1]: group.conflict for group in proposal.groups} == {"AHU-14": False, "CH-02": True}
    assert [row.equipment for row in proposal.needs_review] == ["PUMP-9"]  # Another site's record stays held.
    draft = include(draft, contents, value, "equipment_issues")

    # Opening the section turns its wording into an issue card, not the readings.
    draft = canonical_issues(draft)
    assert [item.text for item in draft.follow_ups] == [ISSUE]
    table, = block(draft, "equipment_issues").extra_tables
    assert table.rows == (AGREED, CHOSEN) and canonical_issues(draft) == draft
    assert not block(draft, "activity_summary").extra_tables

    draft = reopened(draft)
    assert review.check_binding(draft) is None
    assert not any(check.code == "inspection_source" for check in preflight(draft))
    assert source_uses(draft, contents[0].source.id)[0][:2] == ("rows", "equipment_issues")

    issues, training = (word_sections(section_preview_docx(draft, key)) for key in ("issues", "training"))
    for text in ("AHU-14", "CH-02", ISSUE):
        only_in(issues, "Equipment Performance Issues", text)
    only_in(training, "Training Summary", "Synthetic lockout drill")
    assert "AHU-14" not in str(training) + str(word_sections(section_preview_docx(draft, "activity")))

    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    for printed in (word_sections(package.docx), pdf_sections(package.pdf)):
        for text in (*AGREED[1:], *CHOSEN[1:3], CHOSEN[5], ISSUE):
            only_in(printed, "Equipment Performance Issues", text)
        for text in ("Synthetic lockout drill", STANDING):
            only_in(printed, "Training Summary", text)
        only_in(printed, "RFI Matrix", RFI_ROW[1])
        assert not any(text in str(printed) for text in (
            "Superseded reading", "PUMP-9", "Synthetic planned agenda", "Synthetic foreign drill", "Synthetic prior drill"))
    events = next(table for table in block(draft, "training_summary").extra_tables if table.reference == EVENT_REF)
    assert events.rows[0][-1] == ""  # Unknown hours stay blank, never zero.


def test_next_month_keeps_standing_content_and_drops_this_months_readings(sites, tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft = add_training(report("activity", "issues", "training", "rfi"))
    draft, contents, value, _ = reviewed(draft)
    draft = include(draft, contents, value, "equipment_issues")
    following = new_month_draft(draft, ReportPeriod(2026, 12))
    # The open issue continues; readings are neither content nor new issues.
    assert [item.text for item in following.follow_ups] == [ISSUE]
    issues = block(following, "equipment_issues")
    assert not issues.extra_tables and "inspection-review:" not in str(issues.references)
    assert not any(check.code == "inspection_source" for check in preflight(following))
    assert not any(table.reference == EVENT_REF for table in block(following, "training_summary").extra_tables)
    assert block(following, "rfi_matrix").extra_tables[0].rows == (RFI_ROW,)
    assert review.check_binding(draft) is None  # The month they were reviewed for is unchanged.


@pytest.mark.parametrize("name", ["activity_summary", "equipment_issues"])
def test_changed_readings_are_held_in_whichever_section_prints_them(sites, tmp_path, monkeypatch, name):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft, contents, value, _ = reviewed(report("activity", "issues"))
    draft = include(draft, contents, value, name)
    held = block(draft, name)
    table, = held.extra_tables
    edited = replace(held, extra_tables=(replace(table, rows=((*AGREED[:3], "99", *AGREED[4:]), CHOSEN)),))
    changed = replace(draft, blocks=tuple(edited if item.key == name else item for item in draft.blocks))
    problem, = [check for check in preflight(changed) if check.code == "inspection_source"]
    assert problem.blocking and problem.block_key == name
    with pytest.raises(ValueError, match="Inspection decisions or source tables changed"):
        review.verify_output_sources(changed)
    # The exact original must still be there when files are made.
    assert review.verify_output_sources(draft) is None
    source = contents[0].source
    path = sources._existing_original_path(draft.profile, source.sha256, source.suffix)
    path.unlink()
    path.write_bytes(b"damaged synthetic original")
    with pytest.raises(ValueError, match="original changed or is unavailable"):
        review.verify_output_sources(draft)
    # A report that leaves the section out prints no readings, so neither applies.
    omitted = replace(changed, sections=tuple(
        replace(section, included=section.included and all(spec.key != name for spec in section.blocks))
        for section in changed.sections))
    assert review.check_binding(omitted) is None and review.verify_output_sources(omitted) is None


def test_moving_readings_takes_an_explicit_removal(sites, tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft, contents, value, _ = reviewed(report("activity", "issues"))
    draft = include(draft, contents, value, "activity_summary")
    value = review.saved(draft)
    assert review.published_destination(value) == "activity_summary"
    with pytest.raises(ValueError, match="Remove the included inspection tables"):
        include(draft, contents, value, "equipment_issues")
    with pytest.raises(ValueError, match="Choose a report section"):
        include(replace(draft, blocks=(*draft.blocks, ResolvedBlock("service_calls", "This month"))),
                contents, value, "service_calls")
    draft = review.remove_published(draft, value, expected_revision=review.revision(value),
                                    expected_block=block(draft, "activity_summary").fingerprint, confirmed=True)
    value = review.saved(draft)
    assert not block(draft, "activity_summary").extra_tables and not review.published_destination(value)
    draft = include(draft, contents, value, "equipment_issues")
    assert block(draft, "equipment_issues").extra_tables[0].rows == (AGREED, CHOSEN)
    assert not block(draft, "activity_summary").extra_tables and review.check_binding(draft) is None


@pytest.mark.parametrize("name", ["activity_summary", "equipment_issues"])
def test_review_screen_offers_one_button_per_printed_section(sites, tmp_path, monkeypatch, name):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft, contents, _, _ = reviewed(report("activity", "issues"))
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state["test_draft"], app.session_state["test_contents"] = draft, contents
    app.run()
    prefix, places = "Add reviewed inspection tables to ", review.DESTINATIONS
    assert [item.label for item in app.button if item.label.startswith(prefix)] == [prefix + place for place in places.values()]
    button(app, prefix + places[name]).click().run().run()
    assert not app.exception
    result = app.session_state["test_draft"]
    assert [item.key for item in result.blocks if item.extra_tables] == [name]
    # Once included, only the same section is offered until the tables are removed.
    assert [item.label for item in app.button if item.label.startswith(prefix)] == [prefix + places[name]]
    assert any(places[name] in item.value and "remove the included tables first" in item.value for item in app.caption)
    button(app, "Remove included inspection tables").click().run().run()
    assert not app.exception and not any(item.extra_tables for item in app.session_state["test_draft"].blocks)
    assert len([item for item in app.button if item.label.startswith(prefix)]) == 2


def test_only_a_printed_section_is_offered(sites, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft, contents, _, _ = reviewed(report("issues"))
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state["test_draft"], app.session_state["test_contents"] = draft, contents
    app.run()
    assert [item.label for item in app.button if item.label.startswith("Add reviewed")] == [
        "Add reviewed inspection tables to Equipment Performance Issues"]


def test_capital_review_follows_its_appendix_when_readings_beside_it_leave(case):
    """An appendix table without its own reference is known only by position."""
    from app import monthly_report_capital_replacement as capital

    draft, _ = case
    issues = next(section for section in default_sections() if section.key == "issues")
    draft = replace(draft, sections=(*draft.sections, issues),
                    blocks=(*draft.blocks, ResolvedBlock("equipment_issues", "This month")))
    north = draft.profile.facilities[0].title
    content, _ = sources.ingest(draft.profile, "synthetic-readings.xlsx", workbook(((north, *AGREED[1:]),)))
    contents = (replace(content, source=correct_scope(content.source, draft.profile, ("north",))),)
    draft = replace(draft, sources=(*draft.sources, contents[0].source))
    group, = prepare(draft, contents).groups
    row = group.options[0][0]
    value = review.decide(draft, contents, review.begin(draft, contents), group=review.group_key(group),
                          choice=row.key, included=True, values=row_values(row), confirmed=True)
    draft = include(review.save(draft, contents, value), contents, value, "equipment_issues")
    # The covered-asset appendix arrives below the readings, then its year is reviewed.
    appendix = replace(block(draft, "end_of_life").extra_tables[0], reference="")
    draft = replace(draft, blocks=tuple(replace(item, extra_tables=(*item.extra_tables, appendix))
                                        if item.key == "equipment_issues" else item for item in draft.blocks))
    candidate, = capital.propose(draft)[0]
    draft = capital.apply(draft, candidate, confirmed=True)
    assert [len(table.rows) for table in block(draft, "equipment_issues").extra_tables] == [1, 2]
    assert capital.check_binding(draft) == "" and review.check_binding(draft) is None

    value = review.saved(draft)
    current = dict(expected_revision=review.revision(value),
                   expected_block=block(draft, "equipment_issues").fingerprint, confirmed=True)
    for changed, readings in ((canonical_issues(draft), 1), (review.publish(draft, contents, value, **current), 1),
                              (review.remove_published(draft, value, **current), 0),
                              (new_month_draft(draft, ReportPeriod(2026, 12)), 0)):
        tables = block(changed, "equipment_issues").extra_tables
        assert sum(table.columns[1] == "Equipment" for table in tables) == readings
        assert [table.rows[0][3] for table in tables if table.columns[1] == "Item"] == ["2041"]
        assert capital.check_binding(changed) == "" and review.check_binding(changed) is None


EDITOR = """
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _render_ordered_section, _refresh_period_editors_after_commit
from app.monthly_report_ui import _field
current = st.session_state['report']
section = next(item for item in current.sections if item.key == st.session_state['section'])
current, blocks = _render_ordered_section(current, section, {block.key: block for block in current.blocks},
    {spec.key: spec for spec in section.blocks}, SimpleNamespace(profile=current.profile), 'readings', {}, _field)
st.session_state['report'] = replace(current, blocks=tuple(blocks.values()))
_refresh_period_editors_after_commit('readings')
"""


@pytest.mark.parametrize("name, section", [("activity_summary", "activity"), ("equipment_issues", "issues")])
def test_section_editor_shows_included_readings_once_and_read_only(sites, tmp_path, monkeypatch, name, section):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft, contents, value, _ = reviewed(report("activity", "issues"))
    draft = include(draft, contents, value, name)
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"], app.session_state["section"] = draft, section
    # The open report restores its originals and shows their details once.
    app.session_state["readings_evidence"] = contents
    app.session_state["_monthly_source_details_managed"] = True
    app.run()
    assert not app.exception
    shown = [item.value for item in app.main.dataframe if "Equipment" in item.value.columns]
    assert [frame.to_numpy().tolist() for frame in shown] == [[list(AGREED), list(CHOSEN)]]
    # Readable without opening the collapsed Evidence area of the issues editor.
    assert not any("Equipment" in item.value.columns for panel in app.expander for item in panel.dataframe)
    result = app.session_state["report"]
    assert block(result, name).extra_tables == block(draft, name).extra_tables
    assert review.check_binding(result) is None


@requires_libreoffice
def test_uploaded_design_prints_readings_in_equipment_performance_issues(sites, tmp_path, monkeypatch):
    from app import pdf_converter
    from app.monthly_report_native_layout import build_native_docx

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    draft, contents, value, _ = reviewed(report("activity", "issues"))
    draft = canonical_issues(include(draft, contents, value, "equipment_issues"))
    design = Document()
    design.add_paragraph("Synthetic old site")
    for title in ("MONTHLY ACTIVITY SUMMARY", "EQUIPMENT PERFORMANCE ISSUES"):
        design.add_heading(title, 1)
        design.add_paragraph("Old synthetic placeholder")
    path = tmp_path / "synthetic-design.docx"
    design.save(path)
    raw = build_native_docx(draft, path)
    printed = {title.title(): text for title, text in word_sections(raw).items()}
    for text in ("AHU-14", "CH-02", ISSUE):
        only_in(printed, "Equipment Performance Issues", text)
    word = tmp_path / "synthetic-output.docx"
    word.write_bytes(raw)
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    with pymupdf.open(stream=pdf_converter.convert_to_pdf(word).read_bytes(), filetype="pdf") as pdf:
        text = " ".join(" ".join(page.get_text().split()) for page in pdf)
    assert all(text.count(value) == 1 for value in ("AHU-14", "CH-02", "Belt tension checked", ISSUE))
    assert "Old synthetic placeholder" not in text and "Superseded reading" not in text
