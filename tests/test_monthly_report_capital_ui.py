"""Synthetic AppTest coverage for Section 9's explicit capital approvals."""
from dataclasses import replace

from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_capital_master import (
    CapitalItem, load_capital_master, save_capital_master,
)
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock,
    default_sections,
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
from app.monthly_report_guided import _render_ordered_section
from app.monthly_report_ui import _field
current = st.session_state['report']
section = current.sections[0]
current, blocks = _render_ordered_section(
    current, section, {b.key: b for b in current.blocks},
    {s.key: s for s in section.blocks},
    SimpleNamespace(profile=current.profile), 'capital_probe', {}, _field)
st.session_state['report'] = replace(current, blocks=tuple(blocks.values()))
"""


def _render_capital(report):
    app = AppTest.from_string(EDITOR, default_timeout=30)
    app.session_state["report"] = report
    app.run()
    assert not app.exception
    return app.session_state["report"]


def test_source_before_date_headings_reorder_existing_row_cells(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ColumnSpec
    p = profile("Synthetic Contract A")
    report = draft(p, ResolvedBlock(
        "capital_renewal", "This month",
        rows=(("Synthetic A North", "High", "Replace pump",
               "Synthetic inspection note", "2026-11-14"),)))
    section = report.sections[0]
    spec = next(b for b in section.blocks if b.key == "capital_renewal")
    swapped = replace(spec, columns=tuple(
        ColumnSpec(title.casefold(), title) for title in
        ("Facility", "Priority", "Recommendation", "Source", "Date")))
    report = replace(report, sections=(replace(section, blocks=tuple(
        swapped if b.key == "capital_renewal" else b for b in section.blocks)),))
    rendered = _render_capital(report)
    titles = tuple(c.title for s in rendered.sections for b in s.blocks
                   if b.key == "capital_renewal" for c in b.columns)
    assert titles == ("Facility", "Priority", "Recommendation", "Date", "Source")
    assert rendered.blocks[0].rows == ((
        "Synthetic A North", "High", "Replace pump",
        "2026-11-14", "Synthetic inspection note"),)


def test_legacy_details_migrate_by_item_identity_when_rows_reordered(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ReportTable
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
    rendered = _render_capital(draft(p, legacy))
    assert rendered.blocks[0].rows == (
        ("Synthetic A North", "Medium", "Renew roof",
         "2026-10-02", "Roof survey"),
        ("Synthetic A North", "High", "Replace pump",
         "2026-11-14", "Pump inspection"))


def test_missing_date_column_remaps_existing_source_cells(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ColumnSpec
    p = profile("Synthetic Contract A")
    report = draft(p, ResolvedBlock(
        "capital_renewal", "This month",
        rows=(("Synthetic A North", "High", "Replace pump",
               "Synthetic inspection note"),)))
    section = report.sections[0]
    spec = next(b for b in section.blocks if b.key == "capital_renewal")
    four = replace(spec, columns=tuple(
        ColumnSpec(title.casefold(), title) for title in
        ("Facility", "Priority", "Recommendation", "Source")))
    report = replace(report, sections=(replace(section, blocks=tuple(
        four if b.key == "capital_renewal" else b for b in section.blocks)),))
    rendered = _render_capital(report)
    titles = tuple(c.title for s in rendered.sections for b in s.blocks
                   if b.key == "capital_renewal" for c in b.columns)
    assert titles == ("Facility", "Priority", "Recommendation", "Date", "Source")
    assert rendered.blocks[0].rows == ((
        "Synthetic A North", "High", "Replace pump",
        "", "Synthetic inspection note"),)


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
    from app.monthly_report_model import ReportTable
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


def test_reordered_columns_without_metadata_remap_existing_cells(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ColumnSpec
    p = profile("Synthetic Contract A")
    report = draft(p, ResolvedBlock(
        "capital_renewal", "This month",
        rows=(("High", "Synthetic A North", "Replace pump"),)))
    section = report.sections[0]
    spec = next(b for b in section.blocks if b.key == "capital_renewal")
    reordered = replace(spec, columns=tuple(
        ColumnSpec(title.casefold(), title) for title in
        ("Priority", "Facility", "Recommendation")))
    report = replace(report, sections=(replace(section, blocks=tuple(
        reordered if b.key == "capital_renewal" else b
        for b in section.blocks)),))
    rendered = _render_capital(report)
    assert rendered.blocks[0].rows == ((
        "Synthetic A North", "High", "Replace pump", "", ""),)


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


def test_extra_columns_stay_after_inserted_date_source(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ColumnSpec
    p = profile("Synthetic Contract A")
    report = draft(p, ResolvedBlock(
        "capital_renewal", "Library",
        rows=(("Synthetic A North", "High", "Replace pump",
               "125000", "Legacy note"),)))
    section = report.sections[0]
    spec = next(b for b in section.blocks if b.key == "capital_renewal")
    legacy = replace(spec, columns=tuple(
        ColumnSpec(title.casefold(), title) for title in
        ("Facility", "Priority", "Recommendation", "Amount", "Remarks")))
    report = replace(report, sections=(replace(section, blocks=tuple(
        legacy if b.key == "capital_renewal" else b
        for b in section.blocks)),))
    rendered = _render_capital(report)
    titles = tuple(c.title for s in rendered.sections for b in s.blocks
                   if b.key == "capital_renewal" for c in b.columns)
    assert titles == ("Facility", "Priority", "Recommendation",
                      "Date", "Source", "Amount", "Remarks")
    assert rendered.blocks[0].rows == ((
        "Synthetic A North", "High", "Replace pump",
        "", "", "125000", "Legacy note"),)


def test_approved_rows_align_with_asset_before_inspection_metadata(
        monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    from app.monthly_report_model import ColumnSpec
    p = profile("Synthetic Contract A")
    item = CapitalItem(
        "pump", "High", "Replace pump", asset="PUMP-01",
        site_keys=("north",),
        extra_fields=(("Inspection date", "2026-11-14"),
                      ("Source note", "Synthetic inspection note"),
                      ("Condition", "Worn")))
    master = approve(p, (item,))
    report = draft(p, ResolvedBlock("capital_renewal", "This month"))
    section = report.sections[0]
    spec = next(b for b in section.blocks if b.key == "capital_renewal")
    six = replace(spec, columns=tuple(
        ColumnSpec(title.casefold(), title) for title in
        ("Facility", "Priority", "Recommendation", "Asset",
         "Inspection date", "Source")))
    report = replace(report, sections=(replace(section, blocks=tuple(
        six if b.key == "capital_renewal" else b
        for b in section.blocks)),))
    expected = (("Synthetic A North", "High", "Replace pump", "PUMP-01",
                 "2026-11-14", "Synthetic inspection note"),)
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
