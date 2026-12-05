"""Repeated Starting imports must respect saved report-only edits."""
from dataclasses import replace
from io import BytesIO

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app.monthly_report_guided import _edited_rich_text
from app.monthly_report_saved_pictures_ui import remove_saved_picture
from tests.test_monthly_report_start_import import (
    PERIOD, report_file, start_app, save_start,
)


def item(draft, key):
    return next(b for b in draft.blocks if b.key == key)


def replace_item(draft, updated):
    return replace(draft, blocks=tuple(updated if b.key == updated.key else b for b in draft.blocks))


def repeat_saved_start():
    # New session reads the actual saved snapshot and versioned profile. It
    # deliberately does not inject the prior session's draft/widget state.
    return AppTest.from_string("""
from app import monthly_report_library as library
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
from app.monthly_report_model import synthetic_profiles, ReportPeriod
p=synthetic_profiles()[0]
state=library.load_profile(p.contract,p.key)
render_section_setup(p.contract,ReportPeriod(2026,9),"Synthetic Editor",_field,state=state)
""", default_timeout=30).run()


def with_monthly_entries(draft, source):
    """Model the operator's September entries: monthly work starts fresh
    at import, so activity text, the progress picture, and the work-order
    table are entered in the monthly editors after setup."""
    from hashlib import sha256

    from app.monthly_report_import import inspect_docx, read_import_image
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_sections import table_without_prices
    inspection = inspect_docx(source)
    blocks = list(draft.blocks)
    assets = []
    if not any(b.key == "activity_summary" for b in blocks):
        blocks.append(ResolvedBlock("activity_summary", "This month",
                                    text="September 2026 source work."))
    picture = next((i for i in inspection.items if i.kind == "image"), None)
    if picture is not None and not any(b.key == "improvements" for b in blocks):
        image = read_import_image(source, picture, line_art=False)
        reference = sha256(image.data).hexdigest() + "." + image.extension
        assets.append((reference, image.data))
        blocks.append(ResolvedBlock("improvements", "This month", asset_hashes=(reference,),
                                    asset_captions=("",),
                                    asset_provenance=((reference, (f"docx:{inspection.sha256}:{picture.id}",)),)))
    table_item = next((i for i in inspection.items if i.kind == "table"), None)
    if table_item is not None and not any(b.key == "work_orders" for b in blocks):
        table, _ = table_without_prices(table_item)
        table = replace(table, reference=f"docx:{inspection.sha256}:{table_item.id}")
        blocks.append(ResolvedBlock("work_orders", "This month", extra_tables=(table,),
                                    references=(f"docx:{inspection.sha256}:{table_item.id}",)))
    draft = replace(draft, blocks=tuple(blocks), sections=tuple(
        replace(s, included=True) if s.key == "activity" else s for s in draft.sections))
    return draft, tuple(assets)


@pytest.mark.parametrize("edit", ["clear_text", "remove_picture", "remove_table_row"])
def test_saved_report_only_edit_survives_reload_and_same_source_reimport(monkeypatch, tmp_path, edit):
    source = report_file(tmp_path, activity=("September 2026 source work.",), photo=True, table=True)
    raw = source.read_bytes()
    initial = save_start(start_app(monkeypatch, tmp_path, source))
    initial, assets = with_monthly_entries(initial, source)
    standing_before = library.load_profile(initial.profile.contract, initial.profile.key)
    library.save_snapshot(initial, expected_revision=0, entered_editor="Synthetic Editor", assets=assets)
    if edit == "clear_text":
        editor = AppTest.from_string("""
import streamlit as st
from app.monthly_report_guided import _edit_content
from app.monthly_report_ui import _field
st.session_state["block"] = _edit_content(
    st.session_state["spec"], st.session_state["block"], None,
    "synthetic_replay_clear", {}, _field)
""")
        editor.session_state["block"] = item(initial, "activity_summary")
        editor.session_state["spec"] = next(b for s in initial.sections for b in s.blocks if b.key == "activity_summary")
        editor.run()
        next(b for b in editor.button if b.label == "Clear Activity for this report").click().run()
        assert not editor.exception
        changed = editor.session_state["block"]
        assert changed.text == ""
    elif edit == "remove_picture":
        changed = remove_saved_picture(item(initial, "improvements"), 0)
    else:
        old = item(initial, "work_orders")
        table = old.extra_tables[0]
        changed = replace(old, extra_tables=(replace(table, rows=table.rows[1:]),))
    edited = replace_item(initial, changed)
    library.save_snapshot(edited, expected_revision=1, entered_editor="Synthetic Editor")
    assert library.load_snapshot(initial.profile.contract, initial.profile.key, PERIOD).draft == edited

    replay = repeat_saved_start()
    assert not replay.exception
    next(b for b in replay.button if b.label == "Continue to this month’s updates").click().run()
    assert not replay.exception
    assert not replay.error, [e.value for e in replay.error]
    actual = library.load_imported_draft(initial.profile.contract, initial.profile.key)
    assert item(actual, changed.key) == changed, "Reimport resurrected removed report content."
    assert source.read_bytes() == raw
    assert library.imported_original(initial.profile.contract, initial.profile.key).read_bytes() == raw
    standing_after = library.load_profile(initial.profile.contract, initial.profile.key)
    assert standing_after.current == standing_before.current
    assert standing_after.versions == standing_before.versions


def test_reimport_after_another_source_preserves_acknowledged_omission(monkeypatch, tmp_path):
    from docx import Document
    first = report_file(tmp_path, activity=("September 2026 original wording.",))
    first_raw = first.read_bytes()
    initial = save_start(start_app(monkeypatch, tmp_path, first))
    initial, assets = with_monthly_entries(initial, first)
    edited = replace_item(initial, _edited_rich_text(item(initial, "activity_summary"), ""))
    library.save_snapshot(edited, expected_revision=0, entered_editor="Synthetic Editor", assets=assets)

    doc = Document()
    doc.add_heading(initial.profile.facilities[0].title, 0)
    doc.add_paragraph("September 2026")
    doc.add_heading("11 Training Summary", 1)
    doc.add_paragraph("September 2026 client staff training pending.")
    second = tmp_path / "different-source.docx"
    doc.save(second)
    second_raw = second.read_bytes()
    from app import monthly_report_section_ui as ui
    real = ui.st.file_uploader
    current = {"raw": second_raw}
    def upload(label, *args, **kwargs):
        if label != "Starting report":
            return real(label, *args, **kwargs)
        result = BytesIO(current["raw"])
        result.name = "same-filename.docx"
        result.size = len(result.getvalue())
        return result
    monkeypatch.setattr(ui.st, "file_uploader", upload)
    added = save_start(repeat_saved_start())
    assert item(added, "activity_summary").text == ""
    # Training is monthly work and starts fresh: the second source's
    # training prose does not populate either.
    assert not any(b.key == "training_summary" and b.text for b in added.blocks)
    current["raw"] = first_raw
    replayed = save_start(repeat_saved_start())
    assert item(replayed, "activity_summary").text == ""
    assert not any(b.key == "training_summary" and b.text for b in replayed.blocks)
    assert library.imported_original(initial.profile.contract, initial.profile.key).read_bytes() == first_raw


@pytest.mark.parametrize("stale", [False, True])
def test_unsaved_current_draft_clear_is_preserved_and_stale_revision_still_blocks(monkeypatch, tmp_path, stale):
    source = report_file(tmp_path, activity=("September 2026 source work.",))
    initial = save_start(start_app(monkeypatch, tmp_path, source))
    imported = initial
    initial, assets = with_monthly_entries(initial, source)
    edited = replace_item(initial, _edited_rich_text(item(initial, "activity_summary"), ""))
    if stale:
        library.save_snapshot(initial, expected_revision=0, entered_editor="Synthetic Editor", assets=assets)
    before = library.load_profile(initial.profile.contract, initial.profile.key)
    app = AppTest.from_string("""
import streamlit as st
from app import monthly_report_library as library
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_ui import _field
draft=st.session_state["working"]
state=library.load_profile(draft.profile.contract,draft.profile.key)
render_section_setup(draft.profile.contract,draft.period,"Synthetic Editor",_field,
    state=state,working_draft=draft,working_revision=0)
""", default_timeout=30)
    app.session_state["working"] = edited
    app.run()
    next(b for b in app.button if b.label == "Continue to this month’s updates").click().run()
    assert not app.exception
    if stale:
        assert any("Another version was saved" in e.value for e in app.error)
        assert library.load_profile(initial.profile.contract, initial.profile.key).revision == before.revision
        assert library.load_imported_draft(initial.profile.contract, initial.profile.key) == imported
    else:
        assert not app.error
        actual = library.load_imported_draft(initial.profile.contract, initial.profile.key)
        assert item(actual, "activity_summary") == item(edited, "activity_summary")
    assert app.session_state["working"] == edited
