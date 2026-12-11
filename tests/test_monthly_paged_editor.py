"""One report section per page: only the open page renders; leaving it saves."""
from pathlib import Path

from streamlit.testing.v1 import AppTest

from tests.test_about_logo_refresh_journey import app_test_process  # noqa: F401
from tests.test_compact_contact_journey import receipt

ROOT = Path(__file__).resolve().parents[1]
TOKEN = 'ef' * 16


def _page(app):
    keys = [key for key in app.session_state.filtered_state if key.endswith('_editor_page')]
    assert len(keys) == 1, keys
    return app.session_state[keys[0]]


def _button(app, key_part):
    return next(b for b in app.button if b.key and key_part in b.key)


def test_paged_editor_renders_one_page_and_saves_on_next(monkeypatch, tmp_path, app_test_process):
    if not app_test_process:
        return
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_MONTHLY_DOM_APPTEST', '1')
    monkeypatch.setenv('EPC_MONTHLY_CONTACT_TASK', '1')
    monkeypatch.setenv('EPC_MONTHLY_PAGED_EDITOR', '1')
    (tmp_path / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    from app import monthly_report_section_preview_ui as preview
    monkeypatch.setattr(preview, 'render_section_preview', lambda *args, **kwargs: None)
    app = AppTest.from_file(str(ROOT / 'tests/fixtures/workspaces/monthly_app.py'), default_timeout=45)
    app.session_state['_monthly_dom_app_test_token'] = TOKEN
    app.run()
    next(b for b in app.button if b.label == 'Create synthetic compact contact report').click().run()
    assert not app.exception
    assert _page(app) == 'cover'
    # Only the Cover page is mounted: no section heading anchors elsewhere.
    assert not any(b.label == 'Edit contacts' for b in app.button)
    assert _button(app, '_editor_page_back_top').disabled
    select = next(s for s in app.selectbox if s.key.endswith('_editor_page_select_top'))
    order = ['cover'] + [b.key.removeprefix('monthly_page_jump_') for b in app.button
                         if b.key and b.key.startswith('monthly_page_jump_')]
    assert len(select.options) == len(order) > 2
    assert select.options[0].endswith('Cover')

    _button(app, '_editor_page_next_top').click().run()
    assert not app.exception
    second = _page(app)
    assert second != 'cover'
    assert not _button(app, '_editor_page_back_top').disabled

    # A "#report-section-<key>" link presses this page's hidden jump button.
    contact_page = None
    jumps = [b for b in app.button if b.key and b.key.startswith('monthly_page_jump_')]
    assert [b.key.removeprefix('monthly_page_jump_') for b in jumps] == order[1:]
    assert second == order[1]
    for jump in jumps:
        jump.click().run()
        assert not app.exception
        if any(b.label == 'Edit contacts' for b in app.button):
            contact_page = jump.key.removeprefix('monthly_page_jump_')
            break
    assert contact_page and _page(app) == contact_page

    next(b for b in app.button if b.label == 'Edit contacts').click().run()
    next(b for b in app.button if b.label == 'Add contact').click().run()
    for label, value in [('Facility', 'Demo North'), ('Role', 'Engineer'),
                         ('Name', 'Synthetic Paged North'), ('Phone', '202-555-0177')]:
        next(w for w in app.text_input if w.label == label).set_value(value).run()
        assert not app.exception
    state = receipt(app)
    assert state['working'] == state['durable']

    # Back returns to the previous page; the saved edit is still there.
    _button(app, '_editor_page_back_bottom').click().run()
    assert not app.exception
    assert _page(app) == order[order.index(contact_page) - 1]
    after = receipt(app)
    assert after['working'] == after['durable']
    assert after['working']['contacts'] == state['working']['contacts']


def test_paging_switch_and_page_order():
    from types import SimpleNamespace
    from app import monthly_report_paged_editor as paged
    draft = SimpleNamespace(sections=(SimpleNamespace(key='activity'), SimpleNamespace(key='water')))
    assert paged.page_keys(draft) == ('cover', 'activity', 'water')
    assert paged.neighbours(draft, 'cover') == (None, 'activity')
    assert paged.neighbours(draft, 'activity') == ('cover', 'water')
    assert paged.neighbours(draft, 'water') == ('activity', None)


def test_paging_off_by_environment(monkeypatch):
    from app import monthly_report_paged_editor as paged
    monkeypatch.setenv('EPC_MONTHLY_PAGED_EDITOR', '0')
    assert not paged.enabled('report')


def test_paging_defaults(monkeypatch):
    from app import monthly_report_paged_editor as paged
    monkeypatch.delenv('EPC_MONTHLY_PAGED_EDITOR', raising=False)
    monkeypatch.delenv('GITHUB_ACTIONS', raising=False)
    assert paged.available()
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    assert not paged.available()
    monkeypatch.setenv('EPC_MONTHLY_PAGED_EDITOR', '1')
    assert paged.available()


def test_page_jump_script_does_no_idle_work():
    from pathlib import Path
    app_dir = Path(__file__).resolve().parents[1] / 'app'
    script = (app_dir / 'monthly_report_page_jump.js').read_text()
    assert 'MutationObserver' not in script
    assert 'monthly_report_page_jump.js' in (app_dir / 'workspace_layout.py').read_text()
