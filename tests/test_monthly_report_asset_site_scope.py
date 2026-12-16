"""#1450: single-site reports scope carried asset tables to their own campus.

A covered-asset (Contract Asset List / New Equipment) table is contract-wide
standing content. A report shows only its selected sites' rows: other
campuses' rows and their section header rows drop out, an explicit item
range in the intro line reflects the kept rows, and rows whose campus cannot
be identified stay. Multi-site reports keep every selected site's rows.
"""
from dataclasses import replace

import pytest

from app import monthly_report_directory as directory
from app import monthly_report_library as library
from app.monthly_report_asset_site_scope import scope_asset_tables_to_report
from app.monthly_report_model import (
    BlockSpec, Facility, ReportDraft, ReportPeriod, ReportProfile,
    ReportTable, ResolvedBlock, SectionSpec,
)

CONTRACT = "Synthetic asset site scope"
NORTH = Facility("north", "North Campus", ("NC",))
SOUTH = Facility("south", "South Campus", ("SC",))
EAST = Facility("east", "East Campus")
SITES = tuple(directory.DirectorySite(f.key, f.title, f.aliases)
              for f in (NORTH, SOUTH, EAST))

SECTION = SectionSpec("capital", "9", "Priority Capital Renewal List", (
    BlockSpec("end_of_life", "table", columns=()),))

BANDED = ReportTable(("Description", "End of Useful Life", "Notes"), (
    ("Contract-wide note row", "x", "n/a"),
    ("NORTH CAMPUS", "", ""),
    ("1", "AHU-1", "2030"),
    ("2", "AHU-2", "2031"),
    ("NEW EQUIPMENT", "", ""),
    ("3", "PUMP-1", "2032"),
    ("SOUTH CAMPUS", "", ""),
    ("4", "CH-1", "2029"),
    ("5", "CH-2", "2030"),
    ("MYSTERY ANNEX", "", ""),
    ("6", "BLDG-1", "2033"),
))
CAMPUS_COLUMN = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
    ("North Campus", "CSV-101", "2027"),
    ("South Campus", "CSC-202", "2026"),
    ("", "Unattributed spare", ""),
))
INTRO = "Contract Asset List — covered equipment. The list shows items 1-6 for this contract."


@pytest.fixture
def sites(monkeypatch):
    state = directory.DirectoryState(CONTRACT, 1, SITES, "Synthetic reviewer",
                                     "2026-11-04T17:00:00Z")
    monkeypatch.setattr(directory, "load_directory",
                        lambda contract, *args, **kwargs: state if contract == CONTRACT else None)
    monkeypatch.setattr(library, "list_profiles", lambda contract: ())
    return state


def draft_for(facilities, block, scope_type="individual"):
    profile = ReportProfile(CONTRACT, "synthetic-asset-scope", "Synthetic asset scope report",
                            tuple(facilities), scope_type=scope_type)
    return ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer",
                       (SECTION,), (block,))


def asset_block(**kwargs):
    return ResolvedBlock("end_of_life", "Library", **kwargs)


def table_text(table):
    return [tuple(row) for row in table.rows]


def test_single_site_keeps_only_its_campus_bands_and_rows(sites):
    block = asset_block(extra_tables=(BANDED,), text=INTRO)
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    rows = table_text(scoped.extra_tables[0])
    assert ("NORTH CAMPUS", "", "") in rows
    assert ("NEW EQUIPMENT", "", "") in rows  # category band inside the kept campus group
    assert ("1", "AHU-1", "2030") in rows and ("3", "PUMP-1", "2032") in rows
    # The other campus's header drops with its rows.
    assert not any("SOUTH" in row[0] or row[0] in ("4", "5") for row in rows)
    # Contract-wide content before the first campus band stays.
    assert ("Contract-wide note row", "x", "n/a") in rows
    # A band after a dropped campus header belongs to that campus's group
    # (the directory knows every contract campus), so it drops with it.
    assert not any("MYSTERY" in row[0] or row[0] == "6" for row in rows)


def test_single_site_filters_a_campus_column_table(sites):
    block = asset_block(extra_tables=(CAMPUS_COLUMN,))
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    rows = table_text(scoped.extra_tables[0])
    assert rows == [("North Campus", "CSV-101", "2027"), ("", "Unattributed spare", "")]


def test_block_rows_with_facility_column_filter_the_same_way(sites):
    block = asset_block(rows=(("North Campus", "CSV-101", "2027"),
                              ("South Campus", "CSC-202", "2026")))
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert list(scoped.rows) == [("North Campus", "CSV-101", "2027")]


def test_multi_site_report_keeps_each_selected_site(sites):
    block = asset_block(extra_tables=(BANDED,))
    draft = draft_for([NORTH, SOUTH], block, scope_type="multi_site")
    scoped = scope_asset_tables_to_report(draft).blocks[0]
    rows = table_text(scoped.extra_tables[0])
    assert ("1", "AHU-1", "2030") in rows and ("5", "CH-2", "2030") in rows
    # The third contract campus is not one of this report's selected sites.
    draft = draft_for([NORTH, EAST], block, scope_type="multi_site")
    scoped = scope_asset_tables_to_report(draft).blocks[0]
    rows = table_text(scoped.extra_tables[0])
    assert not any("SOUTH" in row[0] or row[0] in ("4", "5") for row in rows)


def test_contiguous_item_range_in_intro_follows_the_kept_rows(sites):
    table = ReportTable(("Item", "Description", "End of Useful Life"), (
        ("NORTH CAMPUS", "", ""),
        ("1", "AHU-1", "2030"),
        ("2", "AHU-2", "2031"),
        ("SOUTH CAMPUS", "", ""),
        ("3", "CH-1", "2029"),
        ("4", "CH-2", "2030"),
    ))
    text = "Contract Asset List. The schedule below covers items 1-4 for the contract."
    block = asset_block(extra_tables=(table,), text=text)
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert "items 1-2" in scoped.text
    assert "items 1-4" not in scoped.text


def test_gapped_or_prose_intro_is_left_untouched(sites):
    table = ReportTable(("Item", "Description", "End of Useful Life"), (
        ("NORTH CAMPUS", "", ""),
        ("2", "AHU-2", "2031"),
        ("SOUTH CAMPUS", "", ""),
        ("4", "CH-1", "2029"),
    ))
    block = asset_block(extra_tables=(table,), text="The schedule below covers items 1-4.")
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert "item 2" in scoped.text  # one kept row reads as a single item, never "items 2-2"
    assert "items 1-4" not in scoped.text
    gapped = ReportTable(("Item", "Description", "End of Useful Life"), (
        ("NORTH CAMPUS", "", ""),
        ("1", "AHU-1", "2030"),
        ("3", "AHU-3", "2031"),
        ("SOUTH CAMPUS", "", ""),
        ("4", "CH-1", "2029"),
    ))
    block = asset_block(extra_tables=(gapped,), text="The schedule below covers items 1-4.")
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert scoped.text == block.text


def test_table_with_no_rows_left_for_this_site_drops_out(sites):
    table = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
        ("South Campus", "CSC-202", "2026"),
    ))
    block = asset_block(extra_tables=(table,), references=("docx:abc:1",))
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert scoped.extra_tables == ()
    assert scoped.references == block.references  # reviewed provenance is not rewritten


def test_other_blocks_and_unscoped_reports_are_untouched(sites):
    block = asset_block(extra_tables=(BANDED,))
    other = ResolvedBlock("training_summary", "This month", extra_tables=(BANDED,))
    draft = draft_for([NORTH], block)
    draft = replace(draft, blocks=(block, other))
    scoped = scope_asset_tables_to_report(draft)
    assert scoped.blocks[1] is other
    # When the contract knows no campus beyond the report's own, nothing changes.
    lonely = ReportProfile("Synthetic single-campus contract", "lonely", "Lonely report",
                           (Facility("only", "Only Campus"),))
    draft = ReportDraft(lonely, ReportPeriod(2026, 11), "Synthetic reviewer", (SECTION,), (block,))
    assert scope_asset_tables_to_report(draft) is draft


def test_rendered_single_site_report_shows_only_its_campus(sites):
    from io import BytesIO
    from docx import Document
    from app.monthly_report_docx import assemble_docx
    block = asset_block(text=INTRO, extra_tables=(replace(BANDED, rows=BANDED.rows[:-2]),))
    draft = draft_for([NORTH], block)
    output = Document(BytesIO(assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)))
    text = "\n".join(cell.text for table in output.tables for row in table.rows for cell in row.cells)
    assert "AHU-1" in text and "PUMP-1" in text
    assert "CH-1" not in text and "SOUTH CAMPUS" not in text


def test_scoped_render_raises_no_warnings(sites):
    from app.monthly_report_checks import preflight
    block = asset_block(text=INTRO, extra_tables=(replace(BANDED, rows=BANDED.rows[:-2]),))
    draft = draft_for([NORTH], block)
    assert not preflight(draft)


@pytest.mark.parametrize('table', [
    CAMPUS_COLUMN,  # A populated row has no facility.
    BANDED,  # An unknown campus-like band follows another campus.
    ReportTable(('Facility', 'Asset'), (('Unknown Hospital', 'Synthetic asset'),)),
])
def test_ambiguous_asset_campus_blocks_both_output_paths_without_changing_source(sites, table):
    from app.monthly_report_checks import preflight
    from app.monthly_report_docx import assemble_docx, generate_report
    block = asset_block(extra_tables=(table,))
    draft = draft_for([NORTH], block)
    before = draft.fingerprint
    assert any(item.code == 'asset_site_scope' and item.blocking for item in preflight(draft))
    for generate in (assemble_docx, generate_report):
        with pytest.raises(ValueError, match='unrecognized or missing site'):
            generate(draft, acknowledged_fingerprint=before)
    assert draft.fingerprint == before and draft.blocks[0].extra_tables == (table,)


def test_asset_scope_review_is_limited_to_included_content(sites):
    from app.monthly_report_checks import preflight
    block = asset_block(extra_tables=(CAMPUS_COLUMN,))
    draft = draft_for([NORTH], block)
    for ignored in (replace(draft, sections=(replace(SECTION, included=False),)),
                    replace(draft, blocks=(replace(block, source='Omit'),))):
        assert not any(item.code == 'asset_site_scope' for item in preflight(ignored))
    corrected = replace(CAMPUS_COLUMN, rows=(CAMPUS_COLUMN.rows[0],
        CAMPUS_COLUMN.rows[1], ('North Campus', 'Unattributed spare', '')))
    approved = replace(draft, blocks=(replace(block, extra_tables=(corrected,)),))
    assert not any(item.code == 'asset_site_scope' for item in preflight(approved))
