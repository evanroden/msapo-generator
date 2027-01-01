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
    assert not _button(app, '_editor_page_back_top').disabled
    assert not any(b.key and '_editor_page_back_bottom' in b.key for b in app.button)
    assert not any(b.label == 'Create Word and PDF' for b in app.button)
    assert not any(b.label in ('Manage source files', 'Done with source files') for b in app.button)
    select = next(s for s in app.selectbox if s.key.endswith('_editor_page_select_top'))
    order = [b.key.removeprefix('monthly_page_jump_') for b in app.button
                         if b.key and b.key.startswith('monthly_page_jump_')]
    assert len(select.options) == len(order) > 2
    assert select.options[0] == 'Sources' and select.options[1].endswith('Cover')
    assert select.options[-1] == 'Review and download'
    _button(app, 'monthly_page_jump_sources').click().run()
    assert _page(app) == 'sources' and not app.exception
    assert any(b.label in ('Manage source files', 'Done with source files') for b in app.button)
    assert not any(b.label == 'Create Word and PDF' for b in app.button)
    _button(app, 'monthly_page_jump_report_review').click().run()
    assert _page(app) == 'report_review' and not app.exception
    assert any(b.label == 'Create Word and PDF' for b in app.button)
    assert not any(b.label in ('Manage source files', 'Done with source files') for b in app.button)
    _button(app, 'monthly_page_jump_cover').click().run()

    _button(app, '_editor_page_next_top').click().run()
    assert not app.exception
    second = _page(app)
    assert second != 'cover'
    assert not _button(app, '_editor_page_back_top').disabled

    # A "#report-section-<key>" link presses this page's hidden jump button.
    contact_page = None
    jumps = [b for b in app.button if b.key and b.key.startswith('monthly_page_jump_')]
    assert [b.key.removeprefix('monthly_page_jump_') for b in jumps] == order
    assert second == order[2]
    for key in order:
        jump = _button(app, "monthly_page_jump_" + key)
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
    _button(app, '_editor_page_back_top').click().run()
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
    assert paged.neighbours(draft, 'cover') == ('sources', 'activity')
    assert paged.neighbours(draft, 'activity') == ('cover', 'water')
    assert paged.neighbours(draft, 'water') == ('activity', 'report_review')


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


def test_paged_scroll_nonce_keeps_native_navigation_slots_stable(monkeypatch):
    from types import SimpleNamespace
    from app import monthly_report_paged_editor as paged

    calls = []

    class Slot:
        def markdown(self, content, **kwargs):
            assert 'data-epc-page-open' in content and kwargs == {'unsafe_allow_html': True}

    def placeholder():
        calls.append('scroll-slot')
        return Slot()

    from contextlib import nullcontext
    fake_st = SimpleNamespace(session_state={}, container=lambda **kw: nullcontext(),
        button=lambda label, **kw: calls.append(kw['key']),
        selectbox=lambda *args, **kw: calls.append(kw['key']), empty=placeholder)
    monkeypatch.setattr(paged, 'st', fake_st)
    draft = SimpleNamespace(sections=())
    for marker in (False, True):
        fake_st.session_state['r_editor_page_scroll_top'] = marker
        paged.render_navigation(draft, 'r', 'cover', where='top')
        assert calls == ['r_editor_page_back_top', 'r_editor_page_select_top',
                         'r_editor_page_next_top', 'scroll-slot', 'monthly_page_jump_sources',
                         'monthly_page_jump_cover', 'monthly_page_jump_report_review']
        assert 'r_editor_page_scroll_top' not in fake_st.session_state
        calls.clear()


def test_retained_monthly_root_cannot_reclaim_native_pager():
    import subprocess
    node_test = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
let retired = 0;
const root = () => ({isConnected:true, attrs:new Set(),
  setAttribute(k){this.attrs.add(k)}, removeAttribute(k){this.attrs.delete(k)}});
const old = root(), current = root();
old._epcWorkspace = {cleanup(){retired++}};
const roots = {querySelectorAll:()=>[old,current]};
const context = {document:{addEventListener(){}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync('app/monthly_report_page_jump.js','utf8'),context);
const {claimWorkspace} = context.ENFRAMonthlyPageJump;
assert.equal(claimWorkspace(roots,old,41),true);
assert.equal(claimWorkspace(roots,current,42),true);
assert.equal(old.attrs.has('data-epc-retired-monthly'),true);
assert.equal(current.attrs.has('data-epc-retired-monthly'),false);
assert.equal(retired,1);
// Streamlit still considers both native trees fresh. A delayed old adapter
// can neither restore the Cover pager nor retire the new Sources pager.
assert.equal(claimWorkspace(roots,old,41),false);
assert.equal(current.attrs.has('data-epc-retired-monthly'),false);
"""
    subprocess.run(["node", "-e", node_test], cwd=ROOT, check=True)


def test_page_jump_does_not_scroll_on_marker_present_before_opening_picker():
    import subprocess
    node_test = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
let interval, scrolled = 0;
const workspace = {scrollIntoView(){scrolled++}};
const marker = {dataset:{epcPageOpen:'review-already-open'},
  closest(selector){return selector === '.st-key-epc_workspace_monthly' ? workspace : null}};
const listeners = {};
const context = {setInterval(fn){interval=fn;return 1},clearInterval(){},
  document:{querySelectorAll(){return [marker]},addEventListener(k,fn){listeners[k]=fn}}};
vm.createContext(context);
vm.runInContext(fs.readFileSync('app/monthly_report_page_jump.js','utf8'),context);
listeners.click({button:0,target:{closest(s){return s.includes('monthly_page_navigation') ? {} : null}}});
interval();
assert.equal(scrolled,0,'opening the picker must not move it for an earlier page transition');
marker.dataset.epcPageOpen='cover-newly-open';
interval();
assert.equal(scrolled,1,'the actual new page still scrolls into position');
"""
    subprocess.run(["node", "-e", node_test], cwd=ROOT, check=True)


def test_native_picker_protects_only_an_activated_selection_until_outcome(monkeypatch):
    """Filtering and cancelling must never lock the old editor; an actual choice must."""
    from types import SimpleNamespace
    import pytest
    from app import monthly_report_paged_editor as paged

    playwright = pytest.importorskip('playwright.sync_api')
    markup = []
    monkeypatch.setattr(paged.st, 'html', markup.append)
    draft = SimpleNamespace(sections=())
    paged.render_page_surface(draft, paged.COVER)
    paged.render_page_surface(draft, paged.REVIEW)
    fixture = '''<main data-testid="stMainBlockContainer">
      <div class="st-key-epc_workspace_monthly">
        <div data-testid="stLayoutWrapper"><div class="st-key-monthly_page_navigation_top">
          <input aria-label="Report page" role="combobox" aria-expanded="false" value="1 of 1 · Cover">
        </div></div>
        <div id="receipt"></div>
        <div id="body" style="height:100px"><button type="button" id="cover">Cover control</button></div>
        <div id="already-inert" inert><button>Independent disabled content</button></div>
      </div>
      <div id="save-status"></div>
      <div id="options" role="listbox"><div id="review-option" role="option">Review and download</div></div>
      <button id="outside">Other workflow</button>
    </main>'''
    with playwright.sync_playwright() as pw:
        for engine in (pw.chromium, pw.webkit):
            try:
                browser = engine.launch(headless=True)
            except playwright.Error as error:
                pytest.skip(str(error).splitlines()[0])
            with browser.new_page(viewport={'width': 390, 'height': 844}) as page:
                page.set_content(fixture)
                receipt = page.locator('#receipt')
                receipt.evaluate('(node, html) => {node.innerHTML=html}', markup[0])
                page.add_script_tag(path=str(ROOT / 'app/monthly_report_paged_guard.js'))
                page.evaluate("""() => { window.remountGuard = () => {
                    window.stopGuard?.();
                    window.stopGuard = ENFRAMonthlyPagedGuard.install(document.querySelector('.st-key-epc_workspace_monthly'));
                }; remountGuard(); }""")
                picker = page.get_by_role('combobox', name='Report page')
                cover = page.locator('#cover')
                assert cover.is_visible()
                cover_box = cover.bounding_box()

                def protected():
                    return cover.evaluate("node => !!node.closest('[inert]') && getComputedStyle(node).pointerEvents === 'none'")

                def set_picker(expanded, value):
                    picker.evaluate("""(node, [expanded, value]) => {
                        node.setAttribute('aria-expanded', expanded);
                        node.setAttribute('value', value);
                        if (expanded === 'true') node.setAttribute('aria-controls', 'options');
                        else node.removeAttribute('aria-controls');
                    }""", [str(expanded).lower(), value])

                def frames():
                    page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')

                def commit(*, keyboard=False):
                    set_picker(True, 'Review')
                    if keyboard:
                        picker.evaluate("node => node.setAttribute('aria-activedescendant', 'review-option')")
                        picker.press('Enter')
                    else:
                        page.get_by_role('option', name='Review and download').click()
                    set_picker(False, 'Review and download')
                    page.wait_for_function("!!document.querySelector('#cover').closest('[inert]')")
                    assert protected()

                set_picker(True, 'Review and download')
                frames()
                assert not protected()
                # Simulate a blur rerun that closes the list while preserving
                # typed text, even when it exactly matches an existing title.
                set_picker(False, 'Review and download')
                frames()
                assert not protected()
                cover.click()
                assert cover.evaluate('node => document.activeElement === node')

                commit()
                assert cover.is_visible() and cover.bounding_box() == cover_box
                assert page.locator('#outside').is_visible()
                set_picker(True, 'Reopened search')
                frames()
                assert protected()
                page.evaluate('window.remountGuard()')
                assert protected()
                cover.evaluate('node => node.focus()')
                assert not cover.evaluate('node => document.activeElement === node')
                page.locator('#save-status').evaluate("node => {node.innerHTML='<span data-epc-monthly-page-rejected=\"one\"></span>'}")
                page.wait_for_function("!document.querySelector('#cover').closest('[inert]')")
                assert page.locator('#already-inert').evaluate('node => node.inert')

                commit(keyboard=True)
                receipt.evaluate("node => node.setAttribute('data-stale', 'true')")
                frames()
                assert protected()
                receipt.evaluate('(node, html) => {node.innerHTML=html; node.removeAttribute("data-stale")}', markup[1])
                page.wait_for_function("!document.querySelector('#cover').closest('[inert]')")
                page.evaluate('window.stopGuard()')
                assert page.locator('#already-inert').evaluate('node => node.inert')
            browser.close()


def test_pager_picker_width_expands_at_200_percent_zoom_and_respects_editor_width():
    """The section picker expands within viewport/editor bounds so long labels stay readable.

    Owner decision 2026-12-29 (#1529): at phone widths (<=560px) the
    picker takes its own full row under Back/Next, so it spans the whole
    row (viewport minus the 16px body margins) instead of sharing it. A form
    made as narrow by an open sidebar, zoom or a fold does the same. With the
    preview beside it the bar spans both columns, whatever the editor's width.
    """
    import pytest

    playwright = pytest.importorskip('playwright.sync_api')
    css = (ROOT / 'app' / 'workspace_initial.css').read_text(encoding='utf-8')
    html = (
        f'<style>{css}</style>'
        '<div class="st-key-epc_workspace_monthly" id="ws">'
        '  <div data-testid="stLayoutWrapper" style="width:fit-content">'
        '  <div class="st-key-monthly_page_navigation_top" style="display:flex;gap:16px;align-items:center;width:fit-content;max-width:100%">'
        '    <button id="back" style="width:55px;height:40px">Back</button>'
        '    <div class="st-key-syn_editor_page_select_top" id="sel" style="width:210px;height:40px">Picker</div>'
        '    <button id="next" style="width:53px;height:40px">Next</button>'
        '  </div>'
        '  </div>'
        '</div>'
    )
    with playwright.sync_playwright() as pw:
        for engine in (pw.chromium, pw.webkit):
            try:
                browser = engine.launch(headless=True)
            except playwright.Error as error:
                pytest.skip(str(error).splitlines()[0])
            for viewport, mode, editor_width, expected, own_row in (
                ({'width': 512, 'height': 320}, 'compact', '496px', 496, True),   # 1024x640 at 200% zoom: full row
                ({'width': 390, 'height': 844}, 'compact', '374px', 374, True),   # Phone: full row
                ({'width': 1280, 'height': 800}, None, None, 416, False),  # Desktop, before it is measured
                ({'width': 1280, 'height': 800}, 'wide', '452px', 416, False),  # Desktop with the preview beside it
                ({'width': 768, 'height': 1024}, 'wide', '404px', 416, False),  # Tablet with the preview beside it
                ({'width': 900, 'height': 700}, 'compact', '440px', 440, True),  # Narrowed by an open sidebar
                ({'width': 1114, 'height': 705}, 'book', '530px', 530, True),  # The left half of a fold
                ({'width': 1114, 'height': 705}, 'book', '580px', 416, False),
            ):
                with browser.new_page(viewport=viewport) as page:
                    page.set_content(html)
                    page.locator('#ws').evaluate("""(node, [mode, width]) => {
                        if (mode) node.dataset.epcMode = mode;
                        if (width) node.style.setProperty('--epc-editor-width', width);
                    }""", [mode, editor_width])
                    case = (engine.name, viewport, mode, editor_width)
                    picker = page.locator('#sel').bounding_box()
                    width = round(picker['width'])
                    assert abs(width - expected) <= 2, (case, width, expected)
                    back = page.locator('#back').bounding_box()
                    after = page.locator('#next').bounding_box()
                    assert after['y'] == back['y'], (case, back, after)
                    if own_row:
                        # Separate row below Back/Next, spanning the row.
                        assert picker['y'] >= back['y'] + back['height'], (case, picker, back)
                        assert abs(picker['x'] - back['x']) <= 2, (case, picker, back)
                    else:
                        assert abs(picker['y'] - back['y']) <= 2, (case, picker, back)
                        assert back['x'] < picker['x'] < after['x'], (case, back, picker, after)
            browser.close()


def test_space_beside_a_narrow_forms_bar_lets_clicks_through():
    """Its wrapper spans the form so the form's width can be asked; only the bar takes presses."""
    css = (ROOT / 'app' / 'workspace_initial.css').read_text(encoding='utf-8')
    wrapper = css[css.index('container-type:inline-size'):]
    assert 'pointer-events:none;' in wrapper[:wrapper.index('}')]
    assert '.st-key-epc_workspace_monthly .st-key-monthly_page_navigation_top {pointer-events:auto;}' in css


def test_paged_pager_height_counts_toward_preview_clearance():
    """Paged mode passes no legacy navigationKey, so measure() must still
    count the sticky Back/picker/Next pager: otherwise --epc-preview-top
    (sticky preview top / compact preview scroll-margin) and
    --epc-nav-clearance land underneath it at phone widths (#1529)."""
    import subprocess
    script = r'''
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync('app/workspace_layout.js', 'utf8');
const start = source.indexOf('        const navStyle =');
const end = source.indexOf('        const bottom =', start);
assert.ok(start >= 0 && end > start);
function run({nav, navigation, pagerHeight, ownsScroll = false}) {
    const published = {};
    const pager = pagerHeight === null ? null
        : {getBoundingClientRect: () => ({height: pagerHeight})};
    const env = {
        nav, navigation, ownsScroll,
        root: {querySelector: selector => {
            assert.equal(selector, '.st-key-monthly_page_navigation_top');
            return pager;
        }},
        sample: {visual: {y: 0}, scrollport: {y: 0}, chromeBottom: 48,
                 app: {x: 0, width: 400}},
        css: (name, value) => { published[name] = value; },
        scrollport: {style: {setProperty: (name, value) => { published[name] = value; }}},
        getComputedStyle: () => ({position: 'sticky', top: '48px'}),
    };
    const [top, clearance] = vm.runInNewContext(
        source.slice(start, end) + '\n[top, clearance]', env);
    return {top, clearance, published};
}
// Paged phone: header 48 + pager 44 + 12 gap; preview starts below pager.
let result = run({nav: null, navigation: null, pagerHeight: 44});
assert.equal(result.top, 104);
assert.equal(result.clearance, 104);
assert.equal(result.published['preview-top'], 104);
assert.equal(result.published['--epc-nav-clearance'], '104px');
// Confined/tabletop scroll owner: clearance is pager height plus the gap.
result = run({nav: null, navigation: null, pagerHeight: 44, ownsScroll: true});
assert.equal(result.clearance, 56);
// Legacy single-scroll: the measured navigation already counts; a pager
// element must never be added on top of it.
const legacyNav = {getBoundingClientRect: () => ({height: 53})};
result = run({nav: legacyNav, navigation: {height: () => 53}, pagerHeight: 44});
assert.equal(result.top, 113);
assert.equal(result.clearance, 113);
// Other workflows have neither bar: unchanged header-only clearance.
result = run({nav: null, navigation: null, pagerHeight: null});
assert.equal(result.top, 60);
assert.equal(result.clearance, 0);
'''
    subprocess.run(['node', '-e', script], cwd=ROOT, check=True,
                   capture_output=True, text=True)
