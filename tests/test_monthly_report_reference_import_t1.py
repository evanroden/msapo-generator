"""T1: the ordinary Starting Report route recognizes an invented full reference."""

from collections import Counter
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app import monthly_report_capacity as capacity
from app import monthly_report_section_ui as section_ui
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_capital_master import (
    load_capital_master,
    save_capital_master,
    select_capital,
)
from app.monthly_report_capital_ui import persist_reference_capital
from app.monthly_report_docx import assemble_docx
from app.monthly_report_import import ImportMapping, imported_draft, inspect_docx, map_items
from app.monthly_report_model import (
    EmphasizedTable,
    Facility,
    ReportDraft,
    ReportPeriod,
    ReportProfile,
    ResolvedBlock,
    default_sections,
)
from app.monthly_report_setup import new_month_draft
from app.monthly_report_site_catalog import site_options
from scripts.qa_reference_report_fixture import (
    CONTRACT,
    NORTH,
    SOUTH,
    build_reference_report,
)


PERIOD = ReportPeriod(2026, 9)


def profile():
    return ReportProfile(
        CONTRACT,
        "cedar-valley-monthly-report",
        "Cedar Valley Monthly Report",
        (Facility("cedar-north", NORTH), Facility("cedar-south", SOUTH)),
        scope_type="multi_site",
    )


def _uploaded(path):
    upload = BytesIO(path.read_bytes())
    upload.name = path.name
    upload.size = len(upload.getvalue())
    return upload


def _start_reference(monkeypatch, tmp_path, source):
    """Use the same ordinary Starting Report picker a first-time user sees."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    selected = profile()
    real = section_ui.st.file_uploader

    def picker(label, *args, **kwargs):
        return _uploaded(source) if label == "Starting report" else real(label, *args, **kwargs)

    monkeypatch.setattr(section_ui.st, "file_uploader", picker)
    app = AppTest.from_string(
        '''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_ui import _field
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH

profile = ReportProfile(
    CONTRACT, "cedar-valley-monthly-report", "Cedar Valley Monthly Report",
    (Facility("cedar-north", NORTH), Facility("cedar-south", SOUTH)),
    scope_type="multi_site",
)
render_section_setup(profile.contract, ReportPeriod(2026, 9), "Synthetic Operator", _field,
                     identity=profile)
''',
        default_timeout=45,
    ).run()
    assert not app.exception
    assert not app.error
    return app


def _save(app):
    next(button for button in app.button
         if button.label == "Continue to this month’s updates").click().run()
    assert not app.exception
    assert not app.error
    return library.load_imported_draft(profile().contract, profile().key)


def _approve_reference_capacity_through_normal_uploader(monkeypatch, source):
    """Exercise the ordinary capacity picker before the Starting Report path."""
    from app import monthly_report_capacity_ui as capacity_ui

    original_picker = capacity_ui.st.file_uploader
    native_inspection = capacity_ui.capacity.inspect_capacity

    def picker(label, *args, **kwargs):
        if label == "Thermal capacity file":
            return _uploaded(source)
        return original_picker(label, *args, **kwargs)

    def inspected_without_unrelated_picture_pages(*args, **kwargs):
        # The fixture's non-capacity diagrams are genuine, but are irrelevant
        # to the native capacity tables already parsed from this same DOCX.
        # Keep the ordinary uploader/approval flow entirely local rather than
        # invoking the external document reader in a test.
        return replace(native_inspection(*args, **kwargs), pending_pages=())

    monkeypatch.setattr(capacity_ui.st, "file_uploader", picker)
    monkeypatch.setattr(capacity_ui.capacity, "inspect_capacity", inspected_without_unrelated_picture_pages)
    app = AppTest.from_string(
        '''
import streamlit as st
from app.monthly_report_capacity_ui import render_capacity

def field(key, value):
    st.session_state.setdefault(key, value)
    return key

draft = st.session_state["capacity_draft"]
block = next(block for block in draft.blocks if block.key == "thermal_capacity")
draft, block = render_capacity(draft, block, "reference_capacity", field)
st.session_state["capacity_draft"] = draft
st.session_state["capacity_block"] = block
''',
        default_timeout=45,
    )
    app.session_state["capacity_draft"] = ReportDraft(
        profile(), PERIOD, "Synthetic Operator", default_sections(),
        (ResolvedBlock("thermal_capacity", "Library"),),
    )
    app.run()
    assert not app.exception
    assert not app.error
    state = capacity.load_capacity(CONTRACT)
    assert state is not None and state.revision == 1
    return state


def _block(draft, key):
    return next(block for block in draft.blocks if block.key == key)


def _capital_native_draft(source):
    """Map only the fixture's native Section 9 table for master reconciliation."""
    inspection = inspect_docx(source)
    table = next(item for item in inspection.items
                 if item.kind == "table" and item.section == "capital")
    mapped = map_items(
        source, inspection, (ImportMapping(table.id, "capital_renewal"),))
    return (imported_draft(profile(), PERIOD, "Synthetic Operator", mapped),
            inspection.sha256)


def _insert_capital_introductory_note(document):
    next(paragraph for paragraph in document.paragraphs
         if paragraph.text == "10 Pending & Declined Proposals").insert_paragraph_before(
             "Synthetic Capital Renewal introductory note.")


def _insert_second_capital_table(document):
    proposals = next(paragraph for paragraph in document.paragraphs
                     if paragraph.text == "10 Pending & Declined Proposals")
    table = document.add_table(rows=2, cols=6)
    for row, values in zip(table.rows, (
        ("Facility", "Priority", "Recommendation", "Asset", "Status", "Source note"),
        (NORTH, "Low", "Inspect synthetic condensate loop", "CSV-303", "Planned",
         "Separate invented table"),
    )):
        for cell, value in zip(row.cells, values):
            cell.text = value
    proposals._p.addprevious(table._tbl)


def _output_ready_next_month(draft):
    """Give only the test copy fresh monthly prose and explicit image reviews.

    The imported starting report deliberately contains historical Activity and
    Training wording.  The normal editor asks the operator to replace that
    wording; this small test-only copy models those ordinary edits so the
    generated Word proof exercises the carried standing material, not a
    historical-content warning bypass.  It also makes the required explicit
    asset reviews; the saved draft remains pending review exactly as imported.
    """
    omitted_blocks = {
        "utility_analysis", "mbcx_status", "equipment_issues", "service_calls",
        "proposals",
    }
    blocks = []
    for block in draft.blocks:
        if block.key == "activity_summary":
            block = replace(
                block, source="This month",
                text="October 2026 synthetic inspection follow-up is complete.",
                references=(),
            )
        elif block.key == "training_summary":
            block = replace(
                block, source="This month", text="October 2026 synthetic training recap.",
                references=(),
            )
        elif block.key in omitted_blocks:
            block = replace(
                block, source="Omit", text="", rows=(), extra_tables=(),
                asset_hashes=(), asset_captions=(), references=(),
                client_asset_reviews=(), asset_provenance=(), asset_instances=(),
            )
        if block.asset_hashes:
            block = approve_all_assets(block)
        blocks.append(block)
    # Monthly work starts fresh at import, so its blocks may be absent
    # entirely; model the operator's fresh monthly entries directly.
    present = {block.key for block in blocks}
    if "activity_summary" not in present:
        blocks.append(ResolvedBlock(
            "activity_summary", "This month",
            text="October 2026 synthetic inspection follow-up is complete."))
    if "training_summary" not in present:
        blocks.append(ResolvedBlock(
            "training_summary", "This month",
            text="October 2026 synthetic training recap."))
    for key in omitted_blocks:
        if key not in present:
            blocks.append(ResolvedBlock(key, "Omit"))
    # Equipment issues is a required block in the default design; model
    # the operator's fresh October entry instead of an omission.
    from app.monthly_report_model import ReportTable
    blocks = [replace(block, source="This month",
                       text="October 2026 synthetic bearing review is complete.",
                       extra_tables=(ReportTable(
                           ("Equipment", "Issue"),
                           (("Synthetic pump", "Bearing vibration reviewed"),)),))
              if block.key == "equipment_issues" else block for block in blocks]
    return replace(
        draft,
        blocks=tuple(blocks),
        sections=tuple(replace(section, included=False)
                       if section.key == "proposals" else section
                       for section in draft.sections),
        omitted_sections=tuple(dict.fromkeys((*draft.omitted_sections, "proposals"))),
    )


def test_ordinary_reference_import_preserves_its_deliberate_section_omission(monkeypatch, tmp_path):
    """A report-scoped omitted section must not become a contract-wide default."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    draft = _save(_start_reference(monkeypatch, tmp_path, source))

    # The fixture intentionally omits Section 7, Water Treatment Reports.
    # This is report-scoped: a later report may deliberately include Water.
    water = next(section for section in draft.sections if section.key == "water")
    assert water.included is False
    assert "water" in draft.omitted_sections
    assert "water" not in draft.profile.excluded_sections


def test_reference_capacity_shows_every_contract_site_and_emphasizes_report_sites(monkeypatch, tmp_path):
    """Capacity is contract-wide, while the current report's rows stay distinct."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    shared_profile = profile()
    inspected = capacity.inspect_capacity(shared_profile, source.name, source.read_bytes())
    assert len(inspected.tables) == 2
    state = capacity.save_capacity(
        shared_profile,
        inspected.tables,
        expected_revision=0,
        actor="Synthetic Operator",
        reviewed_fingerprint=capacity.review_fingerprint(inspected.tables),
    )
    north = ReportProfile(
        CONTRACT, "cedar-north-report", NORTH,
        (Facility("cedar-north", NORTH),),
    )
    block = capacity.capacity_block(north, state)

    assert block is not None
    assert all(len(table.rows) == 2 for table in block.extra_tables)
    assert all({row[table.columns.index("Facility")] for row in table.rows} == {NORTH, SOUTH}
               for table in block.extra_tables)
    assert all(isinstance(table, EmphasizedTable) for table in block.extra_tables)
    assert all(table.bold_rows == ((0, table.rows[0]),) for table in block.extra_tables)


def test_reference_capacity_does_not_treat_capital_renewal_as_thermal_data(monkeypatch, tmp_path):
    """A Steam word in a capital recommendation is not thermal-capacity evidence."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")

    tables = capacity.inspect_capacity(profile(), source.name, source.read_bytes()).tables

    assert len(tables) == 2
    assert all("priority" not in {column.casefold() for column in table.columns}
               for table in tables)


def test_ordinary_reference_import_persists_capital_for_each_selected_site(monkeypatch, tmp_path):
    """Accepted native Section 9 rows become the contract master without a second approval."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    _save(_start_reference(monkeypatch, tmp_path, source))

    master = load_capital_master(CONTRACT)
    assert master.revision == 1
    assert {item.site_keys for item in master.items} == {
        ("cedar-north",),
        ("cedar-south",),
    }
    north = ReportProfile(CONTRACT, "cedar-north-next", NORTH,
                          (Facility("cedar-north", NORTH),))
    assert [occurrence.item.recommendation for occurrence in
            select_capital(north, master, ReportPeriod(2026, 10)).occurrences] == [
                "Renew synthetic steam valve",
            ]


def test_older_reference_preserves_approved_capital_lifecycle_fields(monkeypatch, tmp_path):
    """A historical source cannot erase status, recorded month, or target date."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    older = build_reference_report(tmp_path / "cedar-valley-september.docx")
    newer = tmp_path / "cedar-valley-october.docx"
    document = Document(older)
    document.add_paragraph("Synthetic later-report archive marker.")
    document.save(newer)

    current_draft, current_sha = _capital_native_draft(newer)
    first = persist_reference_capital(
        current_draft, source_sha=current_sha, expected_revision=0)
    approved = save_capital_master(
        profile(),
        tuple(replace(
            item, status="In progress", status_period="2026-10", target_date="2027-04-30",
        ) if item.recommendation == "Renew synthetic steam valve" else item
              for item in first.items),
        expected_revision=first.revision,
        actor="Synthetic Operator",
        confirmed=True,
    )

    historical_draft, historical_sha = _capital_native_draft(older)
    saved = persist_reference_capital(
        historical_draft, source_sha=historical_sha,
        expected_revision=approved.revision)

    renewed = next(item for item in saved.items
                   if item.recommendation == "Renew synthetic steam valve")
    assert saved == approved
    assert (renewed.status, renewed.status_period, renewed.target_date) == (
        "In progress", "2026-10", "2027-04-30")


def test_reference_capital_table_with_introductory_prose_persists_defaults(monkeypatch, tmp_path):
    """One verified native table remains promotable when its section has a note."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    document = Document(source)
    _insert_capital_introductory_note(document)
    document.save(source)

    imported = _save(_start_reference(monkeypatch, tmp_path, source))

    capital = _block(imported, "capital_renewal")
    assert capital.text == "Synthetic Capital Renewal introductory note."
    assert len(capital.extra_tables) == 1
    assert len(capital.references) == 2
    master = load_capital_master(CONTRACT)
    assert master.revision == 1
    assert {item.recommendation for item in master.items} == {
        "Renew synthetic steam valve", "Plan synthetic chiller controls renewal",
    }


def test_ambiguous_reference_capital_tables_show_default_save_notice(monkeypatch, tmp_path):
    """An automatic import names the skipped defaults rather than failing silently."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    document = Document(source)
    _insert_capital_introductory_note(document)
    _insert_second_capital_table(document)
    document.save(source)

    app = _start_reference(monkeypatch, tmp_path, source)
    _save(app)

    assert load_capital_master(CONTRACT).revision == 0
    assert any("Capital Renewal defaults were not changed" in warning.value
               for warning in app.warning)


def test_ordinary_reference_import_persists_site_keyed_capacity(monkeypatch, tmp_path):
    """Accepted capacity tables seed the contract store without reparsing the full DOCX."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    _save(_start_reference(monkeypatch, tmp_path, source))

    state = capacity.load_capacity(CONTRACT)
    assert state is not None and state.revision == 1
    assert {site for table in state.tables for site in table.site_keys} == {
        "cedar-north", "cedar-south",
    }
    south = ReportProfile(CONTRACT, "cedar-south-next", SOUTH,
                          (Facility("cedar-south", SOUTH),))
    next_block = capacity.capacity_block(south, state)
    assert next_block is not None
    assert all({row[table.columns.index("Facility")] for row in table.rows} == {NORTH, SOUTH}
               for table in next_block.extra_tables)
    assert all(table.bold_rows == ((1, table.rows[1]),) for table in next_block.extra_tables)


def test_reference_capacity_first_fill_never_replaces_a_saved_measurement(monkeypatch, tmp_path):
    """The automatic import seeds gaps only and still observes its CAS boundary."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    state = capacity.load_capacity(CONTRACT)
    assert state is not None

    original_block = _block(imported, "thermal_capacity")
    changed_table = replace(
        original_block.extra_tables[0],
        rows=((NORTH, "Steam", "999", "150", "klb/hr"),
              *original_block.extra_tables[0].rows[1:]),
    )
    changed = replace(
        imported,
        blocks=tuple(replace(block, extra_tables=(changed_table, *block.extra_tables[1:]))
                     if block.key == "thermal_capacity" else block
                     for block in imported.blocks),
    )
    original = library.imported_original(CONTRACT, profile().key)
    assert capacity.persist_reference_capacity(
        changed, source_path=original, source_sha=imported.profile.imported_from,
        source_filename=source.name, expected_revision=state.revision,
    ) == state
    assert capacity.load_capacity(CONTRACT) == state
    with pytest.raises(library.RevisionConflict):
        capacity.persist_reference_capacity(
            imported, source_path=original, source_sha=imported.profile.imported_from,
            source_filename=source.name, expected_revision=state.revision - 1,
        )
    assert capacity.load_capacity(CONTRACT) == state


def test_normal_capacity_approval_then_starting_report_keeps_one_contract_version(
        monkeypatch, tmp_path):
    """The same verified DOCX must not create a second standing measurement set."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    approved = _approve_reference_capacity_through_normal_uploader(monkeypatch, source)

    imported = _save(_start_reference(monkeypatch, tmp_path, source))

    current = capacity.load_capacity(CONTRACT)
    assert current == approved
    original = library.imported_original(CONTRACT, profile().key)
    assert capacity.persist_reference_capacity(
        imported, source_path=original, source_sha=imported.profile.imported_from,
        source_filename=source.name, expected_revision=current.revision,
    ) == approved
    assert capacity.load_capacity(CONTRACT) == approved
    comparison = capacity.capacity_block(profile(), current)
    assert comparison is not None
    observed = Counter(
        (row[table.columns.index("Facility")], row[table.columns.index("Service")])
        for table in comparison.extra_tables for row in table.rows
    )
    assert observed == Counter({
        (NORTH, "Steam"): 1,
        (SOUTH, "Steam"): 1,
        (NORTH, "Chilled water"): 1,
        (SOUTH, "Chilled water"): 1,
    })


def test_scorecard_utility_table_never_becomes_reusable_thermal_capacity(monkeypatch, tmp_path):
    """A native electricity table remains report content, never contract capacity."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    document = Document(source)
    utility = document.add_table(rows=3, cols=3)
    for row, values in zip(utility.rows, (
        ("Facility", "Month", "Electricity consumption (kWh)"),
        (NORTH, "September 2026", "12000"),
        (SOUTH, "September 2026", "9500"),
    )):
        for cell, value in zip(row.cells, values):
            cell.text = value
    next(paragraph for paragraph in document.paragraphs
         if paragraph.text == "4 MBCx Reports")._p.addprevious(utility._tbl)
    document.save(source)

    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    imported_capacity = _block(imported, "thermal_capacity")
    assert any("Electricity consumption (kWh)" in table.columns
               for table in imported_capacity.extra_tables)

    state = capacity.load_capacity(CONTRACT)
    assert state is not None
    assert not any("Electricity consumption (kWh)" in table.columns for table in state.tables)
    original = library.imported_original(CONTRACT, profile().key)
    assert capacity.persist_reference_capacity(
        imported, source_path=original, source_sha=imported.profile.imported_from,
        source_filename=source.name, expected_revision=state.revision,
    ) == state
    assert capacity.load_capacity(CONTRACT) == state
    later = capacity.capacity_block(
        ReportProfile(CONTRACT, "cedar-north-next", NORTH,
                      (Facility("cedar-north", NORTH),)),
        state,
    )
    assert later is not None
    assert not any("Electricity consumption (kWh)" in table.columns
                   for table in later.extra_tables)


def test_reference_report_standing_items_survive_reopen_rollover_and_word_output(monkeypatch, tmp_path):
    """The ordinary import retains identified items through same-profile rollover."""
    source = build_reference_report(tmp_path / "cedar-valley-reference.docx")
    # This invented fixture is a file only.  It never registers sites in the
    # served catalog or ordinary pickers.
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    assert site_options(CONTRACT) == ()

    imported = _save(_start_reference(monkeypatch, tmp_path, source))
    reopened = library.load_imported_draft(CONTRACT, profile().key)
    assert reopened == imported

    # The visual material remains in its report blocks with direct DOCX
    # provenance. This does not assert contract-wide visual defaults.
    # Contact and roster are Type 3 native report tables, not guessed text or
    # a new contract directory.
    expected_pictures = (
        "cover_photo", "org_chart", "business_hours_workflow", "after_hours_workflow",
    )
    for key in expected_pictures:
        block = _block(imported, key)
        assert len(block.asset_hashes) == 1
        assert len(block.asset_captions) == 1
        assert block.references and all(reference.startswith("docx:") for reference in block.references)
    assert len({_block(imported, key).asset_hashes[0] for key in expected_pictures}) == 4

    contacts = _block(imported, "contact_matrix")
    assert len(contacts.extra_tables) == 1
    assert contacts.extra_tables[0].columns == ("Facility", "Role", "Name", "Phone", "Email")
    assert contacts.extra_tables[0].rows == (
        (NORTH, "Site director", "Alex Rowan", "555-0101", "alex.rowan@example.test"),
        (SOUTH, "Plant lead", "Jordan Vale", "555-0102", "jordan.vale@example.test"),
    )
    roster = _block(imported, "subcontractor_matrix")
    assert len(roster.extra_tables) == 1
    assert roster.extra_tables[0].columns[-1] == "Active ENFRA MSA (checkbox)"
    assert roster.extra_tables[0].rows[0][-1] == "[x]"
    assert roster.extra_tables[0].rows[1][-1] == "[ ]"

    capacity_block = _block(imported, "thermal_capacity")
    assert len(capacity_block.extra_tables) == 2
    assert {row[0] for table in capacity_block.extra_tables for row in table.rows} == {NORTH, SOUTH}
    assert {table.rows[0][1] for table in capacity_block.extra_tables} == {"Steam", "Chilled water"}
    contract_capacity = capacity.load_capacity(CONTRACT)
    assert contract_capacity is not None and contract_capacity.revision == 1
    assert {site for table in contract_capacity.tables for site in table.site_keys} == {
        "cedar-north", "cedar-south",
    }
    assert {table.source_filename for table in contract_capacity.tables} == {source.name}
    capital_block = _block(imported, "capital_renewal")
    assert len(capital_block.extra_tables) == 1
    assert capital_block.extra_tables[0].rows[0][2] == "Renew synthetic steam valve"
    contract_capital = load_capital_master(CONTRACT)
    assert contract_capital.revision == 1
    assert {item.recommendation for item in contract_capital.items} == {
        "Renew synthetic steam valve", "Plan synthetic chiller controls renewal",
    }
    assert not any(item.status for item in contract_capital.items)
    assert {
        dict(item.extra_fields)["Source status (historical, not current completion)"]
        for item in contract_capital.items
    } == {"Planned", "Tracked"}
    water = next(section for section in imported.sections if section.key == "water")
    assert not water.included and "water" in imported.omitted_sections
    assert imported.profile.excluded_sections == ()

    # Same-profile rollover retains these report blocks and tables; its
    # independent snapshot survives a reopen before rendering.
    october = new_month_draft(reopened, ReportPeriod(2026, 10))
    for key in (*expected_pictures, "contact_matrix", "subcontractor_matrix",
                "thermal_capacity", "capital_renewal"):
        before, after = _block(imported, key), _block(october, key)
        assert after.asset_hashes == before.asset_hashes
        assert after.extra_tables == before.extra_tables
        assert after.rows == before.rows
    assert not next(section for section in october.sections if section.key == "water").included
    saved = library.save_snapshot(october, expected_revision=0)
    assert library.load_snapshot(CONTRACT, profile().key, october.period) == saved

    renderable = _output_ready_next_month(saved.draft)
    output = assemble_docx(
        renderable, acknowledged_fingerprint=renderable.fingerprint,
        asset_loader=lambda reference: library.read_asset(CONTRACT, profile().key, reference),
    )
    document = Document(BytesIO(output))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    cells = "\n".join(cell.text for table in document.tables
                      for row in table.rows for cell in row.cells)
    assert "Water Treatment Reports" not in text
    for value in ("Alex Rowan", "Northwind Mechanical", "Renew synthetic steam valve", NORTH, SOUTH):
        assert value in text or value in cells

    expected_hashes = Counter(
        reference.rsplit(".", 1)[0]
        for key in expected_pictures
        for reference in _block(renderable, key).asset_hashes
    )
    emitted_hashes = Counter(
        sha256(relationship.target_part.blob).hexdigest()
        for relationship in document.part.rels.values()
        if relationship.reltype.endswith("/image")
    )
    # Native-layout output deliberately retains the original cover PNG rather
    # than its normalized editable JPEG.  The other three inputs are emitted
    # from their content-addressed report assets.  Together this proves each
    # distinct fixture picture occurs exactly once in the next-month DOCX.
    non_cover_hashes = expected_hashes - Counter({
        _block(renderable, "cover_photo").asset_hashes[0].rsplit(".", 1)[0]: 1,
    })
    assert emitted_hashes & non_cover_hashes == non_cover_hashes
    cover_hashes = emitted_hashes - non_cover_hashes
    with ZipFile(source) as archive:
        source_media_hashes = {
            sha256(archive.read(name)).hexdigest()
            for name in archive.namelist() if name.startswith("word/media/")
        }
    assert len(cover_hashes) == 1 and sum(cover_hashes.values()) == 1
    assert set(cover_hashes) <= source_media_hashes
    assert len(emitted_hashes) == len(expected_pictures)
    assert all(count == 1 for count in emitted_hashes.values())
