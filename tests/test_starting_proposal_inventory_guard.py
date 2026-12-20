"""A prior equipment inventory is not automatically a proposal register."""
from docx import Document

from app.monthly_report_checks import preflight
from app.monthly_report_model import synthetic_profiles
from app.monthly_report_start_proposals import carry_starting_proposals
from tests.test_monthly_report_start_proposals import _candidate


def _report(tmp_path, columns, rows):
    profile = synthetic_profiles()[0]
    document = Document()
    document.add_heading(profile.facilities[0].title, 0)
    document.add_paragraph('Monthly Report August 2026')
    document.add_heading('Pending & Declined Proposals', 1)
    table = document.add_table(rows=len(rows) + 1, cols=len(columns))
    for row, values in zip(table.rows, (columns, *rows)):
        for cell, value in zip(row.cells, values):
            cell.text = value
    path = tmp_path / 'synthetic-starting-report.docx'
    document.save(path)
    return path, profile


def test_inventory_table_in_starting_report_does_not_create_proposal_gates(tmp_path):
    site = synthetic_profiles()[0].facilities[0].title
    columns = ('Facility', 'Asset ID', 'Equipment', 'Manufacturer', 'Model', 'Replacement year', 'Status')
    rows = tuple((site, f'ASSET-{n}', f'Synthetic pump {n}', 'Synthetic maker', f'M-{n}', '2040', 'Operating')
                 for n in range(1, 4))
    path, _ = _report(tmp_path, columns, rows)
    original = path.read_bytes()
    draft, inspection, analysis, plans = _candidate(path)
    updated = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert not updated.follow_ups
    assert not any(check.code == 'follow_up' for check in preflight(updated))
    assert path.read_bytes() == original


def test_proposal_with_equipment_details_remains_a_candidate(tmp_path):
    site = synthetic_profiles()[0].facilities[0].title
    columns = ('Facility', 'Asset ID', 'Equipment', 'Model', 'Proposal ID', 'Scope', 'Status')
    rows = ((site, 'ASSET-1', 'Synthetic pump', 'M-1', 'P-1', 'Replace seal', 'Pending'),)
    path, _ = _report(tmp_path, columns, rows)
    draft, inspection, analysis, plans = _candidate(path)
    updated = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert len(updated.follow_ups) == 1
    assert updated.follow_ups[0].status == 'pending'
    assert 'Replace seal' in updated.follow_ups[0].text


def test_ambiguous_scoped_work_with_a_decision_is_an_excluded_suggestion(tmp_path):
    site = synthetic_profiles()[0].facilities[0].title
    columns = ('Facility', 'Asset ID', 'Equipment', 'Model', 'Scope', 'Status')
    rows = ((site, 'ASSET-1', 'Synthetic pump', 'M-1', 'Replace seal', 'Pending'),)
    path, _ = _report(tmp_path, columns, rows)
    draft, inspection, analysis, plans = _candidate(path)
    updated = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    # No proposal/quote id: kept only as an excluded, untyped suggestion a person can promote.
    assert len(updated.follow_ups) == 1
    assert updated.follow_ups[0].status == 'not_confirmed'
    assert not updated.follow_ups[0].included
    assert not updated.follow_ups[0].reviewed_fingerprint


def test_project_number_keeps_an_unconfirmed_proposal_for_review(tmp_path):
    site = synthetic_profiles()[0].facilities[0].title
    columns = ('Facility', 'Asset ID', 'Equipment', 'Model', 'Project Number', 'Scope', 'Status')
    rows = ((site, 'ASSET-1', 'Synthetic pump', 'M-1', 'PROJECT-1', 'Replace seal', 'Unknown'),)
    path, _ = _report(tmp_path, columns, rows)
    draft, inspection, analysis, plans = _candidate(path)
    updated = carry_starting_proposals(draft, inspection, analysis, plans.values(), filename=path.name)
    assert len(updated.follow_ups) == 1
    assert updated.follow_ups[0].status == 'not_confirmed'
    assert not updated.follow_ups[0].reviewed_fingerprint
