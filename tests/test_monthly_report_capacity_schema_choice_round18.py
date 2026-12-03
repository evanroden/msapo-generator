"""F04: incompatible named schemas require an explicit, scoped decision."""
from collections import Counter
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity, monthly_report_capacity_ui as ui
from app import monthly_report_library as library
from app.monthly_report_docx import assemble_docx
from test_monthly_report_capacity import draft, profile
from test_monthly_report_capacity_release_identity import workbook
from test_monthly_report_capacity_ui import APP


STEAM = ("Facility", "Required steam (lb/hr)", "Available steam (lb/hr)")
COOLING = ("Facility", "Required cooling (tons)", "Available cooling (tons)", "Notes")
NEW_STEAM = ("Facility", "Required capacity", "Available capacity", "Units", "Notes")


@pytest.mark.parametrize("choice,mode", [
    ("Replace capacity tables for these sites", "replace_sites"),
    ("Keep both sets of tables", "keep_both"),
])
def test_named_schema_choice_preserves_other_service_and_history(profile, monkeypatch, choice, mode):
    original_raw = workbook([
        ("Steam", [STEAM, ("NH", 40000, 50000), ("SH", 20000, 24000)]),
        ("Chilled water", [COOLING, ("NH", 0, 1600, "Reserve"),
                          ("SH", "NR", 1000, "Review")]),
    ])
    incoming_raw = workbook([("Steam", [NEW_STEAM, ("NH", 42000, "NR", "lb/hr", "Revised")])])
    initial = capacity.inspect_capacity(profile, "synthetic-original.xlsx", original_raw)
    original = capacity.save_capacity(
        profile, initial.tables, expected_revision=0, actor="Synthetic Reviewer",
        reviewed_fingerprint=capacity.review_fingerprint(initial.tables))
    pinned = draft(profile, capacity.capacity_block(profile, original))
    library.save_snapshot(pinned, expected_revision=0)

    upload = BytesIO(incoming_raw)
    upload.name = "synthetic-revised.xlsx"
    monkeypatch.setattr(ui.st, "file_uploader", lambda *args, **kwargs: upload)
    actual_save = capacity.save_capacity
    attempts = []

    def track_save(*args, **kwargs):
        attempts.append(kwargs["mode"])
        return actual_save(*args, **kwargs)

    monkeypatch.setattr(capacity, "save_capacity", track_save)
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = pinned
    app.run()
    assert not app.exception
    # Browsing a known incompatible layout must not even attempt a merge.
    assert attempts == []
    assert capacity.load_capacity(profile.contract) == original
    assert app.session_state["test_block"] == pinned.blocks[0]
    label = "These tables use different columns from the saved capacity data"
    selector, = [w for w in app.selectbox if w.label == label]
    assert selector.value == "Choose how to update"
    assert next(b for b in app.button if b.label == "Apply reviewed capacity for 1 site").disabled
    selector.set_value(choice).run()
    assert not app.exception
    assert attempts == []
    assert capacity.load_capacity(profile.contract) == original
    apply = next(b for b in app.button if b.label == "Apply reviewed capacity for 1 site")
    assert not apply.disabled
    apply.click().run()
    assert not app.exception
    assert attempts == [mode]
    latest = capacity.load_capacity(profile.contract)
    assert latest.revision == 2
    expected = {
        ("Steam", STEAM, "south", ("SH", "20000", "24000")),
        ("Chilled water", COOLING, "north", ("NH", "0", "1600", "Reserve")),
        ("Chilled water", COOLING, "south", ("SH", "NR", "1000", "Review")),
        ("Steam", NEW_STEAM, "north", ("NH", "42000", "NR", "lb/hr", "Revised")),
    }
    if mode == "keep_both":
        expected.add(("Steam", STEAM, "north", ("NH", "40000", "50000")))
    actual = Counter((table.title, table.columns, site, row)
                     for table in latest.tables for site, row in zip(table.site_keys, table.rows))
    assert actual == Counter(expected)
    assert capacity.load_capacity(profile.contract, 1) == original
    assert library.load_snapshot(profile.contract, profile.key, pinned.period).draft.blocks == pinned.blocks
    for raw, state in ((original_raw, original), (incoming_raw, latest)):
        from hashlib import sha256
        digest = sha256(raw).hexdigest()
        assert any(t.source_sha256 == digest for t in state.tables)
        assert (capacity._root(profile.contract) / "sources" / (digest + ".xlsx")).read_bytes() == raw

    # Check exact editable native headings and current site's values; do not
    # assert exclusion of other sites, since contract-wide output is separate.
    block = app.session_state["test_block"]
    assert block == capacity.capacity_block(profile, latest)
    report = replace(draft(profile, block), sections=tuple(
        section for section in pinned.sections if section.key == "scorecards"))
    document = Document(BytesIO(assemble_docx(report, acknowledged_fingerprint=report.fingerprint)))
    cells = Counter((tuple(c.text for c in table.rows[0].cells),
                     tuple(c.text for c in row.cells))
                    for table in document.tables for row in table.rows[1:])
    for title, columns, site, row in expected:
        if site == "north":
            assert cells[(("Source table", *columns), (title, *row))] == 1
    if mode == "replace_sites":
        assert cells[(("Source table", *STEAM), ("Steam", "NH", "40000", "50000"))] == 0
    app.run()
    assert not app.exception
    assert attempts == [mode]
    assert capacity.load_capacity(profile.contract) == latest
