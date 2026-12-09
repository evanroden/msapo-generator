"""Submission scope, source receipts and reversible section edits. Refs #1259, #1358."""

from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import pytest

from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_clear_section import clear_section
from app.monthly_report_model import ReportFollowUp, ReportPeriod, ReportTable, ResolvedBlock
from app.monthly_report_receivable_intake import check_review_binding
from app.monthly_report_setup import start_report_month
from test_monthly_report_receivable_intake import prepared

OCT = ReportPeriod(2026, 10)
NOV = ReportPeriod(2026, 11)


def blocks(draft):
    return {block.key: block for block in draft.blocks}


def test_same_submission_retains_review_but_a_new_submission_owns_its_month(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    report, ar, _, _, original = prepared(monkeypatch)
    from app.monthly_report_sources import source_bytes
    from app.monthly_report_followups import confirmation
    item = ReportFollowUp("synthetic-proposal", "proposal", "Synthetic decision", OCT.key, status="pending")
    item = replace(item, reviewed_fingerprint=confirmation(item, OCT))
    capital = ResolvedBlock("capital_renewal", "Library", rows=(("Demo North", "P2", "Restore controls"),))
    proposal = ResolvedBlock("proposals", "This month", text="Current proposal table reviewed")
    report = replace(report, blocks=(*report.blocks, capital, proposal), follow_ups=(item,))

    for revision in (0, 1):
        library.save_snapshot(report, expected_revision=revision)
        report = library.load_snapshot(report.profile.contract, report.profile.key, OCT).draft
        assert start_report_month(report, OCT) == report
        assert report.follow_ups == (item,)
        assert check_review_binding(report) is None

    next_month = start_report_month(report, NOV)
    assert not any(i.category == "proposal" and i.included for i in next_month.follow_ups)
    assert not blocks(next_month)["proposals"].text
    assert not blocks(next_month)["accounts_receivable"].rows
    assert blocks(next_month)["capital_renewal"] == capital
    previous = library.load_snapshot(report.profile.contract, report.profile.key, OCT).draft
    assert blocks(previous)["accounts_receivable"] == ar
    assert previous.source_row_reviews == report.source_row_reviews
    assert source_bytes(previous.profile, previous.sources[0]) == original


def test_prior_scope_keeps_mixed_dates_and_whole_standing_capital(monkeypatch):
    report = prepared(monkeypatch)[0]
    item = ReportFollowUp("q", "proposal", "Scope from September 2026", "2026-09", update="Due 2026/11/01")
    undated = replace(item, key="p", text="Old submission", update="")
    unknown = replace(undated, key="u", carried_from="")
    report = replace(report, follow_ups=(item, undated, unknown))
    new, _ = clear_section(report, {}, "proposals", "prior")
    assert new.follow_ups == (item, replace(undated, included=False), unknown)
    details = ReportTable(("Facility", "Capital ID", "Field", "Value"), (
        ("Demo North", "a1", "Recorded status", "Completed"),
        ("Demo North", "a1", "Status recorded month", "2026-09"),
        ("Demo North", "a1", "Target date", "2026/11/01")), "capital-master:demo:r1")
    capital = ResolvedBlock("capital_renewal", "Library", rows=(("Demo North", "P2", "Service"),),
                            extra_tables=(details,), references=(details.reference,))
    assert clear_section(report, {capital.key: capital}, "capital", "prior")[1][capital.key] == capital
    rows = tuple(("A", text, "Open") for text in (
        "9/30/2026", "2026/10/15", "2026/11/01", "September 2026 and November 2026",
        "September 2026 and 12/31/99", "September 2026 and 2026/99/01",
        "Check 31 September 2026", "Data from September 2026. Resolve in FY 2028.",
        "Inspected October 2026; next check due Q1 2027", "Unknown"))
    block = ResolvedBlock("accounts_receivable", "This month", rows=rows, references=("manual-source",))
    out = clear_section(replace(report, period=NOV), {block.key: block}, "accounts_receivable", "prior")[1][block.key]
    assert out == replace(block, rows=rows[2:])


def test_reviewed_ar_clear_preserves_original_and_source_receipt(monkeypatch):
    report, ar, _, _, original = prepared(monkeypatch)
    from app.monthly_report_sources import source_bytes
    _, untouched = clear_section(report, blocks(report), "accounts_receivable", "prior")
    assert untouched[ar.key] == ar
    cleared, kept = clear_section(report, untouched, "accounts_receivable", "all")
    assert kept[ar.key] == replace(ar, source="Omit")
    cleared = replace(cleared, blocks=tuple(kept.values()))
    assert cleared.source_row_reviews == report.source_row_reviews
    assert check_review_binding(cleared) is None
    assert source_bytes(cleared.profile, cleared.sources[0]) == original
    from app.monthly_report_docx import assemble_docx
    word = assemble_docx(cleared, acknowledged_fingerprint=cleared.fingerprint)
    with ZipFile(BytesIO(word)) as package:
        xml = package.read("word/document.xml")
    assert all(value not in xml for value in (b"INV-101", b"INV-102", b"INV-103"))


EDITOR = """
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _render_ordered_section, _refresh_period_editors_after_commit
from app.monthly_report_ui import _field
current = st.session_state['report']
section = current.sections[0]
current, blocks = _render_ordered_section(current, section, {b.key:b for b in current.blocks},
    {s.key:s for s in section.blocks}, SimpleNamespace(profile=current.profile), 'scoped', {}, _field)
st.session_state['report'] = replace(current, blocks=tuple(blocks.values()))
_refresh_period_editors_after_commit('scoped')
"""


def test_mounted_ar_grid_clear_undo_repeated_saves_and_price_gate(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    report = prepared(monkeypatch)[0]
    rows = (("Demo North", "September 2026", "Old"),
            ("Demo North", "Invoice 2", "Balance 98765.43"),
            ("Demo North", "Invoice 3", "$8765.43"))
    ar = ResolvedBlock("accounts_receivable", "This month", rows=rows)
    note = ResolvedBlock("accounts_receivable_notes", "This month", text="Status unchanged.")
    report = replace(report, blocks=(ar, note), sources=(), source_row_reviews=())
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = report
    app.run()

    def click(label):
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception

    assert any(g.key and "accounts_receivable_table" in g.key for g in app.dataframe)
    click("Clear prior months")
    assert blocks(app.session_state["report"])[ar.key].rows == rows[1:]
    click("Clear all data")
    for revision in (0, 1):
        current = app.session_state["report"]
        assert not blocks(current)[ar.key].rows
        assert not any(c.code == "pricing" and c.blocking for c in preflight(current))
        library.save_snapshot(current, expected_revision=revision)
        reopened = library.load_snapshot(current.profile.contract, current.profile.key, OCT).draft
        assert reopened == current
        app.session_state["report"] = replace(reopened, prepared_by="New editor",
            address_line="Unrelated change retained", blocks=(*reopened.blocks,
                ResolvedBlock("activity_summary", "This month", text="Another edit"))
            if revision == 0 else reopened.blocks)
        app.run()
    click("Undo clear")
    restored = app.session_state["report"]
    assert restored.prepared_by == "New editor" and restored.address_line == "Unrelated change retained"
    assert blocks(restored)["activity_summary"].text == "Another edit"
    assert blocks(restored)[ar.key] == replace(ar, rows=rows[1:])
    assert any(c.code == "pricing" and c.blocking for c in preflight(restored))
    from app.monthly_report_docx import assemble_docx
    with pytest.raises(ValueError):
        assemble_docx(restored, acknowledged_fingerprint=restored.fingerprint)

    click("Clear all data")
    current = app.session_state["report"]
    # A newer edit in the cleared section invalidates the older Undo.
    app.session_state["report"] = replace(current, blocks=tuple(
        replace(b, text="Edited after clear") if b.key == note.key else b for b in current.blocks))
    app.run()
    assert not any(b.label == "Undo clear" for b in app.button)
    assert blocks(app.session_state["report"])[note.key].text == "Edited after clear"
