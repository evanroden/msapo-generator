"""Synthetic acceptance for the 30-day clean-up of unfinished report copies (#1642)."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from io import BytesIO
import os

from PIL import Image
import pytest

from app import monthly_report_active_work as active, monthly_report_draft_expiry as expiry
from app import monthly_report_library as library
from app.monthly_report_model import ReportPeriod, ResolvedBlock, synthetic_draft, synthetic_profiles
from app.monthly_report_start import rollover_prior_draft

DEVICE, OTHER = 'c' * 32, 'd' * 32
NOW = datetime(2026, 12, 23, 12, tzinfo=timezone.utc)
MONTH = timedelta(days=30)


@pytest.fixture(autouse=True)
def store(monkeypatch, tmp_path):
    """An isolated store in which openings have been recorded for long enough."""
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.delenv('EPC_DRAFT_EXPIRY_DAYS', raising=False)
    recorded_since(NOW - timedelta(days=400))


def recorded_since(moment):
    expiry._note(expiry._recording(), 'draft_openings_recorded_v1', since=moment.isoformat())


def picture(color='orange'):
    output = BytesIO()
    Image.new('RGB', (40, 30), color).save(output, 'PNG')
    return library.asset_reference(output.getvalue(), 'png'), output.getvalue()


def report(month=9, **changes):
    return replace(synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, month)), **changes)


def place(draft):
    return draft.profile.contract, draft.profile.key, draft.period


def folder(draft, device=DEVICE):
    return active._directory(device, *place(draft))


def rewrite(draft, device=DEVICE, **values):
    """Change one stored copy's record, for example to when it was last saved."""
    path = folder(draft, device) / 'working.json'
    value = {**library._read(path), **values}
    library._atomic_write(path, library._store_json_bytes({k: v for k, v in value.items() if v is not None}))
    return path


def unfinished(month=9, *, unused, device=DEVICE, assets=None, legacy=False, **changes):
    """A copy last saved ``unused`` before NOW. A legacy one never recorded a time."""
    draft = report(month, **changes)
    active.save(device, draft, expected_revision=0, base_snapshot_revision=0, assets=assets)
    saved = NOW - unused
    path = rewrite(draft, device, updated_at=None if legacy else saved.isoformat())
    os.utime(path, (saved.timestamp(),) * 2)
    return draft


def stored_files(*without):
    root = library._root()
    return {path.relative_to(root): path.read_bytes() for path in root.rglob('*')
            if path.is_file() and not set(without) & set(path.relative_to(root).parts)}


def unused_days(result):
    return sorted(candidate.unused_days for candidate in result.candidates)


def test_the_dry_run_lists_only_copies_nobody_used_for_30_days_and_changes_nothing():
    name, raw = picture()
    finished = replace(report(1), blocks=(ResolvedBlock('improvements', 'This month', asset_hashes=(name,)),))
    library.save_snapshot(finished, expected_revision=0, assets=((name, raw),), entered_editor='Synthetic Editor')
    library.save_snapshot(replace(finished, prepared_by='Synthetic Second Editor'), expected_revision=1)
    library.save_profile(finished.profile, expected_revision=0, actor='Synthetic Editor', confirmed=True)
    unfinished(2, unused=timedelta(days=29))
    unfinished(3, unused=MONTH - timedelta(seconds=1))
    unfinished(4, unused=MONTH)  # Exactly 30 days is included.
    unfinished(5, unused=timedelta(days=31), blocks=finished.blocks, assets={name: raw})
    unfinished(6, unused=timedelta(days=31), legacy=True)
    unfinished(7, unused=timedelta(days=29), legacy=True)
    unfinished(8, unused=timedelta(days=90))
    expiry.note_opened(DEVICE, *place(report(8)), now=NOW - timedelta(days=3))
    unfinished(9, unused=timedelta(days=-1))
    unfinished(10, unused=timedelta(days=90))
    rewrite(report(10), updated_at='not a time')
    unfinished(11, unused=timedelta(days=90))
    (folder(report(11)) / 'working.json').write_bytes(b'{not json')
    unfinished(12, unused=timedelta(days=90))
    rewrite(report(12), kind='something_newer_v9')
    # The same report in another browser, whose picture is missing.
    unfinished(5, unused=timedelta(days=31), device=OTHER, blocks=finished.blocks, assets={name: raw})
    (folder(report(5), OTHER) / 'assets' / name).unlink()
    before = stored_files()
    result = expiry.dry_run(now=NOW)
    assert unused_days(result) == [30, 31, 31] and result.complete
    assert result.kept == {'saved_recently': 3, 'opened_recently': 1, 'future_clock': 1, 'clock_unreadable': 1,
                           'copy_unreadable': 1, 'copy_unrecognized': 1, 'copy_unverified': 1}
    assert expiry.dry_run(now=NOW) == result
    assert stored_files() == before
    # Nothing in it names a site, a contract or a person.
    assert not any(word in repr(result) for word in (finished.profile.contract, finished.profile.title, 'Synthetic'))


def test_clearing_touches_only_the_unused_copy():
    name, raw = picture()
    other_name, other_raw = picture('teal')
    blocks = (ResolvedBlock('improvements', 'This month', asset_hashes=(name,)),)
    finished = report(9, blocks=blocks)
    library.save_profile(finished.profile, expected_revision=0, actor='Synthetic Editor', confirmed=True)
    saved = library.save_snapshot(finished, expected_revision=0, assets=((name, raw),))
    cleared = unfinished(9, unused=timedelta(days=31), blocks=blocks, assets={name: raw, other_name: other_raw})
    in_use = unfinished(9, unused=timedelta(days=5), device=OTHER, blocks=blocks, assets={name: raw})
    before, others = stored_files('active_work'), stored_files(folder(cleared).parts[-4])
    assert expiry.sweep(now=NOW, days=30).counts() == {'cleared': 1, 'removed': 0, 'kept': {'saved_recently': 1}}
    assert active.load(DEVICE, *place(cleared)) is None
    assert not any((folder(cleared) / 'assets').iterdir())
    # Saved reports, history, the profile, shared pictures and every other browser are byte for byte the same.
    assert stored_files('active_work') == before and stored_files(folder(cleared).parts[-4]) == others
    assert library.load_snapshot(*place(finished)) == saved
    assert library.read_asset(finished.profile.contract, finished.profile.key, name) == raw
    assert dict(active.load(OTHER, *place(in_use)).assets) == {name: raw}
    # A tab that was open before the clean-up cannot silently save over it, and a repeat run has nothing to do.
    with pytest.raises(active.ActiveWorkConflict):
        active.save(DEVICE, replace(cleared, prepared_by='Late tab'), expected_revision=1, base_snapshot_revision=0)
    after = stored_files()
    assert expiry.sweep(now=NOW, days=30).counts() == {'cleared': 0, 'removed': 0, 'kept': {'saved_recently': 1}}
    assert stored_files() == after


@pytest.mark.parametrize('meanwhile', ('saved', 'opened', 'discarded', 'finished'))
def test_a_copy_used_between_reading_and_clearing_stays(monkeypatch, meanwhile):
    draft = unfinished(unused=timedelta(days=60))
    work = active.load(DEVICE, *place(draft))
    real = library._locked

    def someone_was_first(path):
        """The lock is free again only after this browser's own change."""
        monkeypatch.setattr(library, '_locked', real)
        if meanwhile == 'opened':
            expiry.note_opened(DEVICE, *place(draft), now=NOW)
        elif meanwhile == 'discarded':
            active.discard(DEVICE, *place(draft), expected_revision=work.revision)
        else:
            newer = replace(draft, prepared_by='Synthetic Late Editor')
            if meanwhile == 'finished':
                library.save_snapshot(newer, expected_revision=0)
            active.save(DEVICE, newer, expected_revision=work.revision, base_snapshot_revision=int(meanwhile == 'finished'))
            rewrite(draft, updated_at=NOW.isoformat())
        return real(path)

    monkeypatch.setattr(library, '_locked', someone_was_first)
    kept = {'opened': 'opened_recently', 'discarded': 'no_copy'}.get(meanwhile, 'saved_recently')
    assert expiry.sweep(now=NOW, days=30).counts() == {
        'cleared': 0, 'removed': 0, 'kept': {} if kept == 'no_copy' else {kept: 1}}
    assert not (folder(draft) / expiry.SET_ASIDE).exists()
    current = active.load(DEVICE, *place(draft))
    assert (current and current.draft.prepared_by) == {
        'opened': draft.prepared_by, 'discarded': None}.get(meanwhile, 'Synthetic Late Editor')


def test_a_copy_that_changed_but_still_looks_unused_stays(monkeypatch):
    draft = unfinished(unused=timedelta(days=60))
    real = library._locked

    def changed_first(path):
        monkeypatch.setattr(library, '_locked', real)
        rewrite(draft, revision=2)
        return real(path)

    monkeypatch.setattr(library, '_locked', changed_first)
    assert expiry.sweep(now=NOW, days=30).kept == {'changed_during_check': 1}
    assert active.load(DEVICE, *place(draft)).revision == 2


def test_opening_a_copy_counts_as_using_it():
    draft = unfinished(unused=timedelta(days=90))
    expiry.note_opened(DEVICE, *place(draft), now=NOW - timedelta(days=3))
    path = folder(draft) / expiry.OPENED
    noted = path.read_bytes()
    expiry.note_opened(DEVICE, *place(draft), now=NOW - timedelta(days=3) + timedelta(hours=1))
    assert path.read_bytes() == noted  # At most one note every few hours.
    assert expiry.sweep(now=NOW + timedelta(days=26), days=30).kept == {'opened_recently': 1}
    path.write_bytes(b'{not json')
    assert expiry.sweep(now=NOW + timedelta(days=60), days=30).kept == {'opening_unreadable': 1}
    path.write_bytes(noted)
    assert expiry.sweep(now=NOW + timedelta(days=27), days=30).cleared == 1


def test_nothing_is_unused_until_openings_were_recorded_for_the_whole_period():
    expiry._recording().unlink()
    draft = unfinished(unused=timedelta(days=200))
    waiting = {'openings_not_recorded_long_enough': 1}
    assert expiry.dry_run(now=NOW).kept == expiry.sweep(now=NOW, days=30).kept == waiting
    # The first opening of any copy starts the record, and later ones do not restart it.
    for day in (0, 12):
        expiry.note_opened(OTHER, *place(draft), now=NOW + timedelta(days=day))
    assert expiry.dry_run(now=NOW).recorded_since == NOW
    assert expiry.dry_run(now=NOW + MONTH - timedelta(seconds=1)).kept == waiting
    assert unused_days(expiry.dry_run(now=NOW + MONTH)) == [230]


def test_a_cleared_copy_can_be_brought_back_whole():
    name, raw = picture()
    blocks = (ResolvedBlock('improvements', 'This month', text='Synthetic pump work.', asset_hashes=(name,)),)
    draft = unfinished(unused=timedelta(days=45), blocks=blocks, assets={name: raw})
    rewrite(draft, editor_epoch='e' * 32)
    neighbour = unfinished(10, unused=timedelta(days=2))
    finished = library.save_snapshot(report(8), expected_revision=0)
    others = stored_files('2026-09')
    assert expiry.set_aside_copy(DEVICE, *place(draft), now=NOW) is None
    assert expiry.sweep(now=NOW, days=30).cleared == 1
    boundary = active.current_generation(DEVICE, *place(draft))
    waiting = expiry.set_aside_copy(DEVICE, *place(draft), now=NOW + timedelta(days=29))
    assert (waiting.work.draft, dict(waiting.work.assets)) == (draft, {name: raw})
    assert (waiting.last_used, waiting.until) == (NOW - timedelta(days=45), NOW + MONTH)
    # It belongs to this browser and this report only.
    assert expiry.set_aside_copy(OTHER, *place(draft), now=NOW) is None
    assert expiry.set_aside_copy(DEVICE, *place(neighbour), now=NOW) is None
    work = expiry.bring_back(DEVICE, *place(draft))
    current = active.load(DEVICE, *place(draft))
    assert (current.draft, dict(current.assets), current.editor_epoch) == (draft, {name: raw}, 'e' * 32)
    assert current.generation == work.generation == boundary and current.revision == work.revision > 1
    assert stored_files('2026-09') == others and library.load_snapshot(*place(report(8))) == finished
    # A tab from before the clean-up is still refused, and there is nothing left to bring back.
    for generation in (None, ''):
        with pytest.raises(active.ActiveWorkConflict):
            active.save(DEVICE, replace(draft, prepared_by='Late tab'), expected_revision=1,
                        expected_generation=generation, base_snapshot_revision=0)
    assert expiry.set_aside_copy(DEVICE, *place(draft), now=NOW) is None
    with pytest.raises(active.ActiveWorkConflict):
        expiry.bring_back(DEVICE, *place(draft))


def test_next_month_still_starts_from_a_cleared_copy_until_it_is_removed(monkeypatch):
    """The latest choices may only be in this browser's own unfinished report of an earlier month."""
    library.save_profile(report().profile, expected_revision=0, actor='Synthetic Editor', confirmed=True)
    library.save_snapshot(report(7, prepared_by='Synthetic July Editor'), expected_revision=0)
    draft = unfinished(8, unused=timedelta(days=45), prepared_by='Synthetic August Editor')
    where = draft.profile.contract, draft.profile.key, ReportPeriod(2026, 9)

    class Clock(datetime):
        moment = NOW

        @classmethod
        def now(cls, tz=None):
            return cls.moment

    monkeypatch.setattr(expiry, 'datetime', Clock)

    def starting_editor(token):
        return rollover_prior_draft(*where, token)[2].prepared_by

    assert starting_editor(DEVICE) == 'Synthetic August Editor'
    assert expiry.sweep(days=30).cleared == 1
    assert starting_editor(DEVICE) == 'Synthetic August Editor'
    assert starting_editor(OTHER) == 'Synthetic July Editor'
    Clock.moment = NOW + MONTH
    assert starting_editor(DEVICE) == 'Synthetic July Editor'


def test_bringing_back_never_replaces_newer_work():
    draft = unfinished(unused=timedelta(days=45))
    expiry.sweep(now=NOW, days=30)
    newer = replace(draft, prepared_by='Synthetic Newer Editor')
    active.save(DEVICE, newer, expected_revision=0, base_snapshot_revision=0)
    assert expiry.set_aside_copy(DEVICE, *place(draft), now=NOW) is None
    with pytest.raises(active.ActiveWorkConflict):
        expiry.bring_back(DEVICE, *place(draft))
    assert active.load(DEVICE, *place(draft)).draft == newer
    # Discarding that newer work does not bring the older copy back either.
    active.discard(DEVICE, *place(draft))
    assert expiry.set_aside_copy(DEVICE, *place(draft), now=NOW) is None


def test_a_cleared_copy_is_removed_after_30_more_days():
    name, raw = picture()
    blocks = (ResolvedBlock('improvements', 'This month', asset_hashes=(name,)),)
    draft = unfinished(unused=timedelta(days=45), blocks=blocks, assets={name: raw})
    library.save_snapshot(report(8, blocks=blocks), expected_revision=0, assets=((name, raw),))
    expiry.sweep(now=NOW, days=30)
    assert expiry.dry_run(now=NOW).set_aside == 1
    assert expiry.sweep(now=NOW + MONTH - timedelta(seconds=1), days=30).removed == 0
    assert expiry.set_aside_copy(DEVICE, *place(draft), now=NOW + MONTH) is None
    assert expiry.sweep(now=NOW + MONTH, days=30).counts() == {'cleared': 0, 'removed': 1, 'kept': {}}
    assert not any((folder(draft) / expiry.SET_ASIDE).iterdir())
    assert library.read_asset(draft.profile.contract, draft.profile.key, name) == raw
    assert library._read(folder(draft) / 'working.json')['kind'] == 'browser_active_work_discarded_v1'


def test_a_copy_that_cannot_be_kept_aside_is_not_cleared(monkeypatch):
    name, raw = picture()
    blocks = (ResolvedBlock('improvements', 'This month', asset_hashes=(name,)),)
    draft = unfinished(unused=timedelta(days=45), blocks=blocks, assets={name: raw})
    before = stored_files()
    real = library._atomic_write

    def full_disk(path, content):
        if path.parent.name == 'assets':
            raise OSError('Synthetic full disk')
        real(path, content)

    monkeypatch.setattr(library, '_atomic_write', full_disk)
    assert expiry.sweep(now=NOW, days=30).kept == {'clearing_failed': 1}
    assert {path: raw for path, raw in stored_files().items() if path.name != '.write-lock'} == {
        path: raw for path, raw in before.items() if path.name != '.write-lock'}
    assert active.load(DEVICE, *place(draft)).draft == draft


@pytest.mark.parametrize('setting, days', ((None, 0), ('', 0), ('0', 0), ('-5', 0), ('junk', 0), ('99999', 0),
                                           ('30', 30), (' 45 ', 45)))
def test_clean_up_runs_only_when_a_number_of_days_is_set(monkeypatch, setting, days):
    if setting is not None:
        monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', setting)
    unfinished(unused=timedelta(days=60))
    assert expiry.expiry_days() == days
    assert expiry.sweep(now=NOW).cleared == (1 if days else 0)


def test_the_daily_run_is_off_in_tests_and_records_what_it_did(monkeypatch):
    monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', '30')
    draft = unfinished(unused=timedelta(days=-3))
    monkeypatch.setattr(expiry, 'sweep', lambda **_: expiry.SweepResult(cleared=2, kept=expiry.Counter(saved_recently=5)))

    class Now:
        def __init__(self, *, target, **_):
            self.start = target

    monkeypatch.setattr(expiry.threading, 'Thread', Now)
    state = {}
    expiry.note_use(state, 'page', DEVICE, *place(draft))
    assert expiry.maybe_sweep_in_background() is False and expiry.last_run() == {} and not state
    monkeypatch.setattr(expiry, 'served', lambda: True)
    assert expiry.maybe_sweep_in_background() is True
    assert expiry.last_run()['result'] == {'cleared': 2, 'removed': 0, 'kept': {'saved_recently': 5}}
    assert expiry.maybe_sweep_in_background() is False  # Once a day.
    monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', '0')
    assert expiry.maybe_sweep_in_background() is False
    # Openings are recorded whether or not clean-up is on, and failing to does not stop the page.
    expiry.note_use(state, 'page', DEVICE, *place(draft))
    assert (folder(draft) / expiry.OPENED).is_file() and state
    monkeypatch.setattr(expiry, 'note_opened', lambda *_: 1 / 0)
    expiry.note_use(state, 'page', DEVICE, *place(draft))  # Noted a moment ago.


def test_symlinked_folders_are_never_followed(tmp_path):
    draft = unfinished(unused=timedelta(days=60))
    elsewhere = tmp_path / 'outside'
    folder(draft).rename(elsewhere)
    folder(draft).symlink_to(elsewhere, target_is_directory=True)
    assert expiry.dry_run(now=NOW) == expiry.DryRun(recorded_since=NOW - timedelta(days=400))
    assert expiry.sweep(now=NOW, days=30).counts() == {'cleared': 0, 'removed': 0, 'kept': {}}
    assert library._read(elsewhere / 'working.json')['kind'] == 'browser_active_work_v1'
