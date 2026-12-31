"""#1789: setup and lookup tabs of a workbook must never become Activity prose."""
from io import BytesIO

from openpyxl import Workbook

from app import monthly_report_sources as sources
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_structured_uploads import native_update


def _workbook(*sheets):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets:
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    raw = BytesIO()
    book.save(raw)
    return raw.getvalue()


def _activity(tmp_path, monkeypatch, *sheets):
    monkeypatch.setenv("MONTHLY_REPORT_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "tracker.xlsx", _workbook(*sheets))
    return native_update((content,), "activity_summary", profile=profile,
                         period=ReportPeriod(2026, 11))


LOOKUP = ("Contract Data", [
    ["Contract Data directory", None, None],
    [None, None, None],
    ["Other Account", "Another Client Medical Center", "Boiler room was replaced"],
    ["Second Account", "Unrelated University", "Chiller plant serviced"],
])
SETUP = ("Start Here", [
    [None, None, "PROGRAM TRACKER"],
    ["Client / system name", "Some Health System", "Appears in report subtitles."],
])


def test_lookup_and_setup_tabs_add_nothing(tmp_path, monkeypatch):
    block = _activity(tmp_path, monkeypatch, SETUP, LOOKUP)
    assert not block.text
    assert not block.references


def test_named_work_sheet_still_adds_beside_lookup_tabs(tmp_path, monkeypatch):
    work = ("Work", [["Work Performed", "Notes"],
                     ["Replaced the failed condensate pump seal.", "Tested."]])
    block = _activity(tmp_path, monkeypatch, work, SETUP, LOOKUP)
    assert "condensate pump seal" in block.text
    for foreign in ("Another Client", "Unrelated University", "Some Health System"):
        assert foreign not in block.text
