"""RFI Matrix: on by default, removable, checkable status boxes that carry over.

Owner decision (11 Dec 2026): "Include by default, with an option to remove.
It should have checkable boxes, as needed, and carry over correctly." A
ticked box is stored as "X", the mark the owner's reports use. Synthetic
values only.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from streamlit.testing.v1 import AppTest

from app.monthly_report_docx import _build_docx
from app.monthly_report_model import (ReportPeriod, ReportTable, ResolvedBlock, default_sections,
                                      included_sections, synthetic_draft, synthetic_profiles)
from app.monthly_report_row_cards_ui import rfi_check_columns
from app.monthly_report_setup import new_month_draft

SCRIPT = '''
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _edit_content
from app.monthly_report_model import ReportPeriod, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles
from app.monthly_report_ui import _field
original = replace(synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9)),
    sections=default_sections(), blocks=(ResolvedBlock("rfi_matrix", "This month"),))
draft = st.session_state.setdefault("draft", original)
spec = next(spec for section in draft.sections for spec in section.blocks if spec.key == "rfi_matrix")
block = next(block for block in draft.blocks if block.key == "rfi_matrix")
changed = _edit_content(spec, block, SimpleNamespace(profile=draft.profile), "rfi_check", {}, _field, draft)
st.session_state["draft"] = replace(draft, blocks=tuple(
    changed if item.key == changed.key else item for item in draft.blocks))
'''

SITE_COLUMNS = ("#", "Requested Items", "North / South")


def _app(incoming=None):
    app = AppTest.from_string(SCRIPT).run()
    if incoming is not None:
        draft = app.session_state["draft"]
        app.session_state["draft"] = replace(draft, blocks=(incoming,))
        app.run()
    assert not app.exception
    return app


def _block(app):
    return app.session_state["draft"].blocks[0]


def _press(app, label, index=0):
    [item for item in app.button if item.label == label][index].click().run()
    assert not app.exception


def test_rfi_matrix_is_an_included_appendix_by_default():
    rfi = next(section for section in default_sections() if section.key == "rfi")
    assert rfi.included and rfi.appendix and rfi.number == "G"
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    assert "rfi" in {section.key for section in included_sections(draft.sections)}


def test_status_columns_are_checkable_only_where_values_are_marks():
    spec = next(section for section in default_sections() if section.key == "rfi").blocks[0]
    assert rfi_check_columns(spec.columns, ("Facility", "Requested item", "Status"), ()) == (False, False, True)
    rows = (("1", "Floor plans", "X"), ("", "Equipment list", "In progress"), ("2", "Drawings", ""))
    assert rfi_check_columns(spec.columns, SITE_COLUMNS, rows) == (False, False, True)
    # Unknown codes stay typed text; a column with nothing recorded is not guessed.
    assert rfi_check_columns(spec.columns, SITE_COLUMNS, (("1", "Plans", "NR"),)) == (False, False, False)
    assert rfi_check_columns(spec.columns, SITE_COLUMNS, (("1", "Plans", ""),)) == (False, False, False)


def test_ticking_a_new_request_records_the_owners_mark():
    app = _app()
    _press(app, "Add request")
    next(item for item in app.text_area if item.label == "Requested item").set_value("Synthetic floor plans").run()
    box = next(item for item in app.checkbox if item.label == "Status — complete")
    box.check().run()
    assert not app.exception
    assert _block(app).rows == (("", "Synthetic floor plans", "X"),)
    next(item for item in app.checkbox if item.label == "Status — complete").uncheck().run()
    assert _block(app).rows == (("", "Synthetic floor plans", ""),)
    next(item for item in app.text_input if item.label == "Status — other status").set_value("In progress").run()
    assert _block(app).rows == (("", "Synthetic floor plans", "In progress"),)


def test_imported_site_status_keeps_in_progress_until_ticked():
    table = ReportTable(SITE_COLUMNS, (("1", "Synthetic floor plans", "X"),
                                       ("", "Synthetic equipment list", "In progress")), "synthetic-rfi-frame")
    incoming = ResolvedBlock("rfi_matrix", "Last month", extra_tables=(table,))
    app = _app(incoming)
    assert _block(app) == incoming
    _press(app, "Edit request", 1)
    box = next(item for item in app.checkbox if item.label == "North / South — complete")
    assert box.value is False
    assert next(item for item in app.text_input if item.label == "North / South — other status").value == "In progress"
    _press(app, "Close editing")
    assert _block(app) == incoming, "opening and closing changes nothing"
    _press(app, "Edit request", 1)
    next(item for item in app.checkbox if item.label == "North / South — complete").check().run()
    assert _block(app).extra_tables[0].rows == (("1", "Synthetic floor plans", "X"),
                                                ("", "Synthetic equipment list", "X"))
    assert _block(app).extra_tables[0].reference == table.reference
    _press(app, "Close editing")
    _press(app, "Edit request", 0)
    box = next(item for item in app.checkbox if item.label == "North / South — complete")
    assert box.value is True
    box.uncheck().run()
    assert _block(app).extra_tables[0].rows[0] == ("1", "Synthetic floor plans", "")


def _rfi_draft(included=True):
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    table = ReportTable(SITE_COLUMNS, (("1", "Synthetic floor plans", "X"),
                                       ("2", "Synthetic equipment list", "In progress")), "synthetic-rfi-frame")
    spec_key = next(b.key for s in draft.sections if s.key == "rfi" for b in s.blocks)
    blocks = tuple(replace(block, source="This month", text="", extra_tables=(table,))
                   if block.key == spec_key else block for block in draft.blocks)
    sections = tuple(replace(section, included=included) if section.key == "rfi" else section
                     for section in draft.sections)
    return replace(draft, blocks=blocks, sections=sections), spec_key, table


def test_ticked_requests_and_the_choice_to_remove_carry_into_next_month():
    draft, key, table = _rfi_draft()
    following = new_month_draft(draft, ReportPeriod(2026, 10))
    carried = next(block for block in following.blocks if block.key == key)
    assert carried.extra_tables[0].rows == table.rows
    assert next(section for section in following.sections if section.key == "rfi").included
    removed, _, _ = _rfi_draft(included=False)
    later = new_month_draft(removed, ReportPeriod(2026, 10))
    assert not next(section for section in later.sections if section.key == "rfi").included


def _word_text(draft):
    document = Document(BytesIO(_build_docx(draft)))
    cells = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    return "\n".join([paragraph.text for paragraph in document.paragraphs] + cells)


def test_rfi_matrix_prints_in_word_and_leaves_when_removed():
    draft, _, _ = _rfi_draft()
    text = _word_text(draft)
    assert "RFI Matrix" in text and "Synthetic floor plans" in text and "In progress" in text
    removed, _, _ = _rfi_draft(included=False)
    assert "Synthetic floor plans" not in _word_text(removed)
