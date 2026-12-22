"""Exercise the redacted stale-binding observer in a disposable synthetic app."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.qa_inspection_review_browser import distinct_input, free_port, settled
from scripts.inspection_stale_diagnostic import record, validate_browser_events

# No page text, selectors, data, hashes or source identifiers are retained.
OBSERVE = r'''(() => {
 const events=[]; let armed=false, overflow=false;
 for (const type of ['pointerdown','pointerup','click']) for (const capture of [true,false]) {
  document.addEventListener(type,e=>{
   if(!armed||overflow) return;
   if(events.length>=63){events.push({type:'overflow'});overflow=true;return;}
   const b=e.target?.closest?.('button'), t=b?.textContent?.trim();
   const kind=t==='Review current inspection files'?'review':t==='Review as separate readings'?'separate':'other';
   events.push({type,phase:capture?'capture':'bubble',kind,trusted:e.isTrusted,
    disabled:!!b?.disabled,stale:!!b?.closest('[data-stale=true],[inert]'),
    run:['running','notRunning'].includes(document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')) ? document.querySelector('[data-testid=stApp]').getAttribute('data-test-script-state') : 'other'});
  },capture);
 }
 window.__qaStaleEvents=events; window.__qaStaleStart=()=>{armed=true};
})();'''


def validate(records, events, case):
    for item in records:
        record(item['event'], **{key: value for key, value in item.items() if key != 'event'})
    assert records and len({item['session'] for item in records}) == 1
    assert not any(item['event'] == 'observation_limit' for item in records)
    assert not any(item['type'] == 'overflow' for item in events)
    assert [item['seq'] for item in records] == list(range(1, len(records) + 1))
    if case == 'stale-normal':
        for kind in ('review', 'separate'):
            click = [e for e in events if e['kind'] == kind and e['phase'] == 'capture'
                     and e['type'] == 'click' and e['trusted']]
            assert len(click) == 1
        assert any(x['event'] == 'begin_exit' and x.get('ok') is True for x in records)
        assert any(x['event'] == 'separate_enter' and x.get('confirmed') is True for x in records)
        assert any(x['event'] == 'separate_exit' and x.get('ok') is True and x.get('decisions') == 1 for x in records)
        assert any(x['event'] == 'save_exit' and x.get('ok') is True and x.get('decisions') == 1
                   and x.get('saved_revision') == x.get('revision') for x in records)
        checks = [x for x in records if x['event'] == 'validate_exit']
        assert checks and all(x.get('comparison_available') is True for x in checks)
        assert all(x.get('scope_equal') is True and x.get('source_triples_equal') is True
                   and x.get('proposal_fingerprint_equal') is True for x in checks)
    elif case in {'guard-scope', 'guard-sources'}:
        kind = 'ui_probe_scope' if case == 'guard-scope' else 'ui_probe_sources'
        start = next(i for i, item in enumerate(records) if item['event'] == kind)
        warnings = [item for item in records[start:] if item['event'] == 'render_guard_warning']
        assert len(warnings) == 1 and warnings[0]['guard_available'] is True
        assert warnings[0]['scope_equal'] is (case != 'guard-scope')
        assert warnings[0]['source_triples_equal'] is (case != 'guard-sources')
        assert 'proposal_fingerprint_equal' not in warnings[0]
        assert warnings[0]['revision'] == records[start]['saved_revision']
        done = next(item for item in records[start:] if item['event'] == 'ui_probe_done')
        assert done['ok'] is True and done['saved_revision'] == records[start]['saved_revision']
    else:
        kind = {'stale-scope':'probe_scope', 'stale-sources':'probe_sources',
                'stale-fingerprint':'probe_fingerprint'}[case]
        flags = {'stale-scope':'scope_equal', 'stale-sources':'source_triples_equal',
                 'stale-fingerprint':'proposal_fingerprint_equal'}
        start = next(i for i, item in enumerate(records) if item['event'] == kind)
        checks = [item for item in records[start:] if item['event'] == 'validate_exit']
        assert len(checks) == 1 and checks[0]['ok'] is False and checks[0]['comparison_available'] is True
        assert checks[0][flags[case]] is False
        assert all(checks[0][flag] is True for flag in flags.values() if flag != flags[case])
        done = next(item for item in records[start:] if item['event'] == 'probe_done')
        assert done['ok'] is True and done['saved_revision'] == records[start]['saved_revision']



def main(engine, case):
    output_root = ROOT / 'test-artifacts' / 'inspection-stale-diagnostic'
    output_root.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix='run-', dir=output_root))
    print('Synthetic redacted evidence:', out, flush=True)
    port = free_port()
    url = f'http://127.0.0.1:{port}'
    with tempfile.TemporaryDirectory(prefix='inspection-diagnostic-') as directory:
        base = Path(directory)
        (base / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1', encoding='ascii')
        env = dict(os.environ, EPC_DATA_DIR=str(base), EPC_MONTHLY_DOM_FIXTURE='1',
                   EPC_INSPECTION_REVIEW_FIXTURE='1', EPC_INSPECTION_DIAGNOSTIC='1',
                   EPC_INSPECTION_STALE_DIAGNOSTIC='1', ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled')
        log_path = base / 'server.log'
        events = []
        with log_path.open('w', encoding='utf-8') as log:
            process = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/inspection_stale_diagnostic.py', '--server.address', '127.0.0.1',
                '--server.port', str(port), '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if process.poll() is not None:
                        raise RuntimeError('Synthetic fixture stopped')
                    try:
                        with urlopen(url + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError('Synthetic fixture did not start')
                with sync_playwright() as p:
                    browser = getattr(p, engine).launch(headless=True)
                    context = browser.new_context(viewport={'width':390,'height':720})
                    try:
                        context.add_cookies([{'name':'epc_device_id','value':secrets.token_hex(16),'url':url},
                                             {'name':'qa_stale_case','value':case,'url':url}])
                        external = []
                        def route(request):
                            target = urlparse(request.request.url)
                            if target.scheme in ('data', 'blob') or target.hostname in {'127.0.0.1', 'localhost'}:
                                request.continue_()
                            else:
                                external.append(True)
                                request.abort()
                        context.route('**/*', route)
                        context.add_init_script(script=OBSERVE)
                        page = context.new_page()
                        page.set_default_timeout(30000)
                        try:
                            page.goto(url, wait_until='domcontentloaded')
                            settled(page, 'v=>v.sources===0 && v.decisions===0')
                            page.locator('input[type=file]').set_input_files({'name':'synthetic-distinct.xlsx',
                                'mimeType':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'buffer':distinct_input()})
                            settled(page, 'v=>v.sources===1 && v.originals_valid && v.decisions===0')
                            panel = page.get_by_test_id('stExpander').filter(has=page.get_by_text('Inspection measurements', exact=True))
                            if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
                                panel.locator('summary').click()
                            page.evaluate('window.__qaStaleStart()')
                            review_button = page.get_by_role('button', name='Review current inspection files', exact=True)
                            if case == 'stale-normal':
                                review_button.click()
                            else:
                                # The controls test binding classification, not
                                # pointer geometry; the normal journey remains a
                                # real pointer click and retains any first failure.
                                review_button.focus()
                                page.keyboard.press('Enter')
                            settled(page, 'v=>v.decisions===0')
                            page.get_by_role('button', name='Review as separate readings', exact=True).wait_for()
                            if case == 'stale-normal':
                                page.get_by_role('button', name='Review as separate readings', exact=True).click()
                                settled(page, 'v=>v.decisions===1 && v.originals_valid && v.valid')
                            elif case in {'guard-scope', 'guard-sources'}:
                                page.get_by_role('button', name='QA probe UI guard', exact=True).click()
                                page.wait_for_selector('[data-qa-ui-guard="warning-unchanged"]', state='attached', timeout=30000)
                            else:
                                page.get_by_role('button', name='QA probe copied binding', exact=True).click()
                                page.wait_for_selector('[data-qa-stale-probe="blocked-unchanged"]', state='attached', timeout=30000)
                            assert not external
                        finally:
                            events = page.evaluate('window.__qaStaleEvents || []')
                    finally:
                        context.close()
                        browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                raw = log_path.read_text(encoding='utf-8')
                records = [json.loads(line.split('QA_STALE ',1)[1]) for line in raw.splitlines() if 'QA_STALE ' in line]
                # Revalidate every record before it is retained, even on failure.
                for item in records:
                    record(item['event'], **{key:value for key,value in item.items() if key != 'event'})
                validate_browser_events(events)
                (out/'server-events.json').write_text(json.dumps(records,indent=2),encoding='utf-8')
                (out/'browser-events.json').write_text(json.dumps(events,indent=2),encoding='utf-8')
        validate(records, events, case)
        print('PASS synthetic binding observations', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=['chromium','webkit'], required=True)
    parser.add_argument('--case', choices=['stale-normal','stale-scope','stale-sources','stale-fingerprint','guard-scope','guard-sources'], default='stale-normal')
    args = parser.parse_args()
    main(args.browser, args.case)
