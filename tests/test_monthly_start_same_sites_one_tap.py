from tests.test_monthly_report_start_import import report_file, start_app, save_start
from app.monthly_report_model import synthetic_profiles


def test_unknown_source_sites_can_be_confirmed_with_one_tap(monkeypatch, tmp_path):
    path = report_file(tmp_path, title="Report without site name", activity=("September 2026 current work",))
    app = start_app(monkeypatch, tmp_path, path)
    assert not any(b.label == "Continue to this month’s updates" for b in app.button)
    tap = next(b for b in app.button if b.label == "These are the same sites as this report")
    tap.click().run()
    assert not app.exception
    selected = synthetic_profiles()[0].facilities[0].title
    assert next(w for w in app.checkbox if w.label == selected).value
    draft = save_start(app)
    assert not any("current work" in b.text for b in draft.blocks)
