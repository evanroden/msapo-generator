"""Read-only inspection of actual synthetic recovery journals; no cleanup."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path

import pytest

from app import monthly_report_active_work as active, monthly_report_library as library
from app.monthly_report_draft_expiry_inspection import inspect_one
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

TOKEN = 'a' * 32
NOW = datetime(2026, 12, 1, tzinfo=timezone.utc)


def authorization(context, scope):
    assert context == 'synthetic-authenticated-owner'
    assert len(scope) == 4 and scope[3] == hashlib.sha256(TOKEN.encode()).hexdigest()
    return 'synthetic-owner-id'


@pytest.fixture
def saved(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setattr(library, '_now', lambda: (NOW - timedelta(days=30)).isoformat())
    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
    work = active.save(TOKEN, draft, expected_revision=0, base_snapshot_revision=0)
    return draft, work, tmp_path


def inspect(draft, **overrides):
    options = dict(token=TOKEN, contract=draft.profile.contract, profile_key=draft.profile.key,
                   period=draft.period, context='synthetic-authenticated-owner',
                   authorizer=authorization, now=NOW)
    options.update(overrides)
    return inspect_one(**options)


def manifest(draft):
    return active._directory(TOKEN, draft.profile.contract, draft.profile.key, draft.period) / 'working.json'


def snapshot(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}


def test_existing_journal_age_is_visible_but_every_result_remains_protected(saved):
    draft, work, root = saved
    before = snapshot(root)
    for when, age in ((NOW - timedelta(days=1), False), (NOW, True), (NOW + timedelta(days=1), True)):
        result = inspect(draft, now=when)
        assert result.status == 'protected' and result.age_at_least_30_days is age
        assert result.revision == work.revision and result.generation == work.generation
        assert {'editor_activity_unverified', 'references_unverified', 'cleanup_not_enabled'} <= set(result.protected_reasons)
        assert len(result.journal_sha256) == 64
    assert snapshot(root) == before
    assert active.load(TOKEN, draft.profile.contract, draft.profile.key, draft.period).draft == draft


def test_no_authority_cannot_read_or_use_browser_token_as_permission(saved, monkeypatch):
    draft, _, root = saved
    before = snapshot(root)
    calls = []
    monkeypatch.setattr('app.monthly_report_draft_expiry_inspection._read_bounded',
                        lambda *_: calls.append('read'))
    for extra in (dict(authorizer=None), dict(context=None), dict(authorizer=lambda *_: ''),
                  dict(authorizer=lambda *_: True)):
        with pytest.raises(PermissionError):
            inspect(draft, **extra)
    assert calls == [] and snapshot(root) == before


def test_lost_access_and_changed_owner_fail_closed(saved):
    draft, _, root = saved
    before = snapshot(root)
    states = iter(('synthetic-owner-id', 'another-owner'))
    with pytest.raises(PermissionError):
        inspect(draft, authorizer=lambda *_: next(states))
    assert snapshot(root) == before


def test_authorizer_must_accept_the_exact_scope_before_any_read(saved, monkeypatch):
    draft, _, root = saved
    expected = (draft.profile.contract, draft.profile.key, draft.period.key,
                hashlib.sha256(TOKEN.encode()).hexdigest())
    reads = []
    monkeypatch.setattr('app.monthly_report_draft_expiry_inspection._read_bounded',
                        lambda *_: reads.append('read'))
    def scoped(context, scope):
        return 'synthetic-owner-id' if context == 'synthetic-authenticated-owner' and scope == expected else None
    before = snapshot(root)
    with pytest.raises(PermissionError):
        inspect(draft, profile_key='unrelated', authorizer=scoped)
    assert reads == [] and snapshot(root) == before


def test_access_revoked_during_draft_parsing_never_returns_result(saved, monkeypatch):
    draft, _, root = saved
    before = snapshot(root)
    state = {'allowed': True}
    original = active._verified_saved_draft
    def parse_and_revoke(value):
        result = original(value)
        state['allowed'] = False
        return result
    def check(context, scope):
        return authorization(context, scope) if state['allowed'] else None
    monkeypatch.setattr(active, '_verified_saved_draft', parse_and_revoke)
    with pytest.raises(PermissionError):
        inspect(draft, authorizer=check)
    assert snapshot(root) == before


def test_timestamp_and_legacy_unknowns_never_become_candidates(saved):
    draft, _, root = saved
    path = manifest(draft)
    original = json.loads(path.read_bytes())
    for changed in (None, 'not-a-date', '2026-01-01T00:00:00', (NOW + timedelta(days=1)).isoformat()):
        value = dict(original)
        if changed is None:
            value.pop('updated_at')
        else:
            value['updated_at'] = changed
        value.pop('generation')
        path.write_text(json.dumps(value))
        before = snapshot(root)
        result = inspect(draft)
        assert result.status == 'protected' and result.age_at_least_30_days is None
        assert {'timestamp_unverified', 'legacy_generation_unverified'} <= set(result.protected_reasons)
        assert snapshot(root) == before


def test_unreadable_fingerprint_and_wrong_scope_are_protected(saved):
    draft, _, root = saved
    path = manifest(draft)
    original = json.loads(path.read_bytes())
    for value in (dict(original, fingerprint='invalid'), dict(original, kind='not-a-journal'),
                  dict(original, revision=True), dict(original, schema=100), dict(original, schema=True)):
        path.write_text(json.dumps(value))
        before = snapshot(root)
        assert inspect(draft).status == 'unreadable'
        assert snapshot(root) == before
    path.write_text(json.dumps(original))
    assert inspect(draft, profile_key='unrelated').status == 'unreadable'


def test_save_between_reads_cannot_produce_a_current_observation(saved):
    draft, work, root = saved
    calls = 0
    def change_on_recheck(context, scope):
        nonlocal calls
        calls += 1
        if calls == 2:
            active.save(TOKEN, replace(draft, prepared_by='Synthetic newer editor'),
                        expected_revision=work.revision, base_snapshot_revision=0)
        return authorization(context, scope)
    result = inspect(draft, authorizer=change_on_recheck)
    assert result.status == 'changed' and result.age_at_least_30_days is None
    assert active.load(TOKEN, draft.profile.contract, draft.profile.key, draft.period).draft.prepared_by == 'Synthetic newer editor'


def test_save_during_parsing_is_reported_as_changed(saved, monkeypatch):
    draft, work, _ = saved
    original = active._verified_saved_draft
    def parse_and_save(value):
        result = original(value)
        monkeypatch.setattr(active, '_verified_saved_draft', original)
        active.save(TOKEN, replace(draft, prepared_by='Synthetic newer editor'),
                    expected_revision=work.revision, base_snapshot_revision=0)
        return result
    monkeypatch.setattr(active, '_verified_saved_draft', parse_and_save)
    result = inspect(draft)
    assert result.status == 'changed' and result.age_at_least_30_days is None


def test_access_revoked_during_final_read_does_not_return_status(saved, monkeypatch):
    from app import monthly_report_draft_expiry_inspection as inspection
    draft, _, root = saved
    before = snapshot(root)
    original = inspection._read_bounded
    state = {'reads': 0, 'allowed': True}
    def read_and_revoke(*args):
        result = original(*args)
        state['reads'] += 1
        if state['reads'] == 3:
            state['allowed'] = False
        return result
    def check(context, scope):
        return authorization(context, scope) if state['allowed'] else None
    monkeypatch.setattr(inspection, '_read_bounded', read_and_revoke)
    with pytest.raises(PermissionError):
        inspect(draft, authorizer=check)
    assert state['reads'] == 3 and snapshot(root) == before


def test_symlink_journal_is_never_followed(saved, tmp_path):
    draft, _, root = saved
    path = manifest(draft)
    external = tmp_path.parent / 'synthetic-foreign-journal'
    external.write_bytes(path.read_bytes())
    path.unlink()
    path.symlink_to(external)
    before = external.read_bytes()
    assert inspect(draft).status == 'unreadable'
    assert external.read_bytes() == before and path.is_symlink()


def test_symlink_parent_is_never_followed(saved, tmp_path):
    draft, _, root = saved
    folder = manifest(draft).parent
    other = root / 'synthetic-foreign-folder'
    other.mkdir()
    (other / 'working.json').write_bytes(manifest(draft).read_bytes())
    moved = folder.parent / (folder.name + '-retained')
    folder.rename(moved)
    folder.symlink_to(other, target_is_directory=True)
    before = (other / 'working.json').read_bytes()
    assert inspect(draft).status == 'unreadable'
    assert (other / 'working.json').read_bytes() == before and folder.is_symlink()


def test_missing_and_discarded_are_not_candidates(saved):
    draft, work, root = saved
    active.discard(TOKEN, draft.profile.contract, draft.profile.key, draft.period,
                   expected_revision=work.revision)
    before = snapshot(root)
    assert inspect(draft).status == 'discarded'
    assert snapshot(root) == before
    assert inspect(draft, period=ReportPeriod(2026, 8)).status == 'unreadable'


def test_missing_root_or_parent_is_unreadable_but_missing_file_is_distinct(saved, monkeypatch, tmp_path):
    draft, _, root = saved
    before = snapshot(root)
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'synthetic-absent-root'))
    assert inspect(draft).status == 'unreadable'
    assert snapshot(root) == before
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    path = manifest(draft)
    path.unlink()
    after_remove = snapshot(root)
    assert inspect(draft).status == 'missing'
    assert snapshot(root) == after_remove


def test_malformed_discard_tombstones_are_unreadable(saved):
    draft, _, root = saved
    path = manifest(draft)
    for revision, generation in ((True, 'a' * 32), (0, 'a' * 32), (1, ''), (1, None), (1, 'bad')):
        value = {'schema': 1, 'kind': 'browser_active_work_discarded_v1',
                 'revision': revision, 'generation': generation}
        path.write_text(json.dumps(value))
        before = snapshot(root)
        assert inspect(draft).status == 'unreadable'
        assert snapshot(root) == before
    value = {'schema': True, 'kind': 'browser_active_work_discarded_v1',
             'revision': 1, 'generation': 'a' * 32}
    path.write_text(json.dumps(value))
    before = snapshot(root)
    assert inspect(draft).status == 'unreadable'
    assert snapshot(root) == before


def test_truncated_and_concatenated_gzip_journals_are_unreadable(saved):
    draft, _, root = saved
    path = manifest(draft)
    compressed = gzip.compress(path.read_bytes())
    for raw in (compressed[:-1], compressed[:-4], compressed[:-8], compressed + gzip.compress(b'{}')):
        path.write_bytes(raw)
        before = snapshot(root)
        assert inspect(draft).status == 'unreadable'
        assert snapshot(root) == before


def test_decoded_limit_applies_equally_to_plain_and_gzip(saved, monkeypatch):
    draft, _, root = saved
    path = manifest(draft)
    plain = path.read_bytes()
    for raw in (plain, gzip.compress(plain)):
        path.write_bytes(raw)
        before = snapshot(root)
        monkeypatch.setattr(library, 'MAX_JSON_DECOMPRESSED_BYTES', len(plain))
        assert inspect(draft).status == 'protected'
        monkeypatch.setattr(library, 'MAX_JSON_DECOMPRESSED_BYTES', len(plain) - 1)
        assert inspect(draft).status == 'unreadable'
        assert snapshot(root) == before


def test_saved_history_and_a_compressed_journal_remain_byte_identical(saved):
    draft, _, root = saved
    published = library.save_snapshot(draft, expected_revision=0, entered_editor='Synthetic editor')
    path = manifest(draft)
    path.write_bytes(gzip.compress(path.read_bytes()))
    before = snapshot(root)
    result = inspect(draft)
    assert result.status == 'protected' and result.age_at_least_30_days is True
    assert snapshot(root) == before
    assert library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period) == published
