from dataclasses import replace

import pytest

from app.monthly_report_model import ReportSource, ResolvedBlock
from app.monthly_report_sources import SourceContent, SourceTable
from app.monthly_report_structured_uploads import mapped_rows, native_update, reader_update, useful_activity


def content(text='', *, suffix='.pdf', tables=(), vision=()):
    return SourceContent(ReportSource('a' * 64, 'source' + suffix, 'a' * 64, suffix,
                                     page_texts=(text,), needs_vision=vision), tables)


@pytest.mark.parametrize('text', ['', 'ENFRA Monthly Report September 2026',
                                 'Signed by: Michael Smith',
                                 'Terms and conditions. Limitation of liability. Governing law.',
                                 'Replaced motor. Total cost $1234'])
def test_activity_omits_boilerplate_and_prices(text):
    assert not useful_activity(text)


def test_activity_preserves_qualifiers_and_human_edits():
    source = content('Inspection findings: motor was not replaced.\nReplacement is scheduled for October.')
    block = native_update((source,), 'activity_summary', ResolvedBlock('activity_summary', 'This month', text='AM notes'))
    assert block.text == 'AM notes\n\nInspection findings: motor was not replaced.\n\nReplacement is scheduled for October.'
    assert len(block.references) == 1


@pytest.mark.parametrize('suffix', ['.xlsx', '.csv', '.docx', '.pdf'])
def test_capital_native_tables_omit_prices(suffix):
    table = SourceTable('Renewals', ('Site', 'Rank', 'Description', 'Cost'), (('Unity', '1', 'Replace boiler', '25000'),))
    source = content('Site\tRank\tDescription\tCost\nUnity\t1\tReplace boiler\t25000', suffix=suffix,
                     tables=(table,) if suffix in {'.xlsx', '.csv'} else ())
    assert mapped_rows(source, 'capital_renewal') == (('Unity', '1', 'Replace boiler', '', ''),)


def test_capital_inspection_date_and_source_are_always_included():
    """#1633 owner decision: Date/Source never drop under the default layout."""
    from app.monthly_report_model import default_sections

    table = SourceTable('Inspection', ('Facility', 'Priority', 'Recommendation', 'Date', 'Source'),
                        (('Unity', '1', 'Replace the synthetic pump seal', '2026-11-14',
                          'Synthetic inspection note'),))
    source = content(tables=(table,), suffix='.csv')
    expected = (('Unity', '1', 'Replace the synthetic pump seal', '2026-11-14',
                 'Synthetic inspection note'),)
    assert mapped_rows(source, 'capital_renewal') == expected
    assert native_update((source,), 'capital_renewal').rows == expected
    spec = next(block for section in default_sections() for block in section.blocks
                if block.key == 'capital_renewal')
    assert [column.title for column in spec.columns] == [
        'Facility', 'Priority', 'Recommendation', 'Date', 'Source']


def test_capital_date_and_source_print_in_preview_word_pdf_and_native_design(tmp_path):
    """A saved three-column design prints Date and Source too."""
    from dataclasses import replace
    from io import BytesIO

    from docx import Document
    import pymupdf

    from app.monthly_report_capital_master import show_date_and_source
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import (
        ReportDraft, ReportPeriod, default_sections, synthetic_profiles)
    from app.monthly_report_native_layout import build_native_docx
    from app.monthly_report_preview import section_preview_docx

    profile = synthetic_profiles()[0]
    sections = tuple(replace(section, included=section.key == 'capital',
                             blocks=tuple(replace(block, columns=block.columns[:3])
                                          if block.key == 'capital_renewal' else block
                                          for block in section.blocks))
                     for section in default_sections())
    row = (profile.facilities[0].title, '1', 'Replace the synthetic pump seal',
           '2026-11-14', 'Synthetic inspection note')
    draft = show_date_and_source(ReportDraft(profile, ReportPeriod(2026, 11), 'Synthetic', sections, (
        ResolvedBlock('capital_renewal', 'This month'),
        ResolvedBlock('end_of_life', 'This month')), synthetic=True))
    draft = replace(draft, blocks=(replace(draft.blocks[0], rows=(row,)), draft.blocks[1]))

    def tables(raw):
        return [[cell.text for cell in item.cells]
                for table in Document(BytesIO(raw)).tables for item in table.rows]

    expected = [['Facility', 'Priority', 'Recommendation', 'Date', 'Source'], list(row)]
    assert tables(section_preview_docx(draft, 'capital')) == expected
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert tables(package.docx) == expected
    if package.pdf:
        with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
            text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
        assert '2026-11-14' in text and 'Synthetic inspection note' in text

    design = Document()
    design.add_heading('9 Priority Capital Renewal List', 1)
    table = design.add_table(rows=2, cols=3)
    for item, values in zip(table.rows, (expected[0][:3], ('Old', '2', 'Old work'))):
        for cell, value in zip(item.cells, values):
            cell.text = value
    path = tmp_path / 'synthetic-design.docx'
    design.save(path)
    assert tables(build_native_docx(draft, path, section_key='capital')) == expected


def test_quotes_never_copy_prices_or_infer_pending_status():
    table = SourceTable('Quotes', ('Company', 'Scope', 'Price'), (('Vendor A', 'Replace pump', '3000'), ('Vendor B', 'Repair for $200', '200')))
    block = native_update((content(tables=(table,)),), 'proposals')
    assert block.rows == (('', 'Vendor A', 'Replace pump', ''),)
    assert not block.asset_hashes


@pytest.mark.parametrize('suffix', ['.pdf', '.docx', '.png'])
def test_reader_scans_accept_values_but_never_quote_images(suffix):
    source = content(suffix=suffix, vision=(1,))
    result, pages = reader_update((source,), 'proposals', {'visual_pages': [[source.source.id, 1]], 'items': [
        {'source': source.source.id, 'page': 1, 'row': ['Unity', 'Vendor', 'Repair pump', 'Pending'], 'include_page': True},
        {'source': source.source.id, 'page': 1, 'row': ['Unity', 'Vendor', 'Repair $100', 'Pending']}]})
    assert result.rows == (('Unity', 'Vendor', 'Repair pump', 'Pending'),)
    assert not pages and not result.asset_hashes


def test_reader_rejects_invented_page_and_native_claim():
    source = content('Inspected pump. Replacement pending.')
    item = {'source': source.source.id, 'page': 1, 'text': 'Replaced pump.', 'row': []}
    with pytest.raises(ValueError, match='not present'):
        reader_update((source,), 'activity_summary', {'items': [item]})
    with pytest.raises(ValueError, match='unknown page'):
        reader_update((source,), 'activity_summary', {'items': [dict(item, page=2)]})


def test_activity_reader_cannot_include_native_priced_page():
    source = content('Inspection completed.\nPrice $400.')
    result, pages = reader_update((source,), 'activity_summary', {'items': [
        {'source': source.source.id, 'page': 1, 'text': 'Inspection completed.', 'row': [], 'include_page': True}]})
    assert result.text == 'Inspection completed.'
    assert not pages


def test_repeat_import_does_not_duplicate_rows_or_text():
    source = content('Inspected motor.')
    first = native_update((source,), 'activity_summary')
    assert native_update((source,), 'activity_summary', first).text == first.text


def test_mixed_price_scope_column_is_not_silently_imported():
    source = content(tables=(SourceTable('Quote', ('Vendor', 'Scope / Cost'), (('V', '5000'),)),))
    assert mapped_rows(source, 'proposals') == ()


def test_repeat_multiple_paragraphs_stays_idempotent():
    source = content('Inspected pump.\nRepaired valve.')
    first = native_update((source,), 'activity_summary')
    assert native_update((source,), 'activity_summary', first).text == first.text


def test_reader_cannot_invent_unread_scanned_values():
    source = content(suffix='.png', vision=(1,))
    block, pages = reader_update((source,), 'proposals', {'items': [
        {'source': source.source.id, 'page': 1, 'row': ['Unity', 'Vendor', 'Repair', 'Pending']}]})
    assert not block.rows and not pages


def test_reader_chunks_large_report_without_changing_page_identity(monkeypatch):
    from dataclasses import replace
    from app import monthly_report_structured_uploads as uploads
    source = content('Inspected motor.')
    source = replace(source, source=replace(source.source, page_texts=('Inspected motor.',) * 45))
    monkeypatch.setattr(uploads, 'reader_request', lambda profile, contents, destination, refs,
                        table_columns=None, *, period=None, corrections=None,
                        accepted_pages=(): refs)
    chunks = uploads.reader_batches(None, (source,), 'activity_summary')
    assert list(map(len, chunks)) == [8, 8, 8, 8, 8, 5]  # #1798 bounded chunks
    assert [page for chunk in chunks for _, page in chunk] == list(range(1, 46))


@pytest.mark.parametrize('text', ['Installed a replacement motor.', 'Calibrated the meter.', 'Restarted the controller.', 'Fixed the valve.', 'The bearing remained under observation this month.', 'Flow: 450 gpm'])
def test_meaningful_activity_is_not_limited_to_completed_repair_verbs(text):
    assert useful_activity(text)


def test_bulk_visual_budget_is_explicit_bounded_and_content_addressed(monkeypatch, tmp_path):
    from app import monthly_report_structured_uploads as uploads
    from app.monthly_report_model import synthetic_profiles
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(uploads, 'MAX_BULK_SOURCE_IMAGES', 2)
    profile = synthetic_profiles()[0]
    uploads.reserve_bulk_image(profile, 'a' * 64, b'page one')
    uploads.reserve_bulk_image(profile, 'a' * 64, b'page one')
    uploads.reserve_bulk_image(profile, 'a' * 64, b'page two')
    with pytest.raises(ValueError, match='allowance'):
        uploads.reserve_bulk_image(profile, 'a' * 64, b'page three')


def test_capital_planning_dates_are_not_inspection_dates():
    table = SourceTable('Inspection',
                        ('Facility', 'Priority', 'Recommendation', 'Target date', 'Source status'),
                        (('Unity', '1', 'Replace the synthetic pump seal', '2028-08-15', 'Open'),))
    rows = mapped_rows(content(tables=(table,), suffix='.csv'), 'capital_renewal')
    assert rows == (("Unity", "1", "Replace the synthetic pump seal", "", ""),)


def test_custom_capital_service_date_column_prefers_exact_heading():
    table = SourceTable('Inspection',
                        ('Facility', 'Priority', 'Recommendation', 'Inspection date', 'Service date'),
                        (('Unity', '1', 'Replace the synthetic pump seal',
                          '2026-11-14', '2026-10-02'),))
    rows = mapped_rows(content(tables=(table,), suffix='.csv'), 'capital_renewal',
                       ('Facility', 'Priority', 'Recommendation', 'Service date', 'Source'))
    assert rows == (('Unity', '1', 'Replace the synthetic pump seal', '2026-10-02', ''),)


PUMP = ('Unity', '1', 'Replace the synthetic pump seal')


def capital_file(*rows, columns=('Facility', 'Priority', 'Recommendation', 'Date', 'Source')):
    return content(tables=(SourceTable('Inspection', columns, rows),), suffix='.csv')


@pytest.mark.parametrize('saved, added, expected', [
    # Read again after an update of the app: the row saved with three cells is the same row.
    ((PUMP,), (*PUMP, '', ''), (PUMP,)),
    ((PUMP,), (*PUMP, '2026-11-14', 'Synthetic note'), ((*PUMP, '2026-11-14', 'Synthetic note'),)),
    (((*PUMP, '2026-11-14', ''),), (*PUMP, '2026-11-14', 'Synthetic note'), ((*PUMP, '2026-11-14', 'Synthetic note'),)),
    # Of two rows with the same words, the one with this date gains the source.
    ((PUMP, (*PUMP, '2026-11-14', '')), (*PUMP, '2026-11-14', 'Synthetic note'),
     (PUMP, (*PUMP, '2026-11-14', 'Synthetic note'))),
    # What someone entered stays, and nothing prints twice.
    (((*PUMP, '2026-11-20', 'Corrected'),), (*PUMP, '', ''), ((*PUMP, '2026-11-20', 'Corrected'),)),
    # A source from one row and a date from another are never joined into one inspection.
    (((*PUMP, '', 'Synthetic visit'),), (*PUMP, '2026-11-14', ''),
     ((*PUMP, '', 'Synthetic visit'), (*PUMP, '2026-11-14', ''))),
    # Another inspection of the same item is a row of its own.
    (((*PUMP, '2026-10-02', ''),), (*PUMP, '2026-11-14', ''), ((*PUMP, '2026-10-02', ''), (*PUMP, '2026-11-14', ''))),
    # Every other difference makes another row too.
    ((('Unity', '2', PUMP[2]),), (*PUMP, '', ''), (('Unity', '2', PUMP[2]), (*PUMP, '', ''))),
])
@pytest.mark.parametrize('reader', ['native', 'document reader'])
def test_a_capital_row_added_again_only_gains_the_date_or_source_it_lacks(saved, added, expected, reader):
    block = ResolvedBlock('capital_renewal', 'This month', rows=saved)
    if reader == 'native':
        def add(block):
            return native_update((capital_file(added),), 'capital_renewal', block)
    else:
        source = content(' '.join(added), suffix='.pdf')
        def add(block):
            return reader_update((source,), 'capital_renewal', {'items': [
                {'source': source.source.id, 'page': 1, 'row': list(added)}]}, block)[0]
    once = add(block)
    assert once.rows == expected
    # The same file once more changes nothing, so an approval given in between stays.
    reviewed = replace(once, reviewed_fingerprint=once.fingerprint)
    assert add(reviewed) is reviewed


def test_two_inspections_in_one_file_both_stay():
    first, second = (*PUMP, '2026-10-02', 'Visit A'), (*PUMP, '2026-11-14', 'Visit B')
    block = native_update((capital_file(first, second),), 'capital_renewal')
    assert block.rows == (first, second)
    # Also where the report has both already, one of them without its date; in any order.
    saved = replace(block, rows=(PUMP, (*PUMP, '2026-11-14', '')))
    for rows in ((first, second), (second, first)):
        assert native_update((capital_file(*rows),), 'capital_renewal', saved).rows == (first, second)


@pytest.mark.parametrize('saved, in_file, placed', [
    # A row saved before the table had the two columns, from a file without them.
    (PUMP, PUMP, True), ((*PUMP, '', ''), PUMP, True),
    # Someone added the date or source by hand.
    ((*PUMP, '2026-11-14', 'Typed note'), PUMP, True),
    ((*PUMP, '2026-11-14', 'Synthetic note'), (*PUMP, '2026-11-14', 'Synthetic note'), True),
    # The report still lacks what the file says, or says something else.
    (PUMP, (*PUMP, '2026-11-14', 'Synthetic note'), False),
    ((*PUMP, '2026-11-14', ''), (*PUMP, '2026-11-14', 'Synthetic note'), False),
    ((*PUMP, '2026-11-20', 'Synthetic note'), (*PUMP, '2026-11-14', 'Synthetic note'), False),
    (('Unity', '1', 'Another recommendation'), PUMP, False),
])
def test_the_file_list_names_a_capital_row_whose_date_or_source_is_missing(saved, in_file, placed):
    assert _placed((saved,), (in_file,)) == [placed]


@pytest.mark.parametrize('order', (1, -1))
def test_the_file_list_gives_each_capital_row_its_own_place(order):
    # The date of the first row was typed in; both rows of the file are in the report.
    saved = ((*PUMP, '2026-11-14', 'Synthetic note'), (*PUMP, '2026-10-02', 'Typed note'))
    assert _placed(saved, ((*PUMP, '', ''), (*PUMP, '2026-11-14', ''))[::order]) == [True, True]


def _placed(saved, in_file):
    """Which rows of an uploaded capital list the report shows."""
    from app.monthly_report_model import (
        Facility, ReportDraft, ReportPeriod, ReportProfile, default_sections)
    from app.monthly_report_source_manifest import source_manifest
    from app.monthly_report_source_scope import correct_scope
    from app.monthly_report_sources import source_reference
    profile = ReportProfile('Synthetic contract', 'unity', 'Synthetic report', (Facility('unity', 'Unity'),))
    source = correct_scope(ReportSource('b' * 64, 'synthetic-capital.csv', 'b' * 64, '.csv',
                                        classification='Vendor service', service_date='2026-11-07',
                                        page_texts=('Synthetic capital list',)), profile, facilities=('unity',))
    titles = ('Facility', 'Priority', 'Recommendation', 'Date', 'Source')[:len(in_file[0])]
    file = SourceContent(source, (SourceTable('Inspection', titles, in_file),))
    section = next(section for section in default_sections() if section.key == 'capital')
    block = ResolvedBlock('capital_renewal', 'This month', rows=saved, references=(source_reference(source, 1),))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), 'Synthetic Reviewer', (section,), (block,),
                        sources=(source,), synthetic=True)
    return [item.status == 'extracted' for item in source_manifest(draft, source, file).items if item.kind == 'row']
