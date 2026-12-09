"""Monthly count grids stay distinct from individual work-order evidence."""

from io import BytesIO

from openpyxl import Workbook
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import monthly_report_work_order_review_flow as flow
from test_monthly_report_work_order_review_flow import draft_source
from test_monthly_report_work_order_review_ui import SCRIPT, button


HEADERS = ("Work Order", "Site", "Date", "Status", "September", "October")
GRID_ROW = ("PM", "North", "2026-09-03", "Open", "5", "7")


def _workbook(*, with_records=False):
    book = Workbook()
    grid = book.active
    grid.title = "Synthetic totals"
    grid.append(HEADERS)
    grid.append(GRID_ROW)
    if with_records:
        records = book.create_sheet("Synthetic individual orders")
        records.append(("Work Order", "Site", "Date", "Status"))
        records.append(("0007", "North", "2026-09-04", "Completed"))
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize("suffix", (".csv", ".xlsx"))
def test_annual_grid_cannot_be_published_as_individual_orders(
    monkeypatch, tmp_path, suffix,
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    raw = ((",".join(HEADERS) + "\n" + ",".join(GRID_ROW) + "\n").encode()
           if suffix == ".csv" else _workbook())
    draft, content = draft_source(raw, "synthetic-grid" + suffix)
    bundle = flow.prepare_bundle(draft, content)
    grid = flow.restored_group(bundle, bundle["groups"][0])

    assert grid.kind == "aggregate"
    assert grid.original_columns == HEADERS
    assert grid.original_rows == (GRID_ROW,)
    assert not grid.rows
    assert sources.source_bytes(draft.profile, content.source) == raw
    with pytest.raises(ValueError, match="unresolved|Aggregate"):
        flow.reviewed_tables(draft, bundle)


def test_workbook_remap_keeps_grid_in_review_but_other_sheet_can_publish(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    raw = _workbook(with_records=True)
    draft, content = draft_source(raw, "synthetic-mixed.xlsx")
    bundle = flow.prepare_bundle(draft, content)
    mapped = flow.remap_group(
        draft, content, bundle, 0,
        {"work_order": 0, "site": 1, "work_date": 2, "status": 3},
    )
    grid = flow.restored_group(mapped, mapped["groups"][0])
    assert grid.kind == "aggregate" and not grid.rows
    assert grid.original_rows == (GRID_ROW,)
    with pytest.raises(ValueError, match="unresolved|Aggregate"):
        flow.reviewed_tables(draft, mapped)

    selected = flow.group_decisions(mapped, 0, omitted=True)
    tables = flow.reviewed_tables(draft, selected)
    assert tuple(row[0] for row in tables[0].rows) == ("0007",)
    assert tables[1].rows[0][1:] == ("1", "1", "0")

    draft = flow.store_bundle(draft, selected)
    block = next(item for item in draft.blocks if item.key == "work_orders")
    accepted = flow.publish_bundle(
        draft, selected, expected_revision=flow.revision(selected),
        expected_block=block.fingerprint,
    )
    library.save_profile(draft.profile, expected_revision=0,
                         actor="Synthetic Editor", confirmed=True)
    library.save_snapshot(accepted, expected_revision=0)
    reopened = library.load_snapshot(
        draft.profile.contract, draft.profile.key, draft.period,
    ).draft
    saved = flow.saved_bundle(reopened, content.source.id, "workorders")
    assert saved["groups"][0]["omitted"]
    assert flow.restored_group(saved, saved["groups"][0]).kind == "aggregate"
    work_orders = next(item for item in reopened.blocks if item.key == "work_orders")
    assert tuple(row[0] for row in work_orders.extra_tables[0].rows) == ("0007",)
    assert sources.source_bytes(draft.profile, content.source) == raw


def test_workbook_grid_shows_review_warning_and_disables_inclusion(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft, content = draft_source(_workbook(), "synthetic-grid.xlsx")
    app = AppTest.from_string(SCRIPT, default_timeout=20)
    app.session_state["draft"] = draft
    app.session_state["content"] = content
    app.run()
    button(app, "Review and correct imported rows").click().run()

    assert not app.exception
    assert any("Aggregate counts are not individual work-order records" in item.value
               for item in app.warning)
    assert button(app, "Include reviewed rows in Activity").disabled
    assert not next(block for block in app.session_state["draft"].blocks
                    if block.key == "work_orders").extra_tables
