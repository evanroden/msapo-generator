"""Synthetic round-18 work-order journeys across review, persistence and output."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app import monthly_report_work_order_review_flow as flow
from app.monthly_report_source_scope import correct_scope
from test_monthly_report_work_order_review_ui import SCRIPT, button
from test_monthly_report_work_order_review_flow import draft_source
from test_monthly_report_work_order_lane_integration import saved, generated
from test_monthly_report_work_order_pdf_review import _mixed_pdf
from tests.conftest import requires_libreoffice


def open_review(draft, content):
    app = AppTest.from_string(SCRIPT, default_timeout=20)
    app.session_state["draft"] = draft
    app.session_state["content"] = content
    app.run()
    assert not app.exception
    return app


@pytest.fixture
def reviewed_pdf_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    raw = _mixed_pdf(scanned=True)
    draft, content = draft_source(raw, "round18-pages.pdf")
    content = replace(content, source=correct_scope(content.source, draft.profile, ("north", "south")))
    draft = replace(draft, sources=(content.source,),
                    sections=tuple(s for s in draft.sections if s.key == "activity"))
    app = open_review(draft, content)
    button(app, "Review and correct imported rows").click().run()
    assert not app.exception
    assert button(app, "Include reviewed rows in Activity").disabled
    assert any("Page 1" in c.value for c in app.caption)
    assert next(t for t in app.text_input if t.label == "Work-order ID").value == "0001"
    next(t for t in app.text_input if t.label == "Recorded status").set_value("Completed")
    button(app, "Save row correction").click().run()
    assert not app.exception
    assert button(app, "Include reviewed rows in Activity").disabled

    next(w for w in app.selectbox if w.label == "Source rows to review").set_value(1).run()
    assert not app.exception
    assert any("Page 2" in c.value for c in app.caption)
    assert next(t for t in app.text_input if t.label == "Work-order ID").value == "0004"
    next(w for w in app.selectbox if w.label == "Source rows to review").set_value(2).run()
    assert not app.exception
    assert any("Page 3" in c.value for c in app.caption)
    assert any("OCR was not performed" in w.value for w in app.warning)
    assert button(app, "Include reviewed rows in Activity").disabled
    next(w for w in app.checkbox if w.label == "Omit this entire source group").check()
    button(app, "Save source-group decisions").click().run()
    assert not app.exception
    assert not button(app, "Include reviewed rows in Activity").disabled
    button(app, "Include reviewed rows in Activity").click().run()
    assert not app.exception
    accepted = app.session_state["draft"]
    reopened = saved(accepted)
    bundle = flow.saved_bundle(reopened, content.source.id, "workorders")
    assert bundle["groups"][2]["omitted"] is True
    records = [flow.restored_group(bundle, group) for group in bundle["groups"][:2]]
    assert [record.source_reference for record in records] == [
        sources.source_reference(content.source, 1), sources.source_reference(content.source, 2)]
    assert records[0].rows[0].status == "Completed"
    assert records[0].rows[0].origin.cells[3] == "Open"
    expected = ["0001", "0002", "0003", "0099", "0004", "0005", "0006"]
    assert [row.work_order for record in records for row in record.rows] == expected
    app = open_review(reopened, content)
    assert next(t for t in app.text_input if t.label == "Recorded status").value == "Completed"
    button(app, "Include reviewed rows in Activity").click().run()
    assert not app.exception and app.session_state["draft"] == reopened

    assert sources.source_bytes(draft.profile, content.source) == raw
    return reopened, expected, content.source, raw


def assert_word_ids(data, expected):
    word = Document(BytesIO(data))
    word_ids = [row.cells[0].text for table in word.tables for row in table.rows
                if row.cells[0].text in expected]
    assert word_ids == expected


def test_pdf_visible_page_review_requires_scan_omission_and_keeps_correction(reviewed_pdf_snapshot):
    from app.monthly_report_docx import _build_docx
    reopened, expected, source, raw = reviewed_pdf_snapshot
    assert_word_ids(_build_docx(reopened), expected)
    assert sources.source_bytes(reopened.profile, source) == raw


@requires_libreoffice
def test_reviewed_pdf_rows_survive_real_word_pdf_export(reviewed_pdf_snapshot, tmp_path, monkeypatch):
    reopened, expected, source, raw = reviewed_pdf_snapshot
    result, text = generated(reopened, tmp_path, monkeypatch)
    assert_word_ids(result.docx, expected)
    assert all(text.count(wo) == 1 for wo in expected)
    assert sources.source_bytes(reopened.profile, source) == raw


def test_word_explicit_date_mapping_correction_and_exact_reimport_survive_snapshot(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    doc = Document()
    doc.add_heading("2 Monthly Activity Summary", 1)
    doc.add_paragraph("Work Order Status")
    table = doc.add_table(rows=3, cols=5)
    table.rows[0].cells[0].merge(table.rows[0].cells[-1]).text = "Work Order Status"
    for cell, header in zip(table.rows[1].cells, ("Work Order", "Site", "Date", "Date", "Status")):
        cell.text = header
    for cell, value in zip(table.rows[2].cells, ("0201", "North", "2026-09-03", "2026-09-04", "Open")):
        cell.text = value
    stream = BytesIO()
    doc.save(stream)
    raw = stream.getvalue()
    draft, content = draft_source(raw, "round18-word.docx")
    app = open_review(draft, content)
    button(app, "Review and correct imported rows").click().run()
    assert not app.exception
    assert button(app, "Include reviewed rows in Activity").disabled
    next(w for w in app.selectbox if w.label == "Work date column").set_value(2)
    next(w for w in app.checkbox if w.label.startswith("Rebuild this table")).check()
    button(app, "Apply source mapping").click().run()
    assert not app.exception
    assert next(t for t in app.text_input if t.label == "Work date").value == "2026-09-03"
    next(t for t in app.text_input if t.label == "Recorded status").set_value("Completed")
    button(app, "Save row correction").click().run()
    assert not app.exception
    assert not button(app, "Include reviewed rows in Activity").disabled
    button(app, "Include reviewed rows in Activity").click().run()
    assert not app.exception
    reopened = saved(app.session_state["draft"])
    same, _ = sources.ingest(draft.profile, content.source.filename, raw)
    bundle = flow.saved_bundle(reopened, same.source.id, "workorders")
    record = flow.restored_group(bundle, bundle["groups"][0])
    row, = record.rows
    assert record.mapping.work_date == 2 and record.mapping.completed_date is None
    assert row.origin.native_row_number == 3 and row.origin.native_item_id
    assert row.origin.cells == ("0201", "North", "2026-09-03", "2026-09-04", "Open")
    assert row.status == "Completed" and row.work_date == "2026-09-03"
    app = open_review(reopened, same)
    assert next(t for t in app.text_input if t.label == "Recorded status").value == "Completed"
    button(app, "Include reviewed rows in Activity").click().run()
    assert not app.exception and app.session_state["draft"] == reopened
    assert sources.source_bytes(draft.profile, same.source) == raw


def test_annual_grid_one_cell_edit_persists_in_word_and_rollover_keeps_history(tmp_path, monkeypatch):
    from app import monthly_report_library as library
    from app.monthly_report_docx import _build_docx
    from app.monthly_report_import import imported_draft
    from app.monthly_report_model import ReportPeriod, synthetic_profiles
    from app.monthly_report_setup import new_month_draft
    from app.monthly_report_start_import import (
        analyze_starting_report, automatic_section_plans, build_starting_import,
    )
    from test_monthly_report_annual_site_month_grid import source, inspected, EXPECTED, PERIOD

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    profile = synthetic_profiles()[1]
    path = source(tmp_path / "annual.docx")
    raw = path.read_bytes()
    inspection, item = inspected(path)
    analysis = analyze_starting_report(inspection, profile, PERIOD,
                                       confirmed_sites=profile.facilities)
    plans = automatic_section_plans(inspection, analysis, profile=profile, period=PERIOD)
    mapped, _ = build_starting_import(path, inspection, plans.values(),
                                     profile=profile, period=PERIOD)
    # Work orders are monthly work: the starting report populates
    # nothing. The reviewed annual grid is carried as the operator's entry.
    assert not any(b.key == "work_orders" for b in mapped.blocks)
    from app.monthly_report_import import MappedImport
    from app.monthly_report_model import ResolvedBlock
    grid = replace(plans["activity"]["tables"][item.id],
                   reference=f"docx:{inspection.sha256}:{item.id}")
    mapped = MappedImport(
        blocks=(ResolvedBlock("work_orders", "This month", extra_tables=(grid,),
                              references=(grid.reference,)),),
        overrides=(), assets=(), mapped_ids=(item.id,))
    draft = imported_draft(profile, PERIOD, "Synthetic Reviewer", mapped)
    block = next(b for b in draft.blocks if b.key == "work_orders")
    table, = block.extra_tables
    assert table.rows == EXPECTED and table.reference.endswith(item.id)
    october = table.columns.index("Oct")
    cells = list(table.rows[1])
    assert cells[october] == "" and cells[table.columns.index("Feb")] == "0"
    cells[october] = "7"
    expected = (*table.rows[:1], tuple(cells), *table.rows[2:])
    edited = replace(table, rows=expected)
    draft = replace(draft, blocks=tuple(replace(b, extra_tables=(edited,)) if b.key == block.key else b
                                        for b in draft.blocks))
    reopened = saved(draft)
    restored, = next(b for b in reopened.blocks if b.key == block.key).extra_tables
    assert restored == edited
    word = Document(BytesIO(_build_docx(reopened)))
    matches = [tuple(tuple(c.text for c in row.cells) for row in t.rows) for t in word.tables
               if tuple(c.text for c in t.rows[0].cells) == table.columns]
    assert matches == [(table.columns, *expected)]
    later = new_month_draft(reopened, ReportPeriod(2026, 10))
    later_block = next(b for b in later.blocks if b.key == block.key)
    assert not any(t.rows for t in later_block.extra_tables)
    assert library.load_snapshot(profile.contract, profile.key, PERIOD).draft == reopened
    assert path.read_bytes() == raw
