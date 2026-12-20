"""#450: qualified Activity work-order headings structure narrative entries.

Only explicit work-order markers with a digit-bearing identifier qualify.
Prose mentioning work orders, weak identifiers, and ordinary narrative keep
their existing treatment. Synthetic-only text.
"""
from app.monthly_report_structured_uploads import (
    _activity_events, _activity_lines, work_order_heading,
)


def test_qualified_headings_recognize_marker_and_identifier():
    assert work_order_heading("WO-2026-0142 — Replace AHU-3 filters") == (
        "WO-2026-0142", "Replace AHU-3 filters")
    assert work_order_heading("Work Order #8841: Pump seal repair") == (
        "8841", "Pump seal repair")
    assert work_order_heading("work order WO-55") == ("WO-55", "")
    assert work_order_heading("W.O. 12345 — Quarterly inspection") == (
        "12345", "Quarterly inspection")


def test_unqualified_lines_never_structure():
    assert work_order_heading("Work orders were completed this month.") is None
    assert work_order_heading("WO-ABC — no digits in this identifier") is None
    assert work_order_heading("Work order 2026") is None  # a year alone
    assert work_order_heading("The technician replaced the WO-9 filter.") is None
    assert work_order_heading("Completed WO-1234 and WO-1235 today.") is None


def test_headings_split_events_and_carry_identity():
    text = ("Monthly activity follows.\n"
            "WO-2026-0142 — Replace AHU-3 filters\n"
            "Completed the filter change. Differential pressure returned to normal.\n"
            "WO-2026-0143 — Inspect pump P-2\n"
            "Found the seal weeping. Parts are on order.\n")
    events = _activity_events(text, ".docx")
    assert events == (
        ("Monthly activity follows.", "", ""),
        ("Replace AHU-3 filters", "", "WO-2026-0142"),
        ("Completed the filter change. Differential pressure returned to normal.",
         "", "WO-2026-0142"),
        ("Inspect pump P-2", "", "WO-2026-0143"),
        ("Found the seal weeping. Parts are on order.", "", "WO-2026-0143"),
    )


def test_unqualified_later_heading_does_not_inherit_previous_work_order():
    text = ("WO-1234 — Inspect pump\n"
            "Completed the pump inspection.\n"
            "WO-ABC — Inspect chiller\n"
            "Found a damaged chiller fan.\n"
            "WO-5678 — Inspect valve\n"
            "Verified the valve position.\n")
    assert _activity_events(text, ".docx") == (
        ("Inspect pump", "", "WO-1234"),
        ("Completed the pump inspection.", "", "WO-1234"),
        ("WO-ABC — Inspect chiller", "", ""),
        ("Found a damaged chiller fan.", "", ""),
        ("Inspect valve", "", "WO-5678"),
        ("Verified the valve position.", "", "WO-5678"),
    )


def test_unqualified_heading_is_not_published_under_previous_job(monkeypatch, tmp_path):
    from app import monthly_report_sources as sources, monthly_report_structured_uploads as structured
    from app.monthly_report_model import synthetic_profiles

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    text = ("WO-1234 — Inspect pump\n"
            "Completed the pump inspection.\n"
            "WO-ABC — Inspect chiller\n"
            "Found a damaged chiller fan.\n"
            "WO-5678 — Inspect valve\n")
    content, _ = sources.ingest(synthetic_profiles()[0], "synthetic-maintenance.txt", text.encode())
    paragraphs = structured.native_update((content,), "activity_summary").text.split("\n\n")
    assert "WO-1234 — Completed the pump inspection." in paragraphs
    assert "WO-ABC — Inspect chiller" in paragraphs
    assert "WO-5678 — Inspect valve" in paragraphs


def test_pipe_events_keep_their_work_order_identity():
    text = ("2026-09-03 | WO-TEST-1001 | PUMP-TEST-02 | In-house preventive maintenance\n"
            "Completed strainer cleaning and leak inspection.\n\n"
            "2026-09-24 | WO-TEST-1003 | VAV-TEST-03 | Equipment Performance Issues\n"
            "Investigate intermittent actuator feedback.\n")
    events = _activity_events(text, ".txt")
    assert events == (
        ("Completed strainer cleaning and leak inspection.", "2026-09-03",
         "WO-TEST-1001"),
    )


def test_plain_narrative_is_unchanged():
    text = ("The technician inspected the pump and found it locked out.\n"
            "A second visit is scheduled next week.\n")
    assert _activity_lines(text, ".pdf") == (
        "The technician inspected the pump and found it locked out.",
        "A second visit is scheduled next week.",
    )
    assert _activity_events(text, ".pdf") == (
        ("The technician inspected the pump and found it locked out.", "", ""),
        ("A second visit is scheduled next week.", "", ""),
    )
