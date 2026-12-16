"""Previous-report proposals remain sourced, scoped, and unconfirmed."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_checks import preflight
from app.monthly_report_followups import confirmation, problems
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_start_import import analyze_starting_report, automatic_section_plans
from app.monthly_report_start_proposals import carry_starting_proposals
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_start_import import save_start, start_app


def _source(tmp_path, profile, *, month='August 2026', rows=None):
    document = Document()
    document.add_heading(profile.facilities[0].title, 0)
    document.add_paragraph('Monthly Report · ' + month)
    document.add_heading('Pending & Declined Proposals', 1)
    rows = rows or (
        (profile.facilities[0].title, 'A-001', 'Replace synthetic valve', 'Pending', '$1200'),
        (profile.facilities[0].title, 'A-002', 'Inspect synthetic fan', 'Declined', '$2500'),
    )
    headings = ('Facility', 'Proposal ID', 'Scope', 'Status', 'Amount')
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
    assert all(any('Confirm this proposal' in problem for problem in problems(item, draft)) for item in proposals)
    assert sum(check.code == 'follow_up' and check.blocking for check in preflight(draft)) >= 2
    assert path.read_bytes() == original

    # The same retained candidates become output only after a decision for
    # this month; their source's price column never becomes client content.
    from app.monthly_report_designs import BUILTIN_PREFIX
    from app.monthly_report_docx import assemble_docx
    confirmed = replace(draft,
        profile=replace(draft.profile, template=BUILTIN_PREFIX + 'standard', imported_from=''),
        sections=tuple(section for section in draft.sections if section.key == 'proposals'),
        blocks=(), follow_ups=tuple(replace(item, reviewed_fingerprint=confirmation(item, draft.period))
                                   for item in proposals))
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
    second_item = replace(second_item, included=False)
    edited = replace(first, follow_ups=(first_item, second_item))
    repeated = carry_starting_proposals(edited, inspection, analysis, plans.values(), filename=path.name)
    assert repeated == edited
    assert first_item.source_item_ref.endswith(':row:2')
    assert second_item.source_item_ref.endswith(':row:3')


def test_changed_source_details_invalidate_a_carried_proposal_reference(tmp_path):
    path = _source(tmp_path, synthetic_profiles()[0])
    draft, inspection, analysis, plans = _candidate(path)
    carried = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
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
    omitted = replace(first, follow_ups=(first.follow_ups[0], replace(first.follow_ups[1], included=False)))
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
        blocks=(), follow_ups=tuple(replace(item, reviewed_fingerprint=confirmation(item, draft.period))
                                   for item in draft.follow_ups))
    package = generate_report(confirmed, acknowledged_fingerprint=confirmed.fingerprint)
    assert package.pdf and not package.pdf_error
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = '\n'.join(page.get_text() for page in pdf)
    assert 'Replace synthetic valve' in text and 'Inspect synthetic fan' in text
    assert '$1200' not in text and '$2500' not in text
