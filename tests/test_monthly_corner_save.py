from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app import web_ui
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_active_work import ActiveWorkConflict, load, save
from test_monthly_report_ui import monthly, choose_report

SCOPE = 'a' * 32
ENTRY = Path(__file__).resolve().parents[1] / 'run_web.py'


def test_corner_save_reopens_and_clear_keeps_standing_information(monkeypatch, tmp_path):
    monkeypatch.setattr(web_ui, 'device_token', lambda _: SCOPE)
    try:
        from app import azure_user_identity
    except ImportError:
        pass
    else:
        monkeypatch.setattr(azure_user_identity, 'azure_user_scope', lambda *_: SCOPE)
    app = monthly(monkeypatch, tmp_path)
    monkeypatch.setenv('EPC_AZURE_SSO_MEMORY', '1')
    app.session_state['_azure_authenticated_scope'] = SCOPE
    app.run()
    assert not app.exception
    assert any(b.label == 'Save' and '_corner_save' in b.key for b in app.button)
    next(w for w in app.text_area if w.label == 'Activity summary').set_value('Synthetic unfinished activity').run()
    next(b for b in app.button if b.label == 'Save' and '_corner_save' in b.key).click().run()
    saved = load(SCOPE, RRH_CONTRACT, 'synthetic-guided', ReportPeriod(2026, 9))
    assert saved and next(b for b in saved.draft.blocks if b.key == 'activity_summary').text == 'Synthetic unfinished activity'
    fresh = AppTest.from_file(ENTRY, default_timeout=30)
    fresh.session_state['_azure_authenticated_scope'] = SCOPE
    fresh.run()
    fresh.segmented_control[0].set_value('Monthly report').run()
    choose_report(fresh, synthetic_profiles()[0].facilities[0].title)
    assert next(w for w in fresh.text_area if w.label == 'Activity summary').value == 'Synthetic unfinished activity'
    next(b for b in fresh.button if b.label == 'Clear All' and '_corner_clear' in b.key).click().run()
    next(b for b in fresh.button if b.label == 'Confirm Clear All' and '_corner_confirm_yes' in b.key).click().run()
    assert not fresh.exception
    assert next(w for w in fresh.text_area if w.label == 'Activity summary').value != 'Synthetic unfinished activity'
    # An older tab cannot recreate the cleared working copy.
    with pytest.raises(ActiveWorkConflict):
        save(SCOPE, saved.draft, expected_revision=saved.revision,
             expected_generation=saved.generation,
             base_snapshot_revision=saved.base_snapshot_revision)
    from app import monthly_report_library as library
    assert library.load_profile(RRH_CONTRACT, 'synthetic-guided').block('activity_summary').text == 'Synthetic initial activity.'


def test_corner_controls_are_hidden_without_verified_sso(monkeypatch, tmp_path):
    monkeypatch.setattr(web_ui, 'device_token', lambda _: SCOPE)
    app = monthly(monkeypatch, tmp_path)
    assert not any('_corner_save' in (b.key or '') for b in app.button)
