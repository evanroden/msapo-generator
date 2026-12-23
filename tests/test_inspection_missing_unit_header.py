"""Synthetic inspections with a missing unit column remain review-only."""
from dataclasses import replace
from io import BytesIO
from shutil import which

import pymupdf
from openpyxl import Workbook
import pytest

from app import monthly_report_inspection_review as review
from app import monthly_report_sources as sources
from app.monthly_report_inspection_measurements import offers_review, prepare
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

COLUMNS = ('Site', 'Equipment ID', 'Inspection date', 'Reading', 'Note')
ROW = ('Demo North', 'PUMP-1', '2026-11-12', '24', 'Inspected')


def original(kind, row=ROW, columns=COLUMNS):
    if kind == 'xlsx':
        book = Workbook()
        sheet = book.active
        sheet.title = 'Equipment inspections'
        sheet.append(columns)
        sheet.append(row)
        output = BytesIO()
        book.save(output)
        return output.getvalue()
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 30), 'Inspection readings', fontsize=10)
        xs = (30, 110, 195, 285, 365, 560)
        for number, values in enumerate((columns, row)):
            top = 55 + number * 25
            for index, value in enumerate(values):
                page.draw_rect(pymupdf.Rect(xs[index], top, xs[index + 1], top + 25))
                page.insert_text((xs[index] + 3, top + 15), str(value), fontsize=7)
        return doc.tobytes()


@pytest.mark.parametrize('kind', ('xlsx', 'pdf'))
def test_missing_unit_header_is_reviewable_but_never_assumed(kind, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    raw = original(kind)
    content, _ = sources.ingest(profile, 'synthetic.' + kind, raw)
    draft = replace(synthetic_draft(profile, period), sources=(content.source,))
    assert offers_review(content)
    proposal = prepare(draft, (content,))
    assert not proposal.groups and len(proposal.needs_review) == 1
    candidate, = proposal.needs_review
    assert candidate.unit == '' and candidate.issues == ('Unit is missing.',)
    assert candidate.source_sha256 == content.source.sha256
    assert candidate.location == ("'Equipment inspections'!A2:E2" if kind == 'xlsx'
                                  else 'Page 1, table 1, row 2')
    state = review.begin(draft, (content,))
    assert not state['decisions'] and not state['published']
    values = {'equipment': candidate.equipment, 'date': candidate.date,
              'reading': candidate.reading, 'unit': '', 'note': candidate.note}
    with pytest.raises(ValueError, match='needs equipment'):
        review.decide(draft, (content,), state, group=review.unresolved_key(candidate),
                      choice=candidate.key, included=True, values=values, confirmed=True)
    values['unit'] = 'Hz'
    with pytest.raises(ValueError, match='Confirm'):
        review.decide(draft, (content,), state, group=review.unresolved_key(candidate),
                      choice=candidate.key, included=True, values=values, confirmed=False)
    decision = review.decide(draft, (content,), state, group=review.unresolved_key(candidate),
                             choice=candidate.key, included=True, values=values, confirmed=True)
    assert decision['decisions'][0]['values']['unit'] == 'Hz'
    assert sources.source_bytes(profile, content.source) == raw


@pytest.mark.parametrize('kind', ('xlsx', 'pdf'))
@pytest.mark.parametrize('site, day', (('Other site', '2026-11-12'), ('Demo North', '2026-10-12')))
def test_missing_unit_does_not_bypass_foreign_site_or_period(kind, site, day, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    row = (site, 'PUMP-1', day, '24', 'Inspected')
    content, _ = sources.ingest(profile, 'synthetic.' + kind, original(kind, row=row))
    draft = replace(synthetic_draft(profile, period), sources=(content.source,))
    proposal = prepare(draft, (content,))
    candidate, = proposal.needs_review
    state = review.begin(draft, (content,))
    values = {'equipment': candidate.equipment, 'date': candidate.date,
              'reading': candidate.reading, 'unit': 'Hz', 'note': candidate.note}
    with pytest.raises(ValueError, match='scope or financial'):
        review.decide(draft, (content,), state, group=review.unresolved_key(candidate),
                      choice=candidate.key, included=True, values=values, confirmed=True)


@pytest.mark.parametrize('kind', ('xlsx', 'pdf'))
def test_missing_unit_does_not_bypass_payment_hold(kind, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    row = (*ROW[:-1], 'Remittance: bank account 12345678')
    content, _ = sources.ingest(profile, 'synthetic.' + kind, original(kind, row=row))
    draft = replace(synthetic_draft(profile, period), sources=(content.source,))
    candidate, = prepare(draft, (content,)).needs_review
    assert any('financial' in issue or 'payment' in issue for issue in candidate.issues)
    values = {'equipment': candidate.equipment, 'date': candidate.date,
              'reading': candidate.reading, 'unit': 'Hz', 'note': 'Inspected'}
    with pytest.raises(ValueError, match='scope or financial'):
        review.decide(draft, (content,), review.begin(draft, (content,)),
                      group=review.unresolved_key(candidate), choice=candidate.key,
                      included=True, values=values, confirmed=True)


def test_missing_unit_pdf_table_is_not_automatically_routed_as_prose(tmp_path, monkeypatch):
    from app import monthly_report_structured_uploads as structured
    from app.monthly_report_inspection_measurements import inspection_table_page
    from app.monthly_report_model import ResolvedBlock
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, 'synthetic.pdf', original('pdf'))
    assert inspection_table_page(content.source.page_texts[0])
    block = ResolvedBlock('activity_summary', 'This month', text='Existing note.')
    result = structured.native_update((content,), 'activity_summary', block)
    assert result.text == block.text


@pytest.mark.skipif(which('libreoffice') is None, reason='real PDF renderer unavailable')
@pytest.mark.parametrize('kind', ('xlsx', 'pdf'))
def test_explicitly_corrected_unit_reaches_word_and_pdf(kind, tmp_path, monkeypatch):
    from docx import Document
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import ResolvedBlock, default_sections
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    content, _ = sources.ingest(profile, 'synthetic.' + kind, original(kind))
    sections = tuple(replace(section, included=section.key == 'activity') for section in default_sections())
    draft = replace(synthetic_draft(profile, period), sources=(content.source,), sections=sections,
                    synthetic=False, blocks=(ResolvedBlock('activity_summary', 'This month', text='Synthetic activity.'),))
    candidate, = prepare(draft, (content,)).needs_review
    values = {'equipment': candidate.equipment, 'date': candidate.date,
              'reading': candidate.reading, 'unit': 'Hz', 'note': candidate.note}
    state = review.decide(draft, (content,), review.begin(draft, (content,)),
                          group=review.unresolved_key(candidate), choice=candidate.key,
                          included=True, values=values, confirmed=True)
    saved = review.save(draft, (content,), state)
    published = review.publish(saved, (content,), state, expected_revision=review.revision(state),
                               expected_block=saved.blocks[0].fingerprint, confirmed=True)
    result = generate_report(published, acknowledged_fingerprint=published.fingerprint)
    assert result.docx and result.pdf, result.pdf_error
    word = Document(BytesIO(result.docx))
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    assert all(value in cells for value in ('PUMP-1', '2026-11-12', '24', 'Hz', 'Inspected'))
    with pymupdf.open(stream=result.pdf, filetype='pdf') as pdf:
        text = '\n'.join(page.get_text() for page in pdf)
    assert all(value in text for value in ('PUMP-1', '2026-11-12', '24', 'Hz', 'Inspected'))


@pytest.mark.parametrize('kind', ('xlsx', 'pdf'))
def test_source_review_ui_requires_explicit_unit_and_inclusion(kind, tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest
    from test_monthly_inspection_review_ui import APP, button
    from app.monthly_report_model import ResolvedBlock, default_sections
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    content, _ = sources.ingest(profile, 'synthetic.' + kind, original(kind))
    sections = tuple(replace(section, included=section.key == 'activity') for section in default_sections())
    draft = replace(synthetic_draft(profile, period), sources=(content.source,), sections=sections,
                    synthetic=False, blocks=(ResolvedBlock('activity_summary', 'This month'),))
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state['test_draft'] = draft
    app.session_state['test_contents'] = (content,)
    app.run()
    assert not app.exception and review.saved(app.session_state['test_draft']) is None
    button(app, 'Review current inspection files').click().run()
    assert not app.exception
    assert not review.saved(app.session_state['test_draft'])['decisions']
    assert any('Unit is missing.' in item.value for item in app.warning)
    unit = next(item for item in app.text_input if item.label == 'Unit')
    assert unit.value == ''
    assert not any(item.label.startswith('Accept these') for item in app.button)
    unit.set_value('Hz')
    button(app, 'Mark reading ready').click().run()
    assert not app.exception
    draft = app.session_state['test_draft']
    assert review.saved(draft)['decisions'][0]['values']['unit'] == 'Hz'
    assert not draft.blocks[0].extra_tables
    button(app, 'Add reviewed inspection tables to Activity').click().run()
    assert not app.exception
    table, = app.session_state['test_draft'].blocks[0].extra_tables
    assert table.rows[0][1:] == ('PUMP-1', '2026-11-12', '24', 'Hz', 'Inspected')


def test_preexisting_review_is_not_silently_extended_by_parser_change(tmp_path, monkeypatch):
    from app import monthly_report_inspection_measurements as measurements
    from app.monthly_report_model import ResolvedBlock, default_sections
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    book = Workbook()
    full = book.active
    full.title = 'First inspection'
    full.append(('Site', 'Equipment ID', 'Inspection date', 'Reading', 'Unit', 'Note'))
    full.append(('Demo North', 'PUMP-1', '2026-11-12', '24', 'Hz', 'Inspected'))
    missing = book.create_sheet('Second inspection')
    missing.append(COLUMNS)
    missing.append(('Demo North', 'PUMP-2', '2026-11-12', '25', 'Inspected'))
    raw = BytesIO()
    book.save(raw)
    content, _ = sources.ingest(profile, 'synthetic.xlsx', raw.getvalue())
    sections = tuple(replace(section, included=section.key == 'activity') for section in default_sections())
    draft = replace(synthetic_draft(profile, period), sources=(content.source,), sections=sections,
                    synthetic=False, blocks=(ResolvedBlock('activity_summary', 'This month'),))
    current_columns = measurements._columns
    def old_columns(columns):
        mapping = current_columns(columns)
        return mapping if mapping and mapping['unit'] is not None else None
    with monkeypatch.context() as previous:
        previous.setattr(measurements, '_columns', old_columns)
        old = measurements.prepare(draft, (content,))
        group, = old.groups
        accepted = review.accept_matching(draft, (content,), review.begin(draft, (content,)),
                                          groups=(review.group_key(group),), confirmed=True)
        saved = review.save(draft, (content,), accepted)
        published = review.publish(saved, (content,), accepted, expected_revision=review.revision(accepted),
                                   expected_block=saved.blocks[0].fingerprint, confirmed=True)
    assert [row[1] for table in published.blocks[0].extra_tables for row in table.rows] == ['PUMP-1']
    assert review.check_binding(published) is None
    with pytest.raises(ValueError, match='changed'):
        review.validate(published, (content,), review.saved(published))
    proposal = measurements.prepare(published, (content,))
    assert [row.equipment for row in proposal.needs_review] == ['PUMP-2']
    assert [row[1] for table in published.blocks[0].extra_tables for row in table.rows] == ['PUMP-1']


def test_ambiguous_unit_columns_are_not_guessed(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    columns = ('Site', 'Equipment ID', 'Inspection date', 'Reading', 'Unit', 'Units', 'Note')
    row = ('Demo North', 'PUMP-1', '2026-11-12', '24', 'Hz', 'rpm', 'Inspected')
    content, _ = sources.ingest(profile, 'synthetic.xlsx', original('xlsx', row=row, columns=columns))
    draft = replace(synthetic_draft(profile, period), sources=(content.source,))
    proposal = prepare(draft, (content,))
    assert not proposal.groups and not proposal.needs_review
