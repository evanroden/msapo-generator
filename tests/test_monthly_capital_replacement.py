"""Synthetic, site- and original-bound Capital replacement review."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_capital_replacement import apply, check_binding, propose, verify_originals
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, default_sections, synthetic_profiles
from app.monthly_report_source_scope import correct_scope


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


from tests.conftest import requires_libreoffice


@requires_libreoffice
def test_replacement_visible_in_preview_word_and_pdf(case):
    import fitz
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
    with fitz.open(stream=package.pdf, filetype='pdf') as pdf:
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
