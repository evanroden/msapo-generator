"""Exercise the synthetic Cover pointer after delayed virtual-list positioning."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.qa_cover_recovery_service import select_visible_cover

HTML = '''<!doctype html><html><body>
<div data-testid="stMain" style="height:800px;overflow:auto">
  <div class="st-key-monthly_page_navigation_top">
    <button aria-haspopup="listbox">Report page</button>
    <input role="combobox" aria-label="Report page" value="Review and download">
  </div>
  <output id="selected"></output>
</div>
<div id="menu" role="listbox" style="display:none;position:absolute;top:100px;left:10px;width:300px;height:300px;overflow:auto;background:white"></div>
<script>
const list=document.querySelector('#menu');
const labels=['Sources','1 of 13 · Cover',...Array.from({length:12},(_,i)=>`${i+2} of 13 · Synthetic section ${i+2}`),'Review and download'];
for(const text of labels){const row=document.createElement('div');row.setAttribute('role','option');row.textContent=text;row.style.height='40px';row.onclick=()=>{document.querySelector('#selected').textContent=text;};list.append(row);}
document.querySelector('button').onclick=()=>{list.style.display='block';setTimeout(()=>{list.scrollTop=list.scrollHeight;},75);};
</script></body></html>'''


def main():
    from playwright.sync_api import TimeoutError as BrowserTimeout, sync_playwright
    parser = argparse.ArgumentParser()
    parser.add_argument('--browser', choices=('chromium', 'webkit', 'both'), default='chromium')
    args = parser.parse_args()
    engines = ('chromium', 'webkit') if args.browser == 'both' else (args.browser,)
    with sync_playwright() as playwright:
        for name in engines:
            browser = getattr(playwright, name).launch()
            page = browser.new_page(viewport={'width': 1024, 'height': 800})
            page.set_content(HTML)
            hits = select_visible_cover(page)
            assert page.locator('#selected').inner_text() == '1 of 13 · Cover'
            assert hits == [['pointerdown', True, '1 of 13 · Cover'], ['click', True, '1 of 13 · Cover']]
            page.set_content(HTML.replace('1 of 13 · Cover', '1 of 13 · Other'))
            try:
                select_visible_cover(page)
            except BrowserTimeout:
                assert page.locator('#selected').inner_text() == ''
            else:
                raise AssertionError('A missing Cover option must not select another page')
            print('PASS', name, 'selected Cover after delayed list positioning', flush=True)
            browser.close()


if __name__ == '__main__':
    main()
