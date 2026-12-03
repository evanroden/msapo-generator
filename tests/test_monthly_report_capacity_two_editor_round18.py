"""Two independent synthetic capacity editors: scoped CAS, history and reuse."""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

from docx import Document
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity, monthly_report_capacity_ui as ui
from app import monthly_report_library as library
from app.monthly_report_capacity_inclusion import capacity_inclusion
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import Facility, ReportPeriod, ResolvedBlock
from test_monthly_capacity_one_pass_card import _complete_export_draft
from test_monthly_report_capacity import CSV, draft, profile, saved
from test_monthly_report_capacity_ui import APP


def _upload(raw, name):
    value = BytesIO(raw)
    value.name = name
    return value


def _button(app, label):
    button, = [button for button in app.button if button.label == label]
    assert not button.disabled
    return button


def _rows(state):
    return sorted((key, tuple(row)) for table in state.tables
                  for key, row in zip(table.site_keys, table.rows))


def test_two_editors_retry_scoped_corrections_without_rewriting_saved_reports(profile, monkeypatch):
    baseline = saved(profile)
    south = replace(profile, key="south", title="South Hospital",
                    facilities=(Facility("south", "South Hospital", ("SH",)),))
    manual = ResolvedBlock("thermal_capacity", "This month",
                           rows=(("NH", "Steam", "NR", "lb/hr"),))
    omitted = capacity_inclusion(capacity.capacity_block(south, baseline), False)
    north_report, south_report = draft(profile, manual), draft(south, omitted)
    library.save_snapshot(north_report, expected_revision=0)
    library.save_snapshot(south_report, expected_revision=0)
    header, *rows = CSV.splitlines(keepends=True)
    north_raw = header + rows[0].replace(b",1200,", b",0,")
    south_raw = header + rows[2].replace(b",800,1000,", b",NR,,")
    uploads = {
        "north": _upload(north_raw, "synthetic-north.csv"),
        "south": _upload(south_raw, "synthetic-south.csv"),
    }
    monkeypatch.setattr(ui.st, "file_uploader", lambda *a, **kw:
                        uploads[ui.st.session_state["test_draft"].profile.key])

    def editor(report):
        app = AppTest.from_string(APP)
        app.session_state["test_draft"] = report
        app.run()
        assert not app.exception
        app.toggle("test_capacity_change").set_value(True).run()
        assert not app.exception
        return app

    north_app, south_app = editor(north_report), editor(south_report)
    assert capacity.load_capacity(profile.contract) == baseline
    north_apply = _button(north_app, "Apply reviewed capacity for 1 site")
    south_apply = _button(south_app, "Apply reviewed capacity for 1 site")
    north_apply.click().run()
    assert not north_app.exception
    after_north = capacity.load_capacity(profile.contract)
    assert after_north.revision == 2
    assert ("north", ("NH", "Chilled water", "0", "1600", "tons")) in _rows(after_north)
    assert ("south", ("SH", "Chilled water", "800", "1000", "tons")) in _rows(after_north)
    assert north_app.session_state["test_block"] == manual

    south_apply.click().run()
    assert not south_app.exception
    assert capacity.load_capacity(profile.contract) == after_north
    assert south_app.session_state["test_block"] == omitted
    assert any(c.value == "Current saved capacity · version 2" for c in south_app.caption)
    comparison = [tuple(row) for grid in south_app.dataframe
                  for row in grid.value.itertuples(index=False, name=None)]
    assert ("SH", "Chilled water", "800", "1000", "tons") in comparison
    assert ("SH", "Chilled water", "NR", "", "tons") in comparison
    assert not any(b.label.startswith("Apply reviewed capacity") for b in south_app.button)
    _button(south_app, "Reload shared capacity for review").click().run()
    assert not south_app.exception
    assert capacity.load_capacity(profile.contract) == after_north
    _button(south_app, "Apply reviewed capacity for 1 site").click().run()
    assert not south_app.exception
    final = capacity.load_capacity(profile.contract)
    assert final.revision == 3
    assert _rows(final) == sorted([
        ("north", ("NH", "Chilled water", "0", "1600", "tons")),
        ("north", ("NH", "Steam", "40000", "50000", "lb/hr")),
        ("south", ("SH", "Chilled water", "NR", "", "tons")),
        ("south", ("SH", "Steam", "20000", "24000", "lb/hr")),
    ])
    assert south_app.session_state["test_block"] == omitted
    assert capacity.load_capacity(profile.contract, 1) == baseline
    assert capacity.load_capacity(profile.contract, 2) == after_north
    for report in (north_report, south_report):
        reopened = library.load_snapshot(profile.contract, report.profile.key, report.period).draft
        assert reopened.blocks == report.blocks

    # New reports can use the corrected values without mutating standing data.
    # Check each applicable value, not a site-filtered output policy: the
    # owner-approved contract-wide presentation/highlighting is separate.
    for site, expected in (
        (profile, ("NH", "Chilled water", "0", "1600", "tons")),
        (south, ("SH", "Chilled water", "NR", "", "tons")),
    ):
        future = replace(draft(site), period=ReportPeriod(2026, 10))
        future = _complete_export_draft(capacity.resolve_capacity(future))
        word = assemble_docx(future, acknowledged_fingerprint=future.fingerprint)
        cells = [tuple(cell.text for cell in row.cells)
                 for table in Document(BytesIO(word)).tables for row in table.rows]
        assert cells.count(expected) == 1
    for raw in (CSV, north_raw, south_raw):
        path = capacity._root(profile.contract) / "sources" / (sha256(raw).hexdigest() + ".csv")
        assert path.read_bytes() == raw
    assert capacity.load_capacity(profile.contract) == final
