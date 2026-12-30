"""Previous-report proposals remain sourced, scoped, and explicit carry-over only."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_checks import preflight
from app.monthly_report_followups import carry_over_proposals, confirmation, problems
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
from app.monthly_report_start_proposals import carry_starting_proposals
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_start_import import save_start, start_app


def _source(tmp_path, profile, *, month='August 2026', rows=None, headings=None):
    document = Document()
    document.add_heading(profile.facilities[0].title, 0)
    document.add_paragraph('Monthly Report · ' + month)
    document.add_heading('Pending & Declined Proposals', 1)
    rows = rows or (
        (profile.facilities[0].title, 'A-001', 'Replace synthetic valve', 'Pending', '$1200'),
        (profile.facilities[0].title, 'A-002', 'Inspect synthetic fan', 'Declined', '$2500'),
    )
    headings = headings or ('Facility', 'Proposal ID', 'Scope', 'Status', 'Amount')
    table = document.add_table(rows=len(rows) + 1, cols=len(headings))
    for row, values in zip(table.rows, (headings, *rows)):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / 'synthetic-prior-report.docx'
    document.save(path)
    return path


def _candidate(path, profile=None):
    profile = profile or synthetic_profiles()[0]
    inspection = inspect_docx(path)
    period = ReportPeriod(2026, 9)
    analysis = analyze_starting_report(inspection, profile, period,
                                       confirmed_sites=profile.facilities)
    plans = automatic_section_plans(inspection, analysis)
    draft = synthetic_draft(profile, period)
    return draft, inspection, analysis, plans


def test_actual_starting_report_saves_source_and_requires_current_review(tmp_path, monkeypatch):
    profile = synthetic_profiles()[0]
    path = _source(tmp_path, profile)
    original = path.read_bytes()
    app = start_app(monkeypatch, tmp_path, path)
    draft = save_start(app)
    proposals = [item for item in draft.follow_ups if item.category == 'proposal']
    assert [item.status for item in proposals] == ['pending', 'declined']
    assert all(item.carried_from == '2026-08' and not item.reviewed_fingerprint for item in proposals)
    assert all('Amount' not in item.text and '$' not in item.text for item in proposals)
    source, = draft.sources
    assert sources.source_bytes(draft.profile, source) == original
    assert all(item.source_item_ref.startswith(f'docx:{source.sha256}:') for item in proposals)
    assert all(item.references[0].startswith(source.id + ':') for item in proposals)
    assert all(not item.included and item.carryover_candidate for item in proposals)
    assert not [check for check in preflight(draft)
                if check.code == 'follow_up' and check.blocking]
    carried = carry_over_proposals(draft)
    assert all(any('Confirm this proposal' in problem for problem in problems(item, carried))
               for item in carried.follow_ups)
    assert sum(check.code == 'follow_up' and check.blocking for check in preflight(carried)) >= 2
    assert path.read_bytes() == original

    # The same retained candidates become output only after explicit
    # carry-over and a decision for this month; prices never become content.
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_docx import assemble_docx
    confirmed = replace(draft,
        profile=replace(draft.profile, template=BUILTIN_PREFIX + 'standard', imported_from=''),
        sections=tuple(section for section in draft.sections if section.key == 'proposals'),
        blocks=(), follow_ups=tuple(
            replace(item, reviewed_fingerprint=confirmation(item, draft.period))
            for item in carry_over_proposals(draft).follow_ups))
    result = Document(BytesIO(assemble_docx(confirmed, acknowledged_fingerprint=confirmed.fingerprint)))
    text = '\n'.join(paragraph.text for paragraph in result.paragraphs)
    assert 'Replace synthetic valve' in text and 'Inspect synthetic fan' in text
    assert '$1200' not in text and '$2500' not in text


def test_same_source_replay_preserves_edits_confirmations_and_exclusions(tmp_path):
    path = _source(tmp_path, synthetic_profiles()[0])
    draft, inspection, analysis, plans = _candidate(path)
    first = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    first_item, second_item = first.follow_ups
    first_item = replace(first_item, text=first_item.text + '; reviewer note', status='on_hold')
    first_item = replace(first_item, reviewed_fingerprint=confirmation(first_item, first.period))
    second_item = replace(second_item, included=False, carryover_candidate=False)
    edited = replace(first, follow_ups=(first_item, second_item))
    repeated = carry_starting_proposals(edited, inspection, analysis, plans.values(), filename=path.name)
    assert repeated == edited
    assert first_item.source_item_ref.endswith(':row:2')
    assert second_item.source_item_ref.endswith(':row:3')


def test_changed_source_details_invalidate_a_carried_proposal_reference(tmp_path):
    path = _source(tmp_path, synthetic_profiles()[0])
    draft, inspection, analysis, plans = _candidate(path)
    carried = carry_over_proposals(carry_starting_proposals(
        draft, inspection, analysis, plans.values(), filename=path.name))
    item = replace(carried.follow_ups[0], reviewed_fingerprint=confirmation(carried.follow_ups[0], carried.period))
    changed = replace(carried, sources=(replace(carried.sources[0], findings='Changed source details'),))
    assert any('source changed or is missing' in message for message in problems(item, changed))


def test_identical_rows_remain_distinct_and_omitted_occurrence_stays_omitted(tmp_path):
    profile = synthetic_profiles()[0]
    row = (profile.facilities[0].title, 'A-001', 'Replace synthetic valve', 'Pending', '$1200')
    path = _source(tmp_path, profile, rows=(row, row))
    draft, inspection, analysis, plans = _candidate(path)
    first = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert len(first.follow_ups) == 2 and first.follow_ups[0].key != first.follow_ups[1].key
    assert [item.source_item_ref.rsplit(':', 1)[1] for item in first.follow_ups] == ['2', '3']
    omitted = replace(first, follow_ups=(first.follow_ups[0], replace(first.follow_ups[1], included=False, carryover_candidate=False)))
    assert carry_starting_proposals(omitted, inspection, analysis, plans.values(), filename=path.name) == omitted


@pytest.mark.parametrize('change', ['foreign', 'same_month', 'future', 'unknown_month', 'omit', 'source_mismatch'])
def test_unproved_scope_or_period_never_offers_prior_items(tmp_path, change):
    profile = synthetic_profiles()[0]
    month = {'same_month': 'September 2026', 'future': 'October 2026',
             'unknown_month': 'undated'}.get(change, 'August 2026')
    path = _source(tmp_path, profile, month=month)
    draft, inspection, analysis, plans = _candidate(path)
    if change == 'foreign':
        analysis = replace(analysis, site_relation='other')
    elif change == 'omit':
        plans['proposals']['omit'] = True
    elif change == 'source_mismatch':
        plans['proposals']['source_sha256'] = '0' * 64
    assert carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name) == draft


def test_foreign_row_is_not_imported_from_an_otherwise_matching_report(tmp_path):
    profile = synthetic_profiles()[0]
    path = _source(tmp_path, profile, rows=(
        ('Different Facility', 'A-001', 'Foreign work', 'Pending', '$1200'),
        (profile.facilities[0].title, 'A-002', 'Local work', 'Pending', '$2500'),
    ))
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert len(result.follow_ups) == 1 and 'Local work' in result.follow_ups[0].text
    assert result.follow_ups[0].source_item_ref.endswith(':row:3')
    assert not any('Foreign work' in item.text for item in result.follow_ups)


def test_legacy_followup_identity_keeps_its_original_fingerprint():
    from app.monthly_report_model import ReportFollowUp, _digest, followup_record
    item = ReportFollowUp('old', 'proposal', 'Synthetic work', '2026-08', status='pending')
    assert 'source_item_ref' not in followup_record(item)
    assert 'carryover_candidate' not in followup_record(item)
    assert _digest(item) == _digest(replace(item, source_item_ref=''))


@requires_libreoffice
def test_reviewed_prior_rows_reach_pdf_without_prices(tmp_path, monkeypatch):
    import pymupdf
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_docx import generate_report

    profile = synthetic_profiles()[0]
    path = _source(tmp_path, profile)
    draft = save_start(start_app(monkeypatch, tmp_path, path))
    confirmed = replace(draft,
        profile=replace(draft.profile, template=BUILTIN_PREFIX + 'standard', imported_from=''),
        sections=tuple(section for section in draft.sections if section.key == 'proposals'),
        blocks=(), follow_ups=tuple(
            replace(item, reviewed_fingerprint=confirmation(item, draft.period))
            for item in carry_over_proposals(draft).follow_ups))
    package = generate_report(confirmed, acknowledged_fingerprint=confirmed.fingerprint)
    assert package.pdf and not package.pdf_error
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = ' '.join('\n'.join(page.get_text() for page in pdf).split())
    assert 'Replace synthetic valve' in text and 'Inspect synthetic fan' in text
    assert '$1200' not in text and '$2500' not in text


_ASSET = ('Facility', 'Asset ID', 'Equipment', 'Model')


@pytest.mark.parametrize('headings, rows, expected', [
    # Description + decision is a proposal, not an asset record.
    (_ASSET + ('Description', 'Status'), [('A-1', 'Pump', 'M1', 'Replace seal', 'Pending')], ['Replace seal']),
    # Project # + Scope with unknown status: offered unconfirmed, never Declined.
    (_ASSET + ('Project #', 'Scope', 'Status'), [('A-1', 'Pump', 'M1', 'P-9', 'Replace seal', 'Unknown')], ['Replace seal']),
    # Control: inventory-only row stays out.
    (_ASSET + ('Status',), [('A-1', 'Pump', 'M1', 'Operating')], []),
    # Control: scoped equipment row with a decision.
    (_ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', 'Replace seal', 'Pending')], ['Replace seal']),
    # Mixed table: only the proposal row is offered.
    (_ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', '', 'Operating'),
                                    ('A-2', 'Fan', 'M2', 'Replace belt', 'Pending')], ['Replace belt']),
])
def test_inventory_guard_is_per_row(tmp_path, headings, rows, expected):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert len(result.follow_ups) == len(expected)
    for item, text in zip(result.follow_ups, expected):
        assert text in item.text and item.status in {'pending', 'not_confirmed'}
        assert not item.included and item.carryover_candidate
        assert not item.reviewed_fingerprint
    if expected and 'Unknown' in str(rows):
        assert result.follow_ups[0].status == 'not_confirmed'
    assert path.read_bytes() == path.read_bytes()


def _confirmed(draft, *, carry=True):
    from app.monthly_report_designs import BUILTIN_PREFIX
    if carry:
        draft = carry_over_proposals(draft)
    return replace(draft,
        profile=replace(draft.profile, template=BUILTIN_PREFIX + 'standard', imported_from=''),
        sections=tuple(section for section in draft.sections if section.key == 'proposals'),
        blocks=(), follow_ups=tuple(replace(item, reviewed_fingerprint=confirmation(item, draft.period))
                                   for item in draft.follow_ups))


@requires_libreoffice
def test_mixed_table_replay_and_generated_word_pdf(tmp_path, monkeypatch):
    import pymupdf
    from app.monthly_report_docx import generate_report

    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=_ASSET + ('Quote ID', 'Description', 'Status', 'Amount'), rows=[
        (title, 'A-1', 'Synthetic Pump', 'M1', '', '', 'Operating', ''),
        (title, 'A-2', 'Synthetic Fan', 'M2', 'Q-2', 'Replace belt', 'Pending', '$777')])
    original = path.read_bytes()
    first = save_start(start_app(monkeypatch, tmp_path, path))
    assert len(first.follow_ups) == 1 and first.follow_ups[0].source_item_ref.endswith(':row:3')
    # Reviewer edits survive a repeated carry (reopen).
    draft, inspection, analysis, plans = _candidate(path)
    edited = replace(first, follow_ups=(replace(first.follow_ups[0], text=first.follow_ups[0].text + '; note'),))
    assert carry_starting_proposals(edited, inspection, analysis, plans.values(), filename=path.name) == edited
    package = generate_report(_confirmed(first), acknowledged_fingerprint=_confirmed(first).fingerprint)
    word = '\n'.join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = '\n'.join(page.get_text() for page in pdf)
    for text in (word, pdf_text):
        assert 'Replace belt' in text and 'Synthetic Pump' not in text and '$777' not in text
    assert path.read_bytes() == original


@requires_libreoffice
def test_inventory_only_start_prints_none_proposals_page(tmp_path, monkeypatch):
    import pymupdf
    from app.monthly_report_docx import generate_report

    profile = synthetic_profiles()[0]
    path = _source(tmp_path, profile, headings=_ASSET + ('Status',),
                   rows=[(profile.facilities[0].title, 'A-1', 'Synthetic Pump', 'M1', 'Operating')])
    result = save_start(start_app(monkeypatch, tmp_path, path))
    assert not [item for item in result.follow_ups if item.category == 'proposal']
    package = generate_report(_confirmed(result), acknowledged_fingerprint=_confirmed(result).fingerprint)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = '\n'.join(page.get_text() for page in pdf)
    assert 'Synthetic Pump' not in text
    assert 'Pending & Declined' in text and 'None' in text


_REVIEW_CASES = [
    # Negatives: asset or work-order records must not become proposal candidates.
    ('placeholder project id', _ASSET + ('Project #', 'Scope', 'Status'), [('A-1', 'Pump', 'M1', 'TBD', '', 'Operating')], []),
    ('n/a project id with description', _ASSET + ('Project #', 'Description', 'Status'), [('A-1', 'Pump', 'M1', 'N/A', 'Centrifugal chiller', 'Approved')], []),
    ('maintenance id, operating', ('Facility', 'Maintenance ID', 'Equipment', 'Status'), [('MX-4', 'Pump', 'Operating')], []),
    ('equipment description, generic approved', _ASSET + ('Description', 'Status'), [('A-1', 'Pump', 'M1', 'Centrifugal chiller', 'Approved')], []),
    ('pending work order', ('Facility', 'Work Order', 'Asset ID', 'Equipment', 'Description', 'Status'), [('WO-7', 'A-1', 'Pump', 'Replace belt', 'Pending')], []),
    ('reduced inventory headers', ('Facility', 'Asset ID', 'Equipment', 'Status'), [('A-1', 'Pump', 'Operating'), ('A-2', 'Fan', 'Pending')], []),
    ('blank quote id, inventory row', ('Facility', 'Asset ID', 'Equipment', 'Model', 'Quote ID', 'Status'), [('A-1', 'Pump', 'M1', '', 'Operating')], []),
    # Positives: genuine, including ambiguous, proposals stay.
    ('meaningful quote id', ('Facility', 'Asset ID', 'Equipment', 'Model', 'Quote ID', 'Description', 'Status'), [('A-1', 'Pump', 'M1', 'Q-12', 'Replace seal', 'Unknown')], ['Replace seal']),
    ('scoped action, unknown status', _ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', 'Replace seal', 'Unknown')], ['Replace seal']),
    ('mixed, blank quote id', ('Facility', 'Asset ID', 'Equipment', 'Model', 'Quote ID', 'Scope', 'Status'),
     [('A-1', 'Pump', 'M1', '', '', 'Operating'), ('A-2', 'Fan', 'M2', '', 'Replace belt', 'Pending')], ['Replace belt']),
]


@pytest.mark.parametrize('label, headings, rows, expected', _REVIEW_CASES, ids=[c[0] for c in _REVIEW_CASES])
def test_review_cases_negative_and_positive_together(tmp_path, label, headings, rows, expected):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert [text in item.text for item, text in zip(result.follow_ups, expected)] == [True] * len(expected)
    assert len(result.follow_ups) == len(expected)
    assert all(not item.reviewed_fingerprint for item in result.follow_ups)


@requires_libreoffice
def test_corrected_mixed_candidate_survives_reopen_exclusion_and_prints_once(tmp_path, monkeypatch):
    import pymupdf
    from app.monthly_report_docx import generate_report

    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    heads = ('Facility', 'Asset ID', 'Equipment', 'Model', 'Quote ID', 'Scope', 'Status')
    path = _source(tmp_path, profile, headings=heads, rows=[
        (title, 'A-1', 'Synthetic Pump', 'M1', '', '', 'Operating'),
        (title, 'A-2', 'Synthetic Fan', 'M2', 'Q-2', 'Replace belt', 'Pending'),
        (title, 'A-3', 'Synthetic Damper', 'M3', 'Q-5', 'Repair damper', 'Unknown')])
    first = save_start(start_app(monkeypatch, tmp_path, path))
    assert [i.status for i in first.follow_ups] == ['pending', 'not_confirmed']
    draft, inspection, analysis, plans = _candidate(path)
    kept = replace(first.follow_ups[0], text=first.follow_ups[0].text + '; reviewer note')
    gone = replace(first.follow_ups[1], included=False, carryover_candidate=False)
    edited = replace(first, follow_ups=(kept, gone))
    assert carry_starting_proposals(edited, inspection, analysis, plans.values(), filename=path.name) == edited
    confirmed = _confirmed(edited)
    package = generate_report(confirmed, acknowledged_fingerprint=confirmed.fingerprint)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = '\n'.join(page.get_text() for page in pdf)
    word = '\n'.join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
    for text in (word, pdf_text):
        assert text.count('Replace belt') == 1 and 'reviewer note' in text
        assert 'Repair damper' not in text and 'Synthetic Pump' not in text


_WO = ('Facility', 'Work Order #', 'Project ID', 'Work Description', 'Status')
_V3_CASES = [
    ('work order + project id + generic work description', _WO, [('WO-1', 'P-1', 'Replace belt', 'Pending')], [], []),
    ('negated scope', _ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', 'Do not replace, inventory only', 'Pending')], [], []),
    ('placeholder scope typed approved', _ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', 'N/A', 'Approved')], [], []),
    ('quote id not applicable', _ASSET + ('Quote ID', 'Scope', 'Status'), [('A-1', 'Pump', 'M1', 'Not Applicable', '', 'Operating')], [], []),
    ('alternate inventory headers', ('Facility', 'Tag ID', 'Equipment Description', 'Operating Status'), [('T-1', 'Pump', 'Operating')], [], []),
    ('future-dated quote', ('Facility', 'Quote ID', 'Scope', 'Quote Date', 'Status'), [('Q-1', 'Replace seal', '2026-10-05', 'Pending')], [], []),
    ('current-dated quote control', ('Facility', 'Quote ID', 'Scope', 'Quote Date', 'Status'), [('Q-1', 'Replace seal', '2026-08-10', 'Pending')], ['Replace seal'], []),
    # Uncertain wording is review-only: excluded, not blocking, never typed as a decision.
    ('status-like scope typed approved', _ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', 'In service since January', 'Approved')], [], ['In service since January']),
    ('noun-phrase scope, unknown status', _ASSET + ('Scope', 'Status'), [('A-1', 'Pump', 'M1', 'Compressor 2 motor', 'Unknown')], [], ['Compressor 2 motor']),
]


@pytest.mark.parametrize('label, headings, rows, admitted, review', _V3_CASES, ids=[c[0] for c in _V3_CASES])
def test_v3_negatives_review_only_and_controls(tmp_path, label, headings, rows, admitted, review):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    # Admitted and review rows alike wait as explicit carry-over candidates.
    assert all(not i.included and i.carryover_candidate for i in result.follow_ups)
    assert len(result.follow_ups) == len(admitted) + len(review)
    for text in admitted + review:
        assert any(text in i.text for i in result.follow_ups)
    held = [i for i in result.follow_ups if any(t in i.text for t in review)]
    assert all(i.status == 'not_confirmed' and not i.reviewed_fingerprint for i in held)
    # Review-only items never block the report.
    assert not [c for c in preflight(result) if c.code == 'follow_up' and c.blocking]


@requires_libreoffice
def test_saved_and_reloaded_mixed_candidate_keeps_edit_and_exclusion_and_prints_once(tmp_path, monkeypatch):
    import pymupdf
    from app.monthly_report_docx import generate_report

    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    heads = ('Facility', 'Asset ID', 'Equipment', 'Model', 'Quote ID', 'Scope', 'Status')
    path = _source(tmp_path, profile, headings=heads, rows=[
        (title, 'A-1', 'Synthetic Pump', 'M1', '', '', 'Operating'),
        (title, 'A-2', 'Synthetic Fan', 'M2', 'Q-2', 'Replace belt', 'Pending'),
        (title, 'A-3', 'Synthetic Damper', 'M3', 'Q-5', 'Repair damper', 'Unknown')])
    first = save_start(start_app(monkeypatch, tmp_path, path))
    kept = replace(first.follow_ups[0], text=first.follow_ups[0].text + '; reviewer note')
    gone = replace(first.follow_ups[1], included=False, carryover_candidate=False)
    saved = library.save_snapshot(replace(first, follow_ups=(kept, gone)), expected_revision=0)
    reloaded = library.load_snapshot(first.profile.contract, first.profile.key, first.period)
    assert reloaded is not None and reloaded.revision == saved.revision
    items = reloaded.draft.follow_ups
    assert [i.text for i in items] == [kept.text, gone.text]
    assert [i.included for i in items] == [False, False]
    assert [i.carryover_candidate for i in items] == [True, False]
    draft, inspection, analysis, plans = _candidate(path)
    assert carry_starting_proposals(reloaded.draft, inspection, analysis, plans.values(), filename=path.name) == reloaded.draft
    confirmed = _confirmed(reloaded.draft)
    package = generate_report(confirmed, acknowledged_fingerprint=confirmed.fingerprint)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        pdf_text = '\n'.join(page.get_text() for page in pdf)
    word = '\n'.join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
    for text in (word, pdf_text):
        assert text.count('Replace belt') == 1 and 'reviewer note' in text
        assert 'Repair damper' not in text and 'Synthetic Pump' not in text


_QH = ('Facility', 'Quote ID', 'Scope', 'Quote Date', 'Status')
_QS = _ASSET + ('Quote ID', 'Scope', 'Status')
_V4_CASES = [
    # Typed date parsing: every future form drops; ambiguous explicit dates are held for review.
    ('future 2026/10/05', _QH, [('Q-1', 'Replace seal', '2026/10/05', 'Pending')], [], []),
    ('future 2026-10-5', _QH, [('Q-1', 'Replace seal', '2026-10-5', 'Pending')], [], []),
    ('future ISO timestamp', _QH, [('Q-1', 'Replace seal', '2026-10-05T12:00:00', 'Pending')], [], []),
    ('future 10/15/26', _QH, [('Q-1', 'Replace seal', '10/15/26', 'Pending')], [], []),
    ('future 10/15/2026', _QH, [('Q-1', 'Replace seal', '10/15/2026', 'Pending')], [], []),
    ('future Oct 5, 2026', _QH, [('Q-1', 'Replace seal', 'Oct 5, 2026', 'Pending')], [], []),
    ('ambiguous 10/05/26 held', _QH, [('Q-1', 'Replace seal', '10/05/26', 'Pending')], [], ['Replace seal']),
    ('untypable date held', _QH, [('Q-1', 'Replace seal', 'week 3 of Q4', 'Pending')], [], ['Replace seal']),
    ('current 08/20/26 admitted', _QH, [('Q-1', 'Replace seal', '08/20/26', 'Pending')], ['Replace seal'], []),
    ('ambiguous 08/10/26 held', _QH, [('Q-1', 'Replace seal', '08/10/26', 'Pending')], [], ['Replace seal']),
    # Shorthand exclusion wording never admits.
    ('DNR shorthand', _QS, [('A-1', 'Pump', 'M1', '', 'DNR replace seal', 'Pending')], [], []),
    ('inv only shorthand', _QS, [('A-1', 'Pump', 'M1', '', 'Inv. only - replace seal', 'Pending')], [], []),
    ('N/R shorthand', _QS, [('A-1', 'Pump', 'M1', '', 'N/R', 'Approved')], [], []),
    ('FYI shorthand', _QS, [('A-1', 'Pump', 'M1', '', 'Replace seal (FYI)', 'Pending')], [], []),
    # Work-order heading variants need a real proposal id.
    ('work order reference heading', ('Facility', 'Work Order Reference', 'Quote ID', 'Scope', 'Status'), [('WO-1', '', 'Replace belt', 'Pending')], [], []),
    ('work order reference with real quote id', ('Facility', 'Work Order Reference', 'Quote ID', 'Scope', 'Status'), [('WO-1', 'Q-9', 'Replace belt', 'Pending')], ['Replace belt'], []),
    # The word "existing" no longer disqualifies genuine work.
    ('existing seal work, no id: suggestion only', _QS, [('A-1', 'Pump', 'M1', '', 'Replace worn existing seal', 'Pending')], [], ['Replace worn existing seal']),
    ('existing seal work, real id', _QS, [('A-1', 'Pump', 'M1', 'Q-3', 'Replace worn existing seal', 'Pending')], ['Replace worn existing seal'], []),
    # Blank / Not Applicable id with non-actionable or negated scope is never typed Approved.
    ('blank id, non-actionable scope, approved', _QS, [('A-1', 'Pump', 'M1', '', 'Seal condition', 'Approved')], [], ['Seal condition']),
    ('N/A id, non-actionable scope, approved', _QS, [('A-1', 'Pump', 'M1', 'Not Applicable', 'Seal condition', 'Approved')], [], ['Seal condition']),
    ('blank id, negated scope, approved', _QS, [('A-1', 'Pump', 'M1', '', 'Do not replace seal', 'Approved')], [], []),
    ('plain table, blank id, vague scope', ('Facility', 'Quote ID', 'Scope', 'Status'), [('', 'Seal condition', 'Approved')], [], ['Seal condition']),
]


@pytest.mark.parametrize('label, headings, rows, admitted, review', _V4_CASES, ids=[c[0] for c in _V4_CASES])
def test_v4_strict_allow_path(tmp_path, label, headings, rows, admitted, review):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    # Admitted and review rows alike wait as explicit carry-over candidates.
    assert all(not i.included and i.carryover_candidate for i in result.follow_ups)
    assert len(result.follow_ups) == len(admitted) + len(review)
    for text in admitted + review:
        assert any(text in i.text for i in result.follow_ups)
    held = [i for i in result.follow_ups if any(t in i.text for t in review)]
    assert all(i.status == 'not_confirmed' and not i.reviewed_fingerprint for i in held)
    assert not [c for c in preflight(result) if c.code == 'follow_up' and c.blocking]


_QD = ('Facility', 'Quote ID', 'Scope', 'Quote Date', 'Status')
_Q4 = ('Facility', 'Quote ID', 'Scope', 'Status')
_V5_CASES = [
    # Identity spoofing: only exact identifier header roles with identifier-shaped values count.
    ('inventory label in Proposal Scope', ('Facility', 'Proposal Scope', 'Status'), [('Pump A-1 inventory label', 'Approved')], [], ['Pump A-1 inventory label']),
    ('audit prose under Proposal Log', ('Facility', 'Proposal Log', 'Status'), [('Audit complete 2026', 'Approved')], [], []),
    ('prose in a Quote column', ('Facility', 'Quote', 'Status'), [('Q4 inventory review', 'Approved')], [], []),
    ('amount column is not an identity', ('Facility', 'Quote Amount', 'Status'), [('$500', 'Approved')], [], []),
    ('proposal status column is not an identity', ('Facility', 'Proposal Status', 'Scope'), [('P-9', 'Replace seal')], [], ['Replace seal']),
    ('plain Proposal column with a real id', ('Facility', 'Proposal', 'Status'), [('P-9', 'Pending')], ['P-9'], []),
    # A real id with negated scope is review-only, never typed Approved.
    ('real id, do not replace, approved', _Q4, [('Q-7', 'Do not replace', 'Approved')], [], ['Do not replace']),
    ('real id, inventory only, pending', _Q4, [('Q-7', 'Inventory only', 'Pending')], [], ['Inventory only']),
    # Verb-first evasions.
    ('Inspection completed', _Q4, [('', 'Inspection completed', 'Approved')], [], ['Inspection completed']),
    ('Installation date unknown', _Q4, [('', 'Installation date unknown', 'Approved')], [], ['Installation date unknown']),
    ('Replacement year 2040', _Q4, [('', 'Replacement year 2040', 'Approved')], [], ['Replacement year 2040']),
    ('bare Add', _Q4, [('', 'Add', 'Approved')], [], ['Add']),
    ('bare Replace', _Q4, [('', 'Replace', 'Pending')], [], ['Replace']),
    ('Replace 2040', _Q4, [('', 'Replace 2040', 'Pending')], [], ['Replace 2040']),
    ('Upgraded 2019', _Q4, [('', 'Upgraded 2019', 'Approved')], [], ['Upgraded 2019']),
    ('Remove from service', _Q4, [('', 'Remove from service', 'Pending')], [], ['Remove from service']),
    ('replacement of noun phrase, no id: suggestion only', _Q4, [('', 'Replacement of supply fan belt', 'Pending')], [], ['Replacement of supply fan belt']),
    ('replacement of noun phrase, real id', _Q4, [('Q-8', 'Replacement of supply fan belt', 'Pending')], ['Replacement of supply fan belt'], []),
    # Real calendar validation: impossible or malformed dates are held excluded.
    ('Aug 99', _QD, [('Q-1', 'Replace seal', 'Aug 99', 'Pending')], [], ['Replace seal']),
    ('Feb 30 2026', _QD, [('Q-1', 'Replace seal', 'Feb 30 2026', 'Pending')], [], ['Replace seal']),
    ('2026-02-30', _QD, [('Q-1', 'Replace seal', '2026-02-30', 'Pending')], [], ['Replace seal']),
    ('2026-13-01', _QD, [('Q-1', 'Replace seal', '2026-13-01', 'Pending')], [], ['Replace seal']),
    ('bad ISO time', _QD, [('Q-1', 'Replace seal', '2026-08-05T25:00:00', 'Pending')], [], ['Replace seal']),
    ('bogus month name', _QD, [('Q-1', 'Replace seal', 'Smarch 5, 2026', 'Pending')], [], ['Replace seal']),
    ('08/99/26', _QD, [('Q-1', 'Replace seal', '08/99/26', 'Pending')], [], ['Replace seal']),
    ('valid ISO timestamp', _QD, [('Q-1', 'Replace seal', '2026-08-05T12:00:00Z', 'Pending')], ['Replace seal'], []),
    ('valid 5 Aug 2026', _QD, [('Q-1', 'Replace seal', '5 Aug 2026', 'Pending')], ['Replace seal'], []),
    ('valid Feb 28 2026', _QD, [('Q-1', 'Replace seal', 'Feb 28 2026', 'Pending')], ['Replace seal'], []),
    ('future Sept 9, 2026 drops', _QD, [('Q-1', 'Replace seal', 'Sept 9, 2026', 'Pending')], [], []),
]


@pytest.mark.parametrize('label, headings, rows, admitted, review', _V5_CASES, ids=[c[0] for c in _V5_CASES])
def test_v5_allowlisted_identity_positive_signal_and_real_dates(tmp_path, label, headings, rows, admitted, review):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    # Admitted and review rows alike wait as explicit carry-over candidates.
    assert all(not i.included and i.carryover_candidate for i in result.follow_ups)
    assert len(result.follow_ups) == len(admitted) + len(review)
    for text in admitted + review:
        assert any(text in i.text for i in result.follow_ups)
    held = [i for i in result.follow_ups if any(t in i.text for t in review)]
    assert all(i.status == 'not_confirmed' and not i.reviewed_fingerprint for i in held)


_V6_CASES = [
    # ID-less scope, however action-like, is only an excluded suggestion.
    ('TBD id, deferred repair, approved', _Q4, [('TBD', 'Repair deferred until approval', 'Approved')], [], ['Repair deferred until approval']),
    ('no id, repair record attached', _Q4, [('', 'Repair record attached', 'Approved')], [], ['Repair record attached']),
    ('no id, clean verb-first scope', _Q4, [('', 'Replace seal', 'Pending')], [], ['Replace seal']),
    # Typographic apostrophes and dashes are normalised before negation checks.
    ('curly apostrophe negation with real id', _Q4, [('Q-4', 'Don\u2019t replace shaft', 'Approved')], [], ['replace shaft']),
    ('modifier apostrophe negation with real id', _Q4, [('Q-4', 'Don\u02bct replace shaft', 'Approved')], [], ['replace shaft']),
    ('curly apostrophe negation, no id', _Q4, [('', 'Don\u2019t replace shaft', 'Approved')], [], []),
    # Heading variants.
    ('Workorder Number heading, no id', ('Facility', 'Workorder Number', 'Quote ID', 'Scope', 'Status'), [('WO-1', '', 'Replace belt', 'Pending')], [], []),
    ('Work-Order heading with real quote id', ('Facility', 'Workorder Number', 'Quote ID', 'Scope', 'Status'), [('WO-1', 'Q-9', 'Replace belt', 'Pending')], ['Replace belt'], []),
    # Any nonempty, unparseable date evidence is held; placeholders are not evidence.
    ('date next month', _QD, [('Q-1', 'Replace seal', 'next month', 'Pending')], [], ['Replace seal']),
    ('date soon', _QD, [('Q-1', 'Replace seal', 'soon', 'Pending')], [], ['Replace seal']),
    ('invalid +99:99 offset', _QD, [('Q-1', 'Replace seal', '2026-08-05T12:00:00+99:99', 'Pending')], [], ['Replace seal']),
    ('valid -05:00 offset', _QD, [('Q-1', 'Replace seal', '2026-08-05T12:00:00-05:00', 'Pending')], ['Replace seal'], []),
    ('placeholder date TBD is ignored', _QD, [('Q-1', 'Replace seal', 'TBD', 'Pending')], ['Replace seal'], []),
    ('blank date is ignored', _QD, [('Q-1', 'Replace seal', '', 'Pending')], ['Replace seal'], []),
]


@pytest.mark.parametrize('label, headings, rows, admitted, review', _V6_CASES, ids=[c[0] for c in _V6_CASES])
def test_v6_only_an_allowlisted_id_admits_and_unparseable_dates_hold(tmp_path, label, headings, rows, admitted, review):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    # Admitted and review rows alike wait as explicit carry-over candidates.
    assert all(not i.included and i.carryover_candidate for i in result.follow_ups)
    assert len(result.follow_ups) == len(admitted) + len(review)
    for text in admitted + review:
        assert any(text in i.text for i in result.follow_ups)
    held = [i for i in result.follow_ups if any(t in i.text for t in review)]
    assert all(i.status == 'not_confirmed' and not i.reviewed_fingerprint for i in held)
    # Nothing held is typed or blocks the report on its own.
    assert not [c for c in preflight(result) if c.code == 'follow_up' and c.blocking]


_V7_CASES = [
    # Scope-title variants offer the row for review instead of dropping it.
    ('proposal description', ('Facility', 'Proposal Description', 'Status'), [('Replace seal', 'Pending')], ['Replace seal']),
    ('recommended work, unknown status', ('Facility', 'Recommended Work', 'Status'), [('Replace seal', 'Unknown')], ['Replace seal']),
    ('work description', ('Facility', 'Work Description', 'Status'), [('Replace seal', 'Pending')], ['Replace seal']),
    ('description of work', ('Facility', 'Description of Work', 'Status'), [('Replace seal', 'Pending')], ['Replace seal']),
    ('project description', ('Facility', 'Project Description', 'Status'), [('Replace seal', 'Pending')], ['Replace seal']),
    ('awaiting approval decision', ('Facility', 'Description', 'Status'), [('Replace seal', 'Awaiting approval')], ['Replace seal']),
    # Controls: inventory wording and work-order layouts still drop.
    ('work description inventory row', ('Facility', 'Work Description', 'Status'), [('Centrifugal chiller', 'Operating')], []),
    ('work order with work description', ('Facility', 'Work Order', 'Work Description', 'Status'),
     [('WO-7', 'Replace seal', 'Pending')], []),
    ('negated proposal description', ('Facility', 'Proposal Description', 'Status'), [('Do not replace seal', 'Pending')], []),
]


@pytest.mark.parametrize('label, headings, rows, review', _V7_CASES, ids=[c[0] for c in _V7_CASES])
def test_v7_scope_title_variants_are_offered_for_review(tmp_path, label, headings, rows, review):
    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=headings, rows=[(title, *row) for row in rows])
    draft, inspection, analysis, plans = _candidate(path)
    result = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    held = [item for item in result.follow_ups if not item.included]
    assert [t in i.text for i, t in zip(held, review)] == [True] * len(review) and len(held) == len(review)
    assert len(result.follow_ups) == len(review)
    assert all(i.status == 'not_confirmed' and not i.reviewed_fingerprint
               and i.carryover_candidate for i in held)


@requires_libreoffice
def test_held_suggestion_prints_only_after_a_person_promotes_and_confirms_it(tmp_path, monkeypatch):
    import pymupdf
    from app.monthly_report_docx import generate_report

    profile = synthetic_profiles()[0]
    title = profile.facilities[0].title
    path = _source(tmp_path, profile, headings=_Q4, rows=[(title, '', 'Replace seal', 'Pending')])
    draft = save_start(start_app(monkeypatch, tmp_path, path))
    item, = draft.follow_ups
    assert not item.included and item.carryover_candidate
    assert item.status == 'not_confirmed'
    held = _confirmed(draft, carry=False)
    package = generate_report(held, acknowledged_fingerprint=held.fingerprint)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        assert 'Replace seal' not in '\n'.join(page.get_text() for page in pdf)
    promoted = replace(draft, follow_ups=(replace(
        item, included=True, carryover_candidate=False, status='pending'),))
    assert any('Confirm this proposal' in message for message in problems(promoted.follow_ups[0], promoted))
    confirmed = _confirmed(promoted)
    package = generate_report(confirmed, acknowledged_fingerprint=confirmed.fingerprint)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        assert '\n'.join(page.get_text() for page in pdf).count('Replace seal') == 1
