"""Synthetic read-only receipts do not equate original and working masters."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from app import monthly_report_designs as designs, monthly_report_library as library
from app import monthly_report_environment_receipt as receipt
from app.monthly_report_model import Facility, ReportDraft, ReportPeriod, ReportProfile


def snapshot_files(root):
    return {str(p.relative_to(root)): sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


@pytest.fixture
def saved_master(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    original, working = b'synthetic master original', b'synthetic prepared copy one'
    original_hash, working_hash = sha256(original).hexdigest(), sha256(working).hexdigest()
    root = library._root() / 'designs' / 'master'
    library._atomic_write(root / (original_hash + '.docx'), original)
    library._atomic_write(root / 'working' / (working_hash + '.docx'), working)
    metadata = {'schema': 1, 'working_sha256': working_hash, 'compatibility_transformations': ['synthetic']}
    library._atomic_write(root / 'metadata' / (original_hash + '.json'), library._store_json_bytes(metadata))
    library._atomic_write(root / 'manifest.json', library._store_json_bytes(
        {'schema': 1, 'revision': 1, 'default': original_hash, 'history': [{'hash': original_hash}]}))
    library._atomic_write(root / 'history' / '00000001.json', library._store_json_bytes(
        {'schema': 1, 'revision': 1, 'default': original_hash}))
    profile = ReportProfile('Synthetic contract', 'site', 'Synthetic site',
                            (Facility('site', 'Synthetic site'),), template=designs.MASTER_PREFIX + original_hash)
    draft = ReportDraft(profile, ReportPeriod(2026, 1), 'Tester', (), (), synthetic=True)
    saved = library.save_snapshot(draft, expected_revision=0)
    monkeypatch.setattr(receipt, '_runtime', lambda env: {
        'host_role': 'synthetic', 'commit': 'a' * 40, 'image_digest': 'sha256:' + 'b' * 64,
        'pdf_engine': 'pinned', 'word_converter': 'pinned', 'fontconfig': 'pinned', 'font_files_sha256': 'c' * 64})
    return tmp_path, root, original_hash, working_hash, saved


def get_receipt(saved, authorize=lambda context, request: True):
    profile = saved.draft.profile
    return receipt.saved_version_receipt(object(), profile.contract, profile.key, saved.draft.period,
                                         saved.revision, ('site',), authorize=authorize, environ={})


def test_receipt_reads_exact_master_and_changes_no_shared_files(saved_master, monkeypatch):
    root, _, original, working, saved = saved_master
    before = snapshot_files(root)
    from app import monthly_report_master_install_compat
    monkeypatch.setattr(monthly_report_master_install_compat, 'prepare_master_working_copy',
                        lambda *a: pytest.fail('receipt must never regenerate a master'))
    result = get_receipt(saved)
    assert result['design']['status'] == 'verified'
    assert result['design']['original_sha256'] == original
    assert result['design']['working_sha256'] == working
    assert result['design']['master_versions'] == (1,)
    assert snapshot_files(root) == before


def test_equal_originals_with_different_prepared_bytes_are_not_equal(saved_master):
    _, root, original, _, saved = saved_master
    first = get_receipt(saved)
    new = b'synthetic prepared copy two'
    digest = sha256(new).hexdigest()
    library._atomic_write(root / 'working' / (digest + '.docx'), new)
    library._atomic_write(root / 'metadata' / (original + '.json'), library._store_json_bytes(
        {'schema': 1, 'working_sha256': digest, 'compatibility_transformations': ['synthetic']}))
    second = get_receipt(saved)
    assert first['design']['original_sha256'] == second['design']['original_sha256']
    assert first['design']['working_sha256'] != second['design']['working_sha256']
    assert not receipt.matching_design_runtime(first, second)


def test_missing_preparation_receipt_or_copy_is_not_treated_as_parity(saved_master):
    _, root, original, working, saved = saved_master
    library._atomic_write(root / 'metadata' / (original + '.json'), library._store_json_bytes({'schema': 1}))
    unknown = get_receipt(saved)
    assert unknown['design']['status'] == 'working_copy_unavailable'
    assert unknown['design']['working_sha256'] is None
    assert not receipt.matching_design_runtime(unknown, unknown)
    library._atomic_write(root / 'metadata' / (original + '.json'), library._store_json_bytes(
        {'schema': 1, 'working_sha256': working, 'compatibility_transformations': ['synthetic']}))
    (root / 'working' / (working + '.docx')).unlink()
    assert get_receipt(saved)['design']['status'] == 'working_copy_unavailable'


def test_access_loss_wrong_site_and_stale_saved_version_fail_closed(saved_master, monkeypatch):
    _, _, _, _, saved = saved_master
    assert_calls = []
    def changing_access(context, request):
        assert_calls.append(request)
        return len(assert_calls) == 1
    with pytest.raises(PermissionError, match='access changed'):
        get_receipt(saved, changing_access)
    profile = saved.draft.profile
    with pytest.raises(PermissionError, match='different site'):
        receipt.saved_version_receipt(object(), profile.contract, profile.key, saved.draft.period,
                                      saved.revision, ('other',), authorize=lambda *_: True, environ={})
    loader = library.load_snapshot_version
    reads = []
    def changed(*args):
        reads.append(True)
        result = loader(*args)
        return result if len(reads) == 1 else replace(result, draft=replace(result.draft, prepared_by='Changed'))
    monkeypatch.setattr(library, 'load_snapshot_version', changed)
    with pytest.raises(ValueError, match='changed'):
        get_receipt(saved)


def test_recorded_noop_preparation_pins_the_original_exactly(saved_master):
    _, root, original, _, saved = saved_master
    library._atomic_write(root / 'metadata' / (original + '.json'), library._store_json_bytes(
        {'schema': 1, 'working_sha256': None, 'compatibility_transformations': []}))
    result = get_receipt(saved)
    assert result['design']['status'] == 'verified'
    assert result['design']['working_sha256'] == original
    assert receipt.matching_design_runtime(result, result)
