"""#486/#487: site-set changes and month rollover keep contract capacity whole.

Owner rules: capacity values are site-keyed; every report shows all contract
sites' numbers with the report's rows emphasized. Section selection (capacity
inclusion included) is contract-wide standing content and carries into the
next month. Report-only grid edits stay in their report; reusable values
carry through the shared store.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from docx.oxml.ns import qn
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_library as library
from app.monthly_report_capacity_inclusion import capacity_inclusion
from app.monthly_report_model import Facility, ReportPeriod, ResolvedBlock
from app.monthly_report_setup import new_month_draft
from test_monthly_report_capacity import profile as capacity_profile, CSV, draft, saved

SEP = ReportPeriod(2026, 9)
OCT = ReportPeriod(2026, 10)
TOKEN = "a" * 32


@pytest.fixture
def profile(tmp_path, monkeypatch):
    return capacity_profile.__wrapped__(tmp_path, monkeypatch)


def both_sites(profile):
    both = replace(profile, key="north-south", title="North and South",
                   facilities=(Facility("north", "North Hospital", ("NH",)),
                               Facility("south", "South Hospital", ("SH",))),
                   scope_type="multi_site")
    if not any(p.key == both.key for p in library.list_profiles(both.contract)):
        library.save_profile(both, expected_revision=0, actor="Synthetic Editor",
                             confirmed=True)
    return both


def north_only(profile):
    north = replace(profile, key="north", title="North Hospital",
                    facilities=(Facility("north", "North Hospital", ("NH",)),))
    if not any(p.key == north.key for p in library.list_profiles(north.contract)):
        library.save_profile(north, expected_revision=0, actor="Synthetic Editor",
                             confirmed=True)
    return north


def values(block):
    return tuple(row[2] for table in block.extra_tables for row in table.rows)


def emphasized(block):
    return tuple(row[2] for table in block.extra_tables
                 for _, row in getattr(table, "bold_rows", ()))


# --- Defect 1: a blank editor row must not flip the schema or hide values ---

def test_blank_row_block_adopts_all_contract_sites(profile):
    state = saved(profile)
    blank = ResolvedBlock("thermal_capacity", "This month", rows=(("", "", "", ""),))
    current = draft(north_only(profile), blank)
    resolved = capacity.resolve_capacity(current)
    block = resolved.blocks[0]
    assert block.extra_tables[0].columns == (
        "Facility", "Service", "Required capacity", "Available capacity", "Units")
    assert values(block) == ("1200", "40000", "800", "20000")
    assert emphasized(block) == ("1200", "40000")
    assert capacity.can_refresh_capacity(north_only(profile), blank)


def test_cleared_pinned_copy_is_not_resurrected(profile):
    state = saved(profile)
    pinned = capacity.capacity_block(profile, state)
    cleared = replace(pinned, extra_tables=tuple(
        replace(table, rows=tuple(tuple("" for _ in row) for row in table.rows))
        for table in pinned.extra_tables))
    current = draft(profile, cleared)
    assert capacity.resolve_capacity(current) is current
    assert not capacity.can_refresh_capacity(profile, cleared)


SEEDED_TASK_APP = '''
from dataclasses import replace
from types import SimpleNamespace
import streamlit as st
from app import monthly_report_capacity as capacity
from app.monthly_report_guided import _render_ordered_section, _refresh_period_editors_after_commit
from app.monthly_report_model import default_sections
from app.monthly_report_ui import _field
current = capacity.resolve_capacity(st.session_state['test_draft'])
section = next(section for section in default_sections() if section.key == 'scorecards')
section = replace(section, blocks=tuple(spec for spec in section.blocks if spec.key == 'thermal_capacity'))
current = replace(current, sections=(section,))
current, blocks = _render_ordered_section(current, section, {b.key: b for b in current.blocks},
    {s.key:s for s in section.blocks}, SimpleNamespace(profile=current.profile), 'test', {}, _field)
st.session_state['test_draft'] = replace(current, blocks=tuple(blocks.values()))
_refresh_period_editors_after_commit('test')
'''


def test_site_reduction_keeps_both_rows_and_output(profile):
    """Both-sites report edited; the North-only report still shows every site."""
    state = saved(profile)
    both = both_sites(profile)
    pinned = capacity.capacity_block(both, state)
    app = AppTest.from_string(SEEDED_TASK_APP)
    app.session_state["test_draft"] = draft(both, pinned)
    app.run()
    assert not app.exception
    grid, = [w for w in app.dataframe if w.key.startswith("test_edit_thermal_capacity_")]
    app.session_state[grid.key] = {"edited_rows": {0: {"Required capacity": "1250"}},
                                   "added_rows": [], "deleted_rows": []}
    app.run()
    assert not app.exception
    edited = app.session_state["test_draft"].blocks[0]
    assert edited.extra_tables[0].rows[0][2] == "1250"
    library.save_snapshot(app.session_state["test_draft"], expected_revision=0)

    # Operator narrows the report to Demo North only: a different saved
    # report whose capacity block is still the untouched editor default.
    # A fresh session mirrors the profile switch's new widget prefix.
    north = north_only(profile)
    blank = ResolvedBlock("thermal_capacity", "This month", rows=(("", "", "", ""),))
    app = AppTest.from_string(SEEDED_TASK_APP)
    app.session_state["test_draft"] = draft(north, blank)
    app.run()
    assert not app.exception
    block = app.session_state["test_draft"].blocks[0]
    assert block.extra_tables[0].columns == (
        "Facility", "Service", "Required capacity", "Available capacity", "Units")
    assert values(block) == ("1200", "40000", "800", "20000")
    assert emphasized(block) == ("1200", "40000")
    grid, = [w for w in app.dataframe if w.key.startswith("test_edit_thermal_capacity_")]
    assert grid.value.shape[0] == 4

    from app.monthly_report_docx import assemble_docx
    current = app.session_state["test_draft"]
    document = Document(BytesIO(assemble_docx(
        current, acknowledged_fingerprint=current.fingerprint)))
    rows = {row.cells[0].text: row for table in document.tables
            if table.rows and table.rows[0].cells[0].text == "Facility"
            for row in table.rows[1:]}
    assert set(rows) == {"NH", "SH"}
    for site, bold in (("NH", True), ("SH", False)):
        runs = [run for cell in rows[site].cells
                for paragraph in cell.paragraphs for run in paragraph.runs]
        assert runs and all(run.bold is bold for run in runs)


# --- Defect 2: inclusion carries across rollover from the latest state ---

def test_exclusion_and_reusable_values_carry_into_next_month(profile):
    state = saved(profile)
    both = both_sites(profile)
    pinned = capacity.capacity_block(both, state)
    # Report-only edit in September, then exclude, then save the month.
    edited = replace(pinned, extra_tables=tuple(
        replace(table, rows=((table.rows[0][0], table.rows[0][1], "9999",
                              *table.rows[0][3:]), *table.rows[1:]))
        for table in pinned.extra_tables))
    september = draft(both, capacity_inclusion(edited, False))
    library.save_snapshot(september, expected_revision=0)

    from app.monthly_report_start import rollover_prior_draft
    _, _, prior, _ = rollover_prior_draft(both.contract, both.key, OCT, TOKEN)
    october = new_month_draft(prior, OCT, profile=both, fresh_proposals=True)
    block = next(b for b in october.blocks if b.key == "thermal_capacity")
    assert block.source == "Omit"
    # Reusable values carry; the September report-only edit stays behind.
    assert values(block) == ("1200", "40000", "800", "20000")
    restored = capacity_inclusion(block, True)
    assert values(restored) == ("1200", "40000", "800", "20000")
    assert emphasized(restored) == ("1200", "40000", "800", "20000")
    # September's saved report still holds its own edit.
    saved_september = library.load_snapshot(both.contract, both.key, SEP).draft
    assert values(saved_september.blocks[0]) == ("9999", "40000", "800", "20000")


def test_exclusion_in_unsaved_browser_work_carries_into_next_month(profile):
    """September work that only reached the browser journal still rolls over."""
    state = saved(profile)
    both = both_sites(profile)
    pinned = capacity.capacity_block(both, state)
    september = draft(both, capacity_inclusion(pinned, False))
    from app import monthly_report_active_work as active_work
    active_work.save(TOKEN, september, expected_revision=0,
                     base_snapshot_revision=0, assets={})
    assert library.load_snapshot(both.contract, both.key, SEP) is None

    from app.monthly_report_start import rollover_prior_draft
    _, _, prior, _ = rollover_prior_draft(both.contract, both.key, OCT, TOKEN)
    assert prior is not None and prior.period == SEP
    october = new_month_draft(prior, OCT, profile=both, fresh_proposals=True)
    block = next(b for b in october.blocks if b.key == "thermal_capacity")
    assert block.source == "Omit"
    assert values(block) == ("1200", "40000", "800", "20000")


def test_section_omission_in_unsaved_browser_work_carries(profile):
    state = saved(profile)
    both = both_sites(profile)
    september = draft(both, capacity.capacity_block(both, state))
    from app.monthly_report_section_inclusion import set_section_included
    september = set_section_included(september, "mbcx", False)
    from app import monthly_report_active_work as active_work
    active_work.save(TOKEN, september, expected_revision=0,
                     base_snapshot_revision=0, assets={})

    from app.monthly_report_start import rollover_prior_draft
    _, _, prior, _ = rollover_prior_draft(both.contract, both.key, OCT, TOKEN)
    october = new_month_draft(prior, OCT, profile=both, fresh_proposals=True)
    assert "mbcx" in october.omitted_sections
    assert not next(s for s in october.sections if s.key == "mbcx").included


def test_manual_capacity_rows_still_carry_as_saved_copy(profile):
    saved(profile)
    manual = ResolvedBlock("thermal_capacity", "This month",
                           rows=(("NH", "Steam", "NR", "lb/hr"),),
                           references=("capacity:1:old-source:1:old-table",))
    september = draft(profile, manual)
    october = new_month_draft(september, OCT)
    assert october.blocks[0].rows == manual.rows
    assert capacity.resolve_capacity(october) is october


# --- Defect 3: native emphasis must read as emphasis, not banding ---

def _shaded_table(document):
    table = document.add_table(rows=3, cols=3)
    for row, values in zip(table.rows, (("Facility", "Required", "Available"),
                                        ("NH", "1200", "1600"),
                                        ("SH", "800", "1000"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    # Alternating band: shade the second data row like a design prototype.
    for cell in table.rows[2].cells:
        shd = cell._tc.get_or_add_tcPr().makeelement(qn("w:shd"),
            {qn("w:val"): "clear", qn("w:fill"): "D9D9D9"})
        cell._tc.get_or_add_tcPr().append(shd)
    return table


def _cell_fill(cell):
    shd = cell._tc.tcPr.find(qn("w:shd")) if cell._tc.tcPr is not None else None
    return None if shd is None else shd.get(qn("w:fill"))


def test_native_emphasis_is_bold_and_shaded_not_banding():
    from app.monthly_report_native_layout import _table
    document = Document()
    table = _shaded_table(document)
    _table(table._tbl, ("Facility", "Required", "Available"),
           (("NH", "1200", "1600"), ("SH", "800", "1000")),
           bold_rows=((0, ("NH", "1200", "1600")),))
    north, south = table.rows[1], table.rows[2]
    for cell in north.cells:
        assert _cell_fill(cell) == "D9E2F3"
        assert all(run.bold for p in cell.paragraphs for run in p.runs)
    for cell in south.cells:
        assert _cell_fill(cell) in (None, "auto")
        assert all(run.bold is False for p in cell.paragraphs for run in p.runs)


def test_preserved_capacity_emphasis_is_bold_and_shaded():
    from types import SimpleNamespace
    from app.monthly_report_model import EmphasizedTable
    from app.monthly_report_native_layout import _emphasize_preserved_capacity
    document = Document()
    table = _shaded_table(document)
    item = SimpleNamespace(
        rows=(("Facility", "Required", "Available"), ("NH", "1200", "1600"),
              ("SH", "800", "1000")),
        table_header_row=0, table_row_roles=("header", "data", "data"))
    emphasized = EmphasizedTable(
        ("Facility", "Required", "Available"),
        (("NH", "1200", "1600"), ("SH", "800", "1000")),
        bold_rows=((0, ("NH", "1200", "1600")),))
    _emphasize_preserved_capacity(table._tbl, item, emphasized)
    north, south = table.rows[1], table.rows[2]
    for cell in north.cells:
        assert _cell_fill(cell) == "D9E2F3"
        assert all(run.bold for p in cell.paragraphs for run in p.runs)
    for cell in south.cells:
        assert _cell_fill(cell) in (None, "auto")
        assert all(run.bold is False for p in cell.paragraphs for run in p.runs)

def test_skipped_month_journal_still_seeds_rollover(profile):
    """Codex P2 on #1394: with no October report, November rollover must
    still find September's browser journal instead of seeding from the
    older August snapshot."""
    state = saved(profile)
    both = both_sites(profile)
    pinned = capacity.capacity_block(both, state)
    september = draft(both, capacity_inclusion(pinned, False))
    from app import monthly_report_active_work as active_work
    active_work.save(TOKEN, september, expected_revision=0,
                     base_snapshot_revision=0, assets={})
    assert library.load_snapshot(both.contract, both.key, SEP) is None

    from app.monthly_report_start import rollover_prior_draft
    november = ReportPeriod(2026, 11)
    _, _, prior, _ = rollover_prior_draft(both.contract, both.key, november, TOKEN)
    assert prior is not None and prior.period == SEP
    seeded = new_month_draft(prior, november, profile=both, fresh_proposals=True)
    block = next(b for b in seeded.blocks if b.key == "thermal_capacity")
    assert block.source == "Omit"


def test_newest_eligible_journal_avoids_reading_old_picture_bytes(profile, monkeypatch):
    from app import monthly_report_active_work as work
    from app.monthly_report_start import rollover_prior_draft
    state = saved(profile)
    both = both_sites(profile)
    original = draft(both, capacity.capacity_block(both, state))
    for month in (7, 8, 9):
        raw = (b"synthetic history " + str(month).encode()) * 90_000
        ref = library.asset_reference(raw, "png")
        work.save(TOKEN, replace(original, period=ReportPeriod(2026, month)),
                  expected_revision=0, base_snapshot_revision=0, assets={ref: raw})
    hashed = []
    asset_reference = library.asset_reference

    def count_bytes(raw, suffix):
        hashed.append(len(raw))
        return asset_reference(raw, suffix)

    monkeypatch.setattr(library, "asset_reference", count_bytes)
    _, _, prior, assets = rollover_prior_draft(both.contract, both.key, OCT, TOKEN)
    assert prior.period == SEP and len(assets) == 1
    assert hashed == [len(next(iter(assets.values())))]


def test_invalid_newest_journal_still_uses_previous_eligible_month(profile):
    from app import monthly_report_active_work as work
    from app.monthly_report_start import rollover_prior_draft

    both = both_sites(profile)
    existing = draft(both, capacity.capacity_block(both, saved(profile)))
    august = replace(existing, period=ReportPeriod(2026, 8))
    work.save(TOKEN, august, expected_revision=0, base_snapshot_revision=0)
    bad = b"synthetic photo bytes"
    name = library.asset_reference(bad, "png")
    work.save(TOKEN, existing, expected_revision=0, base_snapshot_revision=0, assets={name: bad})
    (work._directory(TOKEN, both.contract, both.key, SEP) / "assets" / name).unlink()
    _, _, prior, assets = rollover_prior_draft(both.contract, both.key, OCT, TOKEN)
    assert prior == august and assets == {}


def test_superseded_journal_cannot_win_over_its_shared_month(profile):
    from app import monthly_report_active_work as work
    from app.monthly_report_start import rollover_prior_draft

    both = both_sites(profile)
    shared = draft(both, capacity.capacity_block(both, saved(profile)))
    browser = replace(shared, blocks=tuple(capacity_inclusion(b, False) for b in shared.blocks))
    work.save(TOKEN, browser, expected_revision=0, base_snapshot_revision=0)
    library.save_snapshot(shared, expected_revision=0)
    _, _, prior, _ = rollover_prior_draft(both.contract, both.key, OCT, TOKEN)
    assert prior is not None and prior.period == SEP
    assert next(b for b in prior.blocks if b.key == "thermal_capacity").source != "Omit"
