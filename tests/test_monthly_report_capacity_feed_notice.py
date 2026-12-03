"""Import-feed failures stay visible after the Continue rerun (#1258).

The source-import Continue handler ends in st.rerun(), which discards the
transient st.info calls that used to report a failed reusable-capacity feed.
Unsaved capacity rows are genuine content loss, so the handler carries the
failure in session state, the guided page surfaces it once as a warning, and
the saved review record keeps it for audit. Synthetic contracts/sites only.
"""

from io import BytesIO

from docx import Document
from streamlit.testing.v1 import AppTest

from app import monthly_report_capacity as capacity
from app import monthly_report_library as library
from app.monthly_report_model import synthetic_profiles, ReportPeriod

PERIOD = ReportPeriod(2026, 9)


def thermal_report(tmp_path):
    profile = synthetic_profiles()[0]
    doc = Document()
    doc.add_heading(profile.facilities[0].title, 0)
    doc.add_paragraph("Monthly Report · September 2026")
    doc.add_heading("1 Monthly Activity Summary", 1)
    doc.add_paragraph("September 2026 finished work")
    doc.add_heading("2 Monthly Scorecards", 1)
    grid = doc.add_table(rows=3, cols=5)
    rows = (("Facility", "Service", "Required capacity", "Available capacity", "Units"),
            ("Demo North", "Chilled water", "1200", "1600", "tons"),
            ("Demo North", "Steam", "40000", "50000", "lb/hr"))
    for row, values in zip(grid.rows, rows):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / "synthetic-start.docx"
    doc.save(path)
    return path


def start_app(monkeypatch, tmp_path, path):
    from app import monthly_report_section_ui as ui
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "runtime"))
    upload = BytesIO(path.read_bytes())
    upload.name, upload.size = path.name, len(upload.getvalue())
    real = ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda label, *a, **kw: upload if label == "Starting report" else real(label, *a, **kw))
    app = AppTest.from_string('''
from app.monthly_report_section_ui import render_section_setup
from app.monthly_report_model import synthetic_profiles, ReportPeriod
from app.monthly_report_ui import _field
p = synthetic_profiles()[0]
render_section_setup(p.contract, ReportPeriod(2026, 9), "Synthetic Editor", _field, identity=p)
''', default_timeout=30).run()
    assert not app.exception
    return app


def continue_once(app):
    for _ in range(6):
        blockers = [w for w in app.checkbox if w.label.startswith("This section is ready") and not w.value]
        if not blockers:
            break
        for w in blockers:
            app.session_state[w.key] = True
        app.run()
    next(b for b in app.button if b.label == "Continue to this month’s updates").click().run()
    assert not app.exception and not app.error


def test_successful_feed_publishes_store_and_leaves_no_notice(monkeypatch, tmp_path):
    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))
    continue_once(app)
    profile = synthetic_profiles()[0]
    assert library.load_imported_draft(profile.contract, profile.key) is not None
    state = capacity.load_capacity(profile.contract)
    assert state is not None
    assert sum(len(table.rows) for table in state.tables) == 2
    assert "report_capacity_feed_notice" not in app.session_state


def test_store_failure_is_carried_as_a_notice_and_the_import_still_saves(monkeypatch, tmp_path):
    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))

    def failing_save(*args, **kwargs):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(capacity, "save_capacity", failing_save)
    continue_once(app)
    profile = synthetic_profiles()[0]
    assert library.load_imported_draft(profile.contract, profile.key) is not None
    assert capacity.load_capacity(profile.contract) is None
    notice = (app.session_state["report_capacity_feed_notice"]
              if "report_capacity_feed_notice" in app.session_state else None)
    assert notice is not None
    assert "was not updated" in notice and "synthetic disk failure" in notice


def test_preview_failure_is_carried_and_recorded_in_the_review(monkeypatch, tmp_path):
    app = start_app(monkeypatch, tmp_path, thermal_report(tmp_path))

    def failing_preview(*args, **kwargs):
        raise ValueError("synthetic preview failure")

    monkeypatch.setattr(capacity, "preview_first_fill", failing_preview)
    continue_once(app)
    profile = synthetic_profiles()[0]
    assert library.load_imported_draft(profile.contract, profile.key) is not None
    notice = (app.session_state["report_capacity_feed_notice"]
              if "report_capacity_feed_notice" in app.session_state else None)
    assert notice is not None and "synthetic preview failure" in notice
    reviews = list((tmp_path / "runtime").glob("**/imports/*.json"))
    assert reviews, "expected a saved import review record"
    assert any("capacity_feed_notice" in review.read_text() for review in reviews)


def test_pending_notice_renders_once_as_a_warning():
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_capacity_ui import render_pending_feed_notice
if "armed" not in st.session_state:
    st.session_state["report_capacity_feed_notice"] = "synthetic carried notice"
    st.session_state["armed"] = True
render_pending_feed_notice()
''').run()
    assert [w.value for w in app.warning] == ["synthetic carried notice"]
    app.run()
    assert not app.warning
