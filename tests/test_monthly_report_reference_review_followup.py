"""Synthetic regressions for the current Starting Report review findings."""

from dataclasses import replace
from io import BytesIO

from docx import Document
from openpyxl import Workbook
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_capacity_ui as capacity_ui
from app import monthly_report_library as library
from app import monthly_report_section_ui as section_ui
from app.monthly_report_docx import assemble_docx
from app.monthly_report_designs import BUILTIN_PREFIX
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportTable, ResolvedBlock
from scripts.qa_reference_report_fixture import build_reference_report
from test_monthly_report_capacity import CSV, draft, profile as capacity_profile, saved
from test_monthly_report_capacity_ui import APP
from test_monthly_report_reference_import_t1 import _output_ready_next_month, _save


@pytest.fixture
def capacity_site(tmp_path, monkeypatch):
    return capacity_profile.__wrapped__(tmp_path, monkeypatch)


def test_old_selected_site_capacity_pin_can_refresh_without_losing_manual_edits(
        capacity_site, monkeypatch):
    """A saved pre-comparison pin remains verifiable after a shared correction."""
    state = saved(capacity_site)
    source = state.tables[0]
    reference = f"capacity:{state.revision}:{source.source_sha256}:{source.page}:{source.id}"
    old_rows = tuple(row for row, site in zip(source.rows, source.site_keys) if site == "north")
    legacy = ResolvedBlock("thermal_capacity", "Library",
                           extra_tables=(ReportTable(source.columns, old_rows, reference),),
                           references=(reference,))
    original = draft(capacity_site, legacy)
    snapshot = library.save_snapshot(original, expected_revision=0, entered_editor="Synthetic Editor")
    latest = saved(capacity_site, CSV.replace(b"1200", b"1300"), revision=1)
    reopened = library.load_snapshot(capacity_site.contract, capacity_site.key, original.period)
    assert reopened == snapshot
    old = reopened.draft.blocks[0]
    assert capacity.can_refresh_capacity(capacity_site, old)
    assert not capacity.can_refresh_capacity(capacity_site, replace(old, text="Synthetic manual note"))
    edited_table = replace(old.extra_tables[0], rows=(("NH", "Steam", "7", "8", "lb/hr"),))
    assert not capacity.can_refresh_capacity(capacity_site, replace(old, extra_tables=(edited_table,)))
    other_site = replace(capacity_site, facilities=(replace(capacity_site.facilities[0],
                                                            key="south", title="South Hospital"),))
    assert not capacity.can_refresh_capacity(other_site, old)

    monkeypatch.setattr(capacity_ui.st, "file_uploader", lambda *args, **kwargs: None)
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = reopened.draft
    app.run()
    assert not app.exception
    next(button for button in app.button if button.label == "Use latest approved capacity in this report").click().run()
    assert not app.exception
    assert app.session_state["test_block"] == capacity.capacity_block(capacity_site, latest)
    assert library.load_snapshot(capacity_site.contract, capacity_site.key, original.period) == snapshot


def test_a_missing_capacity_history_cannot_be_replaced_by_the_current_revision(capacity_site, monkeypatch):
    state = saved(capacity_site)
    block = capacity.capacity_block(capacity_site, state)
    monkeypatch.setattr(capacity, "load_capacity",
                        lambda _contract, revision=None: state if revision is None else None)
    assert not capacity.can_refresh_capacity(capacity_site, block)


def test_legacy_named_capacity_tables_keep_their_original_scope_and_titles(capacity_site):
    workbook = Workbook()
    workbook.remove(workbook.active)
    for title, unit in (("Steam", "lb/hr"), ("Chilled water", "tons")):
        sheet = workbook.create_sheet(title)
        sheet.append(("Facility", "Required", "Available", "Units"))
        sheet.append(("NH", "100", "120", unit))
        sheet.append(("SH", "80", "90", unit))
    output = BytesIO()
    workbook.save(output)
    state = saved(capacity_site, output.getvalue(), filename="synthetic-capacity.xlsx")
    tables, refs = [], []
    for source in state.tables:
        ref = f"capacity:{state.revision}:{source.source_sha256}:{source.page}:{source.id}"
        rows = tuple((source.title, *row) for row, site in zip(source.rows, source.site_keys)
                     if site == "north")
        tables.append(ReportTable(("Source table", *source.columns), rows, ref))
        refs.append(ref)
    block = ResolvedBlock("thermal_capacity", "Library", extra_tables=tuple(tables), references=tuple(refs))
    assert capacity.can_refresh_capacity(capacity_site, block)
    assert not capacity.can_refresh_capacity(capacity_site, replace(block, references=block.references[:1]))
    changed = replace(block.extra_tables[0], rows=(("Different plant", *block.extra_tables[0].rows[0][1:]),))
    assert not capacity.can_refresh_capacity(capacity_site, replace(block, extra_tables=(changed, *block.extra_tables[1:])))


def _start_with_unknown_water(monkeypatch, tmp_path, *, omit=False):
    source = build_reference_report(tmp_path / "synthetic-reference.docx")
    document = Document(source)
    anchor = next(paragraph for paragraph in document.paragraphs
                  if "Equipment Performance Issues" in paragraph.text)
    anchor.insert_paragraph_before("7 PROCESS QUALITY NOTES", style="Heading 1")
    anchor.insert_paragraph_before("Synthetic water chemistry was checked this month.")
    document.save(source)
    inspection = inspect_docx(source)
    assert any(item.section == "unmatched" and "chemistry" in item.text.lower()
               for item in inspection.items)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    upload = BytesIO(source.read_bytes())
    upload.name, upload.size = source.name, source.stat().st_size
    real_picker = section_ui.st.file_uploader
    monkeypatch.setattr(section_ui.st, "file_uploader",
                        lambda label, *args, **kwargs: upload if label == "Starting report"
                        else real_picker(label, *args, **kwargs))
    app = AppTest.from_string('''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile
from app.monthly_report_ui import _field
from scripts.qa_reference_report_fixture import CONTRACT, NORTH, SOUTH
profile = ReportProfile(CONTRACT, 'cedar-valley-monthly-report', 'Cedar Valley Monthly Report',
                        (Facility('cedar-north', NORTH), Facility('cedar-south', SOUTH)), scope_type='multi_site')
render_section_setup(profile.contract, ReportPeriod(2026, 9), 'Synthetic Operator', _field, identity=profile)
''', default_timeout=45).run()
    assert not app.exception
    selector = next(item for item in app.selectbox
                    if item.label == "Where should this content appear?")
    if omit:
        # Choose the destination and the omission in one delivery while
        # the card is open, as the operator's two clicks would land
        # before the card collapses on approval.
        action = next(item for item in app.radio if item.key and item.key.endswith("_section_other_action"))
        app.session_state[selector.key] = "water"
        app.session_state[action.key] = "Leave this section out"
        app.run()
    else:
        selector.set_value("water").run()
    assert not app.exception
    return app


def test_explicitly_mapped_unknown_section_is_not_omitted(monkeypatch, tmp_path):
    """A reviewed unknown heading mapped to Water stays included in the report."""
    app = _start_with_unknown_water(monkeypatch, tmp_path)
    imported = _save(app)
    content = next(block for block in imported.blocks if block.key == "water_monthly_update")
    # Monthly water content starts fresh; the mapped section stays
    # included for fresh entry instead of being inferred omitted.
    assert "Synthetic water chemistry" not in content.text
    water = next(section for section in imported.sections if section.key == "water")
    assert water.included and "water" not in imported.omitted_sections
    renderable = _output_ready_next_month(imported)
    renderable = replace(renderable,
                         sections=tuple(replace(section, included=section.key == "water")
                                        for section in renderable.sections),
                         omitted_sections=tuple(section.key for section in renderable.sections
                                                if section.key != "water"),
                         blocks=tuple(replace(block, text="Fresh synthetic water chemistry recorded.")
                                      if block.key == "water_monthly_update" else block
                                      for block in renderable.blocks))
    # The other branch retains the explicitly mapped source span, so both
    # its native layout and a deliberately selected built-in design work.
    native = assemble_docx(renderable, acknowledged_fingerprint=renderable.fingerprint,
                           asset_loader=lambda ref: library.read_asset(
                               renderable.profile.contract, renderable.profile.key, ref))
    assert any("Fresh synthetic water chemistry recorded." in paragraph.text
               for paragraph in Document(BytesIO(native)).paragraphs)
    assert not any("Synthetic water chemistry was checked" in paragraph.text
                   for paragraph in Document(BytesIO(native)).paragraphs)
    renderable = replace(renderable, profile=replace(
        renderable.profile, template=BUILTIN_PREFIX + "monthly_review_v1"))
    word = assemble_docx(renderable, acknowledged_fingerprint=renderable.fingerprint,
                         asset_loader=lambda ref: library.read_asset(
                             renderable.profile.contract, renderable.profile.key, ref))
    assert any("Fresh synthetic water chemistry recorded." in paragraph.text
               for paragraph in Document(BytesIO(word)).paragraphs)


def test_mapped_but_deliberately_omitted_content_does_not_include_the_section(monkeypatch, tmp_path):
    app = _start_with_unknown_water(monkeypatch, tmp_path, omit=True)
    imported = _save(app)
    water = next(section for section in imported.sections if section.key == "water")
    assert not water.included and "water" in imported.omitted_sections
    assert not any("Synthetic water chemistry" in block.text for block in imported.blocks)
