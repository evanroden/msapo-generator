"""Bounded synthetic observations of inspection acceptance in hosted WebKit.

The existing uninstrumented inspection journey remains a separate required
check. This script cannot open a real report: it creates its own marked temp
store, generates the input bytes, and binds its fixture to loopback only.
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import traceback
from urllib.parse import urlparse
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.qa_inspection_review_browser import free_port, inputs, named_input, settled

OUT_ROOT = ROOT / 'test-artifacts' / 'inspection-acceptance-diagnostic'
OUT = None

# IDs are local to this page. Only a revision suffix, numerical geometry,
# synthetic receipt counts, and fixed event/state labels are recorded.
OBSERVE = r'''(() => {
  const events = [], ids = new WeakMap(); let next = 1, timer = null;
  const MAX_NODES = 4096, MAX_BUTTONS = 16;
  const id = n => { if (!n) return null; if (!ids.has(n)) ids.set(n, next++); return ids.get(n); };
  const buttonLabel = button => {
    if (!button) return '';
    const walker = document.createTreeWalker(button, NodeFilter.SHOW_ALL);
    let node, seen = 0, label = '';
    while (seen < 32 && label.length < 80 && (node = walker.nextNode())) {
      seen++;
      if (node.nodeType === Node.TEXT_NODE) label += node.data.slice(0, 80 - label.length);
    }
    return label.trim();
  };
  const info = node => {
    const b = node?.closest?.('button');
    const label = buttonLabel(b);
    const match = /^Accept these (\d{1,2}) readings$/.exec(label);
    const kind = match ? 'accept' : label === 'Review current inspection files' ? 'review' :
      label === 'QA start bounded rerun' ? 'probe' : 'other';
    if (kind === 'other') return {kind};
    const rect = b.getBoundingClientRect();
    const classes = b.closest('[data-testid=stElementContainer]')?.classList;
    let owner = '';
    for (let index = 0; classes && index < classes.length && index < 32; index++) {
      if (/^st-key-.*_accept_[0-9a-f]{16}$/.test(classes[index])) { owner = classes[index]; break; }
    }
    return {kind, count: match ? Number(match[1]) : null, id: id(b),
      revision: owner?.slice(-16) || '', rect: [rect.x, rect.y, rect.width, rect.height],
      connected: b.isConnected, disabled: b.disabled,
      stale: Boolean(b.closest('[data-stale=true], [inert]'))};
  };
  const stateOf = (app, marker, main) => {
    let receipt = null;
    const raw = marker?.getAttribute('data-inspection-receipt');
    try { if (raw && raw.length <= 8192) receipt = JSON.parse(raw); } catch (_) {}
    const run = app?.getAttribute('data-test-script-state');
    return {run: ['running', 'notRunning'].includes(run) ? run : 'other',
      decisions: Number.isInteger(receipt?.decisions) ? receipt.decisions : null,
      sources: Number.isInteger(receipt?.sources) ? receipt.sources : null,
      valid: typeof receipt?.valid === 'boolean' ? receipt.valid : null,
      scroll: main?.scrollTop ?? null};
  };
  const state = () => stateOf(document.querySelector('[data-testid=stApp]'),
    document.querySelector('[data-inspection-receipt]'), document.querySelector('[data-testid=stMain]'));
  const sample = () => {
    const walker = document.createTreeWalker(document, NodeFilter.SHOW_ELEMENT);
    const buttons = []; let scanned = 0, node, app = null, marker = null, main = null;
    while (scanned < MAX_NODES && buttons.length < MAX_BUTTONS && (node = walker.nextNode())) {
      scanned++;
      const testId = node.getAttribute('data-testid');
      if (testId === 'stApp') app = node;
      if (testId === 'stMain') main = node;
      if (node.hasAttribute('data-inspection-receipt')) marker = node;
      if (node.tagName === 'BUTTON') {
        const candidate = info(node);
        if (candidate.kind === 'accept') buttons.push(candidate);
      }
    }
    // Hitting a limit is conservatively marked truncated, even if it happens
    // to coincide with the final node. No extra DOM traversal is required.
    return {buttons, scanned, truncated: scanned === MAX_NODES || buttons.length === MAX_BUTTONS,
      ...stateOf(app, marker, main)};
  };
  const put = event => { if (events.length < 400) events.push(event); };
  for (const type of ['pointerdown', 'pointerup', 'click']) for (const capture of [true, false]) {
    document.addEventListener(type, event => {
      const target = info(event.target), hit = info(document.elementFromPoint(event.clientX, event.clientY));
      if (!window.__qaAcceptArmed) return;
      put({type, phase: capture ? 'capture' : 'bubble', time: performance.now(),
        trusted: event.isTrusted, prevented: event.defaultPrevented,
        point: [event.clientX, event.clientY], target, hit, ...state()});
    }, capture);
  }
  window.__qaAcceptEvents = events;
  window.__qaAcceptStart = () => {
    window.__qaAcceptArmed = true; let remaining = 300;
    timer = setInterval(() => {
      put({type: 'sample', time: performance.now(), ...sample()});
      if (!--remaining) clearInterval(timer);
    }, 50);
  };
  window.__qaAcceptStop = () => { window.__qaAcceptArmed = false; clearInterval(timer); };
})();'''


def validate_observations(events, records, expected, controlled):
    """Reject missing instrumentation; never infer the cause of a lost click."""
    captured = [event for event in events if event.get('phase') == 'capture' and event.get('trusted')]
    assert {'pointerdown', 'pointerup', 'click'} <= {event.get('type') for event in captured}
    clicks = [event for event in captured if event.get('type') == 'click'
              and event.get('target', {}).get('kind') == 'accept'
              and event['target'].get('count') == expected]
    assert len(clicks) == 1
    revision = clicks[0]['target'].get('revision', '')
    assert len(revision) == 16
    assert any(record.get('event') == 'button' and record.get('pressed') is True
               and record.get('revision') == revision for record in records)
    entries = [index for index, record in enumerate(records)
               if record.get('event') == 'accept_enter'
               and record.get('revision', '').startswith(revision)
               and record.get('groups') == expected and record.get('confirmed') is True]
    assert len(entries) == 1
    entry = entries[0]
    assert any(record.get('event') == 'accept_return' and record.get('decisions') == expected
               for record in records[entry + 1:])
    if controlled:
        assert any(record.get('event') == 'hold_start' for record in records[:entry])
        assert not any(record.get('event') == 'hold_end' for record in records[:entry])


def oversized_dom_negative_control(browser):
    """A large invented page must be capped and never copied into telemetry."""
    context = browser.new_context()
    try:
        page = context.new_page()
        canary = 'SYNTHETIC-REPORT-TEXT-CANARY'
        page.set_content('<button>' + canary + '<span></span>' * 5000 + '</button>' + '<div></div>' * 5000
                         + '<button>Accept these 2 readings</button>')
        page.evaluate(OBSERVE)
        page.evaluate('window.__qaAcceptStart()')
        page.locator('button').first.click()
        page.wait_for_function("window.__qaAcceptEvents.some(event => event.type === 'sample')")
        page.evaluate('window.__qaAcceptStop()')
        events = page.evaluate('window.__qaAcceptEvents')
        samples = [event for event in events if event.get('type') == 'sample']
        assert samples and all(event['scanned'] <= 4096 and len(event['buttons']) <= 16 for event in samples)
        assert samples[0]['truncated'] is True
        assert canary not in json.dumps(events)
        # Also exercise the independent cap on retained matching buttons.
        dense = context.new_page()
        dense.set_content('<button>Accept these 2 readings</button>' * 20)
        dense.evaluate(OBSERVE)
        dense.evaluate('window.__qaAcceptStart()')
        dense.wait_for_function("window.__qaAcceptEvents.some(event => event.type === 'sample')")
        dense.evaluate('window.__qaAcceptStop()')
        dense_events = dense.evaluate('window.__qaAcceptEvents')
        dense_sample = next(event for event in dense_events if event['type'] == 'sample')
        assert len(dense_sample['buttons']) == 16 and dense_sample['truncated'] is True
        assert dense_sample['scanned'] <= 4096 and canary not in json.dumps(dense_events)
        print('PASS oversized DOM capped without page-text collection', flush=True)
    finally:
        context.close()


def case(browser, url, kind, controlled):
    name = kind + ('-controlled' if controlled else '-normal')
    out = OUT / name
    out.mkdir(parents=True, exist_ok=True)
    server_log = OUT / 'server.log'
    offset = server_log.stat().st_size
    context = browser.new_context(viewport={'width': 1280, 'height': 900})
    cookies = [{'name': 'epc_device_id', 'value': secrets.token_hex(16), 'url': url},
               {'name': 'qa_accept_case', 'value': name, 'url': url}]
    context.add_cookies(cookies)
    external = []

    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in ('data', 'blob') or parsed.hostname in {'127.0.0.1', 'localhost'}:
            request.continue_()
        else:
            external.append(True)
            request.abort()
    context.route('**/*', route)
    context.add_init_script(script=OBSERVE)
    context.tracing.start(screenshots=True, snapshots=True)
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        page.goto(url, wait_until='domcontentloaded')
        settled(page, 'v=>v.sources===0 && v.decisions===0')
        if kind == 'mixed':
            workbook, pdf = inputs()
            files = [
                {'name': 'synthetic.xlsx', 'mimeType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'buffer': workbook},
                {'name': 'synthetic.pdf', 'mimeType': 'application/pdf', 'buffer': pdf},
            ]
            source_count, decision_count = 2, 1
        else:
            files = {'name': 'synthetic-named.xlsx', 'mimeType': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'buffer': named_input()}
            source_count, decision_count = 1, 2
        page.locator('input[type=file]').set_input_files(files)
        settled(page, f'v=>v.sources==={source_count} && v.originals_valid && v.decisions===0')
        panel = page.get_by_test_id('stExpander').filter(has=page.get_by_text('Inspection measurements', exact=True))
        expect(panel).to_have_count(1)
        if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            panel.locator('summary').click()
        page.evaluate('window.__qaAcceptStart()')
        page.get_by_role('button', name='Review current inspection files', exact=True).click()
        settled(page, 'v=>v.decisions===0')
        if controlled:
            page.get_by_role('button', name='QA start bounded rerun', exact=True).click()
            page.wait_for_function("document.querySelector('[data-qa-accept-hold=active]') && document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')==='running'", timeout=15000)
        page.get_by_role('button', name=f'Accept these {decision_count} readings', exact=True).click()
        result = settled(page, f'v=>v.decisions==={decision_count} && v.originals_valid')
        assert result['valid'] and not external
        events = page.evaluate('window.__qaAcceptEvents || []')
        lines = server_log.read_bytes()[offset:].decode('utf-8').splitlines()
        records = [record for line in lines if 'QA_ACCEPT ' in line
                   if (record := json.loads(line.split('QA_ACCEPT ', 1)[1])).get('case') == name]
        validate_observations(events, records, decision_count, controlled)
        print(f'PASS {name}', flush=True)
    except Exception:
        page.screenshot(path=str(out / 'first-failure.png'), full_page=True)
        (out / 'first-failure.html').write_text(page.content(), encoding='utf-8')
        raise
    finally:
        try:
            page.evaluate('window.__qaAcceptStop?.()')
            (out / 'events.json').write_text(json.dumps(page.evaluate('window.__qaAcceptEvents || []'), indent=2), encoding='utf-8')
        finally:
            context.tracing.stop(path=str(out / 'trace.zip'))
            context.close()


def main():
    global OUT
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    # Never replace a previous failed trace when a local run is repeated.
    OUT = Path(tempfile.mkdtemp(prefix='run-', dir=OUT_ROOT))
    port = free_port()
    url = f'http://127.0.0.1:{port}'
    failures = []
    with tempfile.TemporaryDirectory(prefix='inspection-diagnostic-') as directory:
        base = Path(directory)
        (base / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1', encoding='ascii')
        env = dict(os.environ, EPC_DATA_DIR=str(base), EPC_MONTHLY_DOM_FIXTURE='1',
                   EPC_INSPECTION_REVIEW_FIXTURE='1', EPC_INSPECTION_DIAGNOSTIC='1',
                   ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled')
        with (OUT / 'server.log').open('w', encoding='utf-8') as log:
            process = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/inspection_acceptance_diagnostic.py', '--server.address', '127.0.0.1',
                '--server.port', str(port), '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if process.poll() is not None:
                        raise RuntimeError('Synthetic diagnostic fixture stopped')
                    try:
                        with urlopen(url + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError('Synthetic diagnostic fixture did not start')
                with sync_playwright() as playwright:
                    browser = playwright.webkit.launch(headless=True)
                    try:
                        oversized_dom_negative_control(browser)
                        for kind in ('mixed', 'named'):
                            for controlled in (False, True):
                                try:
                                    case(browser, url, kind, controlled)
                                except Exception:
                                    failures.append(kind + ('-controlled' if controlled else '-normal'))
                                    traceback.print_exc()
                    finally:
                        browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    if failures:
        raise AssertionError('Synthetic diagnostic cases failed: ' + ', '.join(failures))


if __name__ == '__main__':
    main()
