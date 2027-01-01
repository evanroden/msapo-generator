"""Synthetic AppTest coverage for Section 9's explicit capital approvals."""
from dataclasses import replace

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_capital_master import (
    CapitalItem, load_capital_master, save_capital_master,
)
from app.monthly_report_model import (
    ColumnSpec, Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock,
    capital_titles, default_sections,
)


SCRIPT = """
import streamlit as st
from app.monthly_report_capital_ui import render_capital_master
st.session_state["block"] = render_capital_master(
    st.session_state["draft"], st.session_state["block"], "capital_test")
"""
PERIOD = ReportPeriod(2026, 9)


def profile(contract, facilities=("north",)):
    sites = tuple(Facility(key, f"Synthetic {contract[-1]} {key.title()}")
                  for key in facilities)
    return ReportProfile(contract, "-".join(facilities),
                         "Synthetic report", sites,
                         scope_type="individual" if len(sites) == 1 else "multi_site")


def draft(profile, block=None):
    section = next(s for s in default_sections() if s.key == "capital")
    return ReportDraft(profile, PERIOD, "Synthetic Reviewer", (section,),
                       (block,) if block else (), synthetic=True)


def start(profile, block=None):
    current = block or ResolvedBlock("capital_renewal", "This month")
    app = AppTest.from_string(SCRIPT, default_timeout=20)
    app.session_state["draft"] = draft(profile, current)
    app.session_state["block"] = current
    return app.run()


def button(app, label):
    return next(item for item in app.button if item.label == label)


def check(app, label):
    return next(item for item in app.checkbox if item.label == label)


def approve(profile, items, revision=0):
    return save_capital_master(
        profile, items, expected_revision=revision,
        actor="Synthetic Approver", confirmed=True)


def test_two_contracts_only_offer_their_own_approved_list(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    a = profile("Synthetic Contract A")
    b = profile("Synthetic Contract B")
    first = approve(a, (CapitalItem("a-pump", "High", "Replace north pump",
                                    site_keys=("north",)),))
    app_a = start(a)
    app_b = start(b)
    assert not app_a.exception and not app_b.exception
    assert load_capital_master(b.contract).revision == 0
    assert button(app_a, "Use approved Capital Renewal in this report")
    assert all(item.label != "Use approved Capital Renewal in this report"
               for item in app_b.button)
    assert any("version 1" in item.value for item in app_a.caption)
    assert all("Replace north pump" not in item.value for item in app_b.caption)
    assert not app_a.session_state["block"].rows
    assert load_capital_master(a.contract) == first

    button(app_a, "Use approved Capital Renewal in this report").click().run()
    assert not app_a.exception
    used = app_a.session_state["block"]
    assert used.rows == (("Synthetic A North", "High", "Replace north pump", "", ""),)
    assert used.references == (first.reference,)
    assert used.source == "Library"
    assert load_capital_master(a.contract) == first
    assert not app_b.session_state["block"].rows


def test_explicit_promotion_records_actor_and_never_changes_report(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    b = profile("Synthetic Contract B")
    rows = ResolvedBlock("capital_renewal", "This month",
                         rows=(("Synthetic B North", "Medium", "Renew roof"),))
    app = start(b, rows)
    assert not app.exception and load_capital_master(b.contract).revision == 0
    action = button(app, "Save approved Capital Renewal version")
    assert action.disabled
    app.run()
    assert load_capital_master(b.contract).revision == 0
    check(app, "I reviewed these capital recommendations and approve a new contract version").check().run()
    button(app, "Save approved Capital Renewal version").click().run()
    assert not app.exception
    saved = load_capital_master(b.contract)
    assert saved.revision == 1 and saved.actor == "Synthetic Reviewer"
    assert saved.items[0].recommendation == "Renew roof"
    assert saved.items[0].site_keys == ("north",)
    assert app.session_state["block"] == rows
    assert app.session_state["block"].references == ()
    app.run()
    assert load_capital_master(b.contract) == saved


def test_approval_changes_only_the_reviewed_site_and_preserves_previous_revision(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    both = profile("Synthetic Contract A", ("north", "south"))
    north = profile("Synthetic Contract A")
    initial = approve(both, (
        CapitalItem("north-pump", "High", "Original north pump", site_keys=("north",)),
        CapitalItem("south-roof", "Medium", "Original south roof", site_keys=("south",)),
    ))
    current = ResolvedBlock("capital_renewal", "This month",
                            rows=(("Synthetic A North", "Critical", "Replace north pump now"),))
    app = start(north, current)
    check(app, "I reviewed these capital recommendations and approve a new contract version").check().run()
    button(app, "Save approved Capital Renewal version").click().run()
    assert not app.exception
    updated = load_capital_master(north.contract)
    assert updated.revision == 2
    assert [(item.key, item.recommendation) for item in updated.items if item.site_keys == ("south",)] == [
        ("south-roof", "Original south roof")]
    assert [(item.recommendation, item.site_keys) for item in updated.items if item.site_keys == ("north",)] == [
        ("Replace north pump now", ("north",))]
    assert load_capital_master(north.contract, 1) == initial
    assert app.session_state["block"] == current


def test_reuse_requires_explicit_replacement_and_reports_stay_pinned(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    north = profile("Synthetic Contract A")
    version1 = approve(north, (
        CapitalItem("pump", "High", "Original pump", site_keys=("north",)),))
    manual = ResolvedBlock("capital_renewal", "This month",
                           rows=(("Synthetic A North", "Low", "Keep manual review"),),
                           text="Report-specific observations")
    app = start(north, manual)
    assert button(app, "Use approved Capital Renewal in this report").disabled
    assert app.session_state["block"] == manual
    check(app, "Replace this report's existing capital tables (keep notes and pages)").check().run()
    button(app, "Use approved Capital Renewal in this report").click().run()
    assert not app.exception
    pinned = app.session_state["block"]
    assert pinned.rows[0][2] == "Original pump"
    assert pinned.references == (version1.reference,)
    assert pinned.text == manual.text

    saved = library.save_snapshot(draft(north, pinned), expected_revision=0)
    version2 = approve(north, (
        replace(version1.items[0], recommendation="Updated pump"),), revision=1)
    assert version2.revision == 2
    assert library.load_snapshot(north.contract, north.key, PERIOD).draft.blocks == (pinned,)
    assert saved.draft.blocks == (pinned,)
    assert app.session_state["block"] == pinned
    app.run()
    assert any("changed" in item.value for item in app.warning)
    button(app, "Reload approved capital").click().run()
    assert not app.exception
    assert app.session_state["block"] == pinned
    check(app, "I reviewed these capital recommendations and approve a new contract version").check().run()
    button(app, "Save approved Capital Renewal version").click().run()
    assert any("earlier approved version" in item.value for item in app.warning)
    assert load_capital_master(north.contract) == version2


def test_approval_rejects_prices_without_publishing(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract B")
    block = ResolvedBlock("capital_renewal", "This month",
                          rows=(("Synthetic B North", "High", "Replace chiller for $900"),))
    app = start(p, block)
    check(app, "I reviewed these capital recommendations and approve a new contract version").check().run()
    button(app, "Save approved Capital Renewal version").click().run()
    assert not app.exception
    assert load_capital_master(p.contract).revision == 0
    assert app.session_state["block"] == block
    assert any("monetary" in item.value.lower() for item in app.warning)


def test_reordered_rows_keep_their_own_capital_identity(monkeypatch, tmp_path):
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    north = profile("Synthetic Contract A")
    master = approve(north, (
        CapitalItem("north-pump", "High", "Replace pump", asset="Pump A", site_keys=("north",)),
        CapitalItem("north-roof", "Medium", "Replace roof", asset="Roof B", site_keys=("north",)),
    ))
    current = draft(north)
    used = use_approved_capital(current, ResolvedBlock("capital_renewal", "This month"), master)
    # Same facility on both rows, so the facility sequence is unchanged by the swap.
    swapped = replace(used, rows=tuple(reversed(used.rows)))
    items, removed = reviewed_capital_items(replace(current, blocks=(swapped,)), swapped, master)
    by_text = {item.recommendation: item for item in items}
    assert (by_text["Replace pump"].key, by_text["Replace pump"].asset) == ("north-pump", "Pump A")
    assert (by_text["Replace roof"].key, by_text["Replace roof"].asset) == ("north-roof", "Roof B")
    assert removed == ()
    # Editing one recommendation in place still keeps that row's identity.
    edited = replace(used, rows=(used.rows[0][:2] + ("Replace pump motor",), used.rows[1]))
    items, removed = reviewed_capital_items(replace(current, blocks=(edited,)), edited, master)
    by_text = {item.recommendation: item for item in items}
    assert (by_text["Replace pump motor"].key, by_text["Replace pump motor"].asset) == ("north-pump", "Pump A")
    assert removed == ()

def test_approved_caption_shows_prepared_by_markdown_and_url_literally(monkeypatch, tmp_path):
    from app.monthly_report_ui_text import literal

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract B")
    rows = ResolvedBlock("capital_renewal", "This month",
                         rows=(("Synthetic B North", "Medium", "Renew roof"),))
    actor = "Synthetic *Reviewer_Name* [Ops](https://example.test/ops) https://example.test/profile"
    app = start(p, rows)
    app.session_state["draft"] = replace(app.session_state["draft"], prepared_by=actor)
    app.run()
    check(app, "I reviewed these capital recommendations and approve a new contract version").check().run()
    button(app, "Save approved Capital Renewal version").click().run()
    assert not app.exception
    assert load_capital_master(p.contract).actor == actor
    app.run()
    assert not app.exception
    assert any(
        item.value == f"Contract-approved version 1 · 1 items · approved by {literal(actor)}."
        for item in app.caption
    )


def _identity_fixture(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    master = approve(p, (
        CapitalItem("pump", "High", "Replace pump", asset="P-101",
                    site_keys=("north",), extra_fields=(("Location", "Basement"),)),
        CapitalItem("roof", "Medium", "Renew roof", asset="R-201",
                    site_keys=("north",), extra_fields=(("Location", "Roof"),)),
    ))
    from app.monthly_report_capital_master import capital_report_block, select_capital
    block = capital_report_block(p, select_capital(p, master, PERIOD))
    return p, master, block


def test_single_changed_row_preserves_identity_after_exact_matches(monkeypatch, tmp_path):
    from app.monthly_report_capital_ui import reviewed_capital_items
    p, master, block = _identity_fixture(monkeypatch, tmp_path)
    changed = replace(block, rows=(block.rows[1],
                                  (block.rows[0][0], "Critical", "Replace pump now")))
    items, removed = reviewed_capital_items(draft(p, changed), changed, master)
    by_id = {item.key: item for item in items}
    assert by_id["roof"] == master.items[1]
    assert by_id["pump"] == replace(master.items[0], priority="Critical",
                                    recommendation="Replace pump now")
    assert not removed


def test_ambiguous_same_site_edits_require_identity_review(monkeypatch, tmp_path):
    import pytest
    from app.monthly_report_capital_ui import reviewed_capital_items
    p, master, block = _identity_fixture(monkeypatch, tmp_path)
    changed = replace(block, rows=(
        (block.rows[0][0], "Critical", "Renew roof now"),
        (block.rows[1][0], "High", "Replace pump now"),
    ))
    with pytest.raises(ValueError, match="IDs cannot be verified"):
        reviewed_capital_items(draft(p, changed), changed, master)
    assert load_capital_master(p.contract) == master


def test_orphan_detail_identity_cannot_be_silently_discarded(monkeypatch, tmp_path):
    import pytest
    from app.monthly_report_capital_ui import reviewed_capital_items
    p, master, block = _identity_fixture(monkeypatch, tmp_path)
    table = block.extra_tables[0]
    changed = replace(block, extra_tables=(replace(
        table, rows=(*table.rows, (p.facilities[0].title, "unknown-id",
                                  "Location", "Do not lose this"))),))
    with pytest.raises(ValueError, match="no verified main-table row"):
        reviewed_capital_items(draft(p, changed), changed, master)
    assert load_capital_master(p.contract) == master


def test_unchanged_alias_date_source_reapproval_keeps_contract_wide_item(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    current = profile("Synthetic Contract A", ("north", "south"))
    item = CapitalItem(
        "pump", "High", "Replace pump",
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Service date", "2026-10-02"),
                      ("Source note", "Synthetic inspection note"),
                      ("Source", "Synthetic work order"),
                      ("Condition", "Worn")))
    master = approve(current, (item,))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    report = draft(current)
    block = use_approved_capital(report, ResolvedBlock("capital_renewal", "This month"), master)
    assert block.rows[0][3:] == ("2026-11-14", "Synthetic inspection note")
    proposed, removed = reviewed_capital_items(report, block, master)
    assert removed == ()
    assert proposed == (item,)
    edited = replace(block, rows=tuple(
        (row[0], row[1], row[2], "2026-11-20", "Corrected note") for row in block.rows))
    proposed, _removed = reviewed_capital_items(report, edited, master)
    fields = dict(next(item for item in proposed if item.override_of).extra_fields)
    assert fields["Inspection date"] == "2026-11-20"
    assert fields["Source note"] == "Corrected note"
    assert fields["Source"] == "Synthetic work order"


EDITOR = """
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app.monthly_report_guided import _render_ordered_section, complete_guided_sections
from app.monthly_report_ui import _field
current = complete_guided_sections(st.session_state['report'])
section = next(item for item in current.sections if item.key == 'capital')
current, blocks = _render_ordered_section(
    current, section, {b.key: b for b in current.blocks},
    {s.key: s for s in section.blocks},
    SimpleNamespace(profile=current.profile), 'capital_probe', {}, _field)
st.session_state['report'] = replace(current, blocks=tuple(blocks.values()))
"""


def titled(report, *titles):
    """The same report in a design with these capital headings."""
    return replace(report, sections=tuple(replace(section, blocks=tuple(
        replace(spec, columns=tuple(ColumnSpec(f"imported_{number}", title) for number, title in enumerate(titles)))
        if spec.key == "capital_renewal" else spec for spec in section.blocks)) for section in report.sections))


def capital(report):
    return next(block for block in report.blocks if block.key == "capital_renewal")


def _render_capital(report):
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = report
    app.run()
    assert not app.exception
    return app.session_state["report"]


def test_legacy_details_migrate_by_item_identity_when_rows_reordered(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    master = approve(p, (
        CapitalItem("pump", "High", "Replace pump", site_keys=("north",),
                    extra_fields=(("Date", "2026-11-14"),
                                  ("Source", "Pump inspection"))),
        CapitalItem("roof", "Medium", "Renew roof", site_keys=("north",),
                    extra_fields=(("Date", "2026-10-02"),
                                  ("Source", "Roof survey"))),
    ))
    details = tuple(
        ("Synthetic A North", key, field, value)
        for key, date, source in (("pump", "2026-11-14", "Pump inspection"),
                                  ("roof", "2026-10-02", "Roof survey"))
        for field, value in (("Capital ID", key), ("Date", date),
                             ("Source", source)))
    legacy = ResolvedBlock(
        "capital_renewal", "Library",
        rows=(("Synthetic A North", "Medium", "Renew roof"),
              ("Synthetic A North", "High", "Replace pump")),
        extra_tables=(ReportTable(
            ("Facility", "Capital ID", "Field", "Value"), details,
            master.reference),),
        references=(master.reference,))
    legacy = replace(legacy, reviewed_fingerprint=legacy.fingerprint)
    rendered = _render_capital(draft(p, legacy))
    assert rendered.blocks[0].rows == (
        ("Synthetic A North", "Medium", "Renew roof",
         "2026-10-02", "Roof survey"),
        ("Synthetic A North", "High", "Replace pump",
         "2026-11-14", "Pump inspection"))
    # Each fact prints once, and the same reviewed facts need no second review.
    assert rendered.blocks[0].extra_tables[0].rows == (
        ("Synthetic A North", "pump", "Capital ID", "pump"),
        ("Synthetic A North", "roof", "Capital ID", "roof"))
    assert rendered.blocks[0].reviewed_fingerprint == rendered.blocks[0].fingerprint
    assert _render_capital(rendered).blocks[0] == rendered.blocks[0]


def test_edited_primary_date_source_stay_ahead_of_secondary_aliases(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    item = CapitalItem(
        "pump", "High", "Replace pump", site_keys=("north",),
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Service date", "2026-10-02"),
                      ("Source note", "Synthetic inspection note"),
                      ("Source", "Synthetic work order")))
    master = approve(p, (item,))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    report = draft(p)
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    edited = replace(block, rows=tuple(
        (row[0], row[1], row[2], "2026-11-20", "Corrected note")
        for row in block.rows))
    proposed, _removed = reviewed_capital_items(report, edited, master)
    fields = proposed[0].extra_fields
    assert fields == (("Inspection date", "2026-11-20"),
                      ("Service date", "2026-10-02"),
                      ("Source note", "Corrected note"),
                      ("Source", "Synthetic work order"))


def test_reordered_identical_rows_match_by_date_and_source(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    master = approve(p, (
        CapitalItem("pump-a", "High", "Replace pump", asset="Asset A",
                    site_keys=("north",),
                    extra_fields=(("Date", "2026-11-14"),
                                  ("Source", "Inspection A"))),
        CapitalItem("pump-b", "High", "Replace pump", asset="Asset B",
                    site_keys=("north",),
                    extra_fields=(("Date", "2026-10-02"),
                                  ("Source", "Inspection B"))),
    ))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    report = draft(p)
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    swapped = replace(block, rows=tuple(reversed(block.rows)))
    proposed, removed = reviewed_capital_items(report, swapped, master)
    assert removed == ()
    assert {item.key: item for item in proposed} == {
        item.key: item for item in master.items}


def test_widened_legacy_report_reapproves_without_duplicate_primary_fields(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    item = CapitalItem(
        "pump", "High", "Replace pump", site_keys=("north",),
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Service date", "2026-10-02"),
                      ("Source note", "Synthetic inspection note"),
                      ("Source", "Synthetic work order")))
    master = approve(p, (item,))
    details = (("Synthetic A North", "pump", "Capital ID", "pump"),) + tuple(
        ("Synthetic A North", "pump", field, value)
        for field, value in item.extra_fields)
    legacy = ResolvedBlock(
        "capital_renewal", "Library",
        rows=(("Synthetic A North", "High", "Replace pump"),),
        extra_tables=(ReportTable(
            ("Facility", "Capital ID", "Field", "Value"), details,
            master.reference),),
        references=(master.reference,))
    report = draft(p, legacy)
    rendered = _render_capital(report)
    assert rendered.blocks[0].rows[0][3:] == (
        "2026-11-14", "Synthetic inspection note")
    from app.monthly_report_capital_ui import reviewed_capital_items
    proposed, removed = reviewed_capital_items(
        report, rendered.blocks[0], master)
    assert removed == ()
    assert proposed == (item,)


def test_cleared_primary_cells_do_not_substitute_secondary_metadata(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    item = CapitalItem(
        "pump", "High", "Replace pump", site_keys=("north",),
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Service date", "2026-10-02"),
                      ("Source note", "Synthetic inspection note"),
                      ("Source", "Synthetic work order")))
    master = approve(p, (item,))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    report = draft(p)
    block = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    cleared = replace(block, rows=tuple(
        (row[0], row[1], row[2], "", "") for row in block.rows))
    proposed, _removed = reviewed_capital_items(report, cleared, master)
    assert proposed[0].extra_fields == (
        ("Inspection date", ""), ("Service date", "2026-10-02"),
        ("Source note", ""), ("Source", "Synthetic work order"))


@pytest.mark.parametrize("titles, row, added", [
    (("Facility", "Priority", "Recommendation"), ("Replace pump",), ("Date", "Source")),
    (("Priority", "Facility", "Recommendation"), ("Replace pump",), ("Date", "Source")),
    (("Facility", "Priority", "Recommendation", "Source"), ("Replace pump", "Synthetic note"), ("Date",)),
    (("Facility", "Priority", "Recommendation", "Source", "Date"),
     ("Replace pump", "Synthetic note", "2026-11-14"), ()),
    (("Facility", "Priority", "Recommendation", "Inspection date", "Source note"),
     ("Replace pump", "2026-11-14", "Synthetic note"), ()),
    (("Facility", "Priority", "Recommendation", "Condition", "Remarks"),
     ("Replace pump", "Worn", "Synthetic remark"), ("Date", "Source")),
])
def test_a_design_keeps_its_columns_and_its_saved_rows(monkeypatch, tmp_path, titles, row, added):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    first = ("Synthetic A North", "High") if titles[0] == "Facility" else ("High", "Synthetic A North")
    block = ResolvedBlock("capital_renewal", "This month", rows=((*first, *row),))
    block = replace(block, reviewed_fingerprint=block.fingerprint)
    rendered = _render_capital(titled(draft(profile("Synthetic Contract A"), block), *titles))
    assert capital_titles(rendered.sections) == titles + added
    # Opening the report changes no saved row, so nothing there needs another review.
    assert capital(rendered) == block


def test_the_saved_rows_of_a_design_start_a_new_report_under_their_own_headings(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_guided import _initial_draft
    p = profile("Synthetic Contract A")
    report = titled(draft(p), "Facility", "Priority", "Recommendation", "Source")
    spec = next(spec for spec in report.sections[0].blocks if spec.key == "capital_renewal")
    state = library.save_profile(replace(p, block_overrides=(spec,)), expected_revision=0,
                                 actor="Synthetic Reviewer", confirmed=True)
    row = ("Synthetic A North", "High", "Replace pump", "Synthetic note")
    state = library.replace_block(p.contract, p.key, "capital_renewal", ResolvedBlock(
        "capital_renewal", "Library", rows=(row,)), label="Synthetic", expected_revision=state.revision,
        actor="Synthetic Reviewer", confirmed=True)
    fresh = _initial_draft(state, PERIOD, "Synthetic Reviewer")
    shown = dict(zip(capital_titles(fresh.sections), capital(fresh).rows[0]))
    assert shown == {"Facility": "Synthetic A North", "Priority": "High",
                     "Recommendation": "Replace pump", "Source": "Synthetic note"}
    assert capital_titles(fresh.sections)[-1] == "Date"


PUMP = CapitalItem(
    "pump", "High", "Replace pump", asset="P-1", status="Open", status_period="2026-08",
    extra_fields=(("Inspection date", "2026-11-14"), ("Source", "Synthetic work order"), ("Condition", "Worn")))


@pytest.mark.parametrize("titles, row, listed", [
    (("Facility", "Priority", "Recommendation"), ("Synthetic A North", "High", "Replace pump"),
     ("Asset", "Inspection date", "Source", "Condition")),
    (("Facility", "Priority", "Recommendation", "Date", "Source"),
     ("Synthetic A North", "High", "Replace pump", "2026-11-14", "Synthetic work order"), ("Asset", "Condition")),
    (("Facility", "Priority", "Recommendation", "Asset", "Inspection date", "Source"),
     ("Synthetic A North", "High", "Replace pump", "P-1", "2026-11-14", "Synthetic work order"), ("Condition",)),
    (("Priority", "Facility", "Condition", "Recommendation", "Source", "Date"),
     ("High", "Synthetic A North", "Worn", "Replace pump", "Synthetic work order", "2026-11-14"), ("Asset",)),
    # Another kind of date or source is never shown as this one.
    (("Site", "Rank", "Project", "Service date", "Source document"),
     ("Synthetic A North", "High", "Replace pump", "", "Synthetic work order"),
     ("Asset", "Inspection date", "Condition")),
    # A design with its own words for the first three columns.
    (("Campus", "Urgency", "Proposed work", "Remarks"),
     ("Synthetic A North", "High", "Replace pump", ""), ("Asset", "Inspection date", "Source", "Condition")),
    # What the table has no column for is listed below it, never under a wrong heading.
    (("Facility", "Equipment", "Recommendation", "Date"),
     ("Synthetic A North", "P-1", "Replace pump", "2026-11-14"), ("Priority", "Source", "Condition")),
    (("Priority", "Recommendation"), ("High", "Replace pump"), ("Asset", "Inspection date", "Source", "Condition")),
])
@pytest.mark.parametrize("path", ["new report", "chosen in the report"])
def test_the_approved_list_puts_each_fact_under_its_own_heading(monkeypatch, tmp_path, titles, row, listed, path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_master import apply_capital_defaults
    from app.monthly_report_capital_ui import use_approved_capital
    p = profile("Synthetic Contract A")
    master = approve(p, (PUMP,))
    empty = ResolvedBlock("capital_renewal", "This month")
    report = titled(draft(p, empty), *titles)
    block = (capital(apply_capital_defaults(report)) if path == "new report" else
             use_approved_capital(report, empty, master))
    assert block.rows == (row,)
    details = {line[2]: line[3] for line in block.extra_tables[0].rows}
    assert {line[:2] for line in block.extra_tables[0].rows} == {("Synthetic A North", "pump")}
    assert set(details) == {"Capital ID", "Recorded status", "Status recorded month", *listed}
    # Nothing is lost and nothing is printed twice, also after the two columns are added.
    from app.monthly_report_capital_master import show_date_and_source
    shown = show_date_and_source(replace(report, blocks=(block,)))
    facts = [*capital(shown).rows[0], *(line[3] for line in capital(shown).extra_tables[0].rows)]
    assert sorted(filter(None, facts)) == sorted(filter(None, [
        *([] if "Facility" not in titles and titles[0] == "Priority" else ["Synthetic A North"]),
        "High", "Replace pump", "pump", "P-1", "Open", "2026-08", "2026-11-14", "Synthetic work order", "Worn"]))
    names = [title.casefold() for title in capital_titles(shown.sections)]
    if "date" in names:
        assert capital(shown).rows[0][names.index("date")] == "2026-11-14"
    if "source" in names:
        assert capital(shown).rows[0][names.index("source")] == "Synthetic work order"


def test_an_approved_list_with_prices_in_a_shown_date_or_source_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app import monthly_report_capital_master as capital_master
    p = profile("Synthetic Contract A")
    master = approve(p, (PUMP,))
    selection = capital_master.select_capital(p, master, PERIOD)
    seen = []
    monkeypatch.setattr(capital_master, "table_has_pricing",
                        lambda titles, rows: seen.extend(rows) or any("Synthetic work order" in row for row in rows))
    with pytest.raises(ValueError, match="financial content"):
        capital_master.capital_report_block(p, selection)
    assert ("Synthetic A North", "pump", "Source", "Synthetic work order") in seen


@pytest.mark.parametrize("titles, row", [
    (("Priority", "Facility", "Recommendation"),
     ("High", "Synthetic A North", "Replace pump", "2026-11-14", "Synthetic work order")),
    # No column for the priority: the row stays as it was printed, and only the new cells fill.
    (("Facility", "Equipment", "Recommendation"),
     ("Synthetic A North", "High", "Replace pump", "2026-11-14", "Synthetic work order")),
    # Someone already worked in the fourth column.
    (("Facility", "Priority", "Recommendation", "Condition"),
     ("Synthetic A North", "High", "Replace pump", "Repaired", "2026-11-14", "Synthetic work order")),
])
def test_rows_an_earlier_version_took_from_the_approved_list_gain_their_date_and_source(
        monkeypatch, tmp_path, titles, row):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_guided import complete_guided_sections
    p = profile("Synthetic Contract A")
    master = approve(p, (PUMP,))
    lines = tuple(("Synthetic A North", "pump", *line) for line in (
        ("Capital ID", "pump"), ("Asset", "P-1"), ("Recorded status", "Open"),
        ("Status recorded month", "2026-08"), *PUMP.extra_fields))
    written = ("Synthetic A North", "High", "Replace pump", *(("Repaired",) if len(titles) == 4 else ()))
    old = ResolvedBlock("capital_renewal", "Library", rows=(written,), references=(master.reference,),
                        extra_tables=(ReportTable(("Facility", "Capital ID", "Field", "Value"), lines, master.reference),))
    report = complete_guided_sections(titled(draft(p, old), *titles))
    assert capital_titles(report.sections) == (*titles, "Date", "Source")
    assert capital(report).rows == (row,)
    assert capital(report).extra_tables[0].rows == tuple(
        line for line in lines if line[2] not in ("Inspection date", "Source"))
    assert complete_guided_sections(report) == report


A, B = ("2026-10-01", "Inspection A"), ("2026-10-02", "Inspection B")
SAME = ("Synthetic A North", "High", "Replace pump")


def _listed_below(p, titles, rows, *listed):
    """An earlier report: two approved items with the same words, and their details below the table."""
    from app.monthly_report_guided import complete_guided_sections
    items = tuple(CapitalItem(key, *SAME[1:], extra_fields=(("Date", facts[0]), ("Source", facts[1])))
                  for key, facts in (("pump-a", A), ("pump-b", B)))
    reference = approve(p, items).reference
    lines = tuple((SAME[0], item.key, *line) for item in items if item.key in listed
                  for line in (("Capital ID", item.key), *item.extra_fields))
    old = ResolvedBlock("capital_renewal", "Library", rows=rows, references=(reference,),
                        extra_tables=(ReportTable(("Facility", "Capital ID", "Field", "Value"), lines, reference),))
    report = complete_guided_sections(titled(
        draft(p, replace(old, reviewed_fingerprint=old.fingerprint)), "Facility", "Priority", "Recommendation", *titles))
    assert complete_guided_sections(report) == report
    # What was reviewed stays reviewed, because every fact is still the one of its own item.
    assert capital(report).reviewed_fingerprint == capital(report).fingerprint
    return capital(report), lines


@pytest.mark.parametrize("titles, cells, shown", [
    # The date or source someone typed tells the two apart, in any order.
    (("Date",), (B[:1], A[:1]), (B, A)),
    (("Date",), (A[:1], B[:1]), (A, B)),
    (("Source",), (B[1:], A[1:]), (B[::-1], A[::-1])),
    # Then the other row is known as well, also when it has a date of its own.
    (("Date",), ((), A[:1]), (B, A)),
    (("Date",), (("",), A[:1]), (B, A)),
    (("Date",), (("2026-12-05",), A[:1]), (("2026-12-05", B[1]), A)),
    # Rows that say the same can stand for each other.
    ((), ((), ()), (A, B)),
    (("Date",), (("",), ("",)), (A, B)),
    # A row someone added with the same words takes nothing from an item.
    (("Date",), (("2026-12-05",), B[:1], A[:1]), (("2026-12-05",), B, A)),
])
def test_items_with_the_same_words_keep_their_own_date_and_source(monkeypatch, tmp_path, titles, cells, shown):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    block, lines = _listed_below(profile("Synthetic Contract A"), titles,
                                 tuple(SAME + row for row in cells), "pump-a", "pump-b")
    assert block.rows == tuple(SAME + row for row in shown)
    # Every fact that moved up left the details, and nothing else did.
    left = {line[1:] for line in lines} - {line[1:] for line in block.extra_tables[0].rows}
    assert {line[2] for line in left} == {
        cell for row in shown for cell in row} - {cell for row in cells for cell in row}


@pytest.mark.parametrize("titles, rows", [
    ((), (SAME,)),  # One of the two rows was removed.
    (("Date",), ((*SAME, ""),)),
    (("Date",), ((*SAME, "2026-12-05"), (*SAME, "2026-12-06"))),
    # A reworded row may as well be another recommendation in this place.
    (("Date",), ((*SAME, A[0]), (*SAME[:2], "Renew roof"))),
])
def test_a_date_and_source_stay_below_when_their_row_is_not_certain(monkeypatch, tmp_path, titles, rows):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    block, lines = _listed_below(profile("Synthetic Contract A"), titles, rows, "pump-a", "pump-b")
    certain = rows[:1] if A[0] in rows[0] else ()
    assert block.rows == (*(row + A[1:] for row in certain), *rows[len(certain):])
    assert block.extra_tables[0].rows == tuple(
        line for line in lines if not certain or line[1:] != ("pump-a", "Source", A[1]))


@pytest.mark.parametrize("row", [SAME, (SAME[0], "Medium", SAME[2])], ids=("same words", "another priority"))
def test_the_one_item_still_listed_below_is_the_one_a_row_shows(monkeypatch, tmp_path, row):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    block, _lines = _listed_below(profile("Synthetic Contract A"), (), (row,), "pump-b")
    assert block.rows == (row + B,)
    assert block.extra_tables[0].rows == ((SAME[0], "pump-b", "Capital ID", "pump-b"),)


def test_a_row_with_cells_beyond_its_headings_waits_for_the_reviewer(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_guided import complete_guided_sections
    from app.monthly_report_layout_checks import layout_checks
    wide = ResolvedBlock("capital_renewal", "This month",
                         rows=(("Synthetic A North", "High", "Replace pump", "Unnamed value"),))
    report = complete_guided_sections(titled(
        draft(profile("Synthetic Contract A"), wide), "Facility", "Priority", "Recommendation"))
    assert capital_titles(report.sections) == ("Facility", "Priority", "Recommendation")
    assert capital(report) == wide
    assert any(check.code == "table_columns" and "4 cells" in check.message for check in layout_checks(report))


def test_the_report_prints_date_and_source_without_opening_the_capital_page(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from io import BytesIO
    from docx import Document
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_guided import complete_guided_sections
    p = profile("Synthetic Contract A")
    master = approve(p, (PUMP,))
    # Saved by a version whose table had three columns.
    old = titled(draft(p, ResolvedBlock("capital_renewal", "This month")), "Facility", "Priority", "Recommendation")
    from app.monthly_report_capital_ui import use_approved_capital
    old = replace(old, blocks=(use_approved_capital(old, old.blocks[0], master),))
    printed = Document(BytesIO(_build_docx(complete_guided_sections(old))))
    rows = [[cell.text for cell in row.cells] for table in printed.tables for row in table.rows]
    start = rows.index(["Facility", "Priority", "Recommendation", "Date", "Source"])
    assert rows[start + 1] == ["Synthetic A North", "High", "Replace pump", "2026-11-14", "Synthetic work order"]
    assert not any("2026-11-14" in row or "Synthetic work order" in row for row in rows[start + 2:])


def test_a_table_with_the_standard_columns_in_another_order_can_be_approved(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    p = profile("Synthetic Contract A")
    master = approve(p, (replace(PUMP, site_keys=("north",)),))
    report = titled(draft(p), "Facility", "Priority", "Recommendation", "Source", "Date")
    block = use_approved_capital(report, ResolvedBlock("capital_renewal", "This month"), master)
    assert block.rows == (("Synthetic A North", "High", "Replace pump", "Synthetic work order", "2026-11-14"),)
    assert reviewed_capital_items(report, block, master) == (master.items, ())
    edited = replace(block, rows=(("Synthetic A North", "High", "Replace pump", "Synthetic visit", "2026-11-20"),))
    items, removed = reviewed_capital_items(report, edited, master)
    assert removed == ()
    assert items == (replace(master.items[0], extra_fields=(
        ("Inspection date", "2026-11-20"), ("Source", "Synthetic visit"), ("Condition", "Worn"))),)


def test_a_new_row_is_approved_with_the_date_and_source_someone_entered(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import reviewed_capital_items
    p = profile("Synthetic Contract A")
    block = ResolvedBlock("capital_renewal", "This month", rows=(
        ("Synthetic A North", "High", "Replace pump", "2026-11-14", ""),
        ("Synthetic A North", "Low", "Renew roof"),
        ("Synthetic A North", "Medium", "Clean coils", "", "Synthetic visit")))
    items, removed = reviewed_capital_items(draft(p, block), block, load_capital_master(p.contract))
    assert removed == ()
    assert [item.extra_fields for item in items] == [
        (("Date", "2026-11-14"),), (), (("Source", "Synthetic visit"),)]


def test_a_table_without_a_recommendation_is_not_a_standard_one(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import reviewed_capital_items
    p = profile("Synthetic Contract A")
    block = ResolvedBlock("capital_renewal", "This month", rows=(("Synthetic A North", "High", "2026-11-14"),))
    report = titled(draft(p, block), "Facility", "Priority", "Date")
    with pytest.raises(ValueError, match="one verified DOCX source identity"):
        reviewed_capital_items(report, block, load_capital_master(p.contract))


def test_a_date_that_never_moved_into_the_table_is_not_taken_as_cleared(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import reviewed_capital_items
    p = profile("Synthetic Contract A")
    master = approve(p, (replace(PUMP, site_keys=("north",)),))
    lines = (("Capital ID", "pump"), ("Asset", "P-1"), ("Recorded status", "Open"),
             ("Status recorded month", "2026-08"), *PUMP.extra_fields)
    block = ResolvedBlock(
        "capital_renewal", "Library", rows=(("Synthetic A North", "High", "Replace pump", "", ""),),
        extra_tables=(ReportTable(("Facility", "Capital ID", "Field", "Value"), tuple(
            ("Synthetic A North", "pump", *line) for line in lines), master.reference),),
        references=(master.reference,))
    assert reviewed_capital_items(draft(p, block), block, master) == (master.items, ())


def _capital_schema(report, titles):
    from app.monthly_report_model import ColumnSpec
    section = report.sections[0]
    spec = next(b for b in section.blocks if b.key == "capital_renewal")
    custom = replace(spec, columns=tuple(
        ColumnSpec(title.casefold(), title) for title in titles))
    return replace(report, sections=(replace(section, blocks=tuple(
        custom if b.key == "capital_renewal" else b
        for b in section.blocks)),))


def test_legacy_details_migrate_into_aliased_metadata_columns(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ReportTable
    p = profile("Synthetic Contract A")
    item = CapitalItem(
        "pump", "High", "Replace pump", site_keys=("north",),
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Source note", "Synthetic inspection note")))
    master = approve(p, (item,))
    details = (("Synthetic A North", "pump", "Capital ID", "pump"),) + tuple(
        ("Synthetic A North", "pump", field, value)
        for field, value in item.extra_fields)
    legacy = ResolvedBlock(
        "capital_renewal", "Library",
        rows=(("Synthetic A North", "High", "Replace pump"),),
        extra_tables=(ReportTable(
            ("Facility", "Capital ID", "Field", "Value"), details,
            master.reference),),
        references=(master.reference,))
    report = _capital_schema(draft(p, legacy), (
        "Facility", "Priority", "Recommendation",
        "Inspection date", "Source note"))
    rendered = _render_capital(report)
    assert rendered.blocks[0].rows == ((
        "Synthetic A North", "High", "Replace pump",
        "2026-11-14", "Synthetic inspection note"),)
    from app.monthly_report_capital_ui import reviewed_capital_items
    proposed, removed = reviewed_capital_items(
        report, rendered.blocks[0], master)
    assert removed == ()
    assert proposed == (item,)


def test_schema_with_multiple_date_headings_is_preserved(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p = profile("Synthetic Contract A")
    item = CapitalItem(
        "pump", "High", "Replace pump", site_keys=("north",),
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Service date", "2026-10-02"),
                      ("Source note", "Synthetic inspection note")))
    master = approve(p, (item,))
    report = _capital_schema(
        draft(p, ResolvedBlock("capital_renewal", "This month")), (
            "Facility", "Priority", "Recommendation",
            "Inspection date", "Service date", "Source"))
    expected = (("Synthetic A North", "High", "Replace pump",
                 "2026-11-14", "2026-10-02",
                 "Synthetic inspection note"),)
    from app.monthly_report_capital_master import apply_capital_defaults
    filled = apply_capital_defaults(report)
    assert filled.blocks[0].rows == expected
    from app.monthly_report_capital_ui import (
        reviewed_capital_items, use_approved_capital)
    used = use_approved_capital(
        report, ResolvedBlock("capital_renewal", "This month"), master)
    assert used.rows == expected
    rendered = _render_capital(replace(report, blocks=(used,)))
    assert rendered.blocks[0].rows == expected
    proposed, removed = reviewed_capital_items(report, used, master)
    assert removed == ()
    assert proposed == (item,)


def _approved_again(p, titles, items, edit=lambda rows: rows, **changes):
    """Use the approved list in a design with these headings, edit its rows, and approve it again."""
    from app.monthly_report_capital_ui import reviewed_capital_items, use_approved_capital
    master = approve(p, items, load_capital_master(p.contract).revision)
    report = titled(draft(p), *titles)
    block = use_approved_capital(report, ResolvedBlock("capital_renewal", "This month", **changes), master)
    reviewed, removed = reviewed_capital_items(report, replace(block, rows=edit(block.rows)), master)
    assert removed == ()
    return block, {item.key: item for item in reviewed}


FIRST = ("Facility", "Priority", "Recommendation")
OWN_DESIGNS = (
    ("Facility", "Priority", "Recommendation", "Asset", "Condition"),
    ("Facility", "Priority", "Recommendation", "Asset", "Inspection date", "Source"),
    ("Facility", "Priority", "Recommendation", "Inspection date", "Service date", "Source note"),
    ("Priority", "Equipment", "Facility", "Condition", "Asset ID", "Recommendation", "Status", "Date"),
    ("Site", "Rank", "Project", "Service date", "Source document"),
    ("Campus", "Urgency", "Proposed work", "Remarks", "Target date", "Capital ID"),
    ("Facility", "Equipment", "Recommendation", "Date"),
    ("Priority", "Recommendation"),
    (),
)


@pytest.mark.parametrize("sites", [(), ("north",)], ids=("contract", "site"))
@pytest.mark.parametrize("titles", OWN_DESIGNS, ids=" ".join)
def test_an_unchanged_list_can_be_approved_again_in_every_design(monkeypatch, tmp_path, titles, sites):
    """A design with columns of its own was refused as an unverified Word import."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    items = (replace(PUMP, site_keys=sites),
             CapitalItem("roof", "Low", "Renew roof", site_keys=sites, target_date="2027-03-01", extra_fields=(
                 ("Service date", "2026-10-02"), ("Inspection date", ""), ("Source note", "Synthetic visit "),
                 ("Capital ID", "C-17"), ("Equipment", "Roof")), source_reference="docx:synthetic:r-1"),
             CapitalItem("coil", "Low", "Clean coils", site_keys=sites, extra_fields=(("Target date", "Spring 2027"),)))
    assert _approved_again(profile("Synthetic Contract A"), titles, items)[1] == {item.key: item for item in items}


@pytest.mark.parametrize("titles, cells, changes", [
    # Each cell speaks for the fact it shows, under the name that fact already has.
    (("Asset", "Condition"), ("P-2", "Repaired"), {"asset": "P-2", "Condition": "Repaired"}),
    (("Condition", "Date"), ("Worn", "2026-12-01"), {"Inspection date": "2026-12-01"}),
    (("Recorded status", "Status recorded month"), ("Approved", "2026-09"),
     {"status": "Approved", "status_period": "2026-09"}),
    # An emptied cell empties its fact. Nothing else is lost.
    (("Condition",), ("",), {"Condition": None}),
    (("Date",), ("",), {"Inspection date": None}),
    # What someone adds is kept under its heading; an undated status is never a current one.
    (("Remarks", "Target date"), ("Ask first", "Spring 2027"), {"Remarks": "Ask first", "Target date": "Spring 2027"}),
    (("Status",), ("Ordered",), {"Source status (historical, not current completion)": "Ordered"}),
    (("Service date",), ("2026-10-02",), {"Service date": "2026-10-02"}),
])
def test_a_reviewed_cell_changes_only_its_own_fact(monkeypatch, tmp_path, titles, cells, changes):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    item = replace(PUMP, site_keys=("north",))
    fields = {**dict(item.extra_fields), **{name: value for name, value in changes.items() if not hasattr(item, name)}}
    expected = replace(item, **{name: value for name, value in changes.items() if hasattr(item, name)},
                       extra_fields=tuple((name, value) for name, value in fields.items() if value is not None))
    _block, reviewed = _approved_again(profile("Synthetic Contract A"), (*FIRST, *titles), (item,),
                                       lambda rows: tuple((*row[:3], *cells) for row in rows))
    assert reviewed == {"pump": expected}


def test_a_new_row_in_a_design_of_its_own_comes_back_under_the_same_headings(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_master import approved_row
    titles = (*FIRST, "Asset ID", "Equipment", "Condition", "Target date", "Status")
    row = ("Synthetic A North", "Low", "Renew roof", "R-1", "Roof", "Leaking", "Spring 2027", "Ordered")
    _block, reviewed = _approved_again(profile("Synthetic Contract A"), titles, (replace(PUMP, site_keys=("north",)),),
                                       lambda rows: (*rows, row))
    new = next(item for key, item in reviewed.items() if key != "pump")
    assert new.asset == "R-1" and new.site_keys == ("north",)
    assert approved_row(titles, "Synthetic A North", new) == (
        (*row[:-1], ""), (("Capital ID", new.key), ("Source status (historical, not current completion)", "Ordered")))


def test_several_rows_that_got_a_date_are_still_known_by_their_words(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    items = tuple(CapitalItem(key, "High", words, asset=asset, site_keys=("north",)) for key, words, asset in (
        ("pump-a", "Replace pump", "P-1"), ("pump-b", "Replace pump", "P-2"), ("roof", "Renew roof", "")))
    dates = {"P-1": "2026-12-01", "P-2": "2026-12-02", "": "2026-12-03"}
    dated = {item.key: replace(item, extra_fields=(("Date", dates[item.asset]),)) for item in items}
    p = profile("Synthetic Contract A")
    # In any order, and one of them with another priority.
    _block, reviewed = _approved_again(p, (*FIRST, "Asset", "Date", "Source"), items, lambda rows: tuple(
        (row[0], "Low" if row[2] == "Renew roof" else row[1], row[2], row[3], dates[row[3]], "")
        for row in reversed(rows)))
    assert reviewed == {**dated, "roof": replace(dated["roof"], priority="Low")}
    # The standard table shows no asset, so there the two pumps are the same until one gets a date.
    _block, reviewed = _approved_again(p, (*FIRST, "Date", "Source"), items, lambda rows: (
        (*rows[0][:3], "2026-12-01", ""), *rows[1:]))
    assert reviewed == {**{item.key: item for item in items}, "pump-a": dated["pump-a"]}


@pytest.mark.parametrize("title, cell, message", [
    ("Estimated cost", "$4,500", "remove monetary content"), ("Contact", "Synthetic Person", "Private contact")])
def test_prices_and_contacts_in_columns_of_a_design_are_not_approved(monkeypatch, tmp_path, title, cell, message):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p, titles = profile("Synthetic Contract A"), (*FIRST, title)
    assert _approved_again(p, titles, (PUMP,))[1] == {"pump": PUMP}  # An empty column releases nothing.
    with pytest.raises(ValueError, match=message):
        _approved_again(p, titles, (PUMP,), lambda rows: tuple((*row[:3], cell) for row in rows))


def test_a_design_without_a_priority_column_keeps_the_priority_listed_below(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    p, titles = profile("Synthetic Contract A"), ("Facility", "Equipment", "Recommendation")
    item = replace(PUMP, site_keys=("north",))
    _block, reviewed = _approved_again(p, titles, (item,), lambda rows: tuple((*row[:2], "Rebuild pump") for row in rows))
    assert reviewed == {"pump": replace(item, recommendation="Rebuild pump")}
    with pytest.raises(ValueError, match="needs a priority"):
        _approved_again(p, titles, (item,), lambda rows: (*rows, ("Synthetic A North", "R-1", "Renew roof")))


def test_the_approved_list_beside_kept_notes_of_a_word_report_is_not_an_import(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    block, reviewed = _approved_again(
        profile("Synthetic Contract A"), OWN_DESIGNS[0], (PUMP,), text="Synthetic note",
        references=("docx:" + "a" * 64 + ":block-1",))
    assert len(block.references) == 2 and reviewed == {"pump": PUMP}


def test_a_changed_row_of_an_own_design_is_approved_on_the_page(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_capital_ui import use_approved_capital
    p = profile("Synthetic Contract A")
    master = approve(p, (replace(PUMP, site_keys=("north",)),))
    report = titled(draft(p), *OWN_DESIGNS[0])
    block = use_approved_capital(report, ResolvedBlock("capital_renewal", "This month"), master)
    block = replace(block, rows=tuple((*row[:4], "Repaired") for row in block.rows))
    app = AppTest.from_string(SCRIPT, default_timeout=20)
    app.session_state["draft"], app.session_state["block"] = replace(report, blocks=(block,)), block
    app.run()
    check(app, "I reviewed these capital recommendations and approve a new contract version").check().run()
    button(app, "Save approved Capital Renewal version").click().run()
    assert not app.exception and not app.warning
    saved = load_capital_master(p.contract)
    assert saved.revision == 2 and dict(saved.items[0].extra_fields)["Condition"] == "Repaired"
    assert app.session_state["block"] == block
