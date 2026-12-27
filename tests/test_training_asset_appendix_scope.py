"""Synthetic covered-equipment tables beside Training stay site-scoped."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pymupdf
import pytest

from app.monthly_report_asset_site_scope import asset_scope_issues, scope_asset_tables_to_report
from app import monthly_report_library as library, monthly_report_sources as sources
from app import monthly_report_training_review_flow as training_review
from app.monthly_report_checks import preflight
from app.monthly_report_docx import _build_docx, assemble_docx, generate_report
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import BlockSpec, EmphasizedTable, ReportPeriod, ReportTable, ResolvedBlock, SectionSpec
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_training import EVENT_REF
from app.monthly_report_training_import import restore_training_review
from app.monthly_report_source_scope import correct_scope
from app.monthly_report_setup import new_month_draft
from test_monthly_report_asset_site_scope import NORTH, SOUTH, draft_for, sites
from tests.conftest import requires_libreoffice


TRAINING = SectionSpec('training', '11', 'Training Summary', (BlockSpec('training_summary', 'rich_text'),))
NORTH_ROW = ('North Campus', 'N-01', 'North synthetic equipment finding')
SOUTH_ROW = ('South Campus', 'S-02', 'South synthetic equipment finding')
ASSETS = ReportTable(('Facility', 'Asset ID', 'Condition'), (NORTH_ROW, SOUTH_ROW), 'synthetic:asset-list')
EVENTS = ReportTable(('Topic', 'Date', 'Method', 'Participants', 'Hours'),
                     (('Synthetic completed drill', '2026-11-15', 'Virtual', 'North staff', ''),), EVENT_REF)


def report(*tables, facilities=(NORTH,)):
    block = ResolvedBlock('training_summary', 'This month', text='Synthetic Training notes.',
                          extra_tables=tables)
    return replace(draft_for(facilities, block, scope_type='multi_site' if len(facilities) > 1 else 'individual'),
                   sections=(TRAINING,))


def word_text(raw):
    document = Document(BytesIO(raw))
    return '\n'.join([*(p.text for p in document.paragraphs),
                       *(cell.text for table in document.tables for row in table.rows for cell in row.cells)])


@requires_libreoffice
def test_preview_word_and_pdf_keep_training_and_only_the_selected_asset_site(sites, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    draft = report(EVENTS, ASSETS)
    before = draft.fingerprint
    scoped = scope_asset_tables_to_report(draft)
    assert scoped.blocks[0].extra_tables[0] == EVENTS
    assert scoped.blocks[0].extra_tables[1].rows == (NORTH_ROW,)
    assert draft.blocks[0].extra_tables[1] == ASSETS and draft.fingerprint == before
    assert not asset_scope_issues(draft)
    preview = section_preview_docx(draft, 'training')
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    for raw in (preview, package.docx):
        text = word_text(raw)
        assert text.count('Synthetic completed drill') == 1
        assert text.count('North synthetic equipment finding') == 1
        assert 'South synthetic equipment finding' not in text
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
        assert text.count('Synthetic completed drill') == 1
        assert text.count('North synthetic equipment finding') == 1
        assert 'South synthetic equipment finding' not in text


@pytest.mark.parametrize('site', ['', 'Unknown Hospital'])
def test_unknown_asset_site_blocks_normal_output_and_direct_render_drops_it(sites, site):
    table = replace(ASSETS, rows=(NORTH_ROW, (site, 'X-03', 'Uncertain synthetic equipment')))
    draft = report(EVENTS, table)
    assert any(check.code == 'asset_site_scope' and check.blocking for check in preflight(draft))
    with pytest.raises(ValueError, match='unrecognized or missing site'):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)
    with pytest.raises(ValueError, match='unrecognized or missing site'):
        section_preview_docx(draft, 'training')
    # A caller bypassing preflight cannot print the unscoped row either.
    assert 'Uncertain synthetic equipment' not in word_text(_build_docx(draft))
    assert draft.blocks[0].extra_tables[1] == table


def test_multi_site_and_ordinary_training_tables_remain_intact(sites):
    ordinary = ReportTable(('Facility', 'Topic', 'Status'),
                           (('North Campus', 'Synthetic approved training', 'Completed'),))
    draft = report(EVENTS, ordinary, ASSETS, facilities=(NORTH, SOUTH))
    assert scope_asset_tables_to_report(draft) == draft
    single = scope_asset_tables_to_report(report(EVENTS, ordinary, ASSETS))
    assert single.blocks[0].extra_tables[:2] == (EVENTS, ordinary)
    assert single.blocks[0].extra_tables[2].rows == (NORTH_ROW,)


def test_scope_projection_does_not_move_or_change_the_rfi_appendix(sites):
    original = report(EVENTS, ASSETS)
    rfi_section = SectionSpec('rfi', 'G', 'RFI Matrix', (BlockSpec('rfi_matrix', 'table'),), appendix=True)
    rfi = ResolvedBlock('rfi_matrix', 'This month', rows=(('Synthetic access request', 'Pending'),))
    draft = replace(original, sections=(*original.sections, rfi_section), blocks=(*original.blocks, rfi))
    scoped = scope_asset_tables_to_report(draft)
    assert next(block for block in scoped.blocks if block.key == 'rfi_matrix') == rfi
    assert next(section for section in scoped.sections if section.key == 'rfi') == rfi_section


def test_headerless_continuations_keep_header_and_reviewed_row_emphasis(sites):
    first = EmphasizedTable(ASSETS.columns, (SOUTH_ROW,), 'synthetic:asset-list')
    continuation = EmphasizedTable((), (NORTH_ROW, SOUTH_ROW), 'synthetic:continuation',
                                    bold_rows=((0, NORTH_ROW), (1, SOUTH_ROW)))
    scoped = scope_asset_tables_to_report(report(EVENTS, first, continuation))
    _, header, continuation = scoped.blocks[0].extra_tables
    assert header.columns == ASSETS.columns and not header.rows
    assert continuation.rows == (NORTH_ROW,) and continuation.bold_rows == ((0, NORTH_ROW),)


def test_malformed_continuation_or_duplicate_site_columns_need_review(sites):
    malformed = ReportTable((), (('South Campus', 'S-02'),), 'synthetic:continuation')
    draft = report(ASSETS, malformed)
    assert asset_scope_issues(draft)
    scoped = scope_asset_tables_to_report(draft)
    assert all('S-02' not in str(table.rows) for table in scoped.blocks[0].extra_tables)
    duplicate = ReportTable(('Facility', 'Site', 'Asset ID'), (('North Campus', 'South Campus', 'S-02'),))
    draft = report(duplicate)
    assert asset_scope_issues(draft)
    assert not scope_asset_tables_to_report(draft).blocks[0].extra_tables


@pytest.mark.parametrize('other_site', ['South Campus', 'Unknown Hospital'])
def test_native_template_cannot_restore_an_out_of_scope_asset_row(sites, tmp_path, other_site):
    table = replace(ASSETS, rows=(NORTH_ROW, (other_site, 'S-02', 'Foreign synthetic equipment')))
    source = Document()
    source.add_heading('TRAINING SUMMARY', 1)
    source.add_paragraph('Synthetic Training notes.')
    original_table = source.add_table(rows=3, cols=3)
    for target, values in zip(original_table.rows, (table.columns, *table.rows)):
        for cell, value in zip(target.cells, values):
            cell.text = value
    path = tmp_path / 'synthetic-training-template.docx'
    source.save(path)
    original = path.read_bytes()
    inspection = inspect_docx(path)
    item = next(item for item in inspection.items if item.kind == 'table')
    table = replace(table, reference=f'docx:{inspection.sha256}:{item.id}')
    draft = report(EVENTS, table)
    result = word_text(build_native_docx(draft, path, section_key='training'))
    assert 'North synthetic equipment finding' in result
    assert 'Foreign synthetic equipment' not in result
    assert path.read_bytes() == original


@requires_libreoffice
def test_reviewed_completion_and_scoped_assets_survive_reopen_without_inventing_training(sites, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    raw = (b'Topic,Date,Method,Participants,Hours,Status,Site\n'
           b'Synthetic reviewed drill,2026-11-15,Virtual,North staff,,Completed,North Campus\n'
           b'Synthetic agenda,2026-11-17,Virtual,North staff,,Scheduled,North Campus\n'
           b'Synthetic foreign drill,2026-11-18,Virtual,South staff,2,Completed,South Campus\n'
           b'Synthetic prior drill,2026-10-12,Virtual,North staff,1,Completed,North Campus\n')
    draft = report(ASSETS)
    content, _ = sources.ingest(draft.profile, 'synthetic-training.csv', raw)
    source = correct_scope(content.source, draft.profile, (NORTH.key,))
    draft = replace(draft, sources=(source,))
    review = training_review.prepare_review(draft, source, 1)
    draft = training_review.store_review(draft, review)
    previous = training_review.revision(review)
    for row in restore_training_review(review['record']).rows[1:]:
        review = training_review.change_row(draft, review, row.key, {'Training': row.values[0]}, excluded=True)
    draft = training_review.store_review(draft, review, previous)
    draft = training_review.publish_review(draft, review, expected_revision=training_review.revision(review),
                                           expected_block=draft.blocks[0].fingerprint)
    saved = library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period).draft
    assert reopened == saved.draft and sources.source_bytes(draft.profile, source) == raw
    assert any(not check.blocking for check in preflight(reopened))
    preview = section_preview_docx(reopened, 'training')
    package = generate_report(reopened, acknowledged_fingerprint=reopened.fingerprint)
    assert package.pdf, package.pdf_error
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    for text in (word_text(preview), word_text(package.docx), pdf_text):
        assert text.count('Synthetic reviewed drill') == 1
        assert text.count('North synthetic equipment finding') == 1
        assert not any(value in text for value in ('Synthetic agenda', 'Synthetic foreign drill',
                                                     'Synthetic prior drill', 'South synthetic equipment finding'))
    events = next(table for table in reopened.blocks[0].extra_tables if table.reference == EVENT_REF)
    assert events.rows[0][-1] == ''  # Missing hours are not replaced by zero.
    following = new_month_draft(reopened, ReportPeriod(2026, 12))
    assert not any(table.reference == EVENT_REF for block in following.blocks for table in block.extra_tables)
    changed_assets = replace(ASSETS, rows=(NORTH_ROW, replace_row(SOUTH_ROW)))
    changed = replace(reopened, blocks=tuple(
        replace(block, extra_tables=tuple(changed_assets if table.reference == ASSETS.reference else table
                                          for table in block.extra_tables))
        if block.key == 'training_summary' else block for block in reopened.blocks))
    assert changed.fingerprint != reopened.fingerprint
    with pytest.raises(ValueError, match='Acknowledge the warnings'):
        generate_report(changed, acknowledged_fingerprint=reopened.fingerprint)


def replace_row(row):
    return (*row[:-1], row[-1] + ' revised')


ISSUES = SectionSpec('issues', '8', 'Equipment Performance Issues',
                     (BlockSpec('equipment_issues', 'rich_text', True),))
BANDED_ASSETS = ReportTable(('Asset ID', 'Condition'), (
    ('North Campus', ''), NORTH_ROW[1:], ('NEW EQUIPMENT', ''),
    ('N-03', 'North synthetic new equipment'),
    ('South Campus', ''), SOUTH_ROW[1:]), 'synthetic:banded-asset-list')


def issues_report(*tables, facilities=(NORTH,)):
    block = ResolvedBlock('equipment_issues', 'This month', text='Synthetic performance notes.',
                          extra_tables=tables)
    return replace(draft_for(facilities, block,
                             scope_type='multi_site' if len(facilities) > 1 else 'individual'),
                   sections=(ISSUES,))


def test_banded_asset_appendix_under_training_stays_site_scoped(sites):
    draft = report(EVENTS, BANDED_ASSETS)
    assert not asset_scope_issues(draft)
    scoped = scope_asset_tables_to_report(draft)
    assert scoped.blocks[0].extra_tables[0] == EVENTS
    assert scoped.blocks[0].extra_tables[1].rows == (
        ('North Campus', ''), NORTH_ROW[1:], ('NEW EQUIPMENT', ''),
        ('N-03', 'North synthetic new equipment'))
    assert draft.blocks[0].extra_tables[1] == BANDED_ASSETS
    multi = scope_asset_tables_to_report(report(BANDED_ASSETS, facilities=(NORTH, SOUTH)))
    assert multi.blocks[0].extra_tables[0].rows == BANDED_ASSETS.rows


@pytest.mark.parametrize('rows', [
    (('NEW EQUIPMENT', ''), NORTH_ROW[1:]),
    (('N-01', ''), ('N-02', 'North synthetic equipment finding')),
])
def test_report_local_asset_table_without_campus_evidence_stays_intact(sites, rows):
    # A category band or an asset row with an empty condition is not campus
    # evidence: without a site column or campus band this is the report's
    # own asset list, so nothing blocks and no row is dropped.
    table = replace(BANDED_ASSETS, rows=rows)
    draft = report(EVENTS, table)
    assert not asset_scope_issues(draft)
    assert not any(check.code == 'asset_site_scope' and check.blocking
                   for check in preflight(draft))
    assert scope_asset_tables_to_report(draft) == draft
    text = word_text(_build_docx(draft))
    assert all(row[0] in text for row in rows)


@pytest.mark.parametrize('rows', [
    (('N-01', 'Unattributed synthetic equipment'), ('North Campus', ''), NORTH_ROW[1:]),
    (('Mystery Annex', ''), ('X-05', 'Uncertain synthetic equipment')),
])
def test_banded_asset_appendix_with_unknown_site_needs_review(sites, rows):
    table = replace(BANDED_ASSETS, rows=rows)
    draft = report(table)
    assert any(check.code == 'asset_site_scope' and check.blocking for check in preflight(draft))
    # A caller bypassing preflight cannot print the unscoped rows either.
    scoped = scope_asset_tables_to_report(draft)
    assert all('synthetic equipment' not in str(row) or 'North synthetic' in str(row)
               for table in scoped.blocks[0].extra_tables for row in table.rows)
    assert draft.blocks[0].extra_tables[0] == table


def test_asset_appendix_in_equipment_performance_stays_site_scoped(sites):
    draft = issues_report(ASSETS, BANDED_ASSETS)
    assert not asset_scope_issues(draft)
    scoped = scope_asset_tables_to_report(draft)
    assert scoped.blocks[0].extra_tables[0].rows == (NORTH_ROW,)
    assert SOUTH_ROW[1] not in str(scoped.blocks[0].extra_tables[1].rows)
    assert draft.blocks[0].extra_tables == (ASSETS, BANDED_ASSETS)
    unknown = issues_report(replace(ASSETS, rows=(NORTH_ROW, ('', 'X-03', 'Uncertain synthetic equipment'))))
    assert any(check.code == 'asset_site_scope' and check.blocking for check in preflight(unknown))
    assert 'Uncertain synthetic equipment' not in str(scope_asset_tables_to_report(unknown).blocks)


@pytest.mark.parametrize('heading,slot', [
    ('11 Training Summary', 'training_summary'),
    ('8 Equipment Performance Issues', 'equipment_issues'),
])
def test_starting_import_retains_empty_asset_appendix_schema_for_editor(tmp_path, heading, slot):
    """Monthly appendix values start fresh, but its schema stays editable (#1640)."""
    from app.monthly_report_model import synthetic_profiles
    from app.monthly_report_private_build import builtin_plans
    from app.monthly_report_sections import section_reviews
    from app.monthly_report_start_import import (
        analyze_starting_report, automatic_section_plans, build_starting_import)
    profile = synthetic_profiles()[0]
    period = ReportPeriod(2026, 12)
    path = tmp_path / 'starting.docx'
    doc = Document()
    doc.add_heading('Demonstration Monthly Report', 0)
    doc.add_paragraph('Monthly Report · November 2026')
    doc.add_paragraph('Sites: Demo North and Demo South')
    doc.add_heading(heading, 1)
    doc.add_paragraph('Synthetic November notes.')
    table = doc.add_table(rows=3, cols=3)
    for row, values in zip(table.rows, (ASSETS.columns, NORTH_ROW, SOUTH_ROW)):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.save(path)
    inspection = inspect_docx(path)
    analysis = analyze_starting_report(inspection, profile, period)
    plans = automatic_section_plans(inspection, analysis)
    ready = builtin_plans(section_reviews(inspection), plans, inspection, analysis.site_relation)
    assert ready is not None
    mapped, _ = build_starting_import(path, inspection, ready, profile=profile, period=period)
    block = next(b for b in mapped.blocks if b.key == slot)
    assert not block.text
    assert [t.columns for t in block.extra_tables] == [ASSETS.columns]
    assert all(not t.rows for t in block.extra_tables)
