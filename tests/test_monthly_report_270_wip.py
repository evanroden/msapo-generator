"""#270 work in progress: picker flash, coverage count, capital re-approval."""
from dataclasses import replace
from types import SimpleNamespace

import pytest


def test_picker_keeps_the_chosen_name_while_the_page_is_saving(monkeypatch):
    """#1529: choosing a page must not show the old name again while saving."""
    from contextlib import nullcontext
    from app import monthly_report_paged_editor as paged

    fake_st = SimpleNamespace(
        session_state={"r_editor_page_request": "water"},
        container=lambda **kw: nullcontext(),
        button=lambda label, **kw: None,
        selectbox=lambda *args, **kw: None,
        empty=lambda: SimpleNamespace(markdown=lambda *a, **kw: None))
    monkeypatch.setattr(paged, "st", fake_st)
    draft = SimpleNamespace(sections=(
        SimpleNamespace(key="activity", title="Activity"),
        SimpleNamespace(key="water", title="Water")))
    # The request is applied only after this page's edits are saved, so this
    # render still belongs to Cover; the picker must already name Water.
    paged.render_navigation(draft, "r", "cover", where="top")
    assert fake_st.session_state["r_editor_page_select_top"] == "water"
    # With no request pending the picker names the open page again, so a
    # rejected request (failed save) returns it to the page still open.
    fake_st.session_state.pop("r_editor_page_request")
    paged.render_navigation(draft, "r", "cover", where="top")
    assert fake_st.session_state["r_editor_page_select_top"] == "cover"
    # A request for a page that no longer exists never reaches the picker.
    fake_st.session_state["r_editor_page_request"] = "gone"
    paged.render_navigation(draft, "r", "cover", where="top")
    assert fake_st.session_state["r_editor_page_select_top"] == "cover"


def test_coverage_count_falls_in_the_same_render_as_the_review(monkeypatch, tmp_path):
    """Sources: recording a review must move "issues need review" at once."""
    from streamlit.testing.v1 import AppTest
    from tests.test_monthly_report_extraction_coverage import fixture
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft, content = fixture(pages=("Unaccepted technical statement.",))
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_coverage_ui import render_coverage
draft = st.session_state["test_draft"]
source_content = st.session_state["test_content"]
st.session_state["test_draft"] = render_coverage(
    draft, (source_content,), "a11-native", {block.key: block for block in draft.blocks})
""")
    app.session_state["test_draft"] = draft
    app.session_state["test_content"] = content
    app.run()
    assert not app.exception
    assert any("1 issues need review" in x.value for x in app.caption)
    next(b for b in app.button if b.label == "Review extraction coverage").click().run()
    assert not app.exception
    next(w for w in app.text_input
         if w.label.startswith("Reason to exclude")).set_value(
             "Not needed in this reporting month.").run()
    assert not app.exception
    next(b for b in app.button
         if b.label == "Record intentional exclusion").click().run()
    assert not app.exception
    assert app.session_state["test_draft"].source_coverage_receipts
    captions = [x.value for x in app.caption if x.value.startswith("All sources ·")]
    assert len(captions) == 1 and "0 issues need review" in captions[0], captions


def _capital_design(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from tests.test_monthly_report_capital_ui import PUMP, approve, draft, profile, titled
    p = profile("Synthetic Contract A")
    master = approve(p, (replace(PUMP, site_keys=("north",)),))
    report = titled(draft(p), "Facility", "Priority", "Recommendation",
                    "Asset", "Inspection date", "Source", "Condition")
    return p, master, report


def test_reapprove_from_a_design_with_further_columns(monkeypatch, tmp_path):
    """Capital: Asset/Condition columns re-approve as the same approved list."""
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    _p, master, report = _capital_design(monkeypatch, tmp_path)
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    assert block.rows == (("Synthetic A North", "High", "Replace pump", "P-1",
                           "2026-11-14", "Synthetic work order", "Worn"),)
    assert reviewed_capital_items(report, block, master) == (master.items, ())


def test_edited_further_columns_are_what_reapproval_saves(monkeypatch, tmp_path):
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    _p, master, report = _capital_design(monkeypatch, tmp_path)
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    edited = replace(block, rows=(("Synthetic A North", "High", "Replace pump",
                                   "P-2", "2026-11-20", "Synthetic work order",
                                   "Repaired"),))
    items, removed = reviewed_capital_items(report, edited, master)
    assert removed == ()
    assert items == (replace(master.items[0], asset="P-2", extra_fields=(
        ("Inspection date", "2026-11-20"), ("Source", "Synthetic work order"),
        ("Condition", "Repaired"))),)
    # Clearing a shown further column clears that fact, nothing else.
    cleared = replace(block, rows=(("Synthetic A North", "High", "Replace pump",
                                    "", "2026-11-14", "Synthetic work order", ""),))
    items, removed = reviewed_capital_items(report, cleared, master)
    assert removed == ()
    assert items == (replace(master.items[0], asset="", extra_fields=(
        ("Inspection date", "2026-11-14"), ("Source", "Synthetic work order"))),)


def test_further_columns_without_a_source_identity_stay_fail_closed(monkeypatch, tmp_path):
    # Readable headings alone do not verify a source table: only the
    # approved list taken into this report re-approves from a design.
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_master import load_capital_master
    from app.monthly_report_capital_ui import reviewed_capital_items
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import draft, profile, titled
    p = profile("Synthetic Contract A")
    block = ResolvedBlock("capital_renewal", "This month", rows=(
        ("Synthetic A North", "High", "Replace pump", "P-1", "Worn"),))
    report = titled(draft(p, block), "Facility", "Priority", "Recommendation",
                    "Asset", "Condition")
    with pytest.raises(ValueError, match="source identity"):
        reviewed_capital_items(report, block, load_capital_master(p.contract))


def test_further_columns_still_refuse_money_and_duplicates(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_master import CapitalItem
    from app.monthly_report_capital_ui import reviewed_capital_items
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import approve, draft, profile, titled
    p = profile("Synthetic Contract A")
    master = approve(p, (CapitalItem("pump", "High", "Replace pump",
                                     site_keys=("north",)),))
    for titles, row in (
            (("Facility", "Priority", "Recommendation", "Cost"),
             ("Synthetic A North", "High", "Replace pump", "5000")),
            (("Facility", "Priority", "Recommendation", "Asset", "Equipment"),
             ("Synthetic A North", "High", "Replace pump", "P-1", "P-2")),
            (("Facility", "Priority", "Recommendation", "Condition", "Condition"),
             ("Synthetic A North", "High", "Replace pump", "Worn", "Repaired"))):
        block = ResolvedBlock("capital_renewal", "Library", rows=(row,),
                              references=(master.reference,))
        report = titled(draft(p, block), *titles)
        with pytest.raises(ValueError):
            reviewed_capital_items(report, block, master)
