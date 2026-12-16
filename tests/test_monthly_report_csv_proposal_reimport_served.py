"""Served #1170 Part C regression: CSV proposal re-import in the same month.

Served failure (a207c92a, 2026-12-03): uploading a changed proposals CSV via
"Add proposal file" appended the changed P-3 row beside the stale one (six
proposals, no review flag), the source coverage review reported the parsed
rows had no exact accepted editable destination, and QA generation exported
only the replay-fixture proposal Q-TEST-731.

These tests drive the served path: native structured upload, the manual
row edit, the changed re-upload, review confirmation, and QA generation.
"""
from dataclasses import replace
import csv
from datetime import date
import hashlib
import io

from app.monthly_report_checks import preflight
from app.monthly_report_followups import problems, seed_followups
from app.monthly_report_model import (
    BlockSpec, ColumnSpec, ReportDraft, ReportPeriod, ReportSource,
    ResolvedBlock, default_sections, synthetic_profiles,
)
from app.monthly_report_setup import new_month_draft
from app.monthly_report_source_manifest import source_manifest
from app.monthly_report_sources import SourceContent, _csv_table
from app.monthly_report_structured_uploads import native_update


SEPTEMBER = ReportPeriod(2026, 9)
OCTOBER = ReportPeriod(2026, 10)
COLUMNS = ("Proposal ID", "Vendor", "Scope", "Status", "Amount", "Unit Rate", "Total")
ROWS = (
    ("P-1", "Synthetic Controls", "Check actuator", "Proposed", "$12,321.98", "$40", "$12,321.98"),
    ("P-2", "Synthetic Controls", "Check actuator", "Approved", "$2,222", "$20", "$2,222"),
    ("P-3", "Synthetic Airflow", "Replace damper", "Pending", "$3,333", "$30", "$3,333"),
    ("P-4", "Synthetic Airflow", "Replace damper", "Declined", "$4,444", "$40", "$4,444"),
    ("P-5", "Synthetic Controls", "Investigate controls", "Awaiting review", "$5,555", "$50", "$5,555"),
)
CHANGED_ROWS = tuple(
    ("P-3", "Synthetic Airflow", "Replace damper and motor", "Pending", "$3,333", "$30", "$3,333")
    if row[0] == "P-3" else row for row in ROWS)
DESIGN_COLUMNS = ("Project Number", "Facility", "Vendor", "Work Description", "Status", "Technical Notes")
MANUAL_NOTE = "Review note: retain bracket. Operator confirmed revised status"
CANARIES = ("12,321.98", "2,222", "3,333", "4,444", "5,555")


def _content(rows, filename):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    text = buffer.getvalue()
    digest = hashlib.sha256(text.encode()).hexdigest()
    source = ReportSource(
        id=digest, filename=filename, sha256=digest, suffix=".csv",
        classification="Proposal / quote", page_texts=(text,))
    return SourceContent(source, (_csv_table(text),))


def _proposals_section():
    section = next(s for s in default_sections() if s.key == "proposals")
    spec = BlockSpec("proposals", "table", columns=tuple(
        ColumnSpec(f"qa-{i}", heading) for i, heading in enumerate(DESIGN_COLUMNS)))
    return replace(section, blocks=(spec,))


def _draft(block, sources=()):
    return ReportDraft(synthetic_profiles()[0], SEPTEMBER, "Synthetic Reviewer",
                       (_proposals_section(),), (block,), sources=tuple(sources))


def _uploaded_block():
    """File 1 through the native CSV path, then the served manual P-3 edit."""
    block = native_update((_content(ROWS, "QA_Proposals_FiveRow.csv"),),
                          "proposals", table_columns=DESIGN_COLUMNS)
    rows = tuple(
        row[:5] + (MANUAL_NOTE,) if row[0] == "P-3" else row for row in block.rows)
    return replace(block, rows=rows)


def test_changed_csv_row_rekeys_against_existing_proposal():
    block = _uploaded_block()
    updated = native_update(
        (_content(CHANGED_ROWS, "QA_Proposals_FiveRow_Changed.csv"),),
        "proposals", existing=block, table_columns=DESIGN_COLUMNS)
    assert len(updated.rows) == 5, updated.rows
    p3 = [row for row in updated.rows if row[0] == "P-3"]
    assert len(p3) == 1
    assert p3[0][3] == "Replace damper and motor"
    assert p3[0][4] == "Pending"  # the manual status survives the re-import
    assert p3[0][5] == MANUAL_NOTE  # the manual note survives the re-import
    assert all(canary not in cell for row in updated.rows for cell in row
               for canary in CANARIES)
    assert all("$" not in cell for row in updated.rows for cell in row)


def test_duplicate_proposal_ids_stay_distinct_across_reimport():
    twins = (
        ("001", "Synthetic Controls", "Replace actuator", "Pending", "$100", "$10", "$100"),
        ("001", "Synthetic Airflow", "Inspect damper", "Declined", "$200", "$20", "$200"),
    )
    block = native_update((_content(twins, "twins.csv"),),
                          "proposals", table_columns=DESIGN_COLUMNS)
    assert len(block.rows) == 2
    changed_twins = (
        twins[0],
        ("001", "Synthetic Airflow", "Inspect damper and motor", "Declined", "$200", "$20", "$200"),
    )
    updated = native_update((_content(changed_twins, "twins-changed.csv"),),
                            "proposals", existing=block, table_columns=DESIGN_COLUMNS)
    assert len(updated.rows) == 2, updated.rows
    scopes = sorted(row[3] for row in updated.rows)
    assert scopes == ["Inspect damper and motor", "Replace actuator"]


def test_source_status_change_never_overwrites_manual_decision():
    block = _uploaded_block()
    rows = tuple(row[:4] + ("On hold",) + row[5:] if row[0] == "P-3" else row
                 for row in block.rows)
    block = replace(block, rows=rows)
    approved = tuple(
        ("P-3", "Synthetic Airflow", "Replace damper", "Approved", "$3,333", "$30", "$3,333")
        if row[0] == "P-3" else row for row in ROWS)
    updated = native_update((_content(approved, "approved.csv"),),
                            "proposals", existing=block, table_columns=DESIGN_COLUMNS)
    p3 = [row for row in updated.rows if row[0] == "P-3"]
    assert len(p3) == 1 and p3[0][4] == "On hold"
    draft = _draft(updated)
    assert [check for check in preflight(draft)
            if "Confirm this proposal's decision" in check.message]


def test_changed_csv_row_is_flagged_for_review_until_confirmed():
    block = _uploaded_block()
    updated = native_update(
        (_content(CHANGED_ROWS, "QA_Proposals_FiveRow_Changed.csv"),),
        "proposals", existing=block, table_columns=DESIGN_COLUMNS)
    draft = _draft(updated)
    flags = [check for check in preflight(draft)
             if check.blocking and "Confirm this proposal's decision" in check.message]
    assert flags, [check.message for check in preflight(draft)]


def test_unchanged_csv_reupload_does_not_flag_review():
    block = _uploaded_block()
    updated = native_update(
        (_content(ROWS, "QA_Proposals_FiveRow.csv"),),
        "proposals", existing=block, table_columns=DESIGN_COLUMNS)
    assert len(updated.rows) == 5
    draft = _draft(updated)
    assert not [check for check in preflight(draft)
                if "Confirm this proposal's decision" in check.message]


def test_rollover_pairs_changed_row_when_stale_row_is_still_present():
    """A block holding both wordings of P-3 (the served six-row state) must
    seed one carried item: the changed wording, manual note kept, flagged."""
    block = _uploaded_block()
    september = _draft(block)
    october = new_month_draft(september, OCTOBER)
    assert len(october.follow_ups) == 5
    p3 = next(item for item in october.follow_ups if "P-3" in item.text)
    p3 = replace(p3, text=p3.text + "; " + MANUAL_NOTE, status="on_hold",
                 reviewed_fingerprint="")
    october = replace(october, follow_ups=tuple(
        p3 if item.key == p3.key else item for item in october.follow_ups))
    stale = next(row for row in block.rows if row[0] == "P-3")
    changed = stale[:3] + ("Replace damper and motor",) + stale[4:5] + ("",)
    both = replace(block, rows=(*block.rows, changed))
    november = new_month_draft(replace(october, blocks=(both,)), ReportPeriod(2026, 11))
    carried = [item for item in november.follow_ups if "P-3" in item.text]
    assert len(carried) == 1, [item.text for item in november.follow_ups]
    assert "Replace damper and motor" in carried[0].text
    assert "retain bracket" in carried[0].text
    assert carried[0].status == "on_hold"
    assert any("Confirm this proposal's decision" in message
               for message in problems(carried[0], november))


def test_csv_rows_are_accepted_destinations_once_scope_is_established():
    content = _content(ROWS, "QA_Proposals_FiveRow.csv")
    block = native_update((content,), "proposals", table_columns=DESIGN_COLUMNS)
    from app.monthly_report_source_scope import correct_scope
    dated = replace(content.source, service_date="2026-09-30")
    source = correct_scope(dated, synthetic_profiles()[0], facilities=("north",))
    draft = _draft(block, sources=(source,))
    manifest = source_manifest(draft, source, replace(content, source=source))
    row_states = [item.status for item in manifest.items if item.kind == "row"]
    assert row_states and all(state == "extracted" for state in row_states), row_states


# ---------------------------------------------------------------------------
# Served-path AppTest drive
# ---------------------------------------------------------------------------

APP_SOURCE = """
import streamlit as st
from app.monthly_report_testing import isolated
from app.monthly_report_testing_ui import render
from app.monthly_report_ui import _field, _move
with isolated("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"):
    render("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "", _field, _move, st.session_state["_qa_base"])
"""


class _Upload(io.BytesIO):
    """Match the seekable, bounded-read interface of a real uploaded file."""
    def __init__(self, name, data):
        super().__init__(data)
        self.name = name
        self.size = len(data)
        self.type = "text/csv"


def _csv_bytes(rows):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(COLUMNS)
    writer.writerows(rows)
    return buffer.getvalue().encode()


def _visit(monkeypatch, tmp_path):
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_ai as ai
    from app import receipt_jobs
    from app import monthly_report_structured_uploads as structured

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(ai, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(ai, "cached", lambda *a, **k: None)

    def forbidden(*args, **kwargs):
        raise AssertionError("paid reader must not run in this test")

    monkeypatch.setattr(ai, "reserve_call", forbidden)
    monkeypatch.setattr(structured, "read_batches", forbidden)
    monkeypatch.setattr(receipt_jobs, "start_receipt", forbidden)

    uploads = {"files": []}

    def fake_uploader(label, *args, **kwargs):
        key = str(kwargs.get("key") or "")
        if "structured_proposals" in key:
            return list(uploads["files"])
        return [] if kwargs.get("accept_multiple_files") else None

    monkeypatch.setattr("streamlit.file_uploader", fake_uploader)
    app = AppTest.from_string(APP_SOURCE, default_timeout=60)
    app.session_state["_qa_base"] = str(tmp_path)
    app.run()
    assert not app.exception
    return app, uploads


def _button(app, label):
    return next(b for b in app.button if b.label == label)


def _editor_draft(app):
    from app.monthly_report_editor import _signature
    from app import monthly_report_qa_fixture as fixture
    key = "report_guided_" + _signature(
        (fixture.CONTRACT, "sites-e0db0a3f7c25f3c10a2b", fixture.PERIOD.key)) + "_draft"
    return app.session_state[key]


def _start_single_site(app):
    _button(app, "Replay synthetic source files").click().run()
    assert not app.exception
    south = next(c for c in app.checkbox if "qa-south" in str(c.key))
    south.set_value(False).run()
    _button(app, "Use a contract report").click().run()
    actor = next(w for w in app.text_input if "report_start_actor" in str(w.key))
    actor.set_value("QA Tester").run()
    _button(app, "Start this report").click().run()
    assert not app.exception


def _correct_source_details(app, rows=None):
    _button(app, "Correct site").click().run()
    digest = hashlib.sha256(_csv_bytes(rows)).hexdigest() if rows else ""
    site = next(s for s in app.selectbox
                if str(s.key).endswith("_source_details_site") and digest in str(s.key))
    site.set_value("qa-north")
    when = next(w for w in app.date_input
                if str(w.key).endswith("_source_details_date") and digest in str(w.key))
    when.set_value(date(2026, 9, 30))
    submit = next(b for b in app.button
                  if b.label == "Use these source details" and digest in str(b.key))
    submit.click().run()
    assert not app.exception


def _upload_first_file(app, uploads):
    uploads["files"] = [_Upload("QA_Proposals_FiveRow.csv", _csv_bytes(ROWS))]
    app.run()
    assert not app.exception
    _correct_source_details(app, ROWS)


def test_qa_generation_exports_the_editor_report_not_the_fixture(monkeypatch, tmp_path):
    app, uploads = _visit(monkeypatch, tmp_path)
    _start_single_site(app)
    _upload_first_file(app, uploads)
    _button(app, "Generate QA Word and PDF").click().run()
    assert not app.exception
    try:
        receipt = app.session_state["monthly_qa_generation_receipt"]
    except Exception:
        receipt = {}
    assert receipt.get("identity", (None, None))[1] == "sites-e0db0a3f7c25f3c10a2b", receipt
    _fingerprint, package = app.session_state["monthly_qa_package"]
    from docx import Document
    doc = Document(io.BytesIO(package.docx))
    cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
    assert "P-1" in cells and "Check actuator" in cells


def test_served_part_c_changed_reupload_end_to_end(monkeypatch, tmp_path):
    app, uploads = _visit(monkeypatch, tmp_path)
    _start_single_site(app)
    _upload_first_file(app, uploads)

    # Manual P-3 edit through the row-card editor, as served.
    editors = [b for b in app.button if b.label == "Edit proposal"]
    assert len(editors) == 5
    editors[2].click().run()
    status = next(w for w in app.text_input if w.label == "Status")
    status.set_value("Pending")
    notes = next(w for w in (*app.text_input, *app.text_area) if w.label == "Technical Notes")
    notes.set_value(MANUAL_NOTE)
    _button(app, "Close editing").click().run()
    assert not app.exception
    _button(app, "Save shared version").click().run()

    # Changed re-upload.
    uploads["files"] = [
        _Upload("QA_Proposals_FiveRow.csv", _csv_bytes(ROWS)),
        _Upload("QA_Proposals_FiveRow_Changed.csv", _csv_bytes(CHANGED_ROWS)),
    ]
    app.run()
    assert not app.exception
    _correct_source_details(app, CHANGED_ROWS)

    draft = _editor_draft(app)
    block = next(b for b in draft.blocks if b.key == "proposals")
    assert len(block.rows) == 5, block.rows
    p3 = [row for row in block.rows if row[0] == "P-3"]
    assert len(p3) == 1 and p3[0][3] == "Replace damper and motor"
    assert p3[0][4] == "Pending" and p3[0][5] == MANUAL_NOTE
    flags = [check for check in preflight(draft)
             if check.blocking and "Confirm this proposal's decision" in check.message]
    assert flags, "changed P-3 must wait for review"

    confirm = next(b for b in app.button if "Confirm proposal P-3" in b.label)
    confirm.click().run()
    assert not app.exception
    draft = _editor_draft(app)
    assert not [check for check in preflight(draft)
                if "Confirm this proposal's decision" in check.message]

    _button(app, "Generate QA Word and PDF").click().run()
    assert not app.exception
    try:
        receipt = app.session_state["monthly_qa_generation_receipt"]
    except Exception:
        receipt = {}
    assert receipt.get("status") == "completed", (
        receipt.get("message"), [e.value for e in app.error])
    _fingerprint, package = app.session_state["monthly_qa_package"]
    from docx import Document
    doc = Document(io.BytesIO(package.docx))
    table_rows = [[cell.text for cell in row.cells]
                  for table in doc.tables for row in table.rows]
    p3_rows = [row for row in table_rows if row and row[0] == "P-3"]
    assert len(p3_rows) == 1, table_rows
    assert "Replace damper and motor" in p3_rows[0]
    for proposal_id in ("P-1", "P-2", "P-4", "P-5"):
        assert any(row and row[0] == proposal_id for row in table_rows)
    text = "\n".join(cell for row in table_rows for cell in row)
    assert all(canary not in text for canary in CANARIES)
    assert "$" not in text
    assert package.pdf and package.pdf.startswith(b"%PDF-")
