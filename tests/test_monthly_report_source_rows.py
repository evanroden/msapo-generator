"""Rows a person has reviewed stop asking for review (#1358).

The Sources page counted every reviewed row as still open for good: a row a
person reviewed is seldom a letter-for-letter copy of its source. The number
rose with each upload and never fell. It now falls with the review, and rises
again as soon as what the review made of a row is no longer in the report.
"""
from dataclasses import replace
from io import BytesIO

from docx import Document
from openpyxl import Workbook
import pytest

from app import monthly_report_sources as sources, monthly_report_source_rows as source_rows
from app import monthly_report_training_review_flow as training, monthly_report_work_order_review_flow as flow
from app.monthly_report_extraction_coverage import source_coverage
from app.monthly_report_maintenance_workflow import publish as publish_maintenance
from app.monthly_report_model import ReportSource, ReportTable
from app.monthly_report_source_manifest import source_manifest
from tests.test_monthly_inspection_measurements import workbook
from tests.test_monthly_inspection_review import evidence, row_values  # noqa: F401 (fixture)
from tests.test_monthly_report_receivable_intake import prepared as prepared_receivables
from tests.test_monthly_report_rolling_workflow import apply_grid, prepared as prepared_grid
from tests.test_monthly_reviewed_rows_scope import (
    CALLS, PROFILE, WORK_ORDERS, _block, _change, _draft, _prints, _published, _status,
)
from tests.test_training_review_flow import (
    prepared as prepared_training, publish as publish_training, report as training_report, selected,
)

SAME = {"applied": "extracted", "excluded": "excluded", "review": "included"}


def _ledger(draft, content, **options):
    return source_coverage(draft, content.source, content, **options)


def _rows(draft, content):
    """{(table, row): (state, section)} on the Sources page; the operator list says the same."""
    titles = {spec.key: section.title for section in draft.sections for spec in section.blocks}
    listed = {item.key: item for item in source_manifest(draft, content.source, content).items if item.kind == "row"}
    result = {}
    for item in _ledger(draft, content).items:
        if item.kind != "row":
            continue
        key = item.item_id.removeprefix("word:") if item.item_id.startswith("word:") else item.item_id
        other = listed[item.item_id] if item.item_id in listed else listed[f"word:{key}"]
        if other.status != "not_relevant":
            assert (other.status, other.section) == (SAME[item.state], titles.get(item.destination, item.destination))
        result[item.page, int(item.item_id.rsplit(":", 1)[1])] = item.state, item.destination
    return result


def _open(draft, content):
    """How many elements the Sources page still asks about."""
    return _ledger(draft, content).needs_review


def _review_again(draft, content, bundle, **values):
    """Save a changed review without putting it into the report."""
    row = flow.restored_group(bundle, bundle["groups"][0]).rows[0]
    changed = flow.change_row(bundle, 0, row.key, **values)
    return flow.store_bundle(draft, changed, expected_revision=flow.revision(bundle))


@pytest.mark.parametrize("route, expected", (
    ("row list", ("work_orders", "work_orders")), ("maintenance", ("service_calls", "work_orders")),
    ("service calls", ("service_calls", "service_calls"))))
def test_the_number_falls_with_a_finished_review(tmp_path, monkeypatch, route, expected):
    draft, content = _published(route, tmp_path, monkeypatch)
    assert _rows(draft, content) == {(1, n): ("applied", key) for n, key in enumerate(expected, 1)}
    assert _open(draft, content) == 0 and _status(draft, content).resolved
    # Before the review, and while it is only saved, every row and their page are open.
    kind = "maintenance" if route == "service calls" else "workorders"
    untouched, same = _draft("synthetic-two-site.csv", CALLS if kind == "maintenance" else WORK_ORDERS)
    assert same.source == content.source
    unfinished = flow.store_bundle(untouched, flow.prepare_bundle(untouched, same, kind=kind))
    assert _open(untouched, same) == _open(unfinished, same) == 3


@pytest.mark.parametrize("route", ("row list", "maintenance", "service calls"))
def test_a_row_is_open_again_when_its_words_leave_the_report(tmp_path, monkeypatch, route):
    draft, content = _published(route, tmp_path, monkeypatch)
    key = "work_orders" if route == "row list" else "service_calls"
    block = _block(draft, key)
    number, table = next((n, item) for n, item in enumerate(block.extra_tables) if item.columns[0] in ("Work order", "WO #"))
    first = table.rows[0]

    def with_rows(*rows):
        tables = (*block.extra_tables[:number], replace(table, rows=rows), *block.extra_tables[number + 1:])
        return _change(draft, key, extra_tables=tables)

    edited, removed = with_rows((*first[:-1], "Typed"), *table.rows[1:]), with_rows(*table.rows[1:])
    for changed in (edited, removed):
        rows = _rows(changed, content)
        assert rows[1, 1] == ("review", "")
        assert route == "row list" or len(table.rows) == 1 or rows[1, 2][0] == "applied"
        assert _open(changed, content) >= 2  # The row, and the page that shows it.
    # The same words in a table of another file are not this file's row.
    foreign = replace(table, reference="0" * 64 + ":1:other")
    moved = _change(draft, key, extra_tables=(*block.extra_tables[:number], foreign, *block.extra_tables[number + 1:]))
    assert _rows(moved, content)[1, 1] == ("review", "")


@pytest.mark.parametrize("hide", ("omitted", "excluded", "not included", "block omitted"))
def test_a_section_left_out_opens_its_rows_again(tmp_path, monkeypatch, hide):
    draft, content = _published("row list", tmp_path, monkeypatch)
    hidden = {"omitted": lambda: replace(draft, omitted_sections=("activity",)),
              "excluded": lambda: replace(draft, profile=replace(draft.profile, excluded_sections=("activity",))),
              "not included": lambda: replace(draft, sections=tuple(
                  replace(section, included=section.key != "activity") for section in draft.sections)),
              "block omitted": lambda: _change(draft, "work_orders", source="Omit")}[hide]()
    assert set(_rows(hidden, content).values()) == {("review", "")} and _open(hidden, content) == 3


def test_a_row_left_out_in_its_review_is_settled_while_that_review_stands(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft, content = _draft("synthetic-two-site.csv", WORK_ORDERS)
    bundle = flow.prepare_bundle(draft, content)
    row = flow.restored_group(bundle, bundle["groups"][0]).rows[1]
    bundle = flow.change_row(bundle, 0, row.key, {}, excluded=True)
    draft = flow.store_bundle(draft, bundle)
    assert _open(draft, content) == 3  # Saved, not used: nobody has finished this file.
    draft = flow.publish_bundle(draft, bundle, expected_revision=flow.revision(bundle),
                                expected_block=_prints(draft)["work_orders"])
    assert _rows(draft, content) == {(1, 1): ("applied", "work_orders"), (1, 2): ("excluded", "")}
    ledger = _ledger(draft, content)
    assert ledger.needs_review == 0 and ledger.excluded == 1
    assert next(item for item in ledger.items if item.item_id.endswith("row:2")).reason == "Left out in this file's row review."
    # Without the section there is no finished decision to lean on.
    gone = _change(draft, "work_orders", extra_tables=())
    assert set(_rows(gone, content).values()) == {("review", "")}


def test_a_review_changed_afterwards_asks_again_for_the_changed_row_only(tmp_path, monkeypatch):
    draft, content = _published("row list", tmp_path, monkeypatch)
    bundle = flow.saved_bundle(draft, content.source.id, "workorders")
    changed = _review_again(draft, content, bundle, changes={"status": "Pending"})
    assert _rows(changed, content) == {(1, 1): ("review", ""), (1, 2): ("applied", "work_orders")}
    # A split into Activity and Maintenance answers for the review it was made from as a whole.
    draft, content = _published("maintenance", tmp_path, monkeypatch)
    bundle = flow.saved_bundle(draft, content.source.id, "workorders")
    changed = _review_again(draft, content, bundle, changes={"status": "Pending"})
    assert set(_rows(changed, content).values()) == {("review", "")}


def test_damaged_or_foreign_reviews_settle_nothing(tmp_path, monkeypatch):
    draft, content = _published("row list", tmp_path, monkeypatch)
    text, = draft.source_row_reviews
    elsewhere = replace(PROFILE.facilities[1], key="gamma", title="Example Gamma", aliases=("Gamma",))
    for changed in (replace(draft, source_row_reviews=(text.replace("A-102", "A-1O2", 1),)),
                    replace(draft, source_row_reviews=(text[:-1],)), replace(draft, source_row_reviews=()),
                    replace(draft, period=replace(draft.period, month=10)),
                    replace(draft, profile=replace(PROFILE, facilities=(PROFILE.facilities[0], elsewhere)))):
        assert set(_rows(changed, content).values()) == {("review", "")}


def _add(draft, raw, name):
    content, _ = sources.ingest(PROFILE, name, raw)
    draft = replace(draft, sources=(*draft.sources, content.source))
    bundle = flow.prepare_bundle(draft, content)
    return flow.store_bundle(draft, bundle), content, bundle


def _use(draft, bundle):
    return flow.publish_bundle(draft, bundle, expected_revision=flow.revision(bundle),
                               expected_block=_prints(draft)["work_orders"])


@pytest.mark.parametrize("winner", ("same order", "existing", "incoming"))
def test_an_order_another_file_supplies_is_settled_in_both_files(tmp_path, monkeypatch, winner):
    draft, first = _published("row list", tmp_path, monkeypatch)
    raw = WORK_ORDERS + b"\n" if winner == "same order" else WORK_ORDERS.replace(b"2026-11-06,Closed", b"2026-11-06,Open")
    draft, second, bundle = _add(draft, raw, "second-export.csv")
    assert _open(draft, second) == 3
    conflict = next((c for c in flow.cross_source_candidates(draft, bundle) if c.kind == "conflict"), None)
    assert bool(conflict) == (winner != "same order")
    if conflict:
        draft = flow.record_cross_source_decision(draft, bundle, conflict.binding, winner,
                                                  expected_revision=flow.revision(bundle))
        bundle = flow.saved_bundle(draft, second.source.id, "workorders")
    draft = _use(draft, bundle)
    used, other = (second, first) if winner == "incoming" else (first, second)
    assert _rows(draft, used)[1, 1] == ("applied", "work_orders") and _rows(draft, other)[1, 1] == ("excluded", "")
    assert _rows(draft, first)[1, 2] == ("applied", "work_orders") and _rows(draft, second)[1, 2] == ("excluded", "")
    assert _open(draft, first) == _open(draft, second) == 0
    # Once the supplying list is gone, the other file's row is a question again.
    table = next(table for table in _block(draft, "work_orders").extra_tables
                 if table.reference == sources.source_reference(first.source, 1) and table.columns[0] == "Work order")
    without = _change(draft, "work_orders", extra_tables=tuple(
        item for item in _block(draft, "work_orders").extra_tables if item is not table))
    assert _rows(without, second)[1, 2] == ("review", "")


def _book(*sheets):
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets:
        sheet = book.create_sheet(title)
        for row in rows:
            sheet.append(row)
    data = BytesIO()
    book.save(data)
    return data.getvalue()


def test_a_sheet_left_out_as_a_whole_is_settled_with_its_page(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    orders = [line.split(",") for line in WORK_ORDERS.decode().splitlines()]
    notes = (("Reference", "Remark"), ("K-1", "Synthetic remark"), ("K-2", "Another remark"))
    draft, content = _draft("synthetic-book.xlsx", _book(("Orders", orders), ("Notes", notes)))
    bundle = flow.group_decisions(flow.prepare_bundle(draft, content), 1, omitted=True)
    draft = _use(flow.store_bundle(draft, bundle), bundle)
    rows = _rows(draft, content)
    assert {row for row, state in rows.items() if state == ("applied", "work_orders")} == {(1, 1), (1, 2)}
    assert {row for row, state in rows.items() if state == ("excluded", "")} == {(2, 1), (2, 2)}
    assert _open(draft, content) == 0
    pages = {item.page: item.state for item in _ledger(draft, content).items if item.kind == "text"}
    assert pages == {1: "applied", 2: "excluded"}


def test_year_grids_settle_the_orders_they_count_and_no_others(tmp_path, monkeypatch):
    draft, content, bundle, *_ = prepared_grid(tmp_path, monkeypatch)
    assert set(_rows(draft, content).values()) == {("review", "")}
    draft = apply_grid(draft, bundle)
    # Nobody confirmed the other site's months, so its order is in no number.
    assert _rows(draft, content) == {(1, 1): ("applied", "work_orders"), (1, 2): ("review", "")}
    tables = _block(draft, "work_orders").extra_tables
    edited = tuple(replace(table, rows=tuple((row[0], *("9" for _ in row[1:])) for row in table.rows))
                   if table.columns[0] == "Non-PM Closed" else table for table in tables)
    assert set(_rows(_change(draft, "work_orders", extra_tables=edited), content).values()) == {("review", "")}


def test_an_order_outside_the_grids_twelve_months_is_settled_without_a_place(tmp_path, monkeypatch):
    from app.monthly_report_rolling_workflow import rolling_months
    draft, content, bundle, *_ = prepared_grid(tmp_path, monkeypatch)
    row = flow.restored_group(bundle, bundle["groups"][0]).rows[1]
    earlier = flow.change_row(bundle, 0, row.key, {"work_date": "2024-12-12"})
    assert "2024-12" not in rolling_months(draft.period)
    draft = flow.store_bundle(draft, earlier, expected_revision=flow.revision(bundle))
    draft = apply_grid(draft, earlier)
    assert _rows(draft, content) == {(1, 1): ("applied", "work_orders"), (1, 2): ("excluded", "")}
    assert _open(draft, content) == 0


def test_training_sessions_history_and_left_out_rows_are_all_settled(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    draft, value = selected(*prepared_training(training_report()))
    content = sources.ingest(draft.profile, "training.csv", sources.source_bytes(draft.profile, draft.sources[0]))[0]
    content = replace(content, source=draft.sources[0])
    assert _open(draft, content) == 4
    accepted = publish_training(draft, value)
    assert _rows(accepted, content) == {(1, 1): ("applied", "training_summary"), (1, 2): ("applied", "training_summary"),
                                        (1, 3): ("excluded", "")}
    assert _open(accepted, content) == 0
    # Only the edited session asks again; a review changed since asks for all its rows.
    block = accepted.blocks[0]
    edited = replace(accepted, blocks=(replace(block, extra_tables=tuple(
        replace(table, rows=(("Renamed drill", *table.rows[0][1:]),)) if table.columns[0] == "Training" else table
        for table in block.extra_tables)),))
    assert _rows(edited, content)[1, 1] == ("review", "") and _rows(edited, content)[1, 2][0] == "applied"
    saved = training.saved_review(accepted, accepted.sources[0], 1)
    row = training.restore_training_review(saved["record"]).rows[0]
    changed = training.change_row(accepted, saved, row.key, {"Hours": "1.25"})
    waiting = training.store_review(accepted, changed, training.revision(saved))
    assert set(_rows(waiting, content).values()) == {("review", "")}


@pytest.mark.parametrize("year", (2026, 2025))
def test_yearly_training_requirements_are_settled_in_the_words_they_are_printed(tmp_path, monkeypatch, year):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    raw = b"Team member,Site,Safety,Ladders\nAlice,Synthetic North,Completed,\nBob,Synthetic North,Pending,Completed\n"
    draft = training_report(raw)
    value = training.prepare_review(draft, draft.sources[0], 1, year)
    draft = training.store_review(draft, value)
    content = replace(sources.ingest(draft.profile, "training.csv", raw)[0], source=draft.sources[0])
    options = {} if year == 2026 else {"carry_prior": True}
    accepted = publish_training(draft, value, **options)
    printed = accepted.blocks[0].extra_tables[0].rows
    assert ("Completed" in printed[0]) == (year == 2026)
    assert set(_rows(accepted, content).values()) == {("applied", "training_summary")} and _open(accepted, content) == 0


def test_reviewed_invoices_are_settled_until_one_is_edited(monkeypatch):
    draft, block, before, content, _ = prepared_receivables(monkeypatch)
    content = replace(content, source=replace(content.source, page_texts=("\n".join(
        "\t".join(row) for row in (content.tables[0].columns, *content.tables[0].rows)),)))
    assert set(_rows(replace(before, sources=(content.source,)), content).values()) == {("review", "")}
    draft = replace(draft, sources=(content.source,), blocks=(block,))
    assert set(_rows(draft, content).values()) == {("applied", "accounts_receivable")} and _open(draft, content) == 0
    edited = replace(draft, blocks=(replace(block, rows=(*block.rows[:2], (*block.rows[2][:2], "Paid"))),))
    assert [state for state, _ in _rows(edited, content).values()] == ["applied", "applied", "review"]


@pytest.mark.parametrize("destination", ("activity_summary", "equipment_issues"))
def test_inspection_readings_are_settled_in_the_section_they_went_to(evidence, destination):  # noqa: F811
    from app import monthly_report_inspection_review as review
    from app.monthly_report_model import ResolvedBlock, default_sections
    draft, _ = evidence
    rows = tuple(("Demo North", f"DRIVE-{n}", "2026-11-12", str(20 + n), "Hz", "Inspected") for n in (1, 2, 3))
    content, _ = sources.ingest(draft.profile, "synthetic.xlsx", workbook(rows))
    draft = replace(draft, sources=(content.source,), blocks=(ResolvedBlock(destination, "This month"),), sections=tuple(
        replace(section, included=section.key in ("activity", "issues")) for section in default_sections()))
    value = review.begin(draft, (content,))
    for group in review.validate(draft, (content,), value).groups:
        row = group.options[0][0]
        value = review.decide(draft, (content,), value, group=review.group_key(group), choice=row.key,
                              included=row.equipment != "DRIVE-2", values=row_values(row), confirmed=True)
    draft = review.save(draft, (content,), value)
    assert set(_rows(draft, content).values()) == {("review", "")}
    draft = review.publish(draft, (content,), value, expected_revision=review.revision(value), confirmed=True,
                           expected_block=draft.blocks[0].fingerprint, destination=destination)
    assert _rows(draft, content) == {(1, 1): ("applied", destination), (1, 2): ("excluded", ""),
                                     (1, 3): ("applied", destination)}
    assert _open(draft, content) == 0
    assert set(_rows(replace(draft, omitted_sections=("activity", "issues")), content).values()) == {("review", "")}


def _word(heading, *rows, title):
    document = Document()
    document.add_heading(heading, 1)
    table = document.add_table(rows=0, cols=len(rows[0]))
    cells = table.add_row().cells
    cells[0].merge(cells[-1]).text = title
    for row in rows:
        for cell, text in zip(table.add_row().cells, row):
            cell.text = text
    data = BytesIO()
    document.save(data)
    return data.getvalue()


@pytest.mark.parametrize("route", ("row list", "maintenance", "service calls"))
def test_a_reviewed_word_table_is_settled_with_its_title_and_heading(tmp_path, monkeypatch, route):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    calls = route == "service calls"
    rows = [line.split(",") for line in (CALLS if calls else WORK_ORDERS).decode().splitlines()]
    heading, title = (("5 Maintenance Schedule / In-House Maintenance", "Service Calls") if calls else
                      ("2 Monthly Activity Summary", "Work Order Status"))
    draft, content = _draft("synthetic-orders.docx", _word(heading, *rows, title=title))
    table, = content.docx_tables
    bundle = flow.prepare_bundle(draft, content, kind="maintenance" if calls else "workorders")
    for index in range(len(bundle["groups"])):
        bundle = flow.group_decisions(bundle, index, omitted=False, omit_unmatched=True, financial=True, layout=True)
    before = _open(draft, content)
    draft = flow.store_bundle(draft, bundle)
    if route == "maintenance":
        draft = publish_maintenance(draft, bundle, index=0, confirmed=True, expected_blocks=_prints(draft),
                                    expected_revision=flow.revision(bundle))
    else:
        draft = flow.publish_bundle(draft, bundle, expected_revision=flow.revision(bundle),
                                    expected_block=_prints(draft)["service_calls" if calls else "work_orders"])
    settled = {row: state for (number, row), (state, _) in _rows(draft, content).items() if number == table.item_number}
    assert [settled[3], settled[4]] == ["applied", "applied"]
    # The split says nothing about a title it never read; the list was inserted as a whole.
    assert [settled[1], settled[2]] == (["review"] * 2 if route == "maintenance" else ["excluded"] * 2)
    assert _open(draft, content) == before - (2 if route == "maintenance" else 5)  # Two or four rows, and their item.
    brief, full = _ledger(draft, content, include_word_rows=False), _ledger(draft, content)
    assert (brief.applied, brief.excluded, brief.needs_review) == (full.applied, full.excluded, full.needs_review)


def test_equal_rows_need_one_place_each(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    line = WORK_ORDERS.splitlines(keepends=True)[1]
    draft, content = _draft("repeated.csv", WORK_ORDERS + line)
    bundle = flow.prepare_bundle(draft, content)
    first, _, repeated = flow.restored_group(bundle, bundle["groups"][0]).rows
    bundle = flow.change_row(bundle, 0, repeated.key, {}, excluded=True)
    draft = _use(flow.store_bundle(draft, bundle), bundle)
    assert [state for state, _ in _rows(draft, content).values()] == ["applied", "applied", "excluded"]
    # Shown twice, both stand for themselves; the third place in the report is nobody's.
    twice = tuple(replace(table, rows=(*table.rows, table.rows[0])) if table.columns[0] == "Work order" else table
                  for table in _block(draft, "work_orders").extra_tables)
    assert [state for state, _ in _rows(_change(draft, "work_orders", extra_tables=twice), content).values()] == [
        "applied", "applied", "excluded"]


def test_a_page_that_says_more_than_its_table_stays_open(tmp_path, monkeypatch):
    draft, content = _published("row list", tmp_path, monkeypatch)
    rows = {(1, 1): source_rows.Settled("work_orders", ""), (1, 2): source_rows.Settled("", "")}
    assert source_rows.settled_pages(content.source, content, rows) == {
        1: source_rows.Settled("work_orders", "Every row of this table is settled.")}
    more = replace(content.source, page_texts=(content.source.page_texts[0] + "\nCall the vendor.",))
    assert source_rows.settled_pages(more, content, rows) == {}
    assert source_rows.settled_pages(content.source, content, {(1, 1): rows[1, 1]}) == {}


def test_an_empty_row_is_nobodys_question(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    rows = (("Reference", "Remark"), ("K-1", "Synthetic remark"), (None, " "), ("K-2", "Another remark"))
    draft, content = _draft("synthetic-notes.xlsx", _book(("Notes", rows)))
    states = [state for state, _ in _rows(draft, content).values()]
    assert states.count("review") == 2 and set(states) <= {"review", "excluded"}


def test_the_large_files_review_is_read_once(tmp_path, monkeypatch):
    draft, content = _published("row list", tmp_path, monkeypatch)
    source_rows._saved_parts.cache_clear()
    reads = []
    original = flow._validate
    monkeypatch.setattr(flow, "_validate", lambda *args: reads.append(1) or original(*args))
    assert _open(draft, content) == _open(draft, content) == 0
    source_manifest(draft, content.source, content)
    assert len(reads) == 1


def test_files_without_a_review_are_not_looked_into(monkeypatch):
    source = ReportSource("a" * 64, "plain.csv", "a" * 64, ".csv", page_texts=("Name\tNote\nAda\tSynthetic",))
    content = sources.SourceContent(source, (ReportTable(("Name", "Note"), (("Ada", "Synthetic"),), ""),))
    draft = replace(_plain_draft(), sources=(source,), source_row_reviews=("not a review", "b" * 64))
    monkeypatch.setattr(source_rows, "_saved_parts", lambda *_: pytest.fail("no review names this file"))
    assert source_rows.settled_rows(draft, source, content, uses=(), accepted=()) == {}


def _plain_draft():
    from app.monthly_report_model import synthetic_draft, synthetic_profiles, ReportPeriod
    return synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
