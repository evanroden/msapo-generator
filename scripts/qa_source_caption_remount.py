"""Real native caption remount oracle, local synthetic data and zero paid calls.

The production field registry and draft mirror are essential: AppTest and a
section owner without them do not reproduce the browser-only blank display.
"""
from __future__ import annotations
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'test-artifacts/shared-fixture-testing/source-caption-remount'
URL = 'http://127.0.0.1:8568'


def idle(page):
    page.wait_for_function("() => document.querySelector('[data-testid=stApp]')"
        "?.getAttribute('data-test-script-state')==='notRunning'", timeout=45000)


def exercise(engine, name):
    launch = {'headless': True}
    if name == 'chromium' and os.environ.get('CAPTION_QA_CHROME_BIN'):
        launch['executable_path'] = os.environ['CAPTION_QA_CHROME_BIN']
        launch['args'] = ['--no-sandbox']
    browser = engine.launch(**launch)
    context = browser.new_context(viewport={'width': 1200, 'height': 1000})
    context.tracing.start(screenshots=True, snapshots=True, sources=True)
    page = context.new_page()
    receipts = []
    try:
        page.goto(URL)
        selector = page.get_by_role('combobox', name='File to review', exact=True)
        selector.wait_for(timeout=45000)
        # Same-source remount, an ordinary edit, and intentional clear must all
        # preserve native/backend ownership without changing the other source.
        visits = [(0, 'CAPTION 2 PAGES ITEM 1', None),
                  (1, 'CAPTION 1 PAGES ITEM 1', None),
                  (0, 'CAPTION 2 PAGES ITEM 1', 'DELIVERED CAPTION EDIT'),
                  (1, 'CAPTION 1 PAGES ITEM 1', None),
                  (0, 'DELIVERED CAPTION EDIT', ''),
                  (1, 'CAPTION 1 PAGES ITEM 1', None), (0, '', None)]
        for number, (index, expected, edit) in enumerate(visits):
            idle(page)
            selector.scroll_into_view_if_needed()
            selector.focus()
            # Focus may preserve an open list from browser keyboard state.
            # Establish closed state before the one navigation action.
            selector.press('Escape')
            selector.press('ArrowDown')
            expect(page.get_by_role('option')).to_have_count(2)
            options = page.get_by_role('option').all_text_contents()
            # Choose with native keyboard, so a tall source thumbnail cannot
            # leave a portalled pointer target outside the viewport.
            page.get_by_role('combobox', name='File to review', exact=True).press('Home')
            if index:
                page.get_by_role('combobox', name='File to review', exact=True).press('ArrowDown')
            page.get_by_role('combobox', name='File to review', exact=True).press('Enter')
            count = 2 if index == 0 else 1
            page.get_by_text(re.compile(r'^Whole PDF: 0 new pages · [0-9]+ report page slots available · '
                + str(count) + r' already included$')).wait_for(timeout=45000)
            idle(page)
            open_review = page.get_by_role('button', name='Report pages', exact=True)
            if open_review.count():
                open_review.click()
            caption = page.get_by_role('textbox', name='Page caption', exact=True)
            expect(caption).to_have_value(expected, timeout=15000)
            if edit is not None:
                caption.fill(edit)
                caption.press('Tab')
                # Wait for the exact server-side model value, not only the
                # textarea which changes locally before the server commits.
                page.wait_for_function("expected => [...document.querySelectorAll('[data-testid=stText]')]"
                    ".some(n=>n.innerText.startsWith('SYNTHETIC_MODEL ') && "
                    "JSON.parse(n.innerText.slice(16)).block_captions[0]===expected)", arg=edit,
                    timeout=45000)
                idle(page)
            model=json.loads(page.get_by_text('SYNTHETIC_MODEL ',exact=False).inner_text()[16:])
            assert model['block_captions'][2]=='CAPTION 1 PAGES ITEM 1'
            if index == 0:
                assert model['block_captions'][0] == (edit if edit is not None else expected)
            receipts.append({'model': model, 'visit': number, 'source_index': index,
                             'native_caption': caption.input_value(), 'edit': edit})
            caption.scroll_into_view_if_needed()
            page.screenshot(path=str(OUT / f'{name}-visit-{number}.png'))
        # A focused edit plus the actual Include action must capture that
        # exact caption, including an intentional clear, in one native action.
        for number, value in enumerate(('SAME PACKET CAPTION', '')):
            caption = page.get_by_role('textbox', name='Page caption', exact=True)
            caption.fill(value)
            page.get_by_role('button', name='Include page', exact=True).click()
            page.wait_for_function("expected => [...document.querySelectorAll('[data-testid=stText]')]"
                ".some(n=>n.innerText.startsWith('SYNTHETIC_MODEL ') && "
                "JSON.parse(n.innerText.slice(16)).block_captions[0]===expected)", arg=value,
                timeout=45000)
            idle(page)
            model = json.loads(page.get_by_text('SYNTHETIC_MODEL ', exact=False).inner_text()[16:])
            assert model['source_captions'][0][0] == [1, value]
            assert model['block_captions'][2] == 'CAPTION 1 PAGES ITEM 1'
            receipts.append({'same_packet_include': value, 'model': model})
            page.screenshot(path=str(OUT / f'{name}-same-packet-{number}.png'))
        return receipts
    except Exception:
        page.screenshot(path=str(OUT / f'{name}-failure.png'))
        raise
    finally:
        context.tracing.stop(path=str(OUT / f'{name}-trace.zip'))
        context.close()
        browser.close()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = {}
    failures = []
    with tempfile.TemporaryDirectory(prefix='source-caption-remount-synthetic-') as temp:
        root = Path(temp)
        (root / '.synthetic-only').write_text('caption-remount-v1')
        env = dict(os.environ, EPC_DATA_DIR=temp, ANTHROPIC_API_KEY='', OPENAI_API_KEY='',
                   SMARTSHEET_API_MODE='disabled')
        with (OUT / 'server.log').open('w') as log:
            server = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                str(ROOT / 'scripts/source_caption_remount_fixture.py'),
                '--server.address=127.0.0.1', '--server.port=8568', '--server.headless=true',
                '--browser.gatherUsageStats=false'], cwd=ROOT, env=env,
                stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if server.poll() is not None:
                        raise RuntimeError('Synthetic caption fixture stopped at startup')
                    try:
                        with urllib.request.urlopen(URL + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError('Synthetic caption fixture failed health check')
                with sync_playwright() as playwright:
                    for engine, name in ((playwright.chromium, 'chromium'), (playwright.webkit, 'webkit')):
                        try:
                            results[name] = {'status': 'passed', 'receipts': exercise(engine, name)}
                        except Exception as error:
                            failures.append(name + ': ' + type(error).__name__ + ': ' + str(error)[:800])
                            results[name] = {'status': 'failed', 'error': failures[-1]}
            finally:
                server.terminate()
                try:
                    server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
                (OUT / 'results.json').write_text(json.dumps({'engines': results, 'failures': failures}, indent=2))
    if failures:
        raise AssertionError('Source caption remount failures: ' + '; '.join(failures))


if __name__ == '__main__':
    main()
