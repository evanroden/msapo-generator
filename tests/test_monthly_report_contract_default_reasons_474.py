"""#474 S4-2: contract-default buttons name why they are disabled, and the
chart editor reseeds from the saved chart on every open."""
from dataclasses import replace

from streamlit.testing.v1 import AppTest

from app import monthly_report_org_chart_defaults as charts
from app import monthly_report_workflow_standards as workflows
from app.monthly_report_model import OrgChartNode, ResolvedBlock
from test_monthly_report_org_chart_defaults import scopes, fresh, picture, with_chart, chart  # noqa: F401
from test_monthly_report_org_chart_defaults_ui import SCRIPT, WRAPPER, start, button
from test_monthly_report_contract_workflows import isolated, report, image_block  # noqa: F401
from test_monthly_report_contract_workflow_ui import start as workflow_start, button as workflow_button


def _captions(app):
    return [c.value for c in app.caption]


def test_synthetic_chart_publish_names_the_demonstration_reason(scopes):
    a1, _, _, _ = scopes
    block, assets = picture('red')
    draft = replace(with_chart(fresh(a1), block), synthetic=True)
    app = start(draft, assets)
    app.checkbox[0].check().run()
    assert not app.exception
    assert button(app, 'Publish chart default').disabled
    assert any('Demonstration reports cannot publish' in value for value in _captions(app)), _captions(app)
    assert charts.load_defaults(a1.contract).revision == 0


def test_chart_publish_names_confirmation_then_publishes_and_surfaces(scopes):
    a1, _, _, _ = scopes
    block, assets = picture('red')
    draft = with_chart(fresh(a1), block)
    app = start(draft, assets)
    assert button(app, 'Publish chart default').disabled
    assert any('confirmation' in value for value in _captions(app)), _captions(app)
    app.checkbox[0].check().run()
    assert not button(app, 'Publish chart default').disabled
    button(app, 'Publish chart default').click().run()
    assert not app.exception
    assert charts.load_defaults(a1.contract).revision == 1
    assert any('Contract default' in value and 'saved version 1' in value for value in _captions(app)), _captions(app)
    # A later report for the same contract sees the saved chart.
    later = start(with_chart(fresh(a1), ResolvedBlock('org_chart', 'This month')), {})
    assert not later.exception
    assert any(b.label == 'Use saved chart in this report' for b in later.button)


def test_chart_publish_names_unreviewed_picture(scopes):
    a1, _, _, _ = scopes
    block, assets = picture('red')
    block = replace(block, client_asset_reviews=(), client_reviewed_fingerprint='')
    app = start(with_chart(fresh(a1), block), assets)
    app.checkbox[0].check().run()
    assert not app.exception
    assert button(app, 'Publish chart default').disabled
    assert any('Review every chart picture' in value for value in _captions(app)), _captions(app)


def test_chart_publish_names_missing_chart_content(scopes):
    a1, _, _, _ = scopes
    app = start(with_chart(fresh(a1), ResolvedBlock('org_chart', 'This month')), {})
    app.checkbox[0].check().run()
    assert not app.exception
    assert button(app, 'Publish chart default').disabled
    assert any('Add chart positions or a reviewed chart picture' in value for value in _captions(app)), _captions(app)


def test_synthetic_workflow_save_names_the_demonstration_reason(isolated):
    block, assets = image_block()
    draft = replace(report(blocks=(block,)), synthetic=True)
    app = workflow_start(draft, assets)
    assert not app.exception
    assert workflow_button(app, 'Save as contract default').disabled
    assert any('Demonstration reports cannot save' in value for value in _captions(app)), _captions(app)
    assert workflows.load_standards('Contract A').revision == 0


def test_workflow_save_names_unreviewed_picture_then_saves_and_surfaces(isolated):
    block, assets = image_block()
    unreviewed = replace(block, client_asset_reviews=(), client_reviewed_fingerprint='')
    app = workflow_start(report(blocks=(unreviewed,)), assets)
    assert not app.exception
    assert workflow_button(app, 'Save as contract default').disabled
    assert any('Review every procedure picture' in value for value in _captions(app)), _captions(app)
    app = workflow_start(report(blocks=(block,)), assets)
    assert not workflow_button(app, 'Save as contract default').disabled
    workflow_button(app, 'Save as contract default').click().run()
    assert not app.exception
    assert workflows.load_standards('Contract A').revision == 1
    assert any('Saved default' in value and 'version 1' in value for value in _captions(app)), _captions(app)


def test_chart_editor_reopen_reseeds_from_saved_chart(scopes):
    a1, _, _, _ = scopes
    nodes = (
        OrgChartNode('lead', 'Ada Lead', 'Asset Manager'),
        OrgChartNode('tech', 'Ben Tech', 'Technician', reports_to='lead'),
    )
    draft = with_chart(fresh(a1), ResolvedBlock('org_chart', 'This month', org_nodes=nodes))
    app = AppTest.from_string(WRAPPER, default_timeout=30)
    app.session_state['draft'] = draft
    app.session_state['assets'] = {}
    app.run()
    button(app, 'Edit chart').click().run()
    assert not app.exception
    name_keys = [w.key for w in app.text_input if w.label == 'Name']
    assert [w.value for w in app.text_input if w.label == 'Name'] == ['Ada Lead', 'Ben Tech']
    # An in-open edit survives reruns within the same open editor.
    next(w for w in app.text_input if w.label == 'Name').set_value('Ada Lead Edited').run()
    assert chart(app.session_state['draft']).org_nodes[0].name == 'Ada Lead Edited'
    button(app, 'Done').click().run()
    # Stale blank widget values retained under the retired field keys (the
    # served post-generation state) must not blank the reopened editor.
    for key in name_keys:
        app.session_state[key] = ''
    button(app, 'Edit chart').click().run()
    assert not app.exception
    assert [w.value for w in app.text_input if w.label == 'Name'] == ['Ada Lead Edited', 'Ben Tech']
    assert [w.value for w in app.text_input if w.label == 'Role / position'] == ['Asset Manager', 'Technician']
    assert chart(app.session_state['draft']).org_nodes[0].name == 'Ada Lead Edited'


def test_chart_editor_reopen_after_generation_shows_saved_positions(monkeypatch, tmp_path):
    """Served #474 journey: build chart, generate Word+PDF, reopen editor."""
    import time
    from datetime import date

    from app import monthly_report_guided as guided
    from app import monthly_report_library as library
    from app import monthly_report_section_preview_ui
    from app.monthly_report_model import default_sections, synthetic_profiles
    from test_monthly_report_ui import ROOT, RRH_CONTRACT, choose_report

    monkeypatch.setattr(monthly_report_section_preview_ui, "render_section_preview", lambda *a, **kw: None)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(guided, "operator_today", lambda tz: date(2026, 10, 7))
    profile = replace(
        synthetic_profiles()[0], contract=RRH_CONTRACT, key="synthetic-guided",
        excluded_sections=tuple(s.key for s in default_sections() if s.key not in ("activity", "organization")),
    )
    library.save_profile(profile, expected_revision=0, actor="Synthetic Editor", confirmed=True)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=180).run()
    app.segmented_control[0].set_value("Monthly report").run()
    choose_report(app, profile.facilities[0].title)
    assert not app.exception
    for widget in app.text_input:
        if widget.label in ("Prepared by", "Your name") and not widget.value:
            widget.set_value("Synthetic Editor").run()
            break
    button(app, "Edit chart").click().run()
    button(app, "Start an editable org chart").click().run()
    assert not app.exception
    next(w for w in app.text_input if w.label == "Name").set_value("Ada Lead").run()
    next(w for w in app.text_input if w.label == "Role / position").set_value("Asset Manager").run()
    button(app, "Add position").click().run()
    assert not app.exception
    [w for w in app.text_input if w.label == "Name"][1].set_value("Ben Tech").run()
    [w for w in app.text_input if w.label == "Role / position"][1].set_value("Technician").run()
    managers = [w for w in app.selectbox if w.label == "Reports to"]
    managers[1].set_value(managers[1].options[1]).run()
    button(app, "Done").click().run()
    assert not app.exception
    button(app, "Create Word and PDF").click().run()
    assert not app.exception
    if any(b.label == "Create anyway" for b in app.button):
        button(app, "Create anyway").click().run()
        assert not app.exception
    for _ in range(60):
        if any("ready to download" in (s.value or "") for s in app.success):
            break
        time.sleep(1)
        app.run()
    assert any("ready to download" in (s.value or "") for s in app.success)
    button(app, "Edit chart").click().run()
    assert not app.exception
    assert [w.value for w in app.text_input if w.label == "Name"] == ["Ada Lead", "Ben Tech"]
    assert [w.value for w in app.text_input if w.label == "Role / position"] == ["Asset Manager", "Technician"]
