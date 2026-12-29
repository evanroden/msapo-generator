"""What a browser sees when its unfinished report copy was cleared (#1642)."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_active_work as active, monthly_report_draft_expiry as expiry
from app import monthly_report_library as library
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from test_monthly_report_ui import choose_report, monthly

TOKEN = 'd' * 32
PLACE = (TOKEN, RRH_CONTRACT, 'synthetic-guided', ReportPeriod(2026, 9))
EARLIER = 'Synthetic pump repair, not finished.'


def summary(app):
    return next((area for area in app.text_area if area.label == 'Activity summary'), None)


def said(app):
    return ' '.join(item.value for item in (*app.warning, *app.success, *app.caption))


def visit():
    app = AppTest.from_file(Path(__file__).resolve().parents[1] / 'run_web.py', default_timeout=30).run()
    app.segmented_control[0].set_value('Monthly report').run()
    choose_report(app, synthetic_profiles()[0].facilities[0].title)
    assert not app.exception
    return app


@pytest.fixture
def now(monkeypatch, tmp_path):
    """An unfinished copy with work in it, and openings recorded for long enough."""
    from app import web_ui
    monkeypatch.setattr(web_ui, 'device_token', lambda cookies: TOKEN)
    moment = datetime.now(timezone.utc)
    app = monthly(monkeypatch, tmp_path)
    summary(app).set_value(EARLIER).run()
    assert active.load(*PLACE).draft.prepared_by == ''
    expiry._note(expiry._recording(), 'draft_openings_recorded_v1',
                 since=(moment - timedelta(days=90)).isoformat())
    path = active._directory(*PLACE) / 'working.json'
    used = (moment - timedelta(days=31)).isoformat()
    library._atomic_write(path, library._store_json_bytes({**library._read(path), 'updated_at': used}))
    return moment


def test_a_cleared_copy_is_offered_before_the_editor_and_brought_back(now):
    assert expiry.sweep(now=now, days=30).cleared == 1
    app = visit()
    assert summary(app) is None and 'You can bring it back until' in said(app)
    # Nothing newer has been kept yet, so the offer still stands in another visit.
    assert active.load(*PLACE) is None and 'was cleared because' in said(visit())
    next(button for button in app.button if button.label == 'Bring back my unfinished copy').click().run()
    assert not app.exception
    assert summary(app).value == EARLIER and 'Recovered your unfinished changes from this browser' in said(app)
    assert 'was cleared because' not in said(app)
    assert expiry.set_aside_copy(*PLACE) is None
    # It is ordinary unfinished work again.
    summary(app).set_value('Synthetic pump repair, finished.').run()
    assert summary(visit()).value == 'Synthetic pump repair, finished.'


def test_starting_without_the_cleared_copy_is_asked_once(now):
    expiry.sweep(now=now, days=30)
    app = visit()
    next(button for button in app.button if button.label == 'Start without it').click().run()
    assert not app.exception
    assert summary(app).value == 'Synthetic initial activity.'
    summary(app).set_value('Synthetic new start.').run()
    again = visit()
    assert summary(again).value == 'Synthetic new start.' and 'was cleared because' not in said(again)


def test_a_cleared_copy_that_cannot_be_read_does_not_block_the_report(now):
    expiry.sweep(now=now, days=30)
    held = next((active._directory(*PLACE) / expiry.SET_ASIDE).iterdir())
    (held / 'copy.json').write_bytes(b'{not json')
    app = visit()
    assert summary(app).value == 'Synthetic initial activity.'
    assert 'could not be read. Your saved reports are unchanged.' in said(app)
    assert (held / 'copy.json').read_bytes() == b'{not json'


def test_opening_a_copy_is_recorded_before_it_is_read(now, monkeypatch):
    monkeypatch.setattr(expiry, 'served', lambda: True)
    monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', '30')
    real, seen = active.load, []

    def load(*place):
        # The moment before the page reads this copy, a clean-up no longer clears it.
        if place == PLACE:
            seen.append(expiry.sweep(now=now + timedelta(seconds=30), days=30).counts())
        return real(*place)

    monkeypatch.setattr(active, 'load', load)
    app = visit()
    assert summary(app).value == EARLIER
    assert seen[0] == {'cleared': 0, 'removed': 0, 'kept': {'opened_recently': 1}}


def test_the_storage_check_counts_unused_copies_without_changing_them(now, monkeypatch):
    app = visit()
    path = active._directory(*PLACE) / 'working.json'
    used = (now - timedelta(days=31)).isoformat()
    library._atomic_write(path, library._store_json_bytes({**library._read(path), 'updated_at': used}))
    before = path.read_bytes()

    def check():
        app.query_params['monthly_admin'] = 'storage'
        app.run()
        app.button('report_storage_check').click().run()
        assert not app.exception
        return said(app)

    assert ('Unfinished report copies: 1 · Not used for 30 days: 1 · Cleared, can still be brought back: 0. '
            'Automatic clean-up is off.') in check()
    expiry._recording().unlink()
    assert ('Not used for 30 days: 0 · Cleared, can still be brought back: 0. 1 more were last saved before that, '
            'but openings are only recorded from the next opening') in check()
    monkeypatch.setenv('EPC_DRAFT_EXPIRY_DAYS', '45')
    assert 'Not used for 45 days: 0' in check() and 'Automatic clean-up is on.' in said(app)
    expiry._note(expiry._marker(), 'draft_expiry_run_v1', last_run='2026-12-01T08:00:00+00:00',
                 result={'cleared': 2, 'removed': 1, 'kept': {}})
    assert 'Automatic clean-up is on; on December 1, 2026 it cleared 2 and removed 1 cleared earlier.' in check()
    assert path.read_bytes() == before
