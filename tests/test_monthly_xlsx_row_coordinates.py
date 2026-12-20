"""Worksheet row positions come from the original, not parsed-row offsets."""

from dataclasses import replace
from io import BytesIO

from openpyxl import Workbook
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_extraction_coverage import exclude_from_coverage, source_coverage
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_source_manifest import source_manifest


def _workbook():
    book = Workbook()
    sheet = book.active
    sheet.title = "Synthetic's inspections"
    for column, value in enumerate(('Site', 'Equipment', 'Date', 'Reading', 'Unit'), 1):
        sheet.cell(3, column, value)
    for number in (5, 9):
        for column, value in enumerate(('Demo North', 'DRIVE-1', '2026-09-12', '24', 'Hz'), 1):
            sheet.cell(number, column, value)
    other = book.create_sheet('Other synthetic tab')
    other.cell(2, 1, 'Note')
    other.cell(7, 1, 'Unrelated record')
    stream = BytesIO()
    book.save(stream)
    return stream.getvalue()


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = _workbook()
    content, _ = sources.ingest(profile, 'inspection.xlsx', raw)
    return profile, raw, content


def _row_items(profile, content, draft=None):
    draft = draft or replace(synthetic_draft(profile, ReportPeriod(2026, 9)), sources=(content.source,))
    ledger = source_coverage(draft, content.source, content)
    return draft, {item.item_id: item for item in ledger.items if item.kind == 'row'}


def test_sheet_and_physical_rows_survive_blanks_duplicates_and_warm_cache(sample, monkeypatch):
    profile, raw, content = sample
    first, other = content.tables
    assert first.worksheet_header_row == 3 and first.worksheet_row_numbers == (5, 9)
    assert other.worksheet_header_row == 2 and other.worksheet_row_numbers == (7,)
    assert first.rows[0] == first.rows[1]
    draft, items = _row_items(profile, content)
    assert items['table:1:row:1'].location == "'Synthetic''s inspections'!A5:E5"
    assert items['table:1:row:2'].location == "'Synthetic''s inspections'!A9:E9"
    assert items['table:2:row:1'].location == "'Other synthetic tab'!A7:A7"
    manifest = {item.key: item for item in source_manifest(draft, content.source, content).items}
    assert manifest['table:1:row:2'].location == "'Synthetic''s inspections'!A9:E9"
    monkeypatch.setattr(sources, '_spreadsheet', lambda *_: pytest.fail('warm cache decoded again'))
    warm, _ = sources.ingest(profile, 'renamed.xlsx', raw)
    assert warm.tables == content.tables
    assert sources.source_bytes(profile, warm.source) == raw


def test_changed_cached_positions_trigger_a_verified_reparse(sample, monkeypatch):
    profile, raw, content = sample
    cache = sources._path(profile, content.source.sha256, '.json')
    record = library._read(cache)
    record['tables'][0]['worksheet_row_numbers'] = [5, 10]
    library._atomic_write(cache, library._store_json_bytes(record))
    parser, calls = sources._spreadsheet, []
    monkeypatch.setattr(sources, '_spreadsheet', lambda *args: (calls.append(1), parser(*args))[1])
    restored, _ = sources.ingest(profile, 'inspection.xlsx', raw)
    assert calls == [1]
    assert restored.tables[0].worksheet_row_numbers == (5, 9)
    assert sources.source_bytes(profile, restored.source) == raw
    sources.ingest(profile, 'inspection.xlsx', raw)
    assert calls == [1]


def test_legacy_cache_keeps_receipts_but_does_not_invent_row_locations(sample, monkeypatch):
    profile, raw, content = sample
    cache = sources._path(profile, content.source.sha256, '.json')
    record = library._read(cache)
    for table in record['tables']:
        table.pop('worksheet_header_row')
        table.pop('worksheet_row_numbers')
    record.pop('xlsx_row_coordinates_policy', None)
    record['parse_manifest'].pop('xlsx_row_coordinates_sha256')
    library._atomic_write(cache, library._store_json_bytes(record))
    monkeypatch.setattr(sources, '_spreadsheet', lambda *_: pytest.fail('legacy cache decoded again'))
    legacy, _ = sources.ingest(profile, 'inspection.xlsx', raw)
    draft, legacy_items = _row_items(profile, legacy)
    row = legacy_items['table:1:row:1']
    assert row.location == 'Worksheet row location unavailable in this saved extraction.'
    manifest = {item.key: item for item in source_manifest(draft, legacy.source, legacy).items}
    assert manifest[row.item_id].location == row.location
    saved = exclude_from_coverage(draft, row, 'Not part of this synthetic report.', content=legacy)
    _, newer_items = _row_items(profile, content, saved)
    assert newer_items[row.item_id].state == 'excluded'
    assert newer_items[row.item_id].location == "'Synthetic''s inspections'!A5:E5"


def test_invalid_or_missing_coordinates_never_become_source_locations():
    table = sources.SourceTable('Synthetic', ('ID',), (('one',), ('two',)),
                                worksheet_header_row=2, worksheet_row_numbers=(3, 3))
    assert sources.worksheet_row_locations(table) == ()
    assert sources.worksheet_row_locations(replace(table, worksheet_row_numbers=(3,))) == ()
    assert sources.worksheet_row_locations(replace(table, worksheet_header_row=0)) == ()
