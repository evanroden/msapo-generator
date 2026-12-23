"""Synthetic checks for the automatic 30-day clear-out of unfinished copies (#1642)."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os

from PIL import Image

from app import monthly_report_active_work as active, monthly_report_draft_expiry as expiry
from app import monthly_report_library as library
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

DEVICE = 'c' * 32
OTHER = 'd' * 32


def _draft(period=ReportPeriod(2026, 9)):
    return synthetic_draft(synthetic_profiles()[0], period)


def _picture():
    buffer = BytesIO()
    Image.new('RGB', (4, 4), (10, 20, 30)).save(buffer, 'PNG')
    raw = buffer.getvalue()
    return library.asset_reference(raw, 'png'), raw


def _folder(draft, device=DEVICE):
    return active._directory(device, draft.profile.contract, draft.profile.key, draft.period)


def _age(draft, saved_at, device=DEVICE):
    """Rewrite the journal's save time, keeping its content otherwise intact."""
    path = _folder(draft, device) / 'working.json'
    value = library._read(path)
    value['updated_at'] = saved_at.isoformat()
    library._atomic_write(path, library._store_json_bytes(value))


NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)


def test_copy_untouched_for_30_days_is_cleared_like_discard(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    name, raw = _picture()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0, assets={name: raw})
    _age(draft, NOW - timedelta(days=30))  # exactly 30 days is included
    result = expiry.sweep(now=NOW)
    assert result.cleared == 1 and result.protected == {}
    assert active.load(DEVICE, draft.profile.contract, draft.profile.key, draft.period) is None
    stored = library._read(_folder(draft) / 'working.json')
    assert stored['kind'] == 'browser_active_work_discarded_v1'
    assert not (_folder(draft) / 'assets' / name).exists()
    # A stale tab cannot silently write over the cleared boundary.
    try:
        active.save(DEVICE, replace(draft, prepared_by='Late tab'), expected_revision=1,
                    base_snapshot_revision=0, expected_generation='')
    except active.ActiveWorkConflict:
        pass
    else:
        raise AssertionError('A stale tab replaced a cleared copy.')
    # A repeat run finds nothing more to do.
    again = expiry.sweep(now=NOW)
    assert again.cleared == 0 and again.protected == {}


def test_recent_copies_and_one_day_short_are_kept(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(draft, NOW - timedelta(days=30) + timedelta(seconds=1))
    later = _draft(ReportPeriod(2026, 10))
    active.save(DEVICE, later, expected_revision=0, base_snapshot_revision=0)
    _age(later, NOW - timedelta(days=2))
    result = expiry.sweep(now=NOW)
    assert result.cleared == 0 and result.kept_recent == 2
    assert active.load(DEVICE, draft.profile.contract, draft.profile.key, draft.period).draft == draft


def test_opening_the_copy_counts_as_touching_it(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(draft, NOW - timedelta(days=90))
    expiry.note_opened(DEVICE, draft.profile.contract, draft.profile.key, draft.period,
                       now=NOW - timedelta(days=3))
    assert expiry.sweep(now=NOW).cleared == 0
    assert expiry.sweep(now=NOW + timedelta(days=28)).cleared == 1


def test_open_note_is_throttled(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    args = (DEVICE, draft.profile.contract, draft.profile.key, draft.period)
    expiry.note_opened(*args, now=NOW)
    path = _folder(draft) / expiry.OPENED
    first = path.read_bytes()
    expiry.note_opened(*args, now=NOW + timedelta(hours=1))
    assert path.read_bytes() == first
    expiry.note_opened(*args, now=NOW + timedelta(hours=7))
    assert path.read_bytes() != first


def test_unreadable_future_or_unknown_clocks_are_kept(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    future, bad, broken = (_draft(ReportPeriod(2026, m)) for m in (6, 7, 8))
    for draft in (future, bad, broken):
        active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(future, NOW + timedelta(days=1))
    path = _folder(bad) / 'working.json'
    value = library._read(path)
    value['updated_at'] = 'not a time'
    library._atomic_write(path, library._store_json_bytes(value))
    (_folder(broken) / 'working.json').write_bytes(b'{not json')
    result = expiry.sweep(now=NOW)
    assert result.cleared == 0
    assert result.protected == {'future_clock': 1, 'clock_unreadable': 1, 'journal_unreadable': 1}


def test_legacy_copy_without_timestamp_uses_its_last_write(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    path = _folder(draft) / 'working.json'
    value = library._read(path)
    del value['updated_at']
    library._atomic_write(path, library._store_json_bytes(value))
    old = (NOW - timedelta(days=45)).timestamp()
    os.utime(path, (old, old))
    assert expiry.sweep(now=NOW).cleared == 1


def test_saved_reports_history_and_other_files_are_untouched(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(draft, NOW - timedelta(days=60))
    root = library._root()
    keep = {root / 'snapshots' / 'x' / 'y' / 'head.json': b'finished',
            root / 'library' / 'x' / 'y' / 'profile.json': b'master',
            root / 'objects' / 'ab' / ('ab' * 32): b'shared picture'}
    for path, raw in keep.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    before = {p: p.read_bytes() for p in root.rglob('*') if p.is_file() and 'active_work' not in p.parts}
    assert expiry.sweep(now=NOW).cleared == 1
    after = {p: p.read_bytes() for p in root.rglob('*') if p.is_file() and 'active_work' not in p.parts}
    assert after == before


def test_a_save_between_scan_and_clear_keeps_the_copy(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(draft, NOW - timedelta(days=60))
    real = expiry._observe
    calls = []

    def racing(folder, **kwargs):
        calls.append(folder)
        if len(calls) == 2:  # the locked recheck: a tab saved new work first
            path = folder / 'working.json'
            value = library._read(path)
            value['revision'] += 1
            value['updated_at'] = NOW.isoformat()
            library._atomic_write(path, library._store_json_bytes(value))
        return real(folder, **kwargs)

    monkeypatch.setattr(expiry, '_observe', racing)
    result = expiry.sweep(now=NOW)
    assert result.cleared == 0 and result.kept_recent == 1
    assert library._read(_folder(draft) / 'working.json')['kind'] == 'browser_active_work_v1'


def test_days_setting_and_off_switch(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(draft, NOW - timedelta(days=60))
    monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', '0')
    assert expiry.expiry_days() == 0 and expiry.sweep(now=NOW).cleared == 0
    monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', 'junk')
    assert expiry.expiry_days() == 30
    monkeypatch.delenv('EPC_DRAFT_EXPIRY_DAYS')
    assert expiry.sweep(now=NOW).cleared == 1


def test_automatic_run_is_off_in_tests_and_never_blocks(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    assert expiry.automatic_enabled() is False
    assert expiry.maybe_sweep_in_background() is False
    assert not (library._root() / 'maintenance').exists()


def test_symlinked_journal_folders_are_skipped(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    draft = _draft()
    active.save(DEVICE, draft, expected_revision=0, base_snapshot_revision=0)
    _age(draft, NOW - timedelta(days=60))
    folder = _folder(draft)
    elsewhere = tmp_path / 'outside'
    folder.rename(elsewhere)
    folder.symlink_to(elsewhere, target_is_directory=True)
    assert expiry.sweep(now=NOW).cleared == 0
    assert json.loads(json.dumps(library._read(elsewhere / 'working.json')['kind'])) == 'browser_active_work_v1'
