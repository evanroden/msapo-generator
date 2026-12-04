"""Regressions for the 2026-12-02 Codex findings on PR #1241.

Finding 1: a capacity pin saved before #1241 (plain ReportTable, selected-site
rows only) must keep its refresh eligibility after the contract-wide
EmphasizedTable representation lands; an actually edited pin must not.

Finding 2: content the user explicitly maps to a section during Starting
Report review must not be treated as a deliberate omission of that section.

P2 (2026-12-02 21:10 EST review): the native Word renderer must apply the
capacity table's row emphasis, so a native-design report distinguishes its
own sites' rows in the contract-wide comparison.
"""

from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_directory as directory
from app import monthly_report_library as library
from app import monthly_report_section_ui as section_ui
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import (
    Facility,
    ReportDraft,
    ReportPeriod,
    ReportProfile,
    ReportTable,
    ResolvedBlock,
    default_sections,
)
from scripts.qa_reference_report_fixture import CONTRACT, build_reference_report
from tests.test_monthly_report_reference_import_t1 import (
    _output_ready_next_month,
    _save,
    profile as t1_profile,
)


# --- Finding 1: legacy capacity pins ---------------------------------------

CSV = (
    b"Facility,Service,Required capacity,Available capacity,Units\n"
    b"NH,Chilled water,1200,1600,tons\n"
    b"NH,Steam,40000,50000,lb/hr\n"
    b"SH,Chilled water,800,1000,tons\n"
    b"SH,Steam,20000,24000,lb/hr\n"
)


@pytest.fixture
def capacity_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    facilities = (
        Facility("north", "North Hospital", ("NH",)),
        Facility("south", "South Hospital", ("SH",)),
    )
    profile = ReportProfile(
        "Synthetic Capacity Contract", "north", "North Hospital", facilities[:1])
    directory.save_directory(
        profile.contract,
        tuple(directory.DirectorySite(f.key, f.title, f.aliases) for f in facilities),
        expected_revision=0, actor="Synthetic Reviewer", confirmed=True)
    return profile


def _save_capacity(profile, raw, revision):
    inspection = capacity.inspect_capacity(profile, "capacity.csv", raw)
    return capacity.save_capacity(
        profile, inspection.tables, expected_revision=revision,
        actor="Synthetic Reviewer",
        reviewed_fingerprint=capacity.review_fingerprint(inspection.tables))


def _legacy_pin(profile, state):
    """The pre-#1241 capacity_block representation a saved report carries.

    Plain ReportTable with only the report's selected-site rows, rebuilt here
    from the stored state exactly as the old code produced it.
    """
    wanted = capacity.selected_site_keys(profile)
    selected, refs = [], []
    for table in state.tables:
        rows = tuple(row for row, site in zip(table.rows, table.site_keys)
                     if site in wanted)
        if rows:
            reference = (f"capacity:{state.revision}:{table.source_sha256}"
                         f":{table.page}:{table.id}")
            if capacity._table_scope(table.title):
                selected.append(ReportTable(
                    ("Source table", *table.columns),
                    tuple((table.title, *row) for row in rows), reference))
            else:
                selected.append(ReportTable(table.columns, rows, reference))
            refs.append(reference)
    return ResolvedBlock("thermal_capacity", "Library",
                         extra_tables=tuple(selected), references=tuple(refs))


def test_legacy_capacity_pin_keeps_refresh_eligibility(capacity_profile):
    state = _save_capacity(capacity_profile, CSV, 0)
    pin = _legacy_pin(capacity_profile, state)
    _save_capacity(capacity_profile, CSV.replace(b"1200", b"1300"), 1)

    assert capacity.can_refresh_capacity(capacity_profile, pin)


def test_legacy_capacity_pin_renders_refresh_affordance(capacity_profile):
    state = _save_capacity(capacity_profile, CSV, 0)
    pin = _legacy_pin(capacity_profile, state)
    _save_capacity(capacity_profile, CSV.replace(b"1200", b"1300"), 1)

    app = AppTest.from_string(
        '''
import streamlit as st
from app.monthly_report_capacity_ui import render_capacity

def field(key, value):
    st.session_state.setdefault(key, value)
    return key

draft = st.session_state["capacity_draft"]
block = next(block for block in draft.blocks if block.key == "thermal_capacity")
render_capacity(draft, block, "legacy_capacity", field)
''',
        default_timeout=45,
    )
    app.session_state["capacity_draft"] = ReportDraft(
        capacity_profile, ReportPeriod(2026, 9), "Synthetic Editor",
        default_sections(), (pin,))
    app.run()

    assert not app.exception
    assert "Use latest approved capacity in this report" in {
        button.label for button in app.button}


def test_edited_legacy_capacity_pin_still_fails_verification(capacity_profile):
    state = _save_capacity(capacity_profile, CSV, 0)
    pin = _legacy_pin(capacity_profile, state)
    table = pin.extra_tables[0]
    edited = replace(pin, extra_tables=(replace(table, rows=tuple(
        tuple("9999" if cell == "1200" else cell for cell in row)
        for row in table.rows)),))
    truncated = replace(pin, extra_tables=(replace(table, rows=table.rows[:1]),))
    _save_capacity(capacity_profile, CSV.replace(b"1200", b"1300"), 1)

    assert not capacity.can_refresh_capacity(capacity_profile, edited)
    assert not capacity.can_refresh_capacity(capacity_profile, truncated)


# --- Finding 2: explicit mappings vs inferred omissions --------------------


def _unrecognized_water_reference(tmp_path):
    """The T1 reference plus water content under an unrecognized heading."""
    source = build_reference_report(
        tmp_path / "cedar-valley-unrecognized-water.docx")
    document = Document(source)
    anchor = next(paragraph for paragraph in document.paragraphs
                  if paragraph.text == "8 Equipment Performance Issues")
    heading = document.add_heading("7 UTILITY CHEMISTRY REVIEW", 1)
    paragraph = document.add_paragraph(
        "Synthetic water treatment results are within range.")
    anchor._p.addprevious(heading._p)
    heading._p.addnext(paragraph._p)
    document.save(source)
    return source


def _start_unrecognized_water(monkeypatch, tmp_path, source):
    """Start the ordinary Starting Report flow, expecting the destination ask."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))

    def uploaded(path):
        upload = BytesIO(path.read_bytes())
        upload.name = path.name
        upload.size = len(upload.getvalue())
        return upload

    real = section_ui.st.file_uploader

    def picker(label, *args, **kwargs):
        return uploaded(source) if label == "Starting report" else real(
            label, *args, **kwargs)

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
    assert [error.value for error in app.error] == [
        "Choose a section above, or leave this additional content out of the draft."]
    return app


def test_mapped_unrecognized_water_content_is_not_inferred_omitted(
        monkeypatch, tmp_path):
    source = _unrecognized_water_reference(tmp_path)
    app = _start_unrecognized_water(monkeypatch, tmp_path, source)
    destination = next(choice for choice in app.selectbox
                       if choice.label == "Where should this content appear?")
    destination.set_value("water").run()
    assert not app.exception
    assert not app.error

    draft = _save(app)

    water = next(section for section in draft.sections if section.key == "water")
    assert water.included
    assert "water" not in draft.omitted_sections
    # Monthly water content starts fresh: the section is included for
    # fresh entry, but the starting report's monthly text never populates.
    block = next(b for b in draft.blocks if b.key == "water_monthly_update")
    assert "Synthetic water treatment results are within range." not in block.text

    renderable = _output_ready_next_month(draft)
    # The imported September draft carries no issue follow-ups, so resolve
    # the required Equipment Issues block the way the editor asks, with
    # fresh monthly wording instead of the helper's omission.
    renderable = replace(renderable, blocks=tuple(
        replace(block, source="This month",
                text="No synthetic performance issues are open.")
        if block.key == "equipment_issues" else block
        for block in renderable.blocks))
    # The mapped water section starts fresh; the operator's fresh
    # monthly entry is what renders under its heading.
    renderable = replace(renderable, blocks=tuple(
        replace(block, source="This month",
                text="Fresh synthetic water results recorded for this month.")
        if block.key == "water_monthly_update" else block
        for block in renderable.blocks))
    output = assemble_docx(
        renderable, acknowledged_fingerprint=renderable.fingerprint,
        asset_loader=lambda reference: library.read_asset(
            CONTRACT, t1_profile().key, reference))
    document = Document(BytesIO(output))
    text = "\n".join(paragraph.text for paragraph in document.paragraphs)
    # Native headings keep the source's case style; the adopted span's
    # heading carries the chosen section's canonical title.
    assert "water treatment reports" in text.casefold()
    assert "Synthetic water treatment results are within range." not in text
    assert "Fresh synthetic water results recorded for this month." in text


def test_unmapped_unrecognized_content_still_infers_deliberate_omission(
        monkeypatch, tmp_path):
    source = _unrecognized_water_reference(tmp_path)
    app = _start_unrecognized_water(monkeypatch, tmp_path, source)
    action = next(choice for choice in app.radio
                  if choice.label == "What would you like to do?"
                  and "_section_other_" in choice.key)
    action.set_value("Leave this section out").run()
    assert not app.exception
    assert not app.error

    draft = _save(app)

    water = next(section for section in draft.sections if section.key == "water")
    assert not water.included
    assert "water" in draft.omitted_sections
    assert not any("Synthetic water treatment results" in b.text
                   for b in draft.blocks)


# --- P2: native renderer capacity emphasis ---------------------------------
#
# capacity_block emits an EmphasizedTable whose bold_rows distinguish the
# report's own sites in the contract-wide comparison. The ordinary renderer
# consumes bold_rows; the native renderer dropped it, so native-design
# reports showed every site's rows without distinguishing this report's.

MULTI_SITE_CSV = (
    b"Facility,Service,Required capacity,Available capacity,Units\n"
    b"NH,Steam,40000,50000,lb/hr\n"
    b"SH,Chilled water,800,1000,tons\n"
    b"NH,Chilled water,1200,1600,tons\n"
)


def _multi_site_state(profile):
    return _save_capacity(profile, MULTI_SITE_CSV, 0)


def _capacity_draft(profile, block):
    sections = tuple(s for s in default_sections() if s.key == "scorecards")
    return ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Reviewer",
                       sections, (block,))


def _native_capacity_word(report, block, tmp_path, *, bold_prototype=False):
    from app.monthly_report_native_layout import build_native_docx

    assemble_docx(report, acknowledged_fingerprint=report.fingerprint)
    columns = block.extra_tables[0].columns
    document = Document()
    document.add_paragraph(report.profile.facilities[0].title)
    document.add_paragraph("November 2026")
    document.add_heading("4 MONTHLY SCORECARDS", 1)
    document.add_heading("Thermal Services Requirements and Capacity", 2)
    table = document.add_table(rows=2, cols=len(columns))
    prototype = ("Old site",) + ("1",) * (len(columns) - 1)
    for row, values in zip(table.rows, (columns, prototype)):
        for cell, value in zip(row.cells, values):
            cell.text = value
    if bold_prototype:
        for cell in table.rows[1].cells:
            for run in cell.paragraphs[0].runs:
                run.bold = True
    path = tmp_path / "synthetic-capacity-design.docx"
    document.save(path)
    return build_native_docx(report, path, section_key="scorecards")


def _output_bold_rows(block, raw):
    table = block.extra_tables[0]
    document = Document(BytesIO(raw))
    output, = document.tables
    assert tuple(cell.text for cell in output.rows[0].cells) == table.columns
    assert tuple(tuple(cell.text for cell in row.cells)
                 for row in output.rows[1:]) == table.rows
    return tuple(
        all(run.bold for cell in row.cells
            for paragraph in cell.paragraphs for run in paragraph.runs)
        for row in output.rows[1:])


def test_native_capacity_emphasis_bolds_only_own_site_rows(
        capacity_profile, tmp_path):
    block = capacity.capacity_block(
        capacity_profile, _multi_site_state(capacity_profile))
    assert [index for index, _ in block.extra_tables[0].bold_rows] == [0, 2]
    raw = _native_capacity_word(
        _capacity_draft(capacity_profile, block), block, tmp_path)
    assert _output_bold_rows(block, raw) == (True, False, True)


def test_native_capacity_emphasis_bolds_all_rows_for_all_site_report(
        capacity_profile, tmp_path):
    facilities = (capacity_profile.facilities[0],
                  Facility("south", "South Hospital", ("SH",)))
    both = replace(capacity_profile, facilities=facilities,
                   scope_type="multi_site")
    block = capacity.capacity_block(
        both, _multi_site_state(capacity_profile))
    assert [index for index, _ in block.extra_tables[0].bold_rows] == [0, 1, 2]
    raw = _native_capacity_word(_capacity_draft(both, block), block, tmp_path)
    assert _output_bold_rows(block, raw) == (True, True, True)


def test_native_table_without_emphasis_keeps_design_formatting(
        capacity_profile, tmp_path):
    emphasized = capacity.capacity_block(
        capacity_profile, _multi_site_state(capacity_profile))
    table = emphasized.extra_tables[0]
    plain = ResolvedBlock(
        "thermal_capacity", "Library",
        extra_tables=(ReportTable(table.columns, table.rows, table.reference),),
        references=(table.reference,))
    raw = _native_capacity_word(
        _capacity_draft(capacity_profile, plain), plain, tmp_path,
        bold_prototype=True)
    assert _output_bold_rows(plain, raw) == (True, True, True)
    # The same bold design prototype must not flatten a real emphasis:
    # only the report's own rows stay bold.
    raw = _native_capacity_word(
        _capacity_draft(capacity_profile, emphasized), emphasized, tmp_path,
        bold_prototype=True)
    assert _output_bold_rows(emphasized, raw) == (True, False, True)
