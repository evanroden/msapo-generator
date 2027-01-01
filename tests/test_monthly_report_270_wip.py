"""#270 work in progress: picker flash, coverage count, capital re-approval."""
from dataclasses import replace
from types import SimpleNamespace

import pytest


def test_picker_keeps_the_chosen_name_while_the_page_is_saving(monkeypatch):
    """#1529: choosing a page must not show the old name again while saving."""
    from contextlib import nullcontext
    from app import monthly_report_paged_editor as paged

    fake_st = SimpleNamespace(
        session_state={"r_editor_page_request": "water",
                       "r_editor_page_select_top": "water"},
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


def test_rejected_navigation_restores_the_picker_selection(monkeypatch):
    """A failed save must not leave the destination named above the open
    page: choosing that same destination again would not fire on_change."""
    from contextlib import nullcontext
    from app import monthly_report_paged_editor as paged

    class Rerun(Exception):
        pass

    def rerun():
        raise Rerun

    chosen, painted = {}, []
    fake_st = SimpleNamespace(
        session_state={"r_editor_page": "cover", "r_editor_page_request": "water",
                       "r_editor_page_select_top": "water"},
        container=lambda **kw: nullcontext(),
        button=lambda label, **kw: None,
        selectbox=lambda *args, **kw: chosen.update(kw),
        empty=lambda: SimpleNamespace(markdown=lambda *a, **kw: None),
        html=painted.append, rerun=rerun, warning=lambda *a, **kw: None)
    monkeypatch.setattr(paged, "st", fake_st)
    draft = SimpleNamespace(sections=(
        SimpleNamespace(key="activity", title="Activity"),
        SimpleNamespace(key="water", title="Water")))
    paged.render_navigation(draft, "r", "cover", where="top")
    assert fake_st.session_state["r_editor_page_select_top"] == "water"
    # The save fails after the picker rendered naming Water. Cancelling
    # reruns, because a widget's value cannot be changed once instantiated.
    with pytest.raises(Rerun):
        paged.cancel_request("r")
    assert "r_editor_page_request" not in fake_st.session_state
    # The finished render names the open page again, with the rejection
    # marker painted once for the client guard to release on.
    paged.render_navigation(draft, "r", "cover", where="top")
    assert fake_st.session_state["r_editor_page_select_top"] == "cover"
    paged.explain_rejection("r", saved=False)
    assert "data-epc-monthly-page-rejected=" in painted[-1]
    paged.explain_rejection("r", saved=False)
    assert len(painted) == 1
    # Choosing Water again is now a change from Cover, so on_change records
    # a fresh request instead of being swallowed as no change.
    fake_st.session_state["r_editor_page_select_top"] = "water"
    chosen["on_change"](*chosen["args"])
    assert fake_st.session_state["r_editor_page_request"] == "water"
    # Cancelling with nothing requested neither reruns nor paints a notice.
    fake_st.session_state.pop("r_editor_page_request")
    assert paged.cancel_request("r") is False
    paged.explain_rejection("r", saved=False)
    assert len(painted) == 1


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
            (("Facility", "Priority", "Recommendation", "Asset", "Asset"),
             ("Synthetic A North", "High", "Replace pump", "P-1", "P-2")),
            (("Facility", "Priority", "Recommendation", "Condition", "Condition"),
             ("Synthetic A North", "High", "Replace pump", "Worn", "Repaired"))):
        block = ResolvedBlock("capital_renewal", "Library", rows=(row,),
                              references=(master.reference,))
        report = titled(draft(p, block), *titles)
        with pytest.raises(ValueError):
            reviewed_capital_items(report, block, master)


def test_edited_capital_id_row_keeps_its_source_identity_beside_an_added_row(
        monkeypatch, tmp_path):
    """A shown Capital ID resolves to the approved item before rebuilding.

    Editing its recommendation beside an added row defeats both the content
    match and the same-order fallback; the imported source identity a later
    import reconciles by must still survive re-approval.
    """
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import PUMP, approve, draft, profile, titled
    p = profile("Synthetic Contract A")
    source = "docx:" + "a" * 64 + ":capital:r-0123456789abcdef0123-001"
    imported = replace(PUMP, site_keys=("north",), target_date="2027-01-15",
                       source_reference=source)
    master = approve(p, (imported,))
    report = titled(draft(p), "Facility", "Priority", "Recommendation", "Capital ID",
                    "Asset", "Recorded status", "Status recorded month", "Target date",
                    "Inspection date", "Source", "Condition")
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    edited = ("Synthetic A North", "High", "Replace pump now", *block.rows[0][3:])
    added = ("Synthetic A North", "Low", "Renew roof", "", "", "", "", "", "", "", "")
    items, removed = reviewed_capital_items(
        report, replace(block, rows=(edited, added)), master)
    assert removed == ()
    assert items[0] == replace(imported, recommendation="Replace pump now")
    assert items[0].source_reference == source
    assert [item.recommendation for item in items] == ["Replace pump now", "Renew roof"]


def test_capital_id_from_another_facility_scope_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_master import CapitalItem
    from app.monthly_report_capital_ui import reviewed_capital_items
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import approve, draft, profile, titled
    both = profile("Synthetic Contract A", ("north", "south"))
    master = approve(both, (
        CapitalItem("pump", "High", "Replace pump", site_keys=("north",)),
        CapitalItem("roof", "Low", "Renew roof", site_keys=("south",)),
    ))
    report = titled(draft(profile("Synthetic Contract A")),
                    "Facility", "Priority", "Recommendation", "Capital ID", "Asset")
    # The south item's ID in a north row cannot reuse or move that identity.
    moved = ResolvedBlock(
        "capital_renewal", "Library",
        rows=(("Synthetic A North", "High", "Replace pump", "roof", "P-1"),),
        references=(master.reference,))
    with pytest.raises(ValueError, match="another facility scope"):
        reviewed_capital_items(report, moved, master)
    # Nor can two north rows claim the one approved north identity.
    doubled = ResolvedBlock(
        "capital_renewal", "Library",
        rows=(("Synthetic A North", "High", "Replace pump", "pump", "P-1"),
              ("Synthetic A North", "Low", "Replace pump later", "pump", "P-2")),
        references=(master.reference,))
    with pytest.raises(ValueError, match="same Capital ID"):
        reviewed_capital_items(report, doubled, master)


def _source_capital_id_design(monkeypatch, tmp_path, source_id, **changes):
    """An approved pump whose own imported Capital ID fact fills that column."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import PUMP, approve, draft, profile, titled
    p = profile("Synthetic Contract A")
    item = replace(PUMP, site_keys=("north",),
                   extra_fields=(*PUMP.extra_fields, ("Capital ID", source_id)),
                   **changes)
    master = approve(p, (item,))
    report = titled(draft(p), "Facility", "Priority", "Recommendation",
                    "Capital ID", "Asset", "Condition")
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    assert block.rows[0][3] == source_id
    return master, report, block


@pytest.mark.parametrize("source_id", ["c-17", "17"])
def test_unchanged_imported_capital_id_fact_reapproves(monkeypatch, tmp_path, source_id):
    """A source Capital ID that looks like a row key is still the item's fact.

    Lowercase and numeric imported IDs match ROW_ID, but the column holds
    pump's own fact here, not its internal key, so an unchanged row must
    re-approve as the same item instead of refusing an identity edit.
    """
    from app.monthly_report_capital_ui import reviewed_capital_items
    master, report, block = _source_capital_id_design(monkeypatch, tmp_path, source_id)
    assert reviewed_capital_items(report, block, master) == (master.items, ())


@pytest.mark.parametrize("source_id, edited_id", [("c-17", "c-18"), ("17", "18")])
def test_edited_imported_capital_id_fact_stays_a_fact_edit(
        monkeypatch, tmp_path, source_id, edited_id):
    """Editing that fact updates the fact; it neither renames nor refuses the row."""
    from app.monthly_report_capital_ui import reviewed_capital_items
    master, report, block = _source_capital_id_design(monkeypatch, tmp_path, source_id)
    row = (*block.rows[0][:3], edited_id, *block.rows[0][4:])
    items, removed = reviewed_capital_items(report, replace(block, rows=(row,)), master)
    assert removed == ()
    assert items == (replace(master.items[0], extra_fields=tuple(
        (name, edited_id if name == "Capital ID" else value)
        for name, value in master.items[0].extra_fields)),)


def test_source_capital_id_row_keeps_its_identity_beside_an_added_row(
        monkeypatch, tmp_path):
    """The unchanged source fact names its item when its words are edited."""
    from app.monthly_report_capital_ui import reviewed_capital_items
    source = "docx:" + "b" * 64 + ":capital:r-0123456789abcdef0123-001"
    master, report, block = _source_capital_id_design(
        monkeypatch, tmp_path, "c-17", source_reference=source)
    edited = (block.rows[0][0], block.rows[0][1], "Replace pump now",
              *block.rows[0][3:])
    added = ("Synthetic A North", "Low", "Renew roof", "", "", "")
    items, removed = reviewed_capital_items(
        report, replace(block, rows=(edited, added)), master)
    assert removed == ()
    assert items[0] == replace(master.items[0], recommendation="Replace pump now")
    assert items[0].key == "pump" and items[0].source_reference == source
    assert [item.recommendation for item in items] == ["Replace pump now", "Renew roof"]


def test_capital_id_fact_matching_another_key_or_repeated_still_reapproves(
        monkeypatch, tmp_path):
    """Content tells apart rows whose Capital ID cells happen to read alike."""
    from app.monthly_report_capital_master import CapitalItem
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import PUMP, approve, draft, profile, titled
    pump = replace(PUMP, site_keys=("north",),
                   extra_fields=(*PUMP.extra_fields, ("Capital ID", "c-17")))
    for name, other in (
            ("other-key", CapitalItem("c-17", "Low", "Renew roof", site_keys=("north",))),
            ("repeated-fact", CapitalItem(
                "roof", "Low", "Renew roof", site_keys=("north",),
                extra_fields=(("Capital ID", "c-17"),)))):
        monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / name))
        p = profile("Synthetic Contract A")
        master = approve(p, (pump, other))
        report = titled(draft(p), "Facility", "Priority", "Recommendation",
                        "Capital ID", "Asset", "Condition")
        block = use_approved_capital(
            report, ResolvedBlock("capital_renewal", "This month"), master)
        assert [row[3] for row in block.rows] == ["c-17", "c-17"]
        assert reviewed_capital_items(report, block, master) == (master.items, ())


def test_internal_capital_id_edit_is_refused_and_unknown_id_names_a_new_row(
        monkeypatch, tmp_path):
    """Where the column truly carries the internal key, its rules stay."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import PUMP, approve, draft, profile, titled
    p = profile("Synthetic Contract A")
    master = approve(p, (replace(PUMP, site_keys=("north",)),))
    report = titled(draft(p), "Facility", "Priority", "Recommendation",
                    "Capital ID", "Asset")
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    assert block.rows[0][3] == "pump"
    edited = (*block.rows[0][:3], "pump2", block.rows[0][4])
    with pytest.raises(ValueError, match="identity cannot be edited"):
        reviewed_capital_items(report, replace(block, rows=(edited,)), master)
    added = ("Synthetic A North", "Low", "Renew roof", "new-1", "")
    items, removed = reviewed_capital_items(
        report, replace(block, rows=(*block.rows, added)), master)
    assert removed == ()
    assert items[0] == master.items[0]
    assert items[1].key == "new-1"
    assert all(name != "Capital ID" for name, _value in items[1].extra_fields)


def _swapped_source_capital_id_design(monkeypatch, tmp_path, roof_changes=None):
    """Pump/roof at one facility, each showing its own imported Capital ID fact."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_master import CapitalItem
    from app.monthly_report_capital_ui import use_approved_capital
    from app.monthly_report_model import ResolvedBlock
    from tests.test_monthly_report_capital_ui import PUMP, approve, draft, profile, titled
    p = profile("Synthetic Contract A")
    pump = replace(PUMP, site_keys=("north",),
                   extra_fields=(*PUMP.extra_fields, ("Capital ID", "c-17")),
                   source_reference="docx:" + "c" * 64 + ":capital:r-pump-001")
    roof = CapitalItem(
        "roof", "Low", "Renew roof", asset="R-1", site_keys=("north",),
        extra_fields=(("Condition", "Sound"), ("Capital ID", "c-18")),
        source_reference="docx:" + "d" * 64 + ":capital:r-roof-001")
    if roof_changes:
        roof = replace(roof, **roof_changes)
    master = approve(p, (pump, roof))
    report = titled(draft(p), "Facility", "Priority", "Recommendation",
                    "Capital ID", "Asset", "Condition")
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    assert [row[3] for row in block.rows] == ["c-17", "c-18"]
    return master, report, block


def _with_capital_id(item, capital_id):
    return replace(item, extra_fields=tuple(
        (name, capital_id if name == "Capital ID" else value)
        for name, value in item.extra_fields))


def test_swapped_imported_capital_id_facts_do_not_swap_identities(monkeypatch, tmp_path):
    """Exchanging only the Capital ID cells exchanges the facts, not the items.

    The pump row keeps pump's key and source_reference with fact c-18, and
    the roof row keeps roof's with fact c-17; unchanged rows still re-approve
    as the same approved list.
    """
    from app.monthly_report_capital_ui import reviewed_capital_items
    master, report, block = _swapped_source_capital_id_design(monkeypatch, tmp_path)
    assert reviewed_capital_items(report, block, master) == (master.items, ())
    swapped = replace(block, rows=tuple(
        (*row[:3], other[3], *row[4:])
        for row, other in zip(block.rows, reversed(block.rows))))
    items, removed = reviewed_capital_items(report, swapped, master)
    assert removed == ()
    assert items == (_with_capital_id(master.items[0], "c-18"),
                     _with_capital_id(master.items[1], "c-17"))
    assert [(item.key, item.source_reference) for item in items] == [
        (item.key, item.source_reference) for item in master.items]


def test_swapped_capital_id_facts_follow_the_rest_of_the_row(monkeypatch, tmp_path):
    """Rows alike in priority/recommendation/asset are told apart by Condition."""
    from app.monthly_report_capital_ui import reviewed_capital_items
    master, report, block = _swapped_source_capital_id_design(
        monkeypatch, tmp_path,
        roof_changes={"priority": "High", "recommendation": "Replace pump",
                      "asset": "P-1"})
    assert reviewed_capital_items(report, block, master) == (master.items, ())
    swapped = replace(block, rows=tuple(
        (*row[:3], other[3], *row[4:])
        for row, other in zip(block.rows, reversed(block.rows))))
    items, removed = reviewed_capital_items(report, swapped, master)
    assert removed == ()
    assert items == (_with_capital_id(master.items[0], "c-18"),
                     _with_capital_id(master.items[1], "c-17"))


def test_added_duplicate_row_does_not_steal_an_edited_rows_identity(
        monkeypatch, tmp_path):
    """Content matching must not take pump from the row its Capital ID names.

    The edited pump row keeps pump's identity by its shown fact; the added
    row repeating pump's old words is a new item, not pump itself.
    """
    from app.monthly_report_capital_ui import reviewed_capital_items
    master, report, block = _swapped_source_capital_id_design(monkeypatch, tmp_path)
    edited = (block.rows[0][0], block.rows[0][1], "Replace pump now",
              *block.rows[0][3:])
    added = (*block.rows[0][:3], "", *block.rows[0][4:])
    items, removed = reviewed_capital_items(
        report, replace(block, rows=(edited, block.rows[1], added)), master)
    assert removed == ()
    assert items[0] == replace(master.items[0], recommendation="Replace pump now")
    assert items[1] == master.items[1]
    assert items[2].key not in {item.key for item in master.items}
    assert items[2].recommendation == "Replace pump"
    assert items[2].source_reference == ""
