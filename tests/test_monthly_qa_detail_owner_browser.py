"""Real Chromium checks for synthetic QA evidence ownership, never live data."""
import ast
from pathlib import Path
import re

import pytest

pw = pytest.importorskip("playwright.sync_api")
DIGEST = "a" * 64


@pytest.fixture
def live_helpers():
    # Load these exact helpers without creating the live runner's output directory.
    path = Path(__file__).resolve().parents[1] / "scripts/qa_monthly_live.py"
    names = {"current_qa_detail_elements", "report_fingerprint"}
    nodes = [n for n in ast.parse(path.read_text()).body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    namespace = {"expect": pw.expect, "re": re}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), namespace)
    return namespace


def panel(identity, stale="false"):
    return f'''<div class="st-key-_qa_details_disclosure" data-stale="{stale}">
       <details open><summary>QA details</summary>
       <div data-testid="stElementContainer" data-stale="false"><p>QA working report SHA256: {DIGEST}</p></div>
       <div data-testid="stElementContainer" data-stale="false"><p>QA durable report SHA256: {DIGEST}</p></div>
       <div class="st-key-monthly_qa_reset_probe" data-testid="stElementContainer" data-stale="false">
          <button id="{identity}" onclick="window.observed.push(this.id)">Check reset readiness</button>
       </div></details></div>'''


def test_unique_panel_owns_working_durable_and_native_probe(live_helpers):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content('<script>window.observed=[];</script>' +
                         ''.join(panel(f'outgoing-{k}', 'true') for k in range(5)) + panel('current'))
        assert page.get_by_text('QA working report SHA256: ' + DIGEST, exact=True).count() == 6
        assert page.get_by_role('button', name='Check reset readiness', exact=True).count() == 6
        details = live_helpers['current_qa_detail_elements'](page)
        for kind in ('working', 'durable'):
            fingerprint = live_helpers['report_fingerprint'](details, kind)
            pw.expect(fingerprint).to_have_count(1)
            pw.expect(fingerprint).to_have_text(f'QA {kind} report SHA256: ' + DIGEST)
            pw.expect(fingerprint).to_be_visible()
        probe = details.get_by_role('button', name='Check reset readiness', exact=True)
        probe.click()
        assert page.evaluate('window.observed') == ['current']
        # Insert a second owner after the first owner count passed. Give it
        # different descendants: strict per-control matching alone won't
        # detect this duplicate, and it need not share the first panel's parent.
        page.evaluate("""() => {
            const other = document.createElement('section');
            other.id = 'second-owner-fixture';
            other.innerHTML = '<div class="st-key-_qa_details_disclosure">Pending redraw</div>';
            document.body.append(other);
        }""")
        assert probe.count() == 0
        assert live_helpers['report_fingerprint'](details, 'working').count() == 0
        with pytest.raises(pw.TimeoutError):
            probe.click(timeout=100)
        assert page.evaluate('window.observed') == ['current']
        page.locator('#second-owner-fixture').evaluate('(el) => el.remove()')
        assert probe.count() == 1
        # Dispatch must remain blocked if two current owners coexist. Picking
        # the first or last match could use a different fixture generation.
        page.set_content('<script>window.observed=[];</script>' + panel('another') + panel('current'))
        with pytest.raises(AssertionError):
            live_helpers['current_qa_detail_elements'](page, timeout=100)
        assert page.evaluate('window.observed') == []
        browser.close()
