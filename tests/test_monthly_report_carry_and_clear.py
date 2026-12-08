"""Proposals and Accounts Receivable carry forward silently; two buttons trim them."""
from dataclasses import replace

from app.monthly_report_clear_section import (
    clear_block, clear_followups, clear_section, is_prior, month_mentions,
)
from app.monthly_report_followups import seed_followups
from app.monthly_report_model import (
    ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, default_sections,
    optional_sections, synthetic_profiles,
)
from app.monthly_report_setup import new_month_draft

OCT = ReportPeriod(2026, 10)


def _draft():
    sections = tuple(s for s in default_sections() if s.key == "proposals") + optional_sections()
    proposals = ResolvedBlock("proposals", "This month", extra_tables=(ReportTable(
        ("Proposal ID", "Scope", "Status"), (("001", "Replace actuator", "Pending"),)),))
    ar = ResolvedBlock("accounts_receivable", "This month", rows=(
        ("Site A", "Invoice 1 dated September 2026", "Open"),
        ("Site A", "Invoice 2 dated October 2026", "Open"),
        ("Site A", "Invoice 3", "Open")),
        references=("receivable:v1:abc", "report-period:2026-09"))
    notes = ResolvedBlock("accounts_receivable_notes", "This month", text="Aug 2026 follow-up\n\nCurrent note")
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), "Synthetic Reviewer",
                        sections, (proposals, ar, notes))
    return replace(draft, follow_ups=seed_followups(draft))


def test_month_mentions_and_prior_rule():
    assert month_mentions("Due 9/15/2026 and Sep 2026") == [(2026, 9), (2026, 9)]
    assert is_prior("September 2026", OCT)
    assert not is_prior("October 2026", OCT)
    assert not is_prior("no date here", OCT)
    assert not is_prior("Sept 2026 and Nov 2026", OCT)  # a current-or-later date keeps it


def test_proposals_and_receivables_carry_forward_without_prompt():
    month = new_month_draft(_draft(), OCT)
    assert [f for f in month.follow_ups if f.category == "proposal" and f.included]
    blocks = {b.key: b for b in month.blocks}
    assert len(blocks["accounts_receivable"].rows) == 3
    assert blocks["accounts_receivable_notes"].text.startswith("Aug 2026")
    # The one-month source receipt cannot follow rows into a new month.
    assert not any(r.startswith("receivable:v1:") for r in blocks["accounts_receivable"].references)


def test_clear_prior_months_removes_only_earlier_dated_rows():
    draft = new_month_draft(_draft(), OCT)
    blocks = {b.key: b for b in draft.blocks}
    out_draft, out = clear_section(draft, blocks, "accounts_receivable", "prior")
    assert [r[1] for r in out["accounts_receivable"].rows] == ["Invoice 2 dated October 2026", "Invoice 3"]
    assert out["accounts_receivable_notes"].text == "Current note"
    assert out_draft.follow_ups == draft.follow_ups


def test_clear_all_empties_the_section():
    draft = new_month_draft(_draft(), OCT)
    blocks = {b.key: b for b in draft.blocks}
    _, out = clear_section(draft, blocks, "accounts_receivable", "all")
    assert out["accounts_receivable"].rows == () and out["accounts_receivable_notes"].text == ""


def test_clear_proposals_leaves_them_out_and_keeps_tombstones():
    draft = new_month_draft(_draft(), OCT)
    blocks = {b.key: b for b in draft.blocks}
    out_draft, _ = clear_section(draft, blocks, "proposals", "all")
    proposals = [f for f in out_draft.follow_ups if f.category == "proposal"]
    assert proposals and not any(f.included for f in proposals)
    # Prior-only mode leaves a current-month proposal alone.
    current = replace(draft.follow_ups[0], carried_from=OCT.key, text="Current scope") if draft.follow_ups else None
    assert clear_followups((current,), OCT, "prior")[0].included


def test_clear_block_is_noop_when_nothing_matches():
    block = ResolvedBlock("accounts_receivable", "This month", rows=(("A", "B", "C"),))
    assert clear_block(block, OCT, "prior") is block


def test_buttons_clear_and_undo():
    from streamlit.testing.v1 import AppTest
    app = AppTest.from_string('''
import streamlit as st
from dataclasses import replace
from app.monthly_report_clear_section import render_clear_buttons
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, optional_sections, synthetic_profiles
draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 10), "Synthetic Reviewer", optional_sections(), ())
blocks = {"accounts_receivable": ResolvedBlock("accounts_receivable", "This month", rows=(("A", "Sep 2026 invoice", "Open"), ("A", "New", "Open")))}
draft, blocks = render_clear_buttons(draft, blocks, "accounts_receivable", "t")
st.session_state["rows"] = len(blocks["accounts_receivable"].rows)
''', default_timeout=20).run()
    assert not app.exception
    labels = [b.label for b in app.button]
    assert "Clear prior months" in labels and "Clear all data" in labels and "Undo clear" not in labels
    next(b for b in app.button if b.label == "Clear prior months").click().run()
    assert app.session_state["rows"] == 1
    assert any(b.label == "Undo clear" for b in app.button)
    next(b for b in app.button if b.label == "Undo clear").click().run()
    assert app.session_state["rows"] == 2
