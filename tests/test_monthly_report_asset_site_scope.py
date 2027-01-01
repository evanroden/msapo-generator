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
from tests.conftest import requires_libreoffice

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


def test_headerless_continuations_keep_the_parent_site_column(sites):
    head = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
        ("South Campus", "SOUTH-1", "2031"),
    ), "synthetic:first")
    continuation = ReportTable((), (
        ("South Campus", "SOUTH-2", "2032"),
        ("North Campus", "NORTH-1", "2033"),
    ), "synthetic:continuation")
    block = asset_block(extra_tables=(head, continuation))
    original = draft_for([NORTH], block)
    scoped = scope_asset_tables_to_report(original).blocks[0]
    assert scoped.rows == ()
    assert scoped.extra_tables[0].columns == head.columns
    assert scoped.extra_tables[0].rows == ()
    assert scoped.extra_tables[1].rows == (("North Campus", "NORTH-1", "2033"),)
    assert original.blocks[0] == block


def test_headerless_continuation_keeps_the_parent_campus_band(sites):
    head = ReportTable(("Item", "Asset", "End of Useful Life"), (
        ("NORTH CAMPUS", "", ""), ("1", "NORTH-1", "2030"),
        ("SOUTH CAMPUS", "", ""), ("2", "SOUTH-1", "2031"),
    ))
    continuation = ReportTable((), (
        ("3", "SOUTH-2", "2032"), ("NORTH CAMPUS", "", ""), ("4", "NORTH-2", "2033"),
    ))
    scoped = scope_asset_tables_to_report(draft_for([NORTH], asset_block(extra_tables=(head, continuation)))).blocks[0]
    all_rows = [row for table in scoped.extra_tables for row in table.rows]
    assert ("1", "NORTH-1", "2030") in all_rows
    assert ("4", "NORTH-2", "2033") in all_rows
    assert not any("SOUTH" in str(cell) for row in all_rows for cell in row)


def test_duplicate_rows_keep_the_selected_site_fragment(sites):
    duplicate = ("7", "Shared identifier", "2030")
    head = ReportTable(("Item", "Asset", "End of Useful Life"), (
        ("SOUTH CAMPUS", "", ""), duplicate), "synthetic:first")
    continuation = ReportTable((), (("NORTH CAMPUS", "", ""), duplicate), "synthetic:continuation")
    scoped = scope_asset_tables_to_report(draft_for([NORTH], asset_block(extra_tables=(head, continuation)))).blocks[0]
    assert scoped.extra_tables[0].reference == 'synthetic:first' and scoped.extra_tables[0].rows == ()
    assert scoped.extra_tables[1].reference == 'synthetic:continuation'
    assert scoped.extra_tables[1].rows == (("NORTH CAMPUS", "", ""), duplicate)


def test_capital_timing_table_scopes_rows_without_changing_recommendations(sites):
    timing = ReportTable(("Facility", "Asset", "End of Useful Life"), (
        ("North Campus", "NORTH-1", "2031"), ("South Campus", "SOUTH-1", "2032")))
    recommendations = ReportTable(("Facility", "Priority", "Recommendation"), (
        ("North Campus", "1", "Keep this recommendation"),))
    section = SectionSpec("capital", "9", "Priority Capital Renewal List", (
        BlockSpec("capital_renewal", "table"),))
    block = ResolvedBlock("capital_renewal", "Last month", extra_tables=(timing, recommendations))
    draft = replace(draft_for([NORTH], block), sections=(section,))
    scoped = scope_asset_tables_to_report(draft).blocks[0]
    assert scoped.extra_tables[0].rows == (("North Campus", "NORTH-1", "2031"),)
    assert scoped.extra_tables[1] == recommendations
    assert draft.blocks[0] == block


def test_missing_site_in_a_continuation_still_blocks_output(sites):
    from app.monthly_report_checks import preflight
    head = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
        ("North Campus", "NORTH-1", "2031"),))
    continuation = ReportTable((), (("", "Unattributed asset", "2032"),))
    draft = draft_for([NORTH], asset_block(extra_tables=(head, continuation)))
    assert any(check.code == 'asset_site_scope' and check.blocking for check in preflight(draft))


@requires_libreoffice
def test_continuation_site_scope_reaches_preview_word_and_pdf(sites):
    from io import BytesIO
    import pymupdf
    from docx import Document
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx

    head = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
        ("South Campus", "SOUTH-1", "2031"),))
    continuation = ReportTable((), (
        ("South Campus", "SOUTH-2", "2032"),
        ("North Campus", "NORTH-1", "2033")))
    draft = draft_for([NORTH], asset_block(extra_tables=(head, continuation)))
    preview = section_preview_docx(draft, 'capital')
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    for word in (preview, package.docx):
        text = ' '.join(cell.text for table in Document(BytesIO(word)).tables for row in table.rows for cell in row.cells)
        assert text.count('NORTH-1') == 1 and 'SOUTH-1' not in text and 'SOUTH-2' not in text
        assert 'Expected replacement timing' in text
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(page.get_text() for page in pdf)
    assert text.count('NORTH-1') == 1 and 'SOUTH-1' not in text and 'SOUTH-2' not in text


@requires_libreoffice
def test_native_continuation_does_not_render_another_site(sites, tmp_path):
    from io import BytesIO
    import pymupdf
    from docx import Document
    from app.monthly_report_native_layout import build_native_docx
    from app.pdf_converter import convert_to_pdf

    original = Document()
    original.add_heading('North Campus', 0)
    original.add_paragraph('Monthly Report November 2026')
    original.add_heading('9 Priority Capital Renewal List', 1)
    original.add_heading('Asset End of Useful Life Schedule', 2)
    table = original.add_table(rows=2, cols=3)
    for row, values in zip(table.rows, (("Facility", "Asset", "Expected replacement timing"),
                                       ("North Campus", "OLD", "2028"))):
        for cell, value in zip(row.cells, values):
            cell.text = value
    source = tmp_path / 'synthetic-design.docx'
    original.save(source)
    before = source.read_bytes()
    head = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
        ("South Campus", "SOUTH-1", "2031"),))
    continuation = ReportTable((), (
        ("South Campus", "SOUTH-2", "2032"), ("North Campus", "NORTH-1", "2033")))
    draft = draft_for([NORTH], asset_block(extra_tables=(head, continuation)))
    word = build_native_docx(draft, source, section_key='capital')
    text = ' '.join(cell.text for table in Document(BytesIO(word)).tables for row in table.rows for cell in row.cells)
    assert 'NORTH-1' in text and 'SOUTH-1' not in text and 'SOUTH-2' not in text
    output = tmp_path / 'synthetic-scoped.docx'
    output.write_bytes(word)
    with pymupdf.open(convert_to_pdf(output)) as pdf:
        text = ' '.join(page.get_text() for page in pdf)
    assert 'NORTH-1' in text and 'SOUTH-1' not in text and 'SOUTH-2' not in text
    assert source.read_bytes() == before


def test_block_rows_with_facility_column_filter_the_same_way(sites):
    block = asset_block(rows=(("North Campus", "CSV-101", "2027"),
                              ("South Campus", "CSC-202", "2026")))
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert list(scoped.rows) == [("North Campus", "CSV-101", "2027")]


def test_scoping_extra_tables_does_not_replace_primary_rows(sites):
    primary = (("North Campus", "PRIMARY-NORTH", "2030"),
               ("South Campus", "PRIMARY-SOUTH", "2031"))
    extra = ReportTable(("Facility", "Asset", "Expected replacement timing"), (
        ("North Campus", "EXTRA-NORTH", "2032"), ("South Campus", "EXTRA-SOUTH", "2033")))
    block = asset_block(rows=primary, extra_tables=(extra,))
    scoped = scope_asset_tables_to_report(draft_for([NORTH], block)).blocks[0]
    assert scoped.rows == (("North Campus", "PRIMARY-NORTH", "2030"),)
    assert scoped.extra_tables[0].rows == (("North Campus", "EXTRA-NORTH", "2032"),)


def test_scoping_keeps_emphasis_on_the_same_physical_row(sites):
    from io import BytesIO
    from docx import Document
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import EmphasizedTable

    values = (("South Campus", "SOUTH-1", "2031"), ("North Campus", "NORTH-1", "2032"))
    table = EmphasizedTable(("Facility", "Asset", "Expected replacement timing"), values,
                            bold_rows=((1, values[1]),))
    draft = draft_for([NORTH], replace(asset_block(extra_tables=(table,)), source='Last month'))
    word = Document(BytesIO(assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)))
    north = next(row for table in word.tables for row in table.rows
                 if len(row.cells) == 3 and row.cells[1].text == 'NORTH-1')
    assert north.cells[2].text == '2032'
    assert any(run.bold is True for paragraph in north.cells[1].paragraphs for run in paragraph.runs)
    assert draft.blocks[0].extra_tables[0].bold_rows == ((1, values[1]),)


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


def test_equal_site_counts_do_not_authorize_a_different_campus(sites, monkeypatch):
    from app import monthly_report_asset_site_scope as scope
    monkeypatch.setattr(scope, '_known_facilities', lambda profile: (NORTH, SOUTH))
    extra = Facility('extra', 'Extra Campus')
    draft = draft_for([NORTH, extra], asset_block(extra_tables=(CAMPUS_COLUMN,)), scope_type='multi_site')
    scoped = scope_asset_tables_to_report(draft).blocks[0]
    assert not any(row[0] == 'South Campus' for table in scoped.extra_tables for row in table.rows)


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


CAMPUS_AND_BUILDING = ReportTable(("#", "Description", "Campus", "Building", "End of Useful Life"), (
    ("NORTH CAMPUS", "", "", "", ""),
    ("1", "Synthetic pump", "North Campus", "Central Plant", "2031"),
    ("SOUTH CAMPUS", "", "", "", ""),
    ("2", "Synthetic chiller", "South Campus", "Central Plant", "2030"),
))


def test_a_building_column_beside_the_campus_is_not_a_second_site(sites):
    """#1780: a contract asset list with Campus and Building blocked Create."""
    from app.monthly_report_checks import preflight
    draft = draft_for([NORTH], asset_block(extra_tables=(CAMPUS_AND_BUILDING,)))
    assert not any(item.code == "asset_site_scope" for item in preflight(draft))
    rows = table_text(scope_asset_tables_to_report(draft).blocks[0].extra_tables[0])
    assert rows == [("NORTH CAMPUS", "", "", "", ""),
                    ("1", "Synthetic pump", "North Campus", "Central Plant", "2031")]
    unknown = replace(CAMPUS_AND_BUILDING, rows=(*CAMPUS_AND_BUILDING.rows,
                                                 ("MYSTERY CAMPUS", "", "", "", "")))
    assert any(item.code == "asset_site_scope" and item.blocking
               for item in preflight(draft_for([NORTH], asset_block(extra_tables=(unknown,)))))


def test_the_carried_asset_list_beside_training_shows_only_the_report_site(sites):
    """#1780: the list after Training carries; it must not show other campuses."""
    from app.monthly_report_checks import preflight
    training = SectionSpec("training", "11", "Training Summary", (BlockSpec("training_summary", "rich_text"),))
    block = ResolvedBlock("training_summary", "Last month", text="Contract Asset List",
                          extra_tables=(CAMPUS_AND_BUILDING,))
    profile = ReportProfile(CONTRACT, "synthetic-asset-scope", "Synthetic asset scope report", (NORTH,))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer", (training,), (block,))
    assert not any(item.code == "asset_site_scope" for item in preflight(draft))
    rows = table_text(scope_asset_tables_to_report(draft).blocks[0].extra_tables[0])
    assert rows == [("NORTH CAMPUS", "", "", "", ""),
                    ("1", "Synthetic pump", "North Campus", "Central Plant", "2031")]


def test_a_carried_designation_list_grouped_under_campus_bands_is_scoped(sites):
    training = SectionSpec("training", "11", "Training Summary", (BlockSpec("training_summary", "rich_text"),))
    table = ReportTable(("Description", "Designation", "End of Useful Life"), (
        ("NORTH CAMPUS", "", ""), ("Synthetic pump", "P-1", "2031"),
        ("SOUTH CAMPUS", "", ""), ("Synthetic chiller", "CH-1", "2030")))
    block = ResolvedBlock("training_summary", "Last month", text="Contract Asset List", extra_tables=(table,))
    profile = ReportProfile(CONTRACT, "synthetic-asset-scope", "Synthetic asset scope report", (NORTH,))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer", (training,), (block,))
    rows = table_text(scope_asset_tables_to_report(draft).blocks[0].extra_tables[0])
    assert rows == [("NORTH CAMPUS", "", ""), ("Synthetic pump", "P-1", "2031")]


def test_a_category_band_beside_the_campus_column_neither_blocks_nor_leaks(sites):
    from app.monthly_report_checks import preflight
    training = SectionSpec("training", "11", "Training Summary", (BlockSpec("training_summary", "rich_text"),))
    table = ReportTable(("Description", "Campus", "Designation", "End of Useful Life"), (
        ("NEW EQUIPMENT", "", "", ""), ("Synthetic pump", "North Campus", "P-1", "2031"),
        ("EXISTING EQUIPMENT", "", "", ""), ("Synthetic chiller", "South Campus", "CH-1", "2030")))
    block = ResolvedBlock("training_summary", "Last month", text="Contract Asset List", extra_tables=(table,))
    profile = ReportProfile(CONTRACT, "synthetic-asset-scope", "Synthetic asset scope report", (NORTH,))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer", (training,), (block,))
    assert not any(item.code == "asset_site_scope" for item in preflight(draft))
    rows = table_text(scope_asset_tables_to_report(draft).blocks[0].extra_tables[0])
    assert rows == [("NEW EQUIPMENT", "", "", ""), ("Synthetic pump", "North Campus", "P-1", "2031")]


def test_every_carried_asset_schema_beside_training_is_scoped(sites):
    training = SectionSpec("training", "11", "Training Summary", (BlockSpec("training_summary", "rich_text"),))
    block = ResolvedBlock("training_summary", "Last month", text="Contract Asset List",
                          extra_tables=(CAMPUS_COLUMN,))
    profile = ReportProfile(CONTRACT, "synthetic-asset-scope", "Synthetic asset scope report", (NORTH,))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer", (training,), (block,))
    assert not any("South" in row[0] for row in table_text(
        scope_asset_tables_to_report(draft).blocks[0].extra_tables[0]))


def test_a_training_roster_with_designation_and_location_is_not_an_asset_list(sites):
    from app.monthly_report_checks import preflight
    training = SectionSpec("training", "11", "Training Summary", (BlockSpec("training_summary", "rich_text"),))
    roster = ReportTable(("Participant", "Designation", "Location", "Course"),
                         (("Synthetic operator", "Lead", "Conference Room", "Synthetic course"),))
    block = ResolvedBlock("training_summary", "This month", extra_tables=(roster,))
    profile = ReportProfile(CONTRACT, "synthetic-asset-scope", "Synthetic asset scope report", (NORTH,))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic reviewer", (training,), (block,))
    assert not any(item.code == "asset_site_scope" for item in preflight(draft))
