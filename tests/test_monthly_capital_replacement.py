"""Synthetic, site- and original-bound Capital replacement review."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_capital_replacement import apply, check_binding, propose, verify_originals
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_source_scope import correct_scope
from tests.conftest import requires_libreoffice


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[1]
    section = next(s for s in default_sections() if s.key == 'capital')
    headers = ('Facility', 'Item', 'Asset', 'End of Useful Life', 'Notes')
    rows = ((profile.facilities[0].title, '7', 'PUMP-A', '2031', 'Keep north note'),
            (profile.facilities[1].title, '7', 'PUMP-A', '2032', 'Keep south note'))
    blocks = tuple(ResolvedBlock(key, 'Library', extra_tables=(ReportTable(headers, rows, 'synthetic:prior'),))
                   for key in ('capital_renewal', 'end_of_life'))
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2041,2026-08-05\n')
    content, _ = sources.ingest(profile, 'synthetic-replacements.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), profile, ('north',))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), 'Synthetic reviewer', (section,), blocks,
                        sources=(source,), synthetic=True)
    return draft, raw


def rows(draft, key):
    return next(block for block in draft.blocks if block.key == key).extra_tables[0].rows


def test_reviewed_replacement_updates_exact_site_in_both_tables_and_reopens(case):
    draft, raw = case
    candidates, notices = propose(draft)
    assert not notices and len(candidates) == 1
    candidate, = candidates
    assert candidate.site == 'north' and candidate.item == '7' and candidate.year == '2041'
    assert len(candidate.targets) == 2
    with pytest.raises(ValueError, match='Review'):
        apply(draft, candidate, confirmed=False)
    changed = apply(draft, candidate, confirmed=True)
    assert rows(draft, 'end_of_life')[0][3] == '2031'
    for key in ('capital_renewal', 'end_of_life'):
        assert rows(changed, key)[0] == (draft.profile.facilities[0].title, '7', 'PUMP-A', '2041', 'Keep north note')
        assert rows(changed, key)[1] == rows(draft, key)[1]
    assert check_binding(changed) == ''
    verify_originals(changed)
    reopened = library.draft_from_dict(library.shared_draft_dict(changed))
    assert reopened == changed and check_binding(reopened) == ''
    assert sources.source_bytes(draft.profile, draft.sources[0]) == raw
    with pytest.raises(ValueError, match='current report'):
        apply(changed, candidate, confirmed=True)


def test_previously_labeled_value_can_be_reconciled_with_new_evidence(case):
    draft, _ = case
    updated = []
    for block in draft.blocks:
        table = block.extra_tables[0]
        first = tuple(value + ' (needs review)' if index == 3 else value
                      for index, value in enumerate(table.rows[0]))
        updated.append(replace(block, source='Last month',
                               extra_tables=(replace(table, rows=(first, *table.rows[1:])),)))
    draft = replace(draft, blocks=tuple(updated))
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    assert rows(changed, 'end_of_life')[0][3] == '2041'
    assert rows(changed, 'end_of_life')[1][3] == '2032'
    assert check_binding(changed) == ''
    verify_originals(changed)


@requires_libreoffice
def test_generated_labeled_report_can_be_reimported_and_reconciled(case, tmp_path):
    from app.monthly_report_docx import generate_report
    from app.monthly_report_setup import new_month_draft
    from test_monthly_report_capital_source_replay import import_source

    draft, _ = case
    block = next(b for b in draft.blocks if b.key == 'end_of_life')
    carried = replace(draft, blocks=(replace(block, source='Last month'),), sources=())
    package = generate_report(carried, acknowledged_fingerprint=carried.fingerprint)
    previous_report = tmp_path / 'synthetic-prior-report.docx'
    previous_report.write_bytes(package.docx)
    imported = import_source(previous_report, draft.profile, draft.period)
    next_month = new_month_draft(imported, ReportPeriod(2026, 12))
    next_month = replace(next_month, sources=draft.sources)
    candidate, = propose(next_month)[0]
    corrected = apply(next_month, candidate, confirmed=True)
    assert check_binding(corrected) == ''
    verify_originals(corrected)
    years = [cell for block in corrected.blocks if block.key in ('capital_renewal', 'end_of_life')
             for table in block.extra_tables for row in table.rows for cell in row]
    assert '2041' in years and '2032 (needs review)' in years


def test_changed_source_scope_or_row_invalidates_review(case):
    draft, _ = case
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    source = changed.sources[0]
    assert check_binding(replace(changed, sources=()))
    assert check_binding(replace(changed, sources=(replace(source, classification='Reference only'),)))
    block = next(b for b in changed.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    edited = replace(table, rows=(tuple('2042' if n == 3 else value for n, value in enumerate(table.rows[0])), *table.rows[1:]))
    altered = replace(changed, blocks=tuple(replace(b, extra_tables=(edited,)) if b.key == block.key else b for b in changed.blocks))
    assert check_binding(altered)
    with pytest.raises(ValueError, match='changed'):
        verify_originals(altered)


def test_conflicting_years_are_not_offered(case):
    draft, _ = case
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2043,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-conflict.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    candidates, notices = propose(replace(draft, sources=(*draft.sources, other)))
    assert not candidates and any('Conflicting' in notice for notice in notices)


@pytest.mark.parametrize('replacement', [b'Demo North,7,PUMP-A,2041,2026-12-01',
                                         b'Demo South,7,PUMP-A,2041,2026-08-05',
                                         b'Demo North,7,PUMP-A,unknown,2026-08-05',
                                         b'Demo North,7,PUMP-A,2041,unknown'])
def test_unavailable_future_or_wrong_scope_evidence_is_not_applied(case, replacement):
    draft, _ = case
    raw = b'Facility,Item,Asset,End of Useful Life,Replacement Date\n' + replacement + b'\n'
    content, _ = sources.ingest(draft.profile, 'synthetic-distractor.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    candidates, _ = propose(replace(draft, sources=(other,)))
    assert not candidates


def test_repeated_target_identity_is_not_guessed(case):
    draft, _ = case
    block = next(b for b in draft.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    doubled = replace(table, rows=(*table.rows, table.rows[0]))
    changed = replace(draft, blocks=tuple(replace(b, extra_tables=(doubled,)) if b.key == block.key else b for b in draft.blocks))
    candidates, notices = propose(changed)
    assert not candidates and any('repeated' in notice for notice in notices)


def test_incomplete_competing_row_is_not_silently_ignored(case):
    draft, _ = case
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,unknown,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-incomplete.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    candidates, notices = propose(replace(draft, sources=(*draft.sources, other)))
    assert not candidates and any('incomplete' in notice for notice in notices)


def test_review_is_not_reoffered_and_corrupt_original_blocks_output(case):
    draft, _ = case
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    assert propose(changed)[0] == ()
    path = sources._existing_original_path(changed.profile, changed.sources[0].sha256, '.csv')
    path.chmod(0o600)  # Only this isolated synthetic fixture is changed.
    path.write_bytes(b'changed bytes')
    with pytest.raises(ValueError, match='integrity'):
        verify_originals(changed)
    from app.monthly_report_preview import preview_report, section_preview_docx
    for preview in (lambda: preview_report(changed), lambda: section_preview_docx(changed, 'capital')):
        with pytest.raises(ValueError, match='integrity'):
            preview()


def test_operation_cache_reparses_for_a_new_period_and_never_skips_integrity(case, monkeypatch):
    from app.monthly_report_capital_replacement import source_read_session

    draft, raw = case
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    spreadsheet = sources._spreadsheet
    decodes = []
    def count_decode(*args, **kwargs):
        decodes.append(1)
        return spreadsheet(*args, **kwargs)
    monkeypatch.setattr(sources, '_spreadsheet', count_decode)
    path = sources._existing_original_path(reviewed.profile, reviewed.sources[0].sha256, '.csv')
    with source_read_session():
        verify_originals(reviewed)
        verify_originals(reviewed)
        assert len(decodes) == 1
        verify_originals(replace(reviewed, period=ReportPeriod(2026, 12)))
        assert len(decodes) == 2
        path.chmod(0o600)
        path.write_bytes(b'synthetic changed bytes')
        with pytest.raises(ValueError, match='integrity'):
            verify_originals(reviewed)
        path.write_bytes(raw)
    # A later render gets a fresh bounded session, not this session's rows.
    verify_originals(reviewed)
    assert len(decodes) == 3


def test_copied_context_does_not_share_parsed_rows_across_threads(case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from app.monthly_report_capital_replacement import source_read_session

    draft, _ = case
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    spreadsheet = sources._spreadsheet
    decodes = []
    def count_decode(*args, **kwargs):
        decodes.append(1)
        return spreadsheet(*args, **kwargs)
    monkeypatch.setattr(sources, '_spreadsheet', count_decode)
    with source_read_session():
        verify_originals(reviewed)
        context = copy_context()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(context.run, verify_originals, reviewed).result()
        verify_originals(reviewed)
        assert len(decodes) == 2


def test_operation_cache_does_not_reuse_a_different_source_review(case, monkeypatch):
    from app.monthly_report_capital_replacement import source_read_session

    draft, _ = case
    source = draft.sources[0]
    other = correct_scope(replace(source, classification='Reference only'), draft.profile, ('north',))
    assert other.fingerprint != source.fingerprint
    spreadsheet = sources._spreadsheet
    decodes = []
    def count_decode(*args, **kwargs):
        decodes.append(1)
        return spreadsheet(*args, **kwargs)
    monkeypatch.setattr(sources, '_spreadsheet', count_decode)
    with source_read_session():
        assert len(propose(draft)[0]) == 1
        assert len(propose(draft)[0]) == 1
        assert len(propose(replace(draft, sources=(other,)))[0]) == 1
    assert len(decodes) == 2


def test_operation_cache_evicts_old_sources(case, monkeypatch):
    from app.monthly_report_capital_replacement import _source_rows, source_read_session

    draft, _ = case
    inputs = []
    for index in range(5):
        raw = ('Facility,Item,Asset,End of Useful Life,Replacement Date\n'
               f'Demo North,{index + 10},PUMP-{index},2041,2026-08-05\n').encode()
        content, _ = sources.ingest(draft.profile, f'synthetic-{index}.csv', raw)
        inputs.append(correct_scope(replace(content.source, classification='Capital renewal'),
                                    draft.profile, ('north',)))
    spreadsheet = sources._spreadsheet
    decodes = []
    def count_decode(*args, **kwargs):
        decodes.append(1)
        return spreadsheet(*args, **kwargs)
    monkeypatch.setattr(sources, '_spreadsheet', count_decode)
    with source_read_session():
        for source in inputs:
            assert len(_source_rows(draft, source)) == 1
        assert len(_source_rows(draft, inputs[0])) == 1
    assert len(decodes) == 6


@requires_libreoffice
def test_section_preview_reuses_parsed_rows_without_skipping_source_checks(case, monkeypatch):
    from app.monthly_report_preview import preview_section

    draft, _ = case
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    spreadsheet = sources._spreadsheet
    decodes = []
    def count_decode(*args, **kwargs):
        decodes.append(1)
        return spreadsheet(*args, **kwargs)
    monkeypatch.setattr(sources, '_spreadsheet', count_decode)
    preview = preview_section(reviewed, 'capital')
    assert preview.pdf and preview.pages > 0
    assert len(decodes) == 1


def test_carried_schedule_is_flagged_without_rewriting_prior_report(case):
    from app.monthly_report_checks import preflight
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    next_month = new_month_draft(draft, ReportPeriod(2026, 12))
    assert rows(draft, 'end_of_life') == rows(next_month, 'end_of_life')
    assert 'capital_replacement_unverified' in {check.code for check in preflight(next_month)}
    assert 'capital_replacement_unverified' not in {check.code for check in preflight(draft)}
    unchanged_month = new_month_draft(next_month, ReportPeriod(2026, 12))
    assert unchanged_month == next_month


@requires_libreoffice
def test_carried_timing_is_labeled_in_preview_word_and_pdf_without_changing_saved_data(case):
    import pymupdf
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx
    from app.monthly_report_setup import new_month_draft

    draft, _ = case
    initial_candidate, = propose(draft)[0]
    prior_review = apply(draft, initial_candidate, confirmed=True)
    carried = new_month_draft(prior_review, ReportPeriod(2026, 12))
    candidate, = propose(carried)[0]
    reviewed = apply(carried, candidate, confirmed=True)
    before = library.shared_draft_dict(reviewed)
    preview = section_preview_docx(reviewed, 'capital')
    package = generate_report(reviewed, acknowledged_fingerprint=reviewed.fingerprint)
    assert package.pdf, package.pdf_error
    for raw in (preview, package.docx):
        document = Document(BytesIO(raw))
        table_rows = [[cell.text for cell in row.cells] for table in document.tables for row in table.rows]
        north = [row for row in table_rows if len(row) == 5 and row[0] == draft.profile.facilities[0].title and row[2] == 'PUMP-A']
        south = [row for row in table_rows if len(row) == 5 and row[0] == draft.profile.facilities[1].title and row[2] == 'PUMP-A']
        assert north and south
        assert all(row[3] == '2041' for row in north)
        assert all(row[3] == '2032 (needs review)' for row in south)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(page.get_text() for page in pdf)
    assert '2032 (needs review)' in ' '.join(text.split())
    assert library.shared_draft_dict(reviewed) == before
    assert rows(reviewed, 'end_of_life')[1][3] == '2032'
    assert rows(draft, 'end_of_life')[0][3] == '2031'


@requires_libreoffice
def test_headerless_carried_continuation_labels_each_timing(case):
    import pymupdf
    from app.monthly_report_docx import generate_report

    draft, _ = case
    block = next(b for b in draft.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    first = replace(table, rows=table.rows[:1], reference='synthetic:first')
    continuation = ReportTable((), table.rows[1:], 'synthetic:continuation')
    block = replace(block, source='Last month', extra_tables=(first, continuation))
    draft = replace(draft, blocks=(block,), sources=())
    original = library.shared_draft_dict(draft)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    words = ' '.join(cell.text for table in Document(BytesIO(package.docx)).tables for row in table.rows for cell in row.cells)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    for text in (words, pdf_text):
        assert '2031 (needs review)' in text and '2032 (needs review)' in text
    assert library.shared_draft_dict(draft) == original


@requires_libreoffice
def test_identical_rows_at_different_site_bands_do_not_share_review(case):
    from app.monthly_report_capital_replacement import carried_unverified
    from app.monthly_report_docx import generate_report

    draft, _ = case
    block = next(b for b in draft.blocks if b.key == 'end_of_life')
    north, south = (facility.title for facility in draft.profile.facilities)
    table = ReportTable(('Item', 'Asset', 'End of Useful Life'), (
        (north, '', ''), ('7', 'PUMP-A', '2031'),
        (south, '', ''), ('7', 'PUMP-A', '2041'),), 'synthetic:site-bands')
    draft = replace(draft, blocks=(replace(block, source='Last month', extra_tables=(table,)),))
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    assert carried_unverified(reviewed)
    package = generate_report(reviewed, acknowledged_fingerprint=reviewed.fingerprint)
    document = Document(BytesIO(package.docx))
    items = [row.cells[2].text for table in document.tables for row in table.rows
             if len(row.cells) == 3 and row.cells[1].text == 'PUMP-A']
    assert items == ['2041', '2041 (needs review)']


@requires_libreoffice
def test_unknown_schedule_schema_gets_a_visible_review_note(case):
    import pymupdf
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx

    draft, _ = case
    block = next(b for b in draft.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    table = replace(table, columns=('Facility', 'Item', 'Asset', 'Life through', 'Notes'))
    block = replace(block, source='Last month', extra_tables=(table,))
    draft = replace(draft, blocks=(block,), sources=())
    before = library.shared_draft_dict(draft)
    preview = section_preview_docx(draft, 'capital')
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    note = 'This carried asset schedule needs review before its replacement timings can be relied upon.'
    for word in (preview, package.docx):
        document = Document(BytesIO(word))
        assert note in '\n'.join(paragraph.text for paragraph in document.paragraphs)
        values = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
        assert '2031' in values and '2032' in values
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    assert note in text
    assert library.shared_draft_dict(draft) == before


@requires_libreoffice
def test_review_label_preserves_approved_row_emphasis(case):
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import EmphasizedTable

    draft, _ = case
    block = next(b for b in draft.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    emphasized = EmphasizedTable(table.columns, table.rows, table.reference,
                                 bold_rows=((0, table.rows[0]),))
    block = replace(block, source='Last month', extra_tables=(emphasized,))
    draft = replace(draft, blocks=(block,), sources=())
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    document = Document(BytesIO(package.docx))
    north = next(row for table in document.tables for row in table.rows
                 if len(row.cells) == 5 and row.cells[2].text == 'PUMP-A'
                 and row.cells[0].text == draft.profile.facilities[0].title)
    assert north.cells[3].text == '2031 (needs review)'
    assert any(run.bold is True for paragraph in north.cells[3].paragraphs for run in paragraph.runs)
    assert block.extra_tables[0].bold_rows == ((0, table.rows[0]),)


@requires_libreoffice
def test_replacement_visible_in_preview_word_and_pdf(case):
    import pymupdf
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx
    draft, _ = case
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    preview = section_preview_docx(changed, 'capital')
    package = generate_report(changed, acknowledged_fingerprint=changed.fingerprint)
    assert package.pdf, package.pdf_error
    for raw in (preview, package.docx):
        document = Document(BytesIO(raw))
        text = '\n'.join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
        assert '2041' in text and '2032' in text
        assert '2031' not in text
        paragraphs = '\n'.join(p.text for p in document.paragraphs)
        assert 'reviewed replacement record effective 2026-08-05' in paragraphs
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = '\n'.join(page.get_text() for page in pdf)
    assert '2041' in text and '2032' in text and '2031' not in text
    assert 'reviewed replacement record effective 2026-08-05' in ' '.join(text.split())


def test_review_controls_require_confirmation_and_apply_to_current_draft(case):
    from streamlit.testing.v1 import AppTest
    draft, _ = case
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_capital_replacement_ui import render_replacement_review
draft = st.session_state['draft']
draft, blocks = render_replacement_review(draft, {b.key:b for b in draft.blocks}, 'capital-test')
st.session_state['draft'] = draft
''')
    app.session_state['draft'] = draft
    app.run()
    assert not app.exception
    next(widget for widget in app.button if widget.label == 'Find matching replacement evidence').click().run()
    action = next(widget for widget in app.button if widget.label == 'Apply reviewed replacement year')
    assert action.disabled
    next(widget for widget in app.checkbox if widget.label.startswith('I checked the source')).check().run()
    next(widget for widget in app.button if widget.label == 'Apply reviewed replacement year').click().run()
    assert not app.exception
    assert rows(app.session_state['draft'], 'end_of_life')[0][3] == '2041'
    assert rows(app.session_state['draft'], 'end_of_life')[1][3] == '2032'


from test_monthly_report_capital_source_replay import source as native_capital_source


def test_native_mixed_review_status_stays_bound_to_each_timing(native_capital_source):
    from app import monthly_report_native_layout as native_layout
    from app.monthly_report_setup import new_month_draft
    path, original, prior = native_capital_source
    block = next(b for b in prior.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    prior_rows = tuple(tuple(value if column != 2 else year for column, value in enumerate(row))
                       for row, year in zip(table.rows, ('2031', '2032')))
    prior = replace(prior, blocks=tuple(
        replace(b, extra_tables=(replace(table, rows=prior_rows),)) if b.key == block.key else b
        for b in prior.blocks))
    draft = new_month_draft(prior, ReportPeriod(2026, 10))
    raw = ('Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           f'{draft.profile.facilities[0].title},7,CH-001,2041,2026-08-05\n').encode()
    content, _ = sources.ingest(draft.profile, 'synthetic-replacement.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile,
                           (draft.profile.facilities[0].key,))
    draft = replace(draft, sources=(*draft.sources, source),
                    sections=tuple(replace(s, included=s.key == 'capital') for s in draft.sections))
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    document = Document(BytesIO(native_layout.build_native_docx(reviewed, path, section_key='capital')))
    rows = [[cell.text for cell in row.cells] for table in document.tables for row in table.rows]
    first, = (row for row in rows if len(row) == 4 and row[1] == 'CH-001')
    second, = (row for row in rows if len(row) == 4 and row[1] == 'CH-002')
    assert first[2] == '2041' and second[2] == '2032 (needs review)'
    assert path.read_bytes() == original
    for candidate in sources._original_candidates(reviewed.profile, source.sha256, '.csv'):
        candidate.unlink(missing_ok=True)
    with pytest.raises(ValueError, match='unavailable'):
        native_layout.build_native_docx(reviewed, path, section_key='capital')


@requires_libreoffice
def test_native_unknown_schedule_schema_displays_review_note(native_capital_source):
    import pymupdf
    from app.monthly_report_native_layout import build_native_docx
    from app.monthly_report_setup import new_month_draft
    from app.pdf_converter import convert_to_pdf

    path, original, prior = native_capital_source
    block = next(b for b in prior.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    table = replace(table, columns=('Facility', 'Asset', 'Life through', 'Source status'),
                    rows=tuple(tuple(value if column != 2 else year for column, value in enumerate(row))
                               for row, year in zip(table.rows, ('2031', '2032'))))
    prior = replace(prior, blocks=tuple(replace(b, extra_tables=(table,)) if b.key == block.key else b
                                        for b in prior.blocks))
    draft = new_month_draft(prior, ReportPeriod(2026, 10))
    saved = library.shared_draft_dict(draft)
    word = build_native_docx(draft, path, section_key='capital')
    note = 'This carried asset schedule needs review before its replacement timings can be relied upon.'
    document = Document(BytesIO(word))
    assert note in '\n'.join(paragraph.text for paragraph in document.paragraphs)
    cells = [cell.text for table in document.tables for row in table.rows for cell in row.cells]
    assert '2031' in cells and '2032' in cells
    output = path.parent / 'synthetic-unknown-capital.docx'
    output.write_bytes(word)
    with pymupdf.open(convert_to_pdf(output)) as pdf:
        text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    assert note in text
    assert library.shared_draft_dict(draft) == saved and path.read_bytes() == original


@requires_libreoffice
def test_native_capital_labels_only_unreviewed_carried_year_in_word_and_pdf(native_capital_source, monkeypatch):
    import pymupdf
    from app import monthly_report_native_layout as native_layout
    from app.monthly_report_setup import new_month_draft
    from app.pdf_converter import convert_to_pdf

    path, original, prior = native_capital_source
    block = next(b for b in prior.blocks if b.key == 'end_of_life')
    table = block.extra_tables[0]
    prior_rows = tuple(tuple(value if column != 2 else year for column, value in enumerate(row))
                       for row, year in zip(table.rows, ('2031', '2032')))
    prior = replace(prior, blocks=tuple(
        replace(b, extra_tables=(replace(table, rows=prior_rows),)) if b.key == block.key else b
        for b in prior.blocks))
    draft = new_month_draft(prior, ReportPeriod(2026, 10))
    raw = ('Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           f'{draft.profile.facilities[0].title},7,CH-001,2041,2026-08-05\n').encode()
    content, _ = sources.ingest(draft.profile, 'synthetic-replacement.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile,
                           (draft.profile.facilities[0].key,))
    draft = replace(draft, sources=(*draft.sources, source),
                    sections=tuple(replace(s, included=s.key == 'capital') for s in draft.sections))
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    saved = library.shared_draft_dict(reviewed)
    word = native_layout.build_native_docx(reviewed, path, section_key='capital')
    all_rows = [[cell.text for cell in row.cells] for table in Document(BytesIO(word)).tables for row in table.rows]
    first, = (row for row in all_rows if len(row) == 4 and row[1] == 'CH-001')
    second, = (row for row in all_rows if len(row) == 4 and row[1] == 'CH-002')
    assert first[2] == '2041'
    assert second[2] == '2032 (needs review)'
    output = path.parent / 'synthetic-capital-review-status.docx'
    output.write_bytes(word)
    with pymupdf.open(convert_to_pdf(output)) as pdf:
        text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    assert '2041' in text and '2032 (needs review)' in text
    assert library.shared_draft_dict(reviewed) == saved
    assert path.read_bytes() == original
    evidence = tuple(dict.fromkeys(sources._original_candidates(reviewed.profile, source.sha256, '.csv')))
    render = native_layout._build_verified_native_docx
    def remove_evidence_after_render(*args, **kwargs):
        result = render(*args, **kwargs)
        for candidate in evidence:
            candidate.unlink(missing_ok=True)
        return result
    monkeypatch.setattr(native_layout, '_build_verified_native_docx', remove_evidence_after_render)
    with pytest.raises(ValueError, match='unavailable'):
        native_layout.build_native_docx(reviewed, path, section_key='capital')


@requires_libreoffice
def test_reviewed_replacement_changes_imported_native_table_without_rewriting_original(native_capital_source):
    from app.monthly_report_native_layout import build_native_docx
    from app.monthly_report_setup import new_month_draft
    from app.pdf_converter import convert_to_pdf
    import pymupdf
    path, original, prior = native_capital_source
    draft = new_month_draft(prior, ReportPeriod(2026, 10))
    raw = ('Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           f'{draft.profile.facilities[0].title},7,CH-001,2041,2026-08-05\n').encode()
    content, _ = sources.ingest(draft.profile, 'synthetic-replacement.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile,
                           (draft.profile.facilities[0].key,))
    draft = replace(draft, sources=(*draft.sources, source),
                    sections=tuple(replace(s, included=s.key == 'capital') for s in draft.sections))
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    verify_originals(changed)
    word = build_native_docx(changed, path, section_key='capital')
    cells = [cell.text for table in Document(BytesIO(word)).tables for row in table.rows for cell in row.cells]
    assert '2041' in cells and 'Not established' not in cells
    assert 'reviewed replacement record effective 2026-08-05' in '\n'.join(p.text for p in Document(BytesIO(word)).paragraphs)
    out = path.parent / 'synthetic-updated.docx'
    out.write_bytes(word)
    with pymupdf.open(convert_to_pdf(out)) as pdf:
        text = ' '.join(page.get_text() for page in pdf)
    assert '2041' in text and 'Not established' not in text
    assert 'reviewed replacement record effective 2026-08-05' in ' '.join(text.split())
    assert path.read_bytes() == original


def test_xlsx_source_uses_real_sheet_row_and_ignores_hidden_conflict(case):
    from datetime import date
    from openpyxl import Workbook
    draft, _ = case
    workbook = Workbook()
    visible = workbook.active
    visible.title = 'Replacement records'
    headings = ['Facility', 'Item', 'Asset', 'End of Useful Life', 'Replacement Date']
    visible.append(headings)
    visible.append(['Demo North', '7', 'PUMP-A', 2041, date(2026, 8, 5)])
    hidden = workbook.create_sheet('Hidden')
    hidden.append(headings)
    hidden.append(['Demo North', '7', 'PUMP-A', 2042, date(2026, 8, 5)])
    hidden.sheet_state = 'hidden'
    stream = BytesIO()
    workbook.save(stream)
    content, _ = sources.ingest(draft.profile, 'synthetic-replacements.xlsx', stream.getvalue())
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    draft = replace(draft, sources=(source,))
    candidate, = propose(draft)[0]
    assert candidate.year == '2041' and '2' in candidate.location
    verify_originals(apply(draft, candidate, confirmed=True))


def test_later_conflicting_evidence_invalidates_previously_reviewed_year(case):
    draft, _ = case
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2043,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-later-conflict.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    contested = replace(changed, sources=(*changed.sources, other))
    with pytest.raises(ValueError, match='Conflicting'):
        verify_originals(contested)


def test_conflicting_evidence_requires_explicit_choice_and_is_audited(case):
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2043,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-conflict-choice.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    contested = replace(draft, sources=(*draft.sources, other))
    assert propose(contested)[0] == ()
    choices, _ = propose(contested, include_conflicts=True)
    assert {entry.year for entry in choices} == {'2041', '2043'}
    chosen = next(entry for entry in choices if entry.year == '2043')
    with pytest.raises(ValueError, match='resolve'):
        apply(contested, chosen, confirmed=True)
    reviewed = apply(contested, chosen, confirmed=True, conflict_confirmed=True)
    assert rows(reviewed, 'end_of_life')[0][3] == '2043'
    verify_originals(reviewed)
    assert propose(reviewed, include_conflicts=True)[0] == ()
    choices_again, _ = propose(reviewed, include_conflicts=True, include_resolved=True)
    earlier = next(entry for entry in choices_again if entry.year == '2041')
    amended = apply(reviewed, earlier, confirmed=True, conflict_confirmed=True)
    verify_originals(amended)
    for block in amended.blocks:
        assert 'expected end of useful life 2043' not in block.text
        assert block.text.count('expected end of useful life 2041') == 1
        assert sum(ref.startswith('capital-replacement:v1:') for ref in block.references) == 2
    rolled = new_month_draft(reviewed, ReportPeriod(2026, 12))
    assert {source.id for source in rolled.sources} == {source.id for source in contested.sources}
    verify_originals(rolled)
    missing = replace(reviewed, sources=(other,))
    assert check_binding(missing)
    with pytest.raises(ValueError, match='changed'):
        verify_originals(missing)


def test_conflict_controls_require_both_confirmations(case):
    from streamlit.testing.v1 import AppTest
    draft, _ = case
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2043,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-conflict-ui.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    draft = replace(draft, sources=(*draft.sources, other))
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_capital_replacement_ui import render_replacement_review
draft = st.session_state['draft']
draft, blocks = render_replacement_review(draft, {b.key:b for b in draft.blocks}, 'capital-test')
st.session_state['draft'] = draft
''')
    app.session_state['draft'] = draft
    app.run()
    next(widget for widget in app.button if widget.label == 'Find matching replacement evidence').click().run()
    next(widget for widget in app.checkbox if widget.label.startswith('I checked the source')).check().run()
    assert next(widget for widget in app.button if widget.label == 'Apply reviewed replacement year').disabled
    next(widget for widget in app.checkbox if widget.label.startswith('I compared these records')).check().run()
    next(widget for widget in app.button if widget.label == 'Apply reviewed replacement year').click().run()
    assert not app.exception
    verify_originals(app.session_state['draft'])


def test_actual_replacement_year_is_not_guessed_as_end_of_life(case):
    draft, _ = case
    raw = (b'Facility,Item,Asset,Replacement Year,Replacement Date\n'
           b'Demo North,7,PUMP-A,2026,2026-08-05\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-actual-replacement.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    draft = replace(draft, sources=(source,))
    assert propose(draft, include_conflicts=True)[0] == ()
    assert rows(draft, 'end_of_life')[0][3] == '2031'


def test_new_month_marks_prior_review_as_needing_confirmation(case):
    from app.monthly_report_capital_replacement import carried_unverified
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    # Keep just the one synthetic asset so its confirmation is measurable.
    blocks = tuple(replace(block, extra_tables=(replace(block.extra_tables[0],
        rows=block.extra_tables[0].rows[:1]),)) for block in draft.blocks)
    draft = replace(draft, blocks=blocks)
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    rolled = new_month_draft(reviewed, ReportPeriod(2026, 12))
    assert carried_unverified(rolled)
    candidate, = propose(rolled)[0]
    reconfirmed = apply(rolled, candidate, confirmed=True)
    assert not carried_unverified(reconfirmed)
    verify_originals(reconfirmed)
    assert rows(reviewed, 'end_of_life')[0][3] == '2041'


@requires_libreoffice
@pytest.mark.parametrize('lost', ['original', 'request', 'generation', 'fingerprint', 'during_decode'])
def test_large_reviewed_capital_preview_stays_bounded_and_requires_current_source(case, monkeypatch, lost):
    """A large scoped request must not evict its own ticket or outlive its source."""
    from app import monthly_report_section_preview_ui as ui
    from app.monthly_report_preview import preview_section
    from app.monthly_report_preview_store import STORE
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest

    draft, raw = case
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    generated = preview_section(draft, 'capital')
    blocks = tuple(replace(block, text=block.text + '\n\n' +
                           'Synthetic independent operator note. ' * 9000)
                   if block.key == 'capital_renewal' else block for block in draft.blocks)
    draft = replace(draft, blocks=blocks)
    assert len(str(draft)) > ui.ORDERED_CACHE_BYTES
    monkeypatch.setattr(ui, 'preview_section', lambda *args, **kwargs: generated)
    app = AppTest.from_string('''
import streamlit as st
from app import monthly_report_section_preview_ui as ui
from app.monthly_report_preview import section_preview_fingerprint
prefix = 'capital-large-mounted'
draft = st.session_state.draft
if st.session_state.get('seed'):
    state = ui._ordered_preview_state(prefix)
    fingerprint = section_preview_fingerprint(draft, 'capital')
    state['visible']['capital'] = True
    ui._register_preview_request(state, 'capital', fingerprint, draft, {}, 'Capital')
    scoped = state['requests']['capital'][1]
    entry = ui._build_preview_entry(scoped, 'capital', {}, 'Capital', state['owner'], release_slot=False)
    state['cache']['capital'] = {'fingerprint': fingerprint, **entry}
    st.session_state.owner, st.session_state.ticket = state['owner'], entry['ticket']
    ui._bound_ordered_preview_cache(state)
elif st.session_state.get('drop_request'):
    ui._ordered_preview_state(prefix)['requests'].pop('capital', None)
elif st.session_state.get('change_generation'):
    state = ui._ordered_preview_state(prefix)
    state['request_generations']['capital'] += 1
elif st.session_state.get('change_fingerprint'):
    ui._ordered_preview_state(prefix)['wanted']['capital'] = 'different-revision'
ui._render_ordered_preview('capital', prefix, 'Capital')
''', default_timeout=30)
    seen = []
    monkeypatch.setattr(ui, 'render_view', lambda **kw: seen.append(kw))
    app.session_state.draft, app.session_state.seed = draft, True
    app.run()
    assert not app.exception and seen[-1]['images'] and seen[-1]['status'].startswith('Current')
    ticket, owner = app.session_state.ticket, app.session_state.owner
    assert STORE.available(owner, ticket)
    app.session_state.seed = False
    app.run()
    assert not app.exception and seen[-1]['ticket'] == ticket and seen[-1]['images']
    copies = [path for path in _original_candidates(draft.profile, draft.sources[0].sha256, '.csv') if path.exists()]
    assert copies
    if lost == 'original':
        for path in copies:
            path.unlink()
    elif lost == 'request':
        app.session_state.drop_request = True
    elif lost == 'generation':
        app.session_state.change_generation = True
    elif lost == 'fingerprint':
        app.session_state.change_fingerprint = True
    else:
        decode = STORE.pages
        def remove_during_decode(*args, **kwargs):
            result = decode(*args, **kwargs)
            for path in copies:
                path.unlink(missing_ok=True)
            return result
        monkeypatch.setattr(STORE, 'pages', remove_during_decode)
    app.run()
    assert not app.exception and seen[-1]['ticket'] is None and not seen[-1]['images']
    assert not STORE.available(owner, ticket)
    assert app.warning
    if lost in ('original', 'during_decode'):
        copies[0].write_bytes(raw)


@requires_libreoffice
def test_mounted_capital_preview_retires_cached_page_when_source_disappears(case, monkeypatch):
    from app import monthly_report_section_preview_ui as ui
    from app.monthly_report_preview import preview_section
    from app.monthly_report_preview_store import STORE
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest
    draft, _ = case
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    app = AppTest.from_string('''
import streamlit as st
from app import monthly_report_section_preview_ui as ui
from app.monthly_report_preview import section_preview_fingerprint
from app.monthly_report_preview_store import STORE
prefix = 'capital-mounted'
draft = st.session_state.draft
if st.session_state.seed:
    state = ui._ordered_preview_state(prefix)
    fingerprint = section_preview_fingerprint(draft, 'capital')
    state['visible']['capital'] = True
    ui._register_preview_request(state, 'capital', fingerprint, draft, {}, 'Capital')
    ticket = STORE.put(state['owner'], st.session_state.generated)
    st.session_state.owner, st.session_state.ticket = state['owner'], ticket
    state['cache']['capital'] = {'fingerprint': fingerprint, 'ticket': ticket, 'capital_source_scope': draft}
ui._render_ordered_preview('capital', prefix, 'Capital')
''', default_timeout=30)
    seen = []
    monkeypatch.setattr(ui, 'render_view', lambda **kw: seen.append(kw))
    app.session_state.draft = draft
    app.session_state.generated = preview_section(draft, 'capital')
    app.session_state.seed = True
    app.run()
    assert not app.exception and seen[-1]['images']
    ticket, owner = app.session_state.ticket, app.session_state.owner
    for path in _original_candidates(draft.profile, draft.sources[0].sha256, '.csv'):
        path.unlink(missing_ok=True)
    app.session_state.seed = False
    app.run()
    assert not app.exception and seen[-1]['ticket'] is None and not seen[-1]['images']
    assert not STORE.available(owner, ticket)
    assert app.warning


@requires_libreoffice
def test_review_gallery_does_not_paint_after_capital_source_disappears_during_decode(case, monkeypatch):
    from app import monthly_report_review_preview_ui as ui
    from app.monthly_report_preview import preview_section
    from app.monthly_report_preview_store import STORE
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest
    draft, _ = case
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    copies = [path for path in _original_candidates(draft.profile, draft.sources[0].sha256, '.csv') if path.exists()]
    assert copies
    owner = 'capital-review-raster-race'
    ticket = STORE.put(owner, preview_section(draft, 'capital'))
    decode = STORE.pages
    decoded = []
    def remove_while_decoding(*args, **kwargs):
        result = decode(*args, **kwargs)
        if not decoded:
            for path in copies:
                path.unlink()
        decoded.extend(result)
        return result
    monkeypatch.setattr(ui.STORE, 'pages', remove_while_decoding)
    app = AppTest.from_string('''
import streamlit as st
from app import monthly_report_review_preview_ui as ui
prefix = 'capital-review-race'
draft, ticket, owner = st.session_state.draft, st.session_state.ticket, st.session_state.owner
current = {'ticket': ticket, 'capital_source_scope': draft}
st.session_state[prefix + '_review_draft_preview'] = current
st.session_state.painted = ui._show_ticket(st.container(), owner, current, draft, prefix, stale=False)
''', default_timeout=30)
    app.session_state.draft, app.session_state.ticket, app.session_state.owner = draft, ticket, owner
    app.run()
    assert not app.exception and decoded and app.session_state.painted is False
    assert not app.get('imgs') and not STORE.available(owner, ticket)
    assert 'capital-review-race_review_draft_preview' not in app.session_state
    assert app.warning


def test_cached_downloads_retire_after_reviewed_capital_source_disappears(case):
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest
    draft, _ = case
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_output_ui import retire_unverifiable_capital_package
prefix = 'capital-output'
st.session_state.setdefault(prefix + '_package', 'synthetic-package')
st.session_state.retired = retire_unverifiable_capital_package(prefix, None, st.session_state.draft,
    st.session_state.get(prefix + '_package'))
''')
    app.session_state.draft = draft
    app.run()
    assert not app.exception and not app.session_state.retired
    for path in _original_candidates(draft.profile, draft.sources[0].sha256, '.csv'):
        path.unlink(missing_ok=True)
    app.run()
    assert not app.exception and app.session_state.retired
    assert 'capital-output_package' not in app.session_state
    assert any('downloads were retired' in warning.value for warning in app.warning)


def test_finished_pdf_callback_rejects_disappearing_capital_source(case, monkeypatch):
    from types import SimpleNamespace
    from app import reference_preview
    from app.monthly_report_sources import _original_candidates
    from streamlit.testing.v1 import AppTest
    import streamlit as st
    draft, _ = case
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    def capture(**kw):
        st.session_state.saved_callback = kw['is_current']
        st.session_state.callback_current = kw['is_current']()
    monkeypatch.setattr(reference_preview, 'render_reference', capture)
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_output_ui import render_current_session_pdf_preview
package, draft = st.session_state.package, st.session_state.draft
if st.session_state.get('check_next'):
    st.session_state.callback_current = st.session_state.saved_callback()
else:
    st.session_state['capital_package'] = package
    render_current_session_pdf_preview(package, draft, 'capital', session_scope='synthetic-session')
''')
    app.session_state.package = SimpleNamespace(fingerprint=draft.fingerprint, docx=b'synthetic docx',
                                               pdf=b'%PDF-synthetic', pdf_name='synthetic.pdf')
    app.session_state.draft = draft
    app.run()
    assert not app.exception and app.session_state.callback_current
    for path in _original_candidates(draft.profile, draft.sources[0].sha256, '.csv'):
        path.unlink(missing_ok=True)
    app.session_state.check_next = True
    app.run()
    assert not app.exception and not app.session_state.callback_current


@requires_libreoffice
def test_new_conflicting_source_retires_previous_section_ticket(case):
    from app.monthly_report_preview import preview_section
    from app.monthly_report_preview_store import STORE
    from streamlit.testing.v1 import AppTest
    draft, _ = case
    candidate, = propose(draft)[0]
    draft = apply(draft, candidate, confirmed=True)
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2043,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-new-conflict.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    contested = replace(draft, sources=(*draft.sources, other))
    app = AppTest.from_string('''
import streamlit as st
from app import monthly_report_section_preview_ui as ui
from app.monthly_report_preview import section_preview_fingerprint
from app.monthly_report_preview_store import STORE
prefix = 'capital-new-conflict'
draft = st.session_state.draft
if st.session_state.seed:
    state = ui._ordered_preview_state(prefix)
    fingerprint = section_preview_fingerprint(draft, 'capital')
    state['visible']['capital'] = True
    ui._register_preview_request(state, 'capital', fingerprint, draft, {}, 'Capital')
    ticket = STORE.put(state['owner'], st.session_state.generated)
    st.session_state.owner, st.session_state.ticket = state['owner'], ticket
    state['cache']['capital'] = {'fingerprint': fingerprint, 'ticket': ticket, 'capital_source_scope': draft}
else:
    ui.render_ordered_section_preview(draft, 'capital', {}, prefix)
''', default_timeout=30)
    app.session_state.draft = draft
    app.session_state.generated = preview_section(draft, 'capital')
    app.session_state.seed = True
    app.run()
    assert not app.exception and STORE.available(app.session_state.owner, app.session_state.ticket)
    app.session_state.draft, app.session_state.seed = contested, False
    app.run()
    assert not app.exception and app.warning
    assert not STORE.available(app.session_state.owner, app.session_state.ticket)


def test_free_text_is_not_promoted_as_an_equipment_item_identifier(case):
    draft, _ = case
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,Unreviewed long free text,PUMP-A,2041,2026-08-05\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-free-text.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    assert propose(replace(draft, sources=(source,)))[0] == ()


@requires_libreoffice
def test_replacement_evidence_does_not_attach_unreviewed_source_columns(case):
    import zipfile
    import pymupdf
    from app.monthly_report_docx import generate_report
    draft, _ = case
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date,Private note,Quoted price\n'
           b'Demo North,7,PUMP-A,2041,2026-08-05,PRIVATE-SYNTHETIC-CANARY,"$47,321.93"\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-private-columns.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'), draft.profile, ('north',))
    draft = replace(draft, sources=(source,))
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    package = generate_report(changed, acknowledged_fingerprint=changed.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    with zipfile.ZipFile(BytesIO(package.docx)) as word:
        content_parts = b' '.join(word.read(name) for name in word.namelist()
                                  if name.startswith('word/') and name.endswith('.xml'))
    assert b'PRIVATE-SYNTHETIC-CANARY' not in content_parts and b'47,321.93' not in content_parts
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join(page.get_text() for page in pdf)
    assert 'PRIVATE-SYNTHETIC-CANARY' not in text and '47,321.93' not in text
    assert '2041' in text


@pytest.mark.parametrize('legacy_marker', ['profile-default', 'omission-marker'])
def test_reincluded_capital_section_still_checks_source(case, legacy_marker):
    from app.monthly_report_capital_replacement import has_bound_replacement
    from app.monthly_report_sources import _original_candidates
    draft, _ = case
    if legacy_marker == 'profile-default':
        draft = replace(draft, profile=replace(draft.profile, excluded_sections=('capital',)))
    else:
        draft = replace(draft, omitted_sections=('capital',))
    # The current section is included, which is what the renderer uses.
    assert next(s for s in draft.sections if s.key == 'capital').included
    candidate, = propose(draft)[0]
    reviewed = apply(draft, candidate, confirmed=True)
    assert has_bound_replacement(reviewed)
    for path in _original_candidates(draft.profile, draft.sources[0].sha256, '.csv'):
        path.unlink(missing_ok=True)
    with pytest.raises(ValueError, match='unavailable'):
        verify_originals(reviewed)
    omitted = replace(reviewed, sections=tuple(replace(section, included=False) for section in reviewed.sections))
    assert not has_bound_replacement(omitted)
    verify_originals(omitted)



def _with_asset_appendix(draft, block_key='training_summary', section_key='training'):
    section = next(s for s in default_sections() if s.key == section_key)
    table = next(b for b in draft.blocks if b.key == 'end_of_life').extra_tables[0]
    appendix = ResolvedBlock(block_key, 'Last month', text='Synthetic appendix notes.',
                             extra_tables=(replace(table, reference='synthetic:asset-appendix'),))
    return replace(draft, sections=(*draft.sections, section), blocks=(*draft.blocks, appendix))


@pytest.mark.parametrize('block_key,section_key', [('training_summary', 'training'),
                                                   ('equipment_issues', 'issues')])
def test_reviewed_replacement_updates_matching_asset_appendix(case, block_key, section_key):
    draft, _ = case
    draft = _with_asset_appendix(draft, block_key, section_key)
    candidate, = propose(draft)[0]
    assert {target.block for target in candidate.targets} == {
        'capital_renewal', 'end_of_life', block_key}
    changed = apply(draft, candidate, confirmed=True)
    appendix = next(b for b in changed.blocks if b.key == block_key)
    assert appendix.extra_tables[0].rows[0][3] == '2041'
    assert appendix.extra_tables[0].rows[1] == rows(draft, 'end_of_life')[1]
    assert 'reviewed replacement record effective 2026-08-05' in appendix.text
    assert 'expected end of useful life 2041' in appendix.text
    assert check_binding(changed) == ''
    verify_originals(changed)
    reopened = library.draft_from_dict(library.shared_draft_dict(changed))
    assert reopened == changed and check_binding(reopened) == ''


@requires_libreoffice
@pytest.mark.parametrize('block_key,section_key', [('training_summary', 'training'),
                                                   ('equipment_issues', 'issues')])
def test_reviewed_appendix_year_and_source_are_visible_in_preview_word_and_pdf(case, block_key, section_key):
    import pymupdf
    from app.monthly_report_docx import generate_report
    from app.monthly_report_preview import section_preview_docx
    draft, _ = case
    draft = _with_asset_appendix(draft, block_key, section_key)
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    package = generate_report(changed, acknowledged_fingerprint=changed.fingerprint)
    assert package.pdf, package.pdf_error
    note = 'reviewed replacement record effective 2026-08-05'
    for raw in (section_preview_docx(changed, section_key), package.docx):
        document = Document(BytesIO(raw))
        appendix = [table for table in document.tables if table.rows[0].cells[0].text == 'Facility'][-1]
        # Only the reviewed row changed; its carried neighbour stays unverified.
        assert [row.cells[3].text for row in appendix.rows[1:]] == ['2041', '2032 (needs review)']
        assert any(note in paragraph.text for paragraph in document.paragraphs)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        page = [' '.join(page.get_text().split()) for page in pdf if 'PUMP-A' in page.get_text()][-1]
    assert note in page and '2041' in page and '2032 (needs review)' in page and '2031' not in page


def test_equipment_issues_appendix_binding_survives_issue_card_normalization(case):
    from app.monthly_report_issues import canonical_issues
    draft, _ = case
    draft = _with_asset_appendix(draft, 'equipment_issues', 'issues')
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    assert check_binding(changed) == ''
    # Opening Equipment Performance Issues normalizes prose/rows into cards;
    # the bound appendix table and its provenance note must survive intact.
    normalized = canonical_issues(changed)
    appendix = next(b for b in normalized.blocks if b.key == 'equipment_issues')
    assert appendix.extra_tables[0].rows[0][3] == '2041'
    assert 'reviewed replacement record effective 2026-08-05' in appendix.text
    assert check_binding(normalized) == ''
    verify_originals(normalized)
    # The appendix rows stay a table, not duplicated issue cards.
    assert not any('PUMP-A' in item.text for item in normalized.follow_ups
                   if item.category == 'issue')
    # Normalization is stable: a second pass changes nothing.
    assert canonical_issues(normalized) == normalized


def test_carried_asset_appendix_year_is_labeled_unverified(case):
    from app.monthly_report_capital_replacement import (
        carried_unverified, label_carried_timings_for_output, mark_carried)
    draft, _ = case
    draft = _with_asset_appendix(replace(draft, sources=()))
    # Only the appendix is carried; Capital blocks are this month's own.
    draft = replace(draft, blocks=tuple(
        replace(block, source='This month') if block.key != 'training_summary' else block
        for block in draft.blocks))
    assert carried_unverified(draft)
    labeled = label_carried_timings_for_output(draft)
    appendix = next(b for b in labeled.blocks if b.key == 'training_summary')
    assert appendix.extra_tables[0].rows[0][3] == '2031 (needs review)'
    assert appendix.extra_tables[0].rows[1][3] == '2032 (needs review)'
    assert next(b for b in labeled.blocks if b.key == 'end_of_life').extra_tables[0].rows[0][3] == '2031'
    original = next(b for b in draft.blocks if b.key == 'training_summary')
    assert original.extra_tables[0].rows[0][3] == '2031'
    marked = mark_carried(replace(original, source='This month'),
                          ReportPeriod(2026, 10), draft.period, sections=draft.sections)
    assert any(ref.startswith('capital-carry:v1:') for ref in marked.references)


def _equipment_appendix_reviewed(case):
    draft, _ = case
    draft = _with_asset_appendix(draft, 'equipment_issues', 'issues')
    candidate, = propose(draft)[0]
    return apply(draft, candidate, confirmed=True)


def test_equipment_appendix_binding_survives_month_rollover(case):
    from app.monthly_report_setup import new_month_draft
    changed = _equipment_appendix_reviewed(case)
    assert check_binding(changed) == ''
    next_month = new_month_draft(changed, ReportPeriod(2026, 12))
    appendix = next(b for b in next_month.blocks if b.key == 'equipment_issues')
    assert appendix.extra_tables[0].rows[0][3] == '2041'
    assert 'reviewed replacement record effective 2026-08-05' in appendix.text
    assert 'expected end of useful life 2041' in appendix.text
    assert check_binding(next_month) == ''
    verify_originals(next_month)
    # The carried appendix is schedule evidence, not new equipment issues.
    assert not any('PUMP-A' in item.text or 'reviewed replacement record' in item.text
                   for item in next_month.follow_ups if item.category == 'issue')


def test_training_appendix_binding_survives_month_rollover(case):
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    draft = _with_asset_appendix(draft, 'training_summary', 'training')
    # Ordinary monthly training content beside the appendix still clears.
    ordinary = ReportTable(('Course', 'Attendees'), (('Forklift refresher', '4'),), '')
    draft = replace(draft, blocks=tuple(
        replace(block, extra_tables=(*block.extra_tables, ordinary))
        if block.key == 'training_summary' else block for block in draft.blocks))
    candidate, = propose(draft)[0]
    changed = apply(draft, candidate, confirmed=True)
    assert check_binding(changed) == ''
    next_month = new_month_draft(changed, ReportPeriod(2026, 12))
    appendix = next(b for b in next_month.blocks if b.key == 'training_summary')
    assert appendix.extra_tables[0].rows[0][3] == '2041'
    assert 'reviewed replacement record effective 2026-08-05' in appendix.text
    assert 'expected end of useful life 2041' in appendix.text
    assert check_binding(next_month) == ''
    verify_originals(next_month)
    # Carried timings are labeled unverified, not presented as reviewed.
    assert any(ref.startswith('capital-carry:v1:') for ref in appendix.references)
    # The ordinary monthly training table starts fresh.
    assert appendix.extra_tables[1].rows == ()
    assert 'Forklift' not in appendix.text


def test_training_only_appendix_rollover_retains_receipt_sources(case):
    # When only a Training appendix was reviewed, no Capital block
    # independently references the evidence: rollover must carry the
    # receipt's source (and any conflict-resolution sources) or the
    # source-retention pass strands the binding.
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    draft = _with_asset_appendix(draft, 'training_summary', 'training')
    draft = replace(draft, blocks=tuple(
        block for block in draft.blocks if block.key == 'training_summary'))
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2043,2026-09-01\n')
    content, _ = sources.ingest(draft.profile, 'synthetic-training-conflict.csv', raw)
    other = correct_scope(replace(content.source, classification='Capital renewal'),
                          draft.profile, ('north',))
    contested = replace(draft, sources=(*draft.sources, other))
    choices, _ = propose(contested, include_conflicts=True)
    chosen = next(entry for entry in choices if entry.year == '2043')
    assert {target.block for target in chosen.targets} == {'training_summary'}
    changed = apply(contested, chosen, confirmed=True, conflict_confirmed=True)
    assert check_binding(changed) == ''
    next_month = new_month_draft(changed, ReportPeriod(2026, 12))
    appendix = next(b for b in next_month.blocks if b.key == 'training_summary')
    assert appendix.extra_tables[0].rows[0][3] == '2043'
    assert {source.id for source in next_month.sources} == {
        source.id for source in contested.sources}
    assert check_binding(next_month) == ''
    verify_originals(next_month)


def test_training_appendix_receipt_identity_survives_event_table_removal(case):
    # An unreferenced appendix is identified by its table index; when
    # rollover drops the preceding Training event table, the carried
    # receipt must follow the appendix to its new index.
    from app.monthly_report_setup import new_month_draft
    from app.monthly_report_training import EVENT_COLUMNS, EVENT_REF
    draft, _ = case
    draft = _with_asset_appendix(draft, 'training_summary', 'training')
    events = ReportTable(EVENT_COLUMNS,
                         (('Forklift refresher', '2026-11-03', 'In person', '4', '2'),),
                         EVENT_REF)
    draft = replace(draft, blocks=tuple(
        replace(block, extra_tables=(events, replace(block.extra_tables[0], reference='')))
        if block.key == 'training_summary' else block for block in draft.blocks))
    candidate, = propose(draft)[0]
    assert ('training_summary', 1, '') in {
        (t.block, t.table, t.table_ref) for t in candidate.targets}
    changed = apply(draft, candidate, confirmed=True)
    assert check_binding(changed) == ''
    next_month = new_month_draft(changed, ReportPeriod(2026, 12))
    appendix = next(b for b in next_month.blocks if b.key == 'training_summary')
    assert len(appendix.extra_tables) == 1
    assert appendix.extra_tables[0].rows[0][3] == '2041'
    assert 'Forklift' not in appendix.text
    assert check_binding(next_month) == ''
    verify_originals(next_month)


@pytest.mark.parametrize('host', ['matrix', 'events'])
def test_training_appendix_receipt_identity_survives_editor_normalization(case, host):
    # Opening the Training editor moves the requirements matrix / session
    # table after the remaining tables; an unreferenced appendix behind
    # one shifts index, and its receipt must follow or generation blocks.
    from app.monthly_report_training import (
        EVENT_COLUMNS, EVENT_REF, MATRIX_REF, apply_tables)
    draft, _ = case
    draft = _with_asset_appendix(draft, 'training_summary', 'training')
    if host == 'matrix':
        host_table = ReportTable(
            ('Team member', 'Site', 'Forklift refresher'),
            (('Synthetic Operator', 'Demo North', 'Completed'),), MATRIX_REF)
    else:
        host_table = ReportTable(
            EVENT_COLUMNS,
            (('Forklift refresher', '2026-11-03', 'In person', '4', '2'),),
            EVENT_REF)
    draft = replace(draft, blocks=tuple(
        replace(block, extra_tables=(host_table,
                                     replace(block.extra_tables[0], reference='')))
        if block.key == 'training_summary' else block for block in draft.blocks))
    candidate, = propose(draft)[0]
    assert ('training_summary', 1, '') in {
        (t.block, t.table, t.table_ref) for t in candidate.targets}
    changed = apply(draft, candidate, confirmed=True)
    assert check_binding(changed) == ''
    block = next(b for b in changed.blocks if b.key == 'training_summary')
    edited = apply_tables(block,
                          host_table if host == 'matrix' else None,
                          host_table if host == 'events' else None)
    assert edited.extra_tables[0].rows[0][3] == '2041'
    assert edited.extra_tables[1] == host_table
    normalized = replace(changed, blocks=tuple(
        edited if b.key == 'training_summary' else b for b in changed.blocks))
    assert check_binding(normalized) == ''
    verify_originals(normalized)
    # Editor normalization is stable on a second open.
    assert apply_tables(edited,
                        host_table if host == 'matrix' else None,
                        host_table if host == 'events' else None) == edited


def test_followup_seeding_excludes_bound_appendix_evidence(case):
    from app.monthly_report_followups import seed_followups
    changed = _equipment_appendix_reviewed(case)
    seeded = seed_followups(changed)
    assert not any('PUMP-A' in item.text or 'reviewed replacement record' in item.text
                   for item in seeded if item.category == 'issue')


def test_issue_normalization_keeps_only_latest_replacement_note(case):
    from app.monthly_report_issues import canonical_issues
    changed = _equipment_appendix_reviewed(case)
    raw = (b'Facility,Item,Asset,End of Useful Life,Replacement Date\n'
           b'Demo North,7,PUMP-A,2045,2026-09-01\n')
    content, _ = sources.ingest(changed.profile, 'synthetic-replacements-v2.csv', raw)
    source = correct_scope(replace(content.source, classification='Capital renewal'),
                           changed.profile, ('north',))
    revised = replace(changed, sources=(source,))
    candidate, = propose(revised)[0]
    assert candidate.year == '2045'
    reviewed = apply(revised, candidate, confirmed=True)
    appendix = next(b for b in reviewed.blocks if b.key == 'equipment_issues')
    assert 'expected end of useful life 2045' in appendix.text
    assert 'expected end of useful life 2041' not in appendix.text
    normalized = canonical_issues(reviewed)
    appendix = next(b for b in normalized.blocks if b.key == 'equipment_issues')
    assert appendix.extra_tables[0].rows[0][3] == '2045'
    assert 'reviewed replacement record effective 2026-09-01' in appendix.text
    assert 'expected end of useful life 2045' in appendix.text
    assert 'expected end of useful life 2041' not in appendix.text
    assert check_binding(normalized) == ''
    verify_originals(normalized)


def test_bound_continuation_fragment_keeps_inherited_header(case):
    # Headed appendix table, then two headerless continuation fragments;
    # only the last fragment holds the reviewed asset. Clearing the
    # unbound fragments during issue normalization (or month rollover)
    # must not strand the bound fragment without its inherited schema.
    from app.monthly_report_issues import canonical_issues
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    north, south = (site.title for site in draft.profile.facilities)
    headers = ('Facility', 'Item', 'Asset', 'End of Useful Life', 'Notes')
    tables = (
        ReportTable(headers, ((south, '7', 'PUMP-B', '2032', 'Headed fragment'),),
                    'synthetic:appendix-headed'),
        ReportTable((), ((north, '7', 'PUMP-C', '2033', 'Middle fragment'),),
                    'synthetic:appendix-middle'),
        ReportTable((), ((north, '7', 'PUMP-A', '2031', 'Bound fragment'),),
                    'synthetic:appendix-bound'),
    )
    section = next(s for s in default_sections() if s.key == 'issues')
    appendix = ResolvedBlock('equipment_issues', 'Last month',
                             text='Synthetic appendix notes.', extra_tables=tables)
    draft = replace(draft, sections=(*draft.sections, section),
                    blocks=(*draft.blocks, appendix))
    candidate, = propose(draft)[0]
    assert ('equipment_issues', 2) in {(t.block, t.table) for t in candidate.targets}
    changed = apply(draft, candidate, confirmed=True)
    assert check_binding(changed) == ''

    normalized = canonical_issues(changed)
    block = next(b for b in normalized.blocks if b.key == 'equipment_issues')
    assert block.extra_tables[2].rows[0][3] == '2041'
    assert block.extra_tables[2].columns == headers
    assert check_binding(normalized) == ''
    verify_originals(normalized)
    assert canonical_issues(normalized) == normalized

    next_month = new_month_draft(changed, ReportPeriod(2026, 12))
    block = next(b for b in next_month.blocks if b.key == 'equipment_issues')
    assert block.extra_tables[2].rows[0][3] == '2041'
    assert block.extra_tables[2].columns == headers
    assert check_binding(next_month) == ''
    verify_originals(next_month)


def test_unreviewed_asset_appendix_survives_issue_normalization(case):
    # Opening Equipment Performance Issues before any replacement review
    # must not convert a recognizable asset-schedule appendix into issue
    # cards: Capital review still needs it as a reconciliation target.
    from app.monthly_report_issues import canonical_issues
    draft, _ = case
    draft = _with_asset_appendix(draft, 'equipment_issues', 'issues')
    normalized = canonical_issues(draft)
    appendix = next(b for b in normalized.blocks if b.key == 'equipment_issues')
    assert appendix.extra_tables[0].rows[0][3] == '2031'
    assert not any('PUMP-A' in item.text for item in normalized.follow_ups
                   if item.category == 'issue')
    assert canonical_issues(normalized) == normalized
    # The preserved appendix is still found and reconciled afterward.
    candidate, = propose(normalized)[0]
    assert 'equipment_issues' in {target.block for target in candidate.targets}
    changed = apply(normalized, candidate, confirmed=True)
    appendix = next(b for b in changed.blocks if b.key == 'equipment_issues')
    assert appendix.extra_tables[0].rows[0][3] == '2041'
    assert check_binding(changed) == ''


def test_bound_appendix_table_found_by_reference_after_reorder(case):
    # A referenced appendix table that moved to another index is still
    # the bound table (check_binding identifies it by reference), so
    # issue normalization must preserve it at its current index.
    from app.monthly_report_issues import canonical_issues
    changed = _equipment_appendix_reviewed(case)
    appendix = next(b for b in changed.blocks if b.key == 'equipment_issues')
    filler = ReportTable(('Issue', 'Status'), (('Synthetic leak', 'Open'),),
                         'synthetic:issue-table')
    moved = replace(appendix, extra_tables=(filler, *appendix.extra_tables))
    reordered = replace(changed, blocks=tuple(
        moved if b.key == 'equipment_issues' else b for b in changed.blocks))
    assert check_binding(reordered) == ''
    normalized = canonical_issues(reordered)
    appendix = next(b for b in normalized.blocks if b.key == 'equipment_issues')
    assert appendix.extra_tables[1].rows[0][3] == '2041'
    assert 'reviewed replacement record effective 2026-08-05' in appendix.text
    assert check_binding(normalized) == ''
    verify_originals(normalized)


def test_omitted_carried_appendix_keeps_needs_review_label_when_included_again(case):
    # A left-out Training appendix keeps its asset rows over a rollover.
    # "Include in this report" sets its source to This month, so the carry
    # marker must already be there or previous timings print as current.
    from app.monthly_report_capital_replacement import (
        carried_unverified, label_carried_timings_for_output)
    from app.monthly_report_setup import new_month_draft
    draft, _ = case
    draft = _with_asset_appendix(replace(draft, sources=()))
    draft = replace(draft, blocks=tuple(
        replace(block, source='Omit') if block.key == 'training_summary' else
        replace(block, source='This month') for block in draft.blocks))
    rolled = new_month_draft(draft, ReportPeriod(2026, 12))
    appendix = next(b for b in rolled.blocks if b.key == 'training_summary')
    if not any(table.rows for table in appendix.extra_tables):
        pytest.skip('Omitted appendix rows are not kept by this rollover.')
    assert appendix.source == 'Omit'
    included = replace(rolled, blocks=tuple(
        replace(b, source='This month') if b.key == 'training_summary' else b
        for b in rolled.blocks))
    assert carried_unverified(included)
    labeled = label_carried_timings_for_output(included)
    shown = next(b for b in labeled.blocks if b.key == 'training_summary')
    years = [row[3] for table in shown.extra_tables for row in table.rows if len(row) > 3]
    assert years and all(year.endswith('(needs review)') for year in years)
