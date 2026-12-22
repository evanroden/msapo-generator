"""Exercise bounded preview diagnostics against synthetic browser DOMs only."""
from __future__ import annotations

import argparse
import json

from playwright.sync_api import sync_playwright

from scripts.qa_preview_wait_diagnostics import capture_preview_wait


def exercise(browser_type):
    browser = browser_type.launch(headless=True)
    try:
        page = browser.new_page(viewport={"width": 1000, "height": 800})
        page.set_content('''<div data-testid="stApp"><div class="st-key-epc_workspace_x">
          <span data-epc-monthly-surface="activity"></span>
          <div class="st-key-epc_pair_monthly_activity"><div id="host"></div></div></div></div>''')
        page.evaluate('''() => {
          const pair=document.querySelector('.st-key-epc_pair_monthly_activity');
          const app=document.querySelector('[data-testid="stApp"]');
          const workspace=pair.closest('[class*="st-key-epc_workspace_"]');
          workspace.dataset.epcFullRender='PRIVATE-NEW';
          app.setAttribute('data-test-script-state','notRunning');
          const shadow=document.querySelector('#host').attachShadow({mode:'open'});
          shadow.innerHTML='<div class="report-preview" style="height:200px;width:300px"><span class="report-preview-status">Updating preview PRIVATE</span><img><img></div>';
          const panel=shadow.querySelector('.report-preview');
          panel._previewState={layout:JSON.stringify(['PRIVATE-NEW','PRIVATE-TICKET',[[1,2]],true,false]),pollSequence:4,requestAttempts:2};
          panel._previewCleanup=()=>{};
          window.__enfraPreviewNativeEditGates=new WeakMap([[app,{pending:true,blockAll:false,scopePair:pair,before:'PRIVATE-OLD'}]]);
        }''')

        def capture():
            result = capture_preview_wait(page, 'PRIVATE-OLD')
            assert 'PRIVATE' not in json.dumps(result)
            return result

        result = capture()
        assert result['activity_owns_surface'] and result['layout_valid'] and result['generation_changed']
        assert result['images'] == 2 and not result['images_truncated'] and result['status'] == 'updating'
        page.evaluate('''() => {
          const panel=document.querySelector('#host').shadowRoot.querySelector('.report-preview');
          for(let i=0;i<1100;i++) panel.appendChild(document.createElement('img'));
          panel._previewState.layout=JSON.stringify(['PRIVATE-NEW','PRIVATE-TICKET',Array.from({length:1100},()=>[1,2]),true,false]);
        }''')
        result = capture()
        assert result['images'] == result['page_count'] == 1024
        assert result['images_truncated'] and result['page_count_truncated'] and not result['scan_truncated']
        page.evaluate('''() => {
          const workspace=document.querySelector('[class*="st-key-epc_workspace_"]');
          for(let i=0;i<4100;i++){const node=document.createElement('i'); node.className='filler'; workspace.appendChild(node);}
        }''')
        result = capture()
        assert result['active_marker_count'] == 1 and result['marker_count_truncated']
        assert not result['activity_owns_surface']
        page.evaluate('''() => {
          const workspace=document.querySelector('[class*="st-key-epc_workspace_"]');
          workspace.querySelectorAll('.filler').forEach(node=>node.remove());
          for(let i=0;i<4;i++){const node=document.createElement('span'); node.dataset.epcMonthlySurface='activity'; workspace.appendChild(node);}
        }''')
        result = capture()
        assert result['active_marker_count'] == 3 and result['marker_count_truncated']
        assert not result['activity_owns_surface']
        page.evaluate('''() => {
          const pair=document.querySelector('.st-key-epc_pair_monthly_activity');
          for(let i=0;i<4100;i++) pair.insertBefore(document.createElement('i'),pair.firstChild);
        }''')
        result = capture()
        assert result['scan_truncated'] and not result['layout_valid'] and result['ready'] is None
    finally:
        browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=('chromium', 'webkit'), action='append')
    args = parser.parse_args()
    with sync_playwright() as playwright:
        for name in args.browser or ('chromium', 'webkit'):
            exercise(getattr(playwright, name))
            print(f'{name}: synthetic bounded preview diagnostics passed', flush=True)


if __name__ == '__main__':
    main()
