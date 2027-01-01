"""Standing "pending" status carries into each new month (#1780 items 6, 9).

Owner decision, 31 Dec 2026: "Carry them forward". The Pending work-order
grids, the pending M&V wording and the ENFRA Connect explanation carry with
the month updated. Dated monthly work still starts fresh.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document

from app.monthly_report_docx import assemble_docx
from app.monthly_report_import import ImportItem
from app.monthly_report_model import (BlockSpec, ReportDraft, ReportPeriod, ReportTable, ResolvedBlock,
                                      SectionSpec, synthetic_profiles)
from app.monthly_report_setup import new_month_draft, normalize_mbcx, start_report_month
from app.monthly_report_standing_status import (STANDING_REF, imported_standing_blocks, pending_table,
                                                standing_text)

OCTOBER = ReportPeriod(2026, 10)
NOVEMBER = ReportPeriod(2026, 11)
PENDING = "Synthetic reporting is pending setup. No October 2026 synthetic data is included in this report."
GRID = ReportTable(("Received", "Jan", "Feb"), (("", "Pending", "Pending"),), "synthetic-grid")


def draft_with(*blocks):
    sections = (
        SectionSpec("activity", "2", "Synthetic activity", (BlockSpec("work_orders", "rich_text"),)),
        SectionSpec("scorecards", "3", "Synthetic results", (BlockSpec("utility_analysis", "rich_text"),)),
        SectionSpec("mbcx", "4", "Synthetic commissioning",
                    (BlockSpec("mbcx_status", "rich_text"), BlockSpec("mbcx_report", "pdf_pages"))),
    )
    return ReportDraft(synthetic_profiles()[0], OCTOBER, "Synthetic Editor", sections, blocks)


def block(draft, key):
    return next(b for b in draft.blocks if b.key == key)


def printed(draft):
    raw = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)
    document = Document(BytesIO(raw))
    return "\n".join(p.text for p in document.paragraphs), document


def test_standing_text_updates_the_month_and_stops_at_dated_work():
    assert standing_text(PENDING, OCTOBER, NOVEMBER) == PENDING.replace("October", "November")
    assert standing_text("October 2026", OCTOBER, NOVEMBER) == "November 2026"
    mixed = "Synthetic reporting is pending; no October 2026 report is included. Access was granted in October."
    assert standing_text(mixed, OCTOBER, NOVEMBER) == "Synthetic reporting is pending; no November 2026 report is included."
    assert standing_text("Synthetic pump was repaired on October 13.", OCTOBER, NOVEMBER) == ""
    assert standing_text("Synthetic study from August 2026 is pending.", OCTOBER, NOVEMBER) == ""
    assert standing_text("Synthetic work cost $400 and is pending.", OCTOBER, NOVEMBER) == ""
    assert standing_text("Synthetic study may be pending.", OCTOBER, NOVEMBER) == "Synthetic study may be pending."
    for dated in ("Inspection on 13 October 2026 is pending.", "Inspection on 2026-10-13 is pending.",
                  "Inspection on 10/13/2026 is pending.", "Synthetic checks this month are pending."):
        assert standing_text(dated, OCTOBER, NOVEMBER) == ""


def test_pending_grid_is_recognized_and_a_counted_grid_is_not():
    assert pending_table((GRID.columns, *GRID.rows))
    assert not pending_table((GRID.columns, ("", "12", "Pending")))
    assert not pending_table((GRID.columns, ("", "", "")))
    year_grid = (("Received", "Jan", "Feb"), ("", "Pending", "Pending"), ("", "July", "Aug"),
                 ("Closed", "Pending", "Pending"))
    assert pending_table(year_grid)
    # A headerless continuation fragment is checked, not an error.
    assert pending_table(((), ("", "Pending", "Pending")))
    assert not pending_table(((), ()))
    # Completed work beside a pending row is monthly work, not standing status.
    assert not pending_table((("Task", "Status"), ("Pump inspection", "Completed"),
                              ("Valve inspection", "Pending")))


def test_new_month_carries_pending_status_with_the_month_updated():
    prior = draft_with(
        ResolvedBlock("work_orders", "This month", text="Synthetic grid lead-in.", extra_tables=(GRID,)),
        ResolvedBlock("utility_analysis", "This month", text=PENDING),
        ResolvedBlock("mbcx_status", "This month", text=PENDING, references=(STANDING_REF,)),
        ResolvedBlock("mbcx_report", "This month"),
    )
    following = start_report_month(prior, NOVEMBER)
    expected = PENDING.replace("October", "November")
    assert block(following, "utility_analysis").text == expected
    assert block(following, "utility_analysis").source == "This month"
    assert block(following, "mbcx_status").text == expected
    assert block(following, "mbcx_status").source == "This month"
    assert block(following, "work_orders").extra_tables[0].rows == GRID.rows
    text, document = printed(following)
    assert text.count(expected) == 2 and "October 2026" not in text
    assert any("Pending" in cell.text for table in document.tables for row in table.rows for cell in row.cells)


def test_dated_work_and_counted_grids_still_start_fresh():
    counted = replace(GRID, rows=(("", "4", "7"),))
    prior = draft_with(
        ResolvedBlock("work_orders", "This month", text="Synthetic lead-in.", extra_tables=(counted,)),
        ResolvedBlock("utility_analysis", "This month", text="Synthetic results were within range."),
        ResolvedBlock("mbcx_status", "This month", text="Synthetic checks passed this month."),
        ResolvedBlock("mbcx_report", "This month"),
    )
    following = start_report_month(prior, NOVEMBER)
    assert not block(following, "work_orders").extra_tables[0].rows
    assert not block(following, "work_orders").text
    assert not block(following, "utility_analysis").text
    assert block(following, "mbcx_status").source == "Omit"


def test_carried_mbcx_wording_survives_normalizing_and_has_a_box():
    prior = draft_with(ResolvedBlock("mbcx_status", "This month", text=PENDING, references=(STANDING_REF,)),
                       ResolvedBlock("mbcx_report", "This month"))
    assert block(normalize_mbcx(prior), "mbcx_status").source == "This month"
    following = new_month_draft(prior, NOVEMBER)
    status = block(following, "mbcx_status")
    assert status.source == "This month" and STANDING_REF in status.references
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_mbcx_ui import render_mbcx
def field(key, value):
    if key not in st.session_state:
        st.session_state[key] = value
    return key
st.session_state.setdefault("status", STATUS)
st.session_state.setdefault("pages", PAGES)
st.session_state["status"], st.session_state["pages"] = render_mbcx(
    st.session_state["status"], st.session_state["pages"], "probe", field, lambda block: block)
'''.replace("STATUS", repr(status)).replace("PAGES", repr(block(following, "mbcx_report")))
       .replace("ResolvedBlock(", "__import__('app.monthly_report_model', fromlist=['x']).ResolvedBlock(")).run()
    assert not app.exception
    assert [box.label for box in app.text_area] == ["MBCx status wording"]
    app.text_area[0].set_value("Synthetic corrected wording is pending.").run()
    assert app.session_state["status"].text == "Synthetic corrected wording is pending."
    assert STANDING_REF in app.session_state["status"].references


def _item(number, kind, section, slot, text="", rows=()):
    return ImportItem(f"item-{number:04d}", kind, "word/document.xml", number, 0, section=section,
                      suggested_slot=slot, text=text, rows=rows)


def test_starting_report_import_fills_standing_status(monkeypatch):
    import app.monthly_report_start_import as start_import
    monkeypatch.setattr(start_import, "cover_report_periods", lambda inspection: [(2026, 10)])
    items = (
        _item(1, "text", "activity", "work_orders", "SYNTHETIC STATUS"),
        _item(2, "text", "activity", "work_orders", "Synthetic grid lead-in."),
        _item(3, "table", "activity", "work_orders", rows=(("Received", "Jan", "Feb"), ("", "Pending", "Pending"))),
        _item(4, "text", "activity", "work_orders", "Synthetic repair finished on October 9."),
        _item(5, "text", "scorecards", "utility_analysis", "October 2026"),
        _item(6, "text", "scorecards", "utility_analysis", PENDING),
        _item(7, "text", "mbcx", "", PENDING),
        _item(8, "text", "mbcx", "", "Synthetic platform explanation."),
    )
    inspection = type("Inspection", (), {"items": items, "sha256": "synthetic"})()
    same = {"source_site_relation": "same", "source_sha256": "synthetic"}
    plans = ({"key": "activity", **same}, {"key": "scorecards", **same}, {"key": "mbcx", **same})
    blocks = {b.key: b for b in imported_standing_blocks(inspection, plans, (), NOVEMBER)}
    expected = PENDING.replace("October", "November")
    assert blocks["work_orders"].text == "SYNTHETIC STATUS\n\nSynthetic grid lead-in."
    assert blocks["work_orders"].extra_tables[0].rows == (("", "Pending", "Pending"),)
    assert blocks["utility_analysis"].text == "November 2026\n\n" + expected
    assert blocks["mbcx_status"].text == expected + "\n\nSynthetic platform explanation."
    assert all(STANDING_REF in b.references for b in blocks.values())
    omitted = ({"key": "activity", **same}, {"key": "scorecards", "omit": True, **same})
    assert set(b.key for b in imported_standing_blocks(inspection, omitted, (), NOVEMBER)) == {"work_orders"}
    other_site = tuple({**plan, "source_site_relation": "different"} for plan in plans)
    assert imported_standing_blocks(inspection, other_site, (), NOVEMBER) == ()
    monkeypatch.setattr(start_import, "cover_report_periods", lambda inspection: [(2026, 11)])
    assert imported_standing_blocks(inspection, plans, (), NOVEMBER) == ()


def test_edited_wording_that_is_no_longer_pending_stops_carrying():
    edited = ResolvedBlock("mbcx_status", "This month", text="Synthetic commissioning checks passed.",
                           references=(STANDING_REF,))
    following = new_month_draft(draft_with(edited, ResolvedBlock("mbcx_report", "This month")), NOVEMBER)
    status = block(following, "mbcx_status")
    assert STANDING_REF not in status.references and status.source == "Omit"


def test_headings_of_a_standing_pending_grid_carry_with_the_grid():
    heading = "Synthetic work orders received\nSynthetic work orders closed"
    standing = ResolvedBlock("work_orders", "This month", text=heading, extra_tables=(GRID,),
                             references=(STANDING_REF,))
    following = new_month_draft(draft_with(standing, ResolvedBlock("mbcx_report", "This month")), NOVEMBER)
    carried = block(following, "work_orders")
    assert carried.text == heading and carried.extra_tables[0].rows == GRID.rows
    # Wording that is no longer pending and has no grid still starts fresh.
    plain = ResolvedBlock("work_orders", "This month", text=heading, references=(STANDING_REF,))
    following = new_month_draft(draft_with(plain, ResolvedBlock("mbcx_report", "This month")), NOVEMBER)
    assert not block(following, "work_orders").text


NOTE_TABLE = (("October 2026 Synthetic Calls", "Column 2", "Column 3"),
              ("WO #", "Finish Date", "Area"),
              ("Synthetic call counts remain pending the new system.", "", ""))


def test_pending_note_table_rolls_its_title_and_keeps_its_note():
    from app.monthly_report_standing_status import pending_note_table
    rolled = pending_note_table(NOTE_TABLE, OCTOBER, NOVEMBER)
    assert rolled[0][0] == "November 2026 Synthetic Calls"
    assert rolled[1:] == [NOTE_TABLE[1], NOTE_TABLE[2]]
    # Real calls, a dated note or a note that no longer says pending are monthly work.
    calls = NOTE_TABLE[:2] + (("WO-101", "2026-10-09", "Synthetic plant"),)
    dated = NOTE_TABLE[:2] + (("Synthetic counts were pending on October 9.", "", ""),)
    done = NOTE_TABLE[:2] + (("Synthetic counts are now available.", "", ""),)
    for rows in (calls, dated, done):
        assert pending_note_table(rows, OCTOBER, NOVEMBER) is None
    # A blank row left by the row editor is kept and does not block the carry.
    blank = NOTE_TABLE + (("", "", ""),)
    assert pending_note_table(blank, OCTOBER, NOVEMBER)[3] == ("", "", "")
    assert pending_note_table(NOTE_TABLE[:2] + (("", "", ""),), OCTOBER, NOVEMBER) is None


def test_starting_report_import_carries_the_service_call_note(monkeypatch):
    import app.monthly_report_start_import as start_import
    monkeypatch.setattr(start_import, "cover_report_periods", lambda inspection: [(2026, 10)])
    items = (
        _item(1, "text", "maintenance", "", "Synthetic Client Calls"),
        _item(2, "text", "maintenance", "", "Synthetic system change is underway; October 2026 counts are pending."),
        _item(3, "text", "maintenance", "", "Synthetic follow-ups: a pump was checked on October 3."),
        _item(4, "table", "maintenance", "service_calls", rows=NOTE_TABLE),
    )
    inspection = type("Inspection", (), {"items": items, "sha256": "synthetic"})()
    plans = ({"key": "maintenance", "source_site_relation": "same", "source_sha256": "synthetic"},)
    blocks = {b.key: b for b in imported_standing_blocks(inspection, plans, (), NOVEMBER)}
    calls = blocks["service_calls"]
    assert calls.text == ("Synthetic Client Calls\n\n"
                          "Synthetic system change is underway; November 2026 counts are pending.")
    table = calls.extra_tables[0]
    assert table.columns[0] == "November 2026 Synthetic Calls"
    assert table.rows == NOTE_TABLE[1:]
    assert STANDING_REF in calls.references


def test_new_month_carries_the_service_call_note():
    sections = (SectionSpec("maintenance", "5", "Synthetic maintenance",
                            (BlockSpec("service_calls", "table", columns=()),)),)
    table = ReportTable(NOTE_TABLE[0], NOTE_TABLE[1:], "synthetic-calls")
    prior = ReportDraft(synthetic_profiles()[0], OCTOBER, "Synthetic Editor", sections, (
        ResolvedBlock("service_calls", "This month", text="Synthetic counts are pending for October 2026.",
                      extra_tables=(table,), references=(STANDING_REF,)),))
    following = new_month_draft(prior, NOVEMBER)
    calls = block(following, "service_calls")
    assert calls.text == "Synthetic counts are pending for November 2026."
    assert calls.extra_tables[0].columns[0] == "November 2026 Synthetic Calls"
    assert calls.extra_tables[0].rows == NOTE_TABLE[1:]
