"""Reviewed rows name their own site and date, so their file needs no second decision (#1634).

A combined export has no single site. Its row review already matched every
published row to a site and month of this report. Asking for the file's sites
afterwards changed the source details and discarded that finished review.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_sources as sources, monthly_report_work_order_review_flow as flow
from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx
from app.monthly_report_maintenance_workflow import publish as publish_maintenance, remove as remove_maintenance
from app.monthly_report_model import ReportDraft, ReportTable, ResolvedBlock, default_sections, used_source_ids
from app.monthly_report_rolling_workflow import remove as remove_grid
from app.monthly_report_source_details import correct_source_details
from app.monthly_report_source_scope import MULTIPLE_FACILITIES, unlist_withdrawn_files
from app.monthly_report_source_status import source_manager_status
from app.monthly_report_work_order_rolling import rolling_labels
from tests.test_monthly_report_rolling_workflow import apply_grid, prepared
from tests.test_monthly_two_site_activity_maintenance_assembly_1634 import PERIOD, PROFILE

WORK_ORDERS = (b"Work Order,Site,Received Date,Closed Date,Status,Type,Area,Description,Asset Tag,Performed By\n"
               b"A-102,Alpha,2026-11-04,2026-11-06,Closed,Repair,Plant,Repair feed pump,P-1,ENFRA\n"
               b"B-105,Beta,2026-11-15,2026-11-16,Closed,Repair,Plant,Vendor chiller service,CH-1,Leased staff\n")
CALLS = (b"Facility,WO #,Finish Date,Status,Area,Task Code-Description,Tag #\n"
         b"Alpha,A-201,2026-11-06,Closed,Plant,Repair feed pump,P-1\n"
         b"Beta,B-205,2026-11-16,Closed,Roof,Replace fan belt,F-2\n")


# A real design's work-order grids arrive with the earlier months already in them.
YEAR_GRIDS = tuple(ReportTable(
    (heading, *rolling_labels(PERIOD)),
    tuple((site.title, *map(str, range(1, 12)), "") for site in PROFILE.facilities), f"master-table:synthetic:{number}")
    for number, heading in enumerate(("PM Received", "Non-PM Received", "PM Closed", "Non-PM Closed")))
LATER = WORK_ORDERS.replace(b"A-102", b"A-302").replace(b"B-105", b"B-305")


def _draft(name, raw, grids=()):
    content, _ = sources.ingest(PROFILE, name, raw)
    assert not content.source.facility and not content.source.service_date
    keys = ("work_orders", "activity_summary", "improvements", "service_calls")
    blocks = tuple(ResolvedBlock(key, "This month", extra_tables=grids if key == "work_orders" else (),
                                 text="Synthetic activity was reviewed." if key == "activity_summary" else "")
                   for key in keys)
    sections = tuple(section for section in default_sections() if section.key in ("activity", "maintenance"))
    return ReportDraft(PROFILE, PERIOD, "Synthetic AM", sections, blocks,
                       sources=(content.source,), synthetic=True), content


def _prints(draft):
    return {block.key: block.fingerprint for block in draft.blocks}


def _published(route, tmp_path, monkeypatch, grids=()):
    if route == "annual grid":
        draft, content, bundle, *_ = prepared(tmp_path, monkeypatch)
        note = "manual:test"  # The helper's hand-written note cites no source.
        assert note in {table.reference for table in draft.blocks[0].extra_tables}
        draft = replace(draft, blocks=(replace(draft.blocks[0], extra_tables=tuple(
            table for table in draft.blocks[0].extra_tables if table.reference != note)),))
        return apply_grid(draft, bundle), content
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    kind = "maintenance" if route == "service calls" else "workorders"
    draft, content = _draft("synthetic-two-site.csv", CALLS if kind == "maintenance" else WORK_ORDERS, grids)
    bundle = flow.prepare_bundle(draft, content, kind=kind)
    draft = flow.store_bundle(draft, bundle)
    options = dict(expected_revision=flow.revision(bundle))
    if route == "maintenance":
        return publish_maintenance(draft, bundle, index=0, confirmed=True,
                                   expected_blocks=_prints(draft), **options), content
    destination = "service_calls" if kind == "maintenance" else "work_orders"
    return flow.publish_bundle(draft, bundle, expected_block=_prints(draft)[destination], **options), content


def _site_blocks(draft):
    return [check for check in preflight(draft) if check.blocking and check.code == "source_facility"]


def _status(draft, content):
    return source_manager_status(draft, (content,))[0]


def _change(draft, key, **changes):
    return replace(draft, blocks=tuple(replace(block, **changes) if block.key == key else block for block in draft.blocks))


def _block(draft, key):
    return next(block for block in draft.blocks if block.key == key)


def _word_cells(draft):
    word = Document(BytesIO(assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)))
    return [cell.text for table in word.tables for row in table.rows for cell in row.cells]


@pytest.mark.parametrize("route", ("row list", "maintenance", "service calls", "annual grid"))
def test_published_review_needs_no_second_site_or_date_decision(tmp_path, monkeypatch, route):
    draft, content = _published(route, tmp_path, monkeypatch)
    status = _status(draft, content)
    assert (status.resolved, status.reason) == (True, "")
    assert status.summary.startswith("Tables accepted · ")
    assert not [check for check in preflight(draft) if check.code.startswith("source_")]
    if route != "annual grid":
        cells = _word_cells(draft)
        first, second = ("A-201", "B-205") if route == "service calls" else ("A-102", "B-105")
        assert cells.count(first) == cells.count(second) == 1


@pytest.mark.parametrize("change", ("edited row", "pasted rows", "source details", "other report site", "damaged review"))
def test_anything_the_review_did_not_publish_still_needs_its_site(tmp_path, monkeypatch, change):
    draft, content = _published("maintenance", tmp_path, monkeypatch)
    assert not _site_blocks(draft)
    index, block = next((n, item) for n, item in enumerate(draft.blocks) if item.key == "service_calls")
    if change == "edited row":
        table = block.extra_tables[0]
        edited = replace(table, rows=(("A-999", *table.rows[0][1:]),))
        block = replace(block, extra_tables=(edited,))
    elif change == "pasted rows":
        block = replace(block, extra_tables=(*block.extra_tables, ReportTable(
            ("Work order", "Task"), (("C-300", "Unreviewed job"),), block.extra_tables[0].reference)))
    draft = replace(draft, blocks=(*draft.blocks[:index], block, *draft.blocks[index + 1:]))
    if change == "source details":
        source = replace(content.source, service_date="2026-11-30")
        draft, content = replace(draft, sources=(source,)), replace(content, source=source)
    elif change == "other report site":
        moved = replace(PROFILE.facilities[1], key="gamma", title="Example Gamma", aliases=("Gamma",))
        draft = replace(draft, profile=replace(PROFILE, facilities=(PROFILE.facilities[0], moved)))
    elif change == "damaged review":
        draft = replace(draft, source_row_reviews=(draft.source_row_reviews[0].replace("A-102", "A-1O2", 1),))
    problem, = _site_blocks(draft)
    assert "Establish the site scope of synthetic-two-site.csv" in problem.message
    assert not _status(draft, content).resolved
    with pytest.raises(ValueError):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)


def _review(draft, raw, name):
    """Add another export, review its rows and place them, as a person would."""
    content, _ = sources.ingest(PROFILE, name, raw)
    draft = replace(draft, sources=(*draft.sources, content.source))
    bundle = flow.prepare_bundle(draft, content)
    draft = flow.store_bundle(draft, bundle)
    return publish_maintenance(draft, bundle, index=0, confirmed=True, expected_blocks=_prints(draft),
                               expected_revision=flow.revision(bundle)), content


def test_identical_rows_from_an_unreviewed_file_still_need_their_site(tmp_path, monkeypatch):
    draft, reviewed = _published("maintenance", tmp_path, monkeypatch)
    # The same jobs exported again: equal rows, but nobody reviewed this file.
    copy, _ = sources.ingest(PROFILE, "second-export.csv", WORK_ORDERS + b"\n")
    assert copy.source.id != reviewed.source.id
    index, block = next((n, item) for n, item in enumerate(draft.blocks) if item.key == "service_calls")
    table, = block.extra_tables
    twin = replace(table, reference=sources.source_reference(copy.source, 1))
    block = replace(block, extra_tables=(table, twin), references=(*block.references, twin.reference))
    draft = replace(draft, sources=(*draft.sources, copy.source),
                    blocks=(*draft.blocks[:index], block, *draft.blocks[index + 1:]))
    assert any("second-export.csv" in check.message for check in _site_blocks(draft))
    assert not _status(draft, copy).resolved
    # The same rows typed into the section are not the reviewed table either.
    typed = replace(block, rows=table.rows, extra_tables=(table,), references=block.references[:-1])
    draft = replace(draft, sources=(reviewed.source,), blocks=(*draft.blocks[:index], typed, *draft.blocks[index + 1:]))
    assert _site_blocks(draft) and not _status(draft, reviewed).resolved


def test_two_reviewed_exports_can_share_a_section(tmp_path, monkeypatch):
    draft, first = _published("maintenance", tmp_path, monkeypatch)
    draft, second = _review(draft, LATER, "synthetic-later.csv")
    assert len({table.reference for table in _block(draft, "service_calls").extra_tables}) == 2
    assert not _site_blocks(draft)
    assert _status(draft, first).resolved and _status(draft, second).resolved
    # A later change to one file's details reopens the question for that file only.
    # Answering it for the first file would discard that file's finished review.
    changed = replace(second.source, service_date="2026-11-30")
    draft, second = replace(draft, sources=(first.source, changed)), replace(second, source=changed)
    asked, = _site_blocks(draft)
    assert "synthetic-later.csv" in asked.message
    assert _status(draft, first).resolved and _status(draft, second).reason == "Check the source facility."


def test_a_file_the_section_only_lists_is_asked_about_itself(tmp_path, monkeypatch):
    draft, reviewed = _published("maintenance", tmp_path, monkeypatch)
    listed, _ = sources.ingest(PROFILE, "only-listed.csv", LATER)
    references = (*_block(draft, "service_calls").references, sources.source_reference(listed.source, 1))
    draft = _change(replace(draft, sources=(*draft.sources, listed.source)), "service_calls", references=references)
    # The other file's review says nothing about this one, in any place that asks.
    asked, = _site_blocks(draft)
    assert "only-listed.csv" in asked.message
    assert _status(draft, listed).reason == "Check the source facility."
    with pytest.raises(ValueError, match="only-listed.csv"):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)
    assert _status(draft, reviewed).resolved
    # Its own site decision settles it and leaves the reviewed file alone.
    source = correct_source_details(listed.source, PROFILE, None, MULTIPLE_FACILITIES, chosen_facilities=("alpha", "beta"))
    draft = replace(draft, sources=(reviewed.source, source))
    assert not _site_blocks(draft) and _status(draft, reviewed).resolved
    assert _word_cells(draft).count("A-102") == 1


def test_another_files_own_table_is_not_this_files_question(tmp_path, monkeypatch):
    draft, reviewed = _published("maintenance", tmp_path, monkeypatch)
    other, _ = sources.ingest(PROFILE, "vendor-list.csv", b"Work Order,Note\nK-1,Synthetic vendor note\n")
    table = ReportTable(("Work order", "Note"), (("K-1", "Synthetic vendor note"),), sources.source_reference(other.source, 1))
    block = _block(draft, "service_calls")
    draft = _change(replace(draft, sources=(*draft.sources, other.source)), "service_calls",
                    extra_tables=(*block.extra_tables, table), references=(*block.references, table.reference))
    asked, = _site_blocks(draft)
    assert "vendor-list.csv" in asked.message and _status(draft, reviewed).resolved
    # Rows naming a file that has left the report are nobody else's to approve.
    assert _site_blocks(replace(draft, sources=(reviewed.source,)))


@pytest.mark.parametrize("route", ("row list", "maintenance"))
def test_earlier_months_in_the_designs_grids_do_not_reopen_the_question(tmp_path, monkeypatch, route):
    draft, content = _published(route, tmp_path, monkeypatch, grids=YEAR_GRIDS)
    block = _block(draft, "work_orders")
    assert block.extra_tables[:4] == YEAR_GRIDS and content.source.id in used_source_ids(draft)
    assert not _site_blocks(draft) and _status(draft, content).resolved
    # Rows typed into another table of the design name no file, so they still ask.
    typed = ReportTable(("Work order", "Task"), (("C-300", "Typed job"),), "master-table:synthetic:9")
    assert _site_blocks(_change(draft, "work_orders", extra_tables=(*block.extra_tables, typed)))


def test_a_grid_this_files_review_filled_stays_its_own(tmp_path, monkeypatch):
    draft, content = _published("annual grid", tmp_path, monkeypatch)
    assert not _site_blocks(draft)
    tables = _block(draft, "work_orders").extra_tables
    edited = tuple(replace(table, rows=tuple((row[0], *("9" for _ in row[1:])) for row in table.rows))
                   if table.columns[0] == "Non-PM Closed" else table for table in tables)
    assert edited != tables and _site_blocks(_change(draft, "work_orders", extra_tables=edited))
    # While its review fills the grids, the section goes on naming the file.
    assert unlist_withdrawn_files(draft, {"work_orders"}, {content.source.id}) == draft
    damaged = replace(draft, source_row_reviews=(*draft.source_row_reviews, "{"))
    assert unlist_withdrawn_files(damaged, {"work_orders"}, {content.source.id}) == damaged


def _withdraw(draft, content):
    bundle = flow.saved_bundle(draft, content.source.id, "workorders")
    return remove_maintenance(draft, bundle, index=0, confirmed=True, expected_blocks=_prints(draft),
                              expected_revision=flow.revision(bundle))


@pytest.mark.parametrize("grids", ((), YEAR_GRIDS), ids=("plain", "design grids"))
def test_a_withdrawn_file_can_leave_the_report(tmp_path, monkeypatch, grids):
    draft, kept = _published("maintenance", tmp_path, monkeypatch, grids=grids)
    draft, wrong = _review(draft, LATER, "wrong-file.csv")
    draft = _withdraw(draft, wrong)
    assert used_source_ids(draft) == {kept.source.id} and not _site_blocks(draft)
    draft = replace(draft, sources=(kept.source,))
    assert not [check for check in preflight(draft) if check.code.startswith("source_")]
    cells = _word_cells(draft)
    assert cells.count("A-102") == 1 and "A-302" not in cells


def test_typed_wording_keeps_its_sections_file_list(tmp_path, monkeypatch):
    draft, _ = _published("maintenance", tmp_path, monkeypatch)
    draft, wrong = _review(draft, LATER, "wrong-file.csv")
    draft = _change(draft, "service_calls", text="Typed note about this month.")
    # The note names no file, so it may rest on any file its section lists.
    assert wrong.source.id in used_source_ids(_withdraw(draft, wrong))


def test_withdrawn_grid_counts_leave_the_report_too(tmp_path, monkeypatch):
    draft, content = _published("annual grid", tmp_path, monkeypatch)
    other, _ = sources.ingest(draft.profile, "vendor-list.csv", b"Work Order,Note\nK-1,Synthetic vendor note\n")
    table = ReportTable(("Work order", "Note"), (("K-1", "Synthetic vendor note"),), sources.source_reference(other.source, 1))
    block = _block(draft, "work_orders")
    draft = _change(replace(draft, sources=(*draft.sources, other.source)), "work_orders",
                    extra_tables=(*block.extra_tables, table), references=(*block.references, table.reference))
    bundle = flow.saved_bundle(draft, content.source.id, "workorders")
    options = dict(expected_revision=flow.revision(bundle), expected_block=_prints(draft)["work_orders"], confirmed=True)
    assert used_source_ids(remove_grid(draft, bundle, **options)) == {other.source.id}
    # Numbers kept as typed entries came from this file, so it stays named.
    assert content.source.id in used_source_ids(remove_grid(draft, bundle, keep_manual=True, **options))


def test_an_export_replaced_row_by_row_leaves_the_report(tmp_path, monkeypatch):
    draft, first = _published("row list", tmp_path, monkeypatch)
    corrected = WORK_ORDERS.replace(b"2026-11-06,Closed", b"2026-11-07,Closed").replace(
        b"2026-11-16,Closed", b"2026-11-17,Closed")
    content, _ = sources.ingest(PROFILE, "corrected-export.csv", corrected)
    draft = replace(draft, sources=(*draft.sources, content.source))
    bundle = flow.prepare_bundle(draft, content)
    draft = flow.store_bundle(draft, bundle)
    conflicts = flow.cross_source_candidates(draft, bundle)
    assert len(conflicts) == 2
    for conflict in conflicts:
        draft = flow.record_cross_source_decision(draft, bundle, conflict.binding, "incoming",
                                                  expected_revision=flow.revision(bundle))
        bundle = flow.saved_bundle(draft, content.source.id, "workorders")
    draft = flow.publish_bundle(draft, bundle, expected_revision=flow.revision(bundle),
                                expected_block=_prints(draft)["work_orders"])
    assert used_source_ids(draft) == {content.source.id} and not _site_blocks(draft)
    assert _status(draft, first).summary == "Not included" and _status(draft, content).resolved


def test_choosing_the_sites_first_still_works(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft, content = _draft("synthetic-two-site.csv", WORK_ORDERS)
    source = correct_source_details(content.source, PROFILE, None, MULTIPLE_FACILITIES,
                                    chosen_facilities=("alpha", "beta"))
    draft, content = replace(draft, sources=(source,)), replace(content, source=source)
    bundle = flow.prepare_bundle(draft, content)
    draft = flow.store_bundle(draft, bundle)
    draft = publish_maintenance(draft, bundle, index=0, confirmed=True, expected_blocks=_prints(draft),
                                expected_revision=flow.revision(bundle))
    assert not _site_blocks(draft) and _status(draft, content).resolved


def test_each_file_is_compared_only_with_its_own_review(tmp_path, monkeypatch):
    # Reading every review for every table took minutes with a dozen files.
    draft, _ = _published("maintenance", tmp_path, monkeypatch)
    for number in range(9):
        raw = WORK_ORDERS.replace(b"A-102", b"A-9%d" % number).replace(b"B-105", b"B-9%d" % number)
        draft, _ = _review(draft, raw, f"synthetic-export-{number}.csv")
    before = flow._published_tables.cache_info().misses
    assert not _site_blocks(draft)
    assert flow._published_tables.cache_info().misses - before <= 3 * len(draft.sources)
