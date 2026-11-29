"""B21: stale shared capacity correction exposes the affected current values."""
from io import BytesIO

from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity, monthly_report_capacity_ui as ui
from app.monthly_report_model import ResolvedBlock
from test_monthly_report_capacity import CSV, draft, saved
from test_monthly_report_capacity_ui import APP, profile


def test_stale_shared_correction_shows_current_affected_rows_and_requires_reload(profile, monkeypatch):
    original = saved(profile)
    # The stale reviewer only intends to correct one South site measure.
    header, *rows = CSV.splitlines(keepends=True)
    south = next(row for row in rows if row.startswith(b"SH,Chilled water,"))
    upload = BytesIO(header + south.replace(b",800,", b",850,"))
    upload.name = "synthetic-south-correction.csv"
    monkeypatch.setattr(ui.st, "file_uploader", lambda *args, **kwargs: upload)
    manual = ResolvedBlock("thermal_capacity", "This month",
                           rows=(("NH", "Steam", "NR", "lb/hr"),))
    app = AppTest.from_string(APP)
    app.session_state["test_draft"] = draft(profile, manual)
    app.run()
    assert not app.exception
    app.toggle("test_capacity_change").set_value(True).run()
    assert not app.exception
    stale, = [button for button in app.button if button.label == "Apply reviewed capacity for 1 site"]
    assert not stale.disabled

    # An independent reviewed publication changes both sites after the
    # stale editor displayed its base revision.
    newest = saved(profile, CSV.replace(b",1200,", b",1350,").replace(b",800,", b",875,"),
                   revision=original.revision, filename="synthetic-newer.csv")
    stale.click().run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract) == newest
    assert app.session_state["test_block"] == manual
    assert any(c.value == f"Current saved capacity · version {newest.revision}"
               for c in app.caption)
    displayed = [tuple(row) for grid in app.dataframe
                 for row in grid.value.itertuples(index=False, name=None)]
    assert ("SH", "Chilled water", "875", "1000", "tons") in displayed
    assert ("SH", "Chilled water", "850", "1000", "tons") in displayed
    assert all(row[0] != "NH" for row in displayed)

    # A rerun must not silently retry or expose another Apply action
    # until the current standing values have been reviewed.
    app.run()
    assert not app.exception
    assert not any(b.label.startswith("Apply reviewed capacity") for b in app.button)
    assert capacity.load_capacity(profile.contract) == newest
    reload_button, = [b for b in app.button if b.label == "Reload shared capacity for review"]
    reload_button.click().run()
    assert not app.exception
    assert capacity.load_capacity(profile.contract) == newest
    assert app.session_state["test_block"] == manual
    retry, = [b for b in app.button if b.label == "Apply reviewed capacity for 1 site"]
    retry.click().run()
    assert not app.exception
    current = capacity.load_capacity(profile.contract)
    assert current.revision == newest.revision + 1
    final_rows = {tuple(row) for table in current.tables for row in table.rows}
    assert ("SH", "Chilled water", "850", "1000", "tons") in final_rows
    assert ("NH", "Chilled water", "1350", "1600", "tons") in final_rows
    assert ("SH", "Chilled water", "875", "1000", "tons") not in final_rows
    assert capacity.load_capacity(profile.contract, original.revision) == original
    assert capacity.load_capacity(profile.contract, newest.revision) == newest
    assert app.session_state["test_block"] == manual
