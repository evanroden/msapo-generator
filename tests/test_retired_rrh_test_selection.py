"""Exact retired test identity never appears in site selection; saved profile intact."""
from dataclasses import replace
from app import monthly_report_library as library
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import Facility, synthetic_profiles
from test_monthly_report_ui import monthly

KEY = 'rrh-tester-ux-review-2026-10-09'
TITLE = 'RRH Tester – UX Review 2026-10-09'


def test_retired_site_never_appears_and_saved_profile_unchanged(monkeypatch, tmp_path):
    monthly(monkeypatch, tmp_path, saved=False)
    profile = replace(synthetic_profiles()[0], contract=RRH_CONTRACT, key=KEY,
                      title=TITLE, facilities=(Facility(KEY, TITLE),))
    library.save_profile(profile, expected_revision=0, actor='Synthetic editor', confirmed=True)
    before = library.load_profile(RRH_CONTRACT, KEY)
    app = monthly(monkeypatch, tmp_path, saved=False)
    assert not app.exception
    assert not any(item.key and item.key.endswith('_' + KEY) for item in app.checkbox)
    assert not any(item.label == 'Show the retired RRH test site' for item in app.checkbox)
    assert not any('Retired test reports' in item.label for item in app.expander)
    app.run()
    assert not app.exception
    assert not any(item.key and item.key.endswith('_' + KEY) for item in app.checkbox)
    assert not any('Site: ' + TITLE in item.value.replace(chr(92), '') for item in app.caption)
    assert library.load_profile(RRH_CONTRACT, KEY) == before


def test_other_test_named_site_is_not_hidden(monkeypatch, tmp_path):
    from app import monthly_report_start_ui as ui
    app = monthly(monkeypatch, tmp_path, saved=False)
    original = ui._site_options
    monkeypatch.setattr(ui, '_site_options', lambda contract: (*original(contract), Facility('test-lab', 'Synthetic Test Laboratory')))
    app.run()
    assert any(item.label == 'Synthetic Test Laboratory' for item in app.checkbox)
