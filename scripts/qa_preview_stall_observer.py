"""Check synthetic preview failure diagnostics in real browser engines."""
import json
from pathlib import Path
import sys

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.workspace_browser_observations import CLIENT_PREVIEW_STALL_SNAPSHOT, CLIENT_SNAPSHOT


def main():
    with sync_playwright() as playwright:
        for name in ('chromium', 'webkit'):
            browser = getattr(playwright, name).launch(headless=True)
            try:
                page = browser.new_page()
                page.set_content('''<div data-testid="stApp" data-test-script-state="notRunning">
                    <div class="epc-workspace" data-epc-full-render="r1">
                    <div class="st-key-epc_pair_monthly_activity"><div id="host"></div></div></div></div>''')
                assert page.evaluate(CLIENT_PREVIEW_STALL_SNAPSHOT)['mounted'] is False
                page.evaluate('''() => {
                    const host=document.querySelector('#host');
                    const panel=document.createElement('div'); panel.className='report-preview';
                    panel._previewState={layout:JSON.stringify(['PRIVATE', 'PRIVATE', [[1,2],[3,4]],false,true]),
                        pollSequence:4,requestFailed:false};
                    panel.innerHTML='<img>'; host.attachShadow({mode:'open'}).append(panel);
                    window.__enfraPreviewNativeEditGates=new WeakMap();
                    window.__enfraPreviewNativeEditGates.set(document.querySelector('[data-testid="stApp"]'),
                        {pending:true,blockAll:false,before:'r1'});
                }''')
                observed = page.evaluate(CLIENT_PREVIEW_STALL_SNAPSHOT)
                assert observed == {'mounted': True, 'ready': False, 'stale': True,
                    'page_count': 2, 'image_count': 1, 'poll_sequence': 4,
                    'request_failed': False, 'edit_gate_pending': True, 'edit_gate_blocks_all': False,
                    'gate_waiting_for_new_render': True, 'script_state': 'notRunning'}
                assert 'PRIVATE' not in json.dumps(observed)
                assert page.evaluate(CLIENT_SNAPSHOT)['server'] is None
                print(name + ': preview diagnostic state passed', flush=True)
            finally:
                browser.close()


if __name__ == '__main__':
    main()
