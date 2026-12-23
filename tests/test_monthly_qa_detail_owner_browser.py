"""Real Chromium checks for synthetic QA evidence ownership, never live data."""
import ast
import json
from pathlib import Path
import re

import pytest

pw = pytest.importorskip("playwright.sync_api")
DIGEST = "a" * 64


@pytest.fixture
def live_helpers():
    # Load these exact helpers without creating the live runner's output directory.
    path = Path(__file__).resolve().parents[1] / "scripts/qa_monthly_live.py"
    names = {"current_qa_detail_elements", "report_fingerprint", "assert_unchanged_receipts_after_switch"}
    nodes = [n for n in ast.parse(path.read_text()).body
             if ((isinstance(n, ast.FunctionDef) and n.name in names) or
                 (isinstance(n, ast.Assign) and any(isinstance(target, ast.Name) and
                  target.id.startswith(("QA_DETAILS_", "QA_CURRENT_DETAILS_", "QA_SWITCH_RECEIPT_"))
                  for target in n.targets)))]
    namespace = {"expect": pw.expect, "BrowserTimeout": pw.TimeoutError, "re": re,
                 "json": json, "EVIDENCE": {}}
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


@pytest.fixture
def receipt_switch(live_helpers):
    with pw.sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.set_content('<div data-testid="stApp" data-test-script-state="notRunning">' +
                         panel('current') + '</div>')
        details = live_helpers['current_qa_detail_elements'](page)
        working = live_helpers['report_fingerprint'](details, 'working')
        durable = live_helpers['report_fingerprint'](details, 'durable')

        def check(timeout):
            live_helpers['assert_unchanged_receipts_after_switch'](
                page, working, durable, DIGEST, timeout=timeout)

        yield page, check, live_helpers['EVIDENCE']
        browser.close()


def test_switch_waits_for_exact_pair_when_script_idles_before_receipts_are_current(receipt_switch):
    page, check, evidence = receipt_switch
    page.evaluate("""() => {
        const captions = [...document.querySelectorAll('[data-testid="stElementContainer"]:has(p)')];
        captions.forEach(node => node.dataset.stale = 'true');
        setTimeout(() => captions[0].dataset.stale = 'false', 150);
        setTimeout(() => {
            captions[1].dataset.stale = 'false';
            window.finished = true;
        }, 550);
    }""")
    assert page.locator('[data-stale="true"]').count() == 2
    check(3000)
    assert page.evaluate('window.finished') is True
    assert 'receipt_switch_failure' not in evidence


@pytest.mark.parametrize('case, mutate, expected', [
    ('missing', 'durable.remove()', {'current': 0, 'exact': 0}),
    ('stale', "durable.parentElement.dataset.stale = 'true'", {'stale': 1, 'current': 0}),
    ('wrong', "durable.textContent = 'QA durable report SHA256: ' + 'b'.repeat(64)",
     {'current': 1, 'exact': 0}),
    ('ambiguous', 'panel.after(panel.cloneNode(true))', {'current': 2}),
    ('duplicate within panel', 'durable.parentElement.after(durable.parentElement.cloneNode(true))',
     {'current': 2, 'exact': 2}),
    ('hidden', 'panel.querySelector("details").open = false', {'current': 1, 'exact_visible': 0}),
])
def test_switch_fails_closed_with_metadata_only(receipt_switch, case, mutate, expected, capsys):
    page, check, evidence = receipt_switch
    page.evaluate(f"""() => {{
        const panel = document.querySelector('.st-key-_qa_details_disclosure');
        const durable = panel.querySelectorAll('p')[1];
        {mutate};
    }}""")
    with pytest.raises(AssertionError, match='wait_for_fresh_pair'):
        check(180)
    state = evidence['receipt_switch_failure']
    assert state['script'] == 'notRunning'
    assert state['ready'] is False
    assert state['current_owners'] == (2 if case == 'ambiguous' else 1)
    assert {key: state['receipts']['durable'][key] for key in expected} == expected
    for output in (capsys.readouterr().out, json.dumps(state)):
        assert DIGEST not in output
        assert 'b' * 64 not in output
        assert 'QA durable report SHA256' not in output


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
