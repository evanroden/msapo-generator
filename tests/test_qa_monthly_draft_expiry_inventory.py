"""Actual journal-shaped synthetic inputs; inventory never deletes or writes."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile

import pytest

from app import monthly_report_active_work as active, monthly_report_library as library
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from scripts.qa_monthly_draft_expiry_inventory import InventedEvidence, inventory
from scripts.qa_monthly_draft_expiry_policy import compare_before_simulated_action

NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)
DEVICE = 'a' * 32


@pytest.fixture
def synthetic_store(monkeypatch):
    with tempfile.TemporaryDirectory(prefix='qa-expiry-') as name:
        root = Path(name)
        (root / 'expiry-synthetic-only.marker').write_text('synthetic-expiry-inventory-v1')
        monkeypatch.setenv('EPC_DATA_DIR', str(root))
        monkeypatch.setenv('EPC_MONTHLY_EXPIRY_SYNTHETIC', '1')
        yield root


def _snapshot(root):
    result = {}
    for path in root.rglob('*'):
        key = str(path.relative_to(root))
        if path.is_symlink():
            result[key] = ('symlink', str(path.readlink()))
        elif path.is_dir():
            result[key] = ('directory',)
        elif path.is_file():
            result[key] = ('file', hashlib.sha256(path.read_bytes()).hexdigest())
    return result


def _save(monkeypatch, days=31, period=ReportPeriod(2026, 10)):
    draft = synthetic_draft(synthetic_profiles()[0], period)
    monkeypatch.setattr(library, '_now', lambda: (NOW - timedelta(days=days)).isoformat())
    result = active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    return draft, result


def _proof(result, **kwargs):
    return {result.decisions[0].identity: InventedEvidence(kind='unfinished',
            open_editor=False, active_write=False, shared_reference=False, **kwargs)}


def test_real_journal_shape_uses_no_inferred_liveness_and_does_not_write(synthetic_store, monkeypatch):
    _save(monkeypatch)
    before = _snapshot(synthetic_store)
    first = inventory(synthetic_store, now=NOW)
    assert first.unknown_entries == 0
    assert len(first.decisions) == 1 and first.decisions[0].disposition == 'protected'
    assert first.decisions[0].reason == 'not_proven_unfinished'
    with_fake_proof = inventory(synthetic_store, now=NOW, evidence=_proof(first))
    assert with_fake_proof.decisions[0].disposition == 'candidate'
    assert with_fake_proof == inventory(synthetic_store, now=NOW, evidence=_proof(first))
    assert _snapshot(synthetic_store) == before


def test_intervening_save_and_simulated_finalization_refuse_stale_compare(synthetic_store, monkeypatch):
    draft, saved = _save(monkeypatch)
    initial = inventory(synthetic_store, now=NOW)
    proof = _proof(initial)
    candidate = inventory(synthetic_store, now=NOW, evidence=proof).decisions[0]
    assert compare_before_simulated_action(candidate, candidate.observation, now=NOW)
    # Actual writer changes the durable journal; the read-only inventory must
    # observe it and the model must reject an earlier candidate.
    monkeypatch.setattr(library, '_now', lambda: NOW.isoformat())
    active.save(DEVICE, replace(draft, prepared_by='Synthetic changed'),
                expected_revision=saved.revision, expected_generation=saved.generation,
                base_snapshot_revision=0)
    before_inventory = _snapshot(synthetic_store)
    changed = inventory(synthetic_store, now=NOW, evidence=proof).decisions[0]
    assert changed.disposition == 'protected' and changed.reason == 'younger_than_30_days'
    assert not compare_before_simulated_action(candidate, changed.observation, now=NOW)
    assert _snapshot(synthetic_store) == before_inventory
    # Snapshot publication alone is not proof that a browser draft is finalized.
    # Represent finalization as a separate fabricated classification change.
    library.save_snapshot(draft, expected_revision=0, entered_editor='Synthetic Reviewer')
    before_inventory = _snapshot(synthetic_store)
    assumed_final = {candidate.identity: InventedEvidence(kind='finalized', open_editor=False,
                                                           active_write=False, shared_reference=False)}
    after = inventory(synthetic_store, now=NOW, evidence=assumed_final).decisions[0]
    assert after.reason == 'not_proven_unfinished'
    assert not compare_before_simulated_action(candidate, after.observation, now=NOW)
    assert _snapshot(synthetic_store) == before_inventory


def test_boundary_legacy_malformed_and_shared_reference_stay_protected(synthetic_store, monkeypatch):
    _save(monkeypatch, 30)
    first = inventory(synthetic_store, now=NOW)
    proof = _proof(first)
    assert inventory(synthetic_store, now=NOW, evidence=proof).decisions[0].disposition == 'candidate'
    proof[first.decisions[0].identity] = InventedEvidence(kind='unfinished', open_editor=False,
                                                           active_write=False, shared_reference=True)
    assert inventory(synthetic_store, now=NOW, evidence=proof).decisions[0].reason == 'references_not_proven_unshared'
    path = next(synthetic_store.rglob('working.json'))
    journal = json.loads(path.read_bytes())
    journal.pop('updated_at')
    path.write_text(json.dumps(journal))
    assert inventory(synthetic_store, now=NOW, evidence=_proof(first)).decisions[0].reason == 'clock_unverified'
    path.write_text('{invalid')
    unknown = inventory(synthetic_store, now=NOW)
    assert unknown.unknown_entries == 1 and not unknown.decisions


def test_rejects_unmarked_roots_and_symlinked_journals(synthetic_store, monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        inventory(tmp_path, now=NOW)
    _save(monkeypatch)
    path = next(synthetic_store.rglob('working.json'))
    path.unlink()
    path.symlink_to(tmp_path / 'elsewhere')
    result = inventory(synthetic_store, now=NOW)
    assert result.unknown_entries == 1 and not result.decisions
    monkeypatch.delenv('EPC_MONTHLY_EXPIRY_SYNTHETIC')
    with pytest.raises(ValueError):
        inventory(synthetic_store, now=NOW)


def test_multiple_journals_are_sorted_and_only_fabricated_proof_yields_candidates(synthetic_store, monkeypatch):
    for age, month in ((29, 7), (30, 8), (31, 9)):
        _save(monkeypatch, age, ReportPeriod(2026, month))
    before = _snapshot(synthetic_store)
    unproved = inventory(synthetic_store, now=NOW)
    assert len(unproved.decisions) == 3 and unproved.unknown_entries == 0
    assert all(item.disposition == 'protected' for item in unproved.decisions)
    assert unproved == inventory(synthetic_store, now=NOW)
    evidence = {item.identity: InventedEvidence('unfinished', False, False, False)
                for item in unproved.decisions}
    result = inventory(synthetic_store, now=NOW, evidence=evidence)
    assert sorted(item.disposition for item in result.decisions) == ['candidate', 'candidate', 'protected']
    assert len({item.identity for item in result.decisions}) == 3
    assert _snapshot(synthetic_store) == before


def test_identical_save_does_not_prove_inactivity(synthetic_store, monkeypatch):
    draft, saved = _save(monkeypatch)
    prior = _snapshot(synthetic_store)
    monkeypatch.setattr(library, '_now', lambda: NOW.isoformat())
    same = active.save(DEVICE, draft, expected_revision=saved.revision,
                       expected_generation=saved.generation, base_snapshot_revision=0)
    assert same.updated_at == saved.updated_at and _snapshot(synthetic_store) == prior
    observed = inventory(synthetic_store, now=NOW)
    evidence = {observed.decisions[0].identity: InventedEvidence(kind='unfinished')}
    decision = inventory(synthetic_store, now=NOW, evidence=evidence).decisions[0]
    assert decision.reason == 'activity_not_proven_inactive' and decision.disposition == 'protected'
    assert _snapshot(synthetic_store) == prior


def test_inventory_count_limit_fails_closed_without_partial_candidates(synthetic_store, monkeypatch):
    from scripts import qa_monthly_draft_expiry_inventory as module
    _save(monkeypatch)
    before = _snapshot(synthetic_store)
    monkeypatch.setattr(module, '_MAX_DIRECTORY_ENTRIES', 2)
    observed = inventory(synthetic_store, now=NOW)
    assert observed.truncated and observed.unknown_entries and not observed.decisions
    assert _snapshot(synthetic_store) == before
