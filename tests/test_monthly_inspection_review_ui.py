"""Synthetic source-manager review; no implicit acceptance or shared writes."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from shutil import which

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_inspection_review as review, monthly_report_sources as sources
from app.monthly_report_inspection_measurements import prepare
from app.monthly_report_model import ReportPeriod, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles
from test_monthly_inspection_measurements import workbook, pdf_table


APP = '''
import streamlit as st
from dataclasses import replace
from app.monthly_report_inspection_review_ui import render
draft = st.session_state['test_draft']
contents = st.session_state['test_contents']
blocks = {block.key: block for block in draft.blocks}
draft, blocks = render(draft, blocks, 'synthetic', contents, contents[0].source.id if contents else None)
st.session_state['test_draft'] = replace(draft, blocks=tuple(blocks.values()))
'''


def app_for(monkeypatch, tmp_path, rows, pdf_rows=None, *, hidden=False, columns=None):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    raw = workbook(rows, hidden=hidden) if columns is None else workbook(rows, columns=columns, hidden=hidden)
    xlsx, _ = sources.ingest(profile, "synthetic.xlsx", raw)
    contents = [xlsx]
    if pdf_rows is not None:
        pdf, _ = sources.ingest(profile, "synthetic.pdf", pdf_table(pdf_rows))
        contents.append(pdf)
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(synthetic_draft(profile, period), sections=sections, synthetic=False,
                    blocks=(ResolvedBlock("activity_summary", "This month", text="Synthetic activity."),),
                    sources=tuple(content.source for content in contents))
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state["test_draft"] = draft
    app.session_state["test_contents"] = tuple(contents)
    return app.run()


def button(app, label):
    return next(item for item in app.button if item.label == label)


def test_submit_guard_token_changes_with_report_source_review_and_reading():
    from app.monthly_report_inspection_review_ui import _submit_guard_token
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    bundle = {'scope': 'scope-a', 'source_fingerprint': 'source-a', 'decisions': []}
    token = _submit_guard_token(draft, bundle, 'row-a', 'source-row-a')
    assert len(token) == 64
    assert token == _submit_guard_token(draft, bundle, 'row-a', 'source-row-a')
    assert token != _submit_guard_token(replace(draft, period=ReportPeriod(2026, 12)), bundle, 'row-a', 'source-row-a')
    for changed in (dict(bundle, scope='scope-b'), dict(bundle, source_fingerprint='source-b'),
                    dict(bundle, decisions=[{'changed': True}])):
        assert token != _submit_guard_token(draft, changed, 'row-a', 'source-row-a')
    assert token != _submit_guard_token(draft, bundle, 'row-b', 'source-row-a')
    assert token != _submit_guard_token(draft, bundle, 'row-a', 'source-row-b')


def test_submit_guard_marker_escapes_source_text_in_html_attributes():
    from html.parser import HTMLParser
    from app.monthly_report_inspection_review_ui import _submit_guard_marker

    class MarkerParser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            self.tag, self.attrs = tag, dict(attrs)

    defaults = {'Note': '</span><script>alert("synthetic")</script> & "quoted"'}
    marker = _submit_guard_marker('a' * 64, defaults)
    assert '<script>' not in marker
    parser = MarkerParser()
    parser.feed(marker)
    assert parser.tag == 'span'
    assert json.loads(parser.attrs['data-enfra-inspection-defaults']) == defaults


def test_matching_sources_require_one_explicit_review_then_include(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,), (row,))
    def stored():
        return {str(path.relative_to(tmp_path)): sha256(path.read_bytes()).hexdigest()
                for path in tmp_path.rglob('*') if path.is_file()}
    original_storage = stored()
    assert not app.exception and not app.session_state["test_draft"].source_row_reviews
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert not review.saved(app.session_state["test_draft"])["decisions"]
    button(app, "Accept these 1 readings").click().run()
    assert not app.exception
    assert len(review.saved(app.session_state["test_draft"])["decisions"]) == 1
    assert not app.session_state["test_draft"].blocks[0].extra_tables
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    draft = app.session_state["test_draft"]
    assert stored() == original_storage  # Review and publication changed only this working draft.
    assert review.check_binding(draft) is None
    assert draft.blocks[0].extra_tables[0].rows[0][1:] == ("DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")


def test_edited_inspection_table_requires_explicit_review_before_rebinding(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,))
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    draft = app.session_state["test_draft"]
    block = draft.blocks[0]
    table, = block.extra_tables
    edited = replace(table, rows=((*table.rows[0][:-3], "25", "Hz", "Checked"),))
    app.session_state["test_draft"] = replace(draft, blocks=(replace(block, extra_tables=(edited,)),))
    app.run()
    assert not app.exception and review.check_binding(app.session_state["test_draft"])
    button(app, "Review inspection table changes").click().run()
    assert not app.exception
    assert any(frame.value.to_dict("records")[0].get("After reading") == "25" for frame in app.dataframe)
    assert review.check_binding(app.session_state["test_draft"])
    # Submitting without the explicit confirmation must not rebind the edit.
    button(app, "Keep reviewed inspection changes").click().run()
    assert not app.exception and review.check_binding(app.session_state["test_draft"])
    assert any("Check the confirmation" in warning.value for warning in app.warning)
    # The check and submit are one form submission, even when used quickly.
    next(item for item in app.checkbox if item.label.startswith("I checked these changes")).check()
    button(app, "Keep reviewed inspection changes").click().run()
    assert not app.exception
    result = app.session_state["test_draft"]
    assert result.blocks[0].extra_tables == (edited,)
    assert review.check_binding(result) is None


def test_named_measurements_are_visible_and_included_separately(monkeypatch, tmp_path):
    columns = ("Site", "Equipment ID", "Inspection date", "Measurement type", "Reading", "Unit", "Note")
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "Voltage", "24", "V", "Inspected"),
            ("Demo North", "DRIVE-1", "2026-11-12", "Current", "2", "A", "Inspected"))
    app = app_for(monkeypatch, tmp_path, rows, columns=columns)
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert {row["Measurement"] for row in app.dataframe[0].value.to_dict("records")} == {"Voltage", "Current"}
    button(app, "Accept these 2 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    table, = app.session_state["test_draft"].blocks[0].extra_tables
    assert table.columns == review.NAMED_COLUMNS
    assert {(row[3], row[4]) for row in table.rows} == {("Voltage", "24"), ("Current", "2")}


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_reviewed_source_manager_values_reach_actual_outputs(monkeypatch, tmp_path):
    from docx import Document
    import pymupdf
    from app.monthly_report_docx import generate_report
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,), (row,))
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    draft = app.session_state["test_draft"]
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    word = Document(BytesIO(package.docx))
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    assert cells.count("DRIVE-1") == 1 and all(value in cells for value in ("24", "Hz", "Inspected"))
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
    assert text.count("DRIVE-1") == 1 and all(value in text for value in ("24", "Hz", "Inspected"))


def test_conflicting_original_choice_loads_its_own_values(monkeypatch, tmp_path):
    first = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    second = ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (first,), (second,))
    button(app, "Review current inspection files").click().run()
    assert not app.exception and not any("Accept these" in item.label for item in app.button)
    draft = app.session_state["test_draft"]
    contents = app.session_state["test_contents"]
    group, = prepare(draft, contents).groups
    chosen = next(row for option in group.options for row in option if row.reading == "25")
    next(item for item in app.selectbox if item.label == "Original reading").set_value(chosen.key).run()
    assert not app.exception
    assert next(item for item in app.text_input if item.label == "Reading").value == "25"
    button(app, "Mark reading ready").click().run()
    assert not app.exception
    decision, = review.saved(app.session_state["test_draft"])["decisions"]
    assert decision["choice"] == chosen.key and decision["values"]["reading"] == "25"


def test_distinct_readings_can_be_separately_reviewed_and_included(monkeypatch, tmp_path):
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "First reading"),
            ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Second reading"))
    app = app_for(monkeypatch, tmp_path, rows)
    button(app, "Review current inspection files").click().run()
    button(app, "Review as separate readings").click().run()
    app.run()  # The guided host reruns after committing this review state.
    assert not app.exception
    draft = app.session_state["test_draft"]
    group, = prepare(draft, app.session_state["test_contents"]).groups
    original_rows = sorted((row for option in group.options for row in option), key=lambda row: row.reading)
    for row in original_rows:
        next(item for item in app.selectbox if item.label == "Reading to review").set_value(
            review.split_row_key(group, row)).run()
        assert next(item for item in app.text_input if item.label == "Reading").value == row.reading
        button(app, "Mark reading ready").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    draft = app.session_state["test_draft"]
    assert review.check_binding(draft) is None
    assert {row[3] for row in draft.blocks[0].extra_tables[0].rows} == {"24", "25"}


def test_save_and_next_keeps_the_edit_and_selects_only_an_unreviewed_reading(monkeypatch, tmp_path):
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "First reading"),
            ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Second reading"))
    app = app_for(monkeypatch, tmp_path, rows)
    button(app, "Review current inspection files").click().run()
    button(app, "Review as separate readings").click().run()
    app.run()
    picker = next(item for item in app.selectbox if item.label == "Reading to review")
    first = picker.value
    value = next(item for item in app.text_input if item.label == "Reading")
    value.set_value("24.5")
    button(app, "Mark ready and review next").click().run()
    assert not app.exception
    decisions = review.saved(app.session_state["test_draft"])["decisions"]
    assert any(item["group"] == first and item["values"]["reading"] == "24.5" for item in decisions)
    app.run()  # The guided host reruns after committing the form.
    assert not app.exception
    assert next(item for item in app.selectbox if item.label == "Reading to review").value != first
    assert next(item for item in app.text_input if item.label == "Reading").value == "25"
    assert not any(item.label == "Mark ready and review next" for item in app.button)
    button(app, "Mark reading ready").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    assert {row[3] for row in app.session_state["test_draft"].blocks[0].extra_tables[0].rows} == {"24.5", "25"}


def test_failed_save_does_not_advance_inspection_selection(monkeypatch, tmp_path):
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "First"),
            ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Second"))
    app = app_for(monkeypatch, tmp_path, rows)
    button(app, "Review current inspection files").click().run()
    button(app, "Review as separate readings").click().run()
    app.run()
    first = next(item for item in app.selectbox if item.label == "Reading to review").value
    def reject_save(*args, **kwargs):
        raise ValueError("Synthetic save conflict")
    monkeypatch.setattr(review, "save", reject_save)
    button(app, "Mark ready and review next").click().run()
    assert not app.exception
    assert any("Synthetic save conflict" in warning.value for warning in app.warning)
    assert next(item for item in app.selectbox if item.label == "Reading to review").value == first
    assert not any(item["group"] == first for item in review.saved(app.session_state["test_draft"])["decisions"])


def test_next_reading_wraps_and_skips_existing_decisions():
    from app.monthly_report_inspection_review_ui import _next_unreviewed
    entries = [("first",), ("second",), ("third",)]
    assert _next_unreviewed(entries, "third", {"second": {}}) == "first"
    assert _next_unreviewed(entries, "first", {"second": {}, "third": {}}) is None
    assert _next_unreviewed(entries, "missing", {}) is None
    assert _next_unreviewed([("first",), ("first",), ("second",)], "first", {"second": {}}) is None


def test_removed_original_offers_safe_table_removal(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,))
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    app.session_state["test_draft"] = replace(app.session_state["test_draft"], sources=())
    app.session_state["test_contents"] = ()
    app.run()
    assert not app.exception and any("originals are no longer available" in w.value for w in app.warning)
    button(app, "Remove included inspection tables").click().run()
    draft = app.session_state["test_draft"]
    assert draft.blocks[0].text == "Synthetic activity." and not draft.blocks[0].extra_tables
    assert review.check_binding(draft) is None


def test_changed_extraction_can_be_reviewed_again_without_dropping_included_tables(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,))
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    draft = app.session_state["test_draft"]
    included = draft.blocks[0].extra_tables
    old_review = review.saved(draft)
    old_review["source_fingerprint"] = "0" * 64  # Earlier extraction identity for the same originals.
    app.session_state["test_draft"] = replace(draft, source_row_reviews=(json.dumps(old_review),))
    app.run()
    assert not app.exception and any("review current evidence" in warning.value for warning in app.warning)
    button(app, "Review current inspection files").click().run()
    draft = app.session_state["test_draft"]
    assert draft.blocks[0].extra_tables == included and review.check_binding(draft)
    app.run()  # The real guided host reruns after committing the replacement review.
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception and review.check_binding(app.session_state["test_draft"]) is None


def test_missing_unit_can_be_reviewed_without_automatic_approval(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,))
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert any("Unit is missing" in item.value for item in app.warning)
    next(item for item in app.text_input if item.label == "Unit").set_value("Hz")
    button(app, "Mark reading ready").click().run()
    assert not app.exception
    value = review.saved(app.session_state["test_draft"])
    assert value["decisions"][0]["values"]["unit"] == "Hz"
    assert not value["published"]


@pytest.mark.parametrize("row", [
    ("Demo North", "DRIVE-1", "2026-10-12", "24", "Hz", "Previous month"),
    ("Unrelated site", "DRIVE-1", "2026-11-12", "24", "Hz", "Out of scope"),
    ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Remittance: bank account 12345678"),
])
def test_unsafe_rows_can_be_left_out_but_not_approved(monkeypatch, tmp_path, row):
    app = app_for(monkeypatch, tmp_path, (row,))
    button(app, "Review current inspection files").click().run()
    assert not app.exception and button(app, "Mark reading ready").disabled
    assert not any(item.label.startswith("Accept these") for item in app.button)
    button(app, "Leave reading out").click().run()
    value = review.saved(app.session_state["test_draft"])
    assert len(value["decisions"]) == 1 and not value["decisions"][0]["included"]
    assert not any(value["decisions"][0]["values"].values())


def test_unreadable_inspection_sheet_is_identified_to_reviewer(monkeypatch, tmp_path):
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    app = app_for(monkeypatch, tmp_path, (row,), hidden=True)
    button(app, "Review current inspection files").click().run()
    assert not app.exception
    assert any("synthetic.xlsx" in item.value and "needs visible" in item.value for item in app.warning)
    assert not any(item.label == "Add reviewed inspection tables to Activity" for item in app.button)


def test_review_is_reachable_from_the_real_source_manager(monkeypatch, tmp_path):
    from app import monthly_report_upload_ui
    from test_monthly_report_upload_ui import app_with_library, upload, current_draft

    app, _ = app_with_library(monkeypatch, tmp_path)
    native_uploader = monthly_report_upload_ui.st.file_uploader
    row = ("Demo North", "DRIVE-1", "2026-09-12", "24", "Hz", "Inspected")
    upload(monkeypatch, "synthetic-inspections.xlsx", workbook((row,)))
    app.run(); app.run()  # The existing upload control performs the native read.
    monkeypatch.setattr(monthly_report_upload_ui.st, "file_uploader", native_uploader)
    app.run()
    assert not app.exception
    assert any(item.label == "Inspection measurements" for item in app.expander)
    assert not review.saved(current_draft(app))
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 1 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    app.run()
    draft = current_draft(app)
    activity = next(block for block in draft.blocks if block.key == "activity_summary")
    assert activity.extra_tables[0].rows[0][1:] == ("DRIVE-1", "2026-09-12", "24", "Hz", "Inspected")
    assert review.check_binding(draft) is None


def test_ready_grid_viewport_scales_up_to_ten_visible_rows():
    from app.monthly_report_inspection_review_ui import _ready_grid_height

    assert _ready_grid_height(1) == 160
    assert _ready_grid_height(1) < _ready_grid_height(5) < _ready_grid_height(10)
    assert _ready_grid_height(10) == _ready_grid_height(50) == 420


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_reviewed_named_readings_keep_measurement_value_and_unit_together_in_outputs(monkeypatch, tmp_path):
    from docx import Document
    import pymupdf
    from app.monthly_report_docx import generate_report

    columns = ("Site", "Equipment ID", "Inspection date", "Measurement type", "Reading", "Unit", "Note")
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "Voltage", "247", "V", "Synthetic baseline"),
            ("Demo North", "DRIVE-1", "2026-11-12", "Current", "83", "A", "Synthetic follow-up"))
    app = app_for(monkeypatch, tmp_path, rows, columns=columns)
    button(app, "Review current inspection files").click().run()
    button(app, "Accept these 2 readings").click().run()
    button(app, "Add reviewed inspection tables to Activity").click().run()
    assert not app.exception
    draft = app.session_state["test_draft"]
    result = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert result.docx and result.pdf, result.pdf_error
    expected = {("Voltage", "247", "V", "Synthetic baseline"),
                ("Current", "83", "A", "Synthetic follow-up")}
    word = Document(BytesIO(result.docx))
    named_rows = [tuple(cell.text for cell in row.cells[3:]) for table in word.tables
                  for row in table.rows if len(row.cells) == 7 and row.cells[1].text == "DRIVE-1"]
    assert len(named_rows) == 2 and set(named_rows) == expected
    with pymupdf.open(stream=result.pdf, filetype="pdf") as pdf:
        words = " ".join(" ".join(page.get_text().split()) for page in pdf)
    for reading in expected:
        assert " ".join(reading) in words
