"""A lazy Training date cannot move an unrelated native press on arrival."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'test-artifacts' / 'training-date-first-paint'
URL = 'http://127.0.0.1:8555'


def exercise(engine, name, width, scale):
    browser = engine.launch(headless=True)
    context = browser.new_context(viewport={'width': width, 'height': 900})
    errors, external, observations = [], [], []
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.hostname != '127.0.0.1' or parsed.port != 8555:
            external.append(parsed.hostname)
            request.abort()
        elif re.search(r'/DateInput\.[^/]+\.js$', parsed.path):
            response = request.fetch()
            assert response.status == 200
            raw = response.body()
            gate = ('window.__dateModuleHash=' + json.dumps(sha256(raw).hexdigest()) + ';'
                    'window.__dateModuleWaiting=true;'
                    'await new Promise(resolve=>{window.__releaseDateModule=resolve;});\n')
            request.fulfill(response=response, body=gate.encode() + raw)
        else:
            request.continue_()
    context.route('**/*', route)
    page = context.new_page()
    page.on('pageerror', lambda error: errors.append(str(error)))
    try:
        for load in ('cold', 'reload'):
            if load == 'cold':
                page.goto(URL, wait_until='domcontentloaded')
            else:
                page.reload(wait_until='domcontentloaded')
            page.add_style_tag(content='html {font-size:' + str(16 * scale) + 'px !important;}')
            button = page.get_by_role('button', name='Record synthetic action', exact=True)
            expect(button).to_be_visible(timeout=30000)
            page.wait_for_function('window.__dateModuleWaiting === true')
            expect(page.locator('.st-key-synthetic_training_date > [data-testid="stSkeleton"]')).to_have_count(1)
            page.wait_for_function('document.querySelector("[data-testid=stApp]")?.dataset.testScriptState === "notRunning"')
            button.evaluate('node => document.querySelector("[data-testid=stMain]").scrollTop += node.getBoundingClientRect().top-400')
            page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            page.evaluate('''() => {window.__datePress=[];
              for(const type of ['pointerdown','pointerup','click'])document.addEventListener(type,event=>
                window.__datePress.push({type,trusted:event.isTrusted,
                  owned:!!event.target.closest('.st-key-date_loading_action')}),{capture:true,passive:true});}''')
            before = page.evaluate('''() => {const rect=s=>document.querySelector(s).getBoundingClientRect().toJSON();
              return {button:rect('.st-key-date_loading_action button'),date:rect('.st-key-synthetic_training_date'),
                scroll:document.querySelector('[data-testid="stMain"]').scrollTop};}''')
            page.mouse.move(before['button']['x'] + before['button']['width']/2,
                            before['button']['y'] + before['button']['height']/2)
            page.mouse.down()
            digest = page.evaluate('() => {window.__releaseDateModule();return window.__dateModuleHash}')
            expect(page.locator('.st-key-synthetic_training_date [data-testid="stDateInput"]')).to_have_count(1)
            page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            after = page.evaluate('''() => {const rect=s=>document.querySelector(s).getBoundingClientRect().toJSON();
              return {button:rect('.st-key-date_loading_action button'),date:rect('.st-key-synthetic_training_date'),
                scroll:document.querySelector('[data-testid="stMain"]').scrollTop};}''')
            page.mouse.up()
            events = page.evaluate('window.__datePress')
            observation = {'engine':name,'width':width,'scale':scale,'load':load,'before':before,
                           'after':after,'events':events,'module_sha256':digest}
            observations.append(observation)
            assert abs(after['button']['y'] - before['button']['y']) <= 3, observation
            assert abs(after['date']['height'] - before['date']['height']) <= 3, observation
            assert abs(after['scroll'] - before['scroll']) <= 3, observation
            assert [item['type'] for item in events] == ['pointerdown', 'pointerup', 'click'], observation
            assert all(item['trusted'] and item['owned'] for item in events), observation
            expect(page.get_by_text('Native actions: 1', exact=True)).to_be_visible()
            expect(page.locator('.st-key-synthetic_training_date [data-testid="stDateInputField"]')).to_have_count(1)
        assert not errors and not external
    finally:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / f'{name}-{width}-{scale}.json').write_text(json.dumps(
            {'observations': observations, 'errors': errors, 'external': external}, indent=2))
        context.close()
        browser.close()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    failures = []
    with tempfile.TemporaryDirectory(prefix='training-date-loading-') as temp:
        env = dict(os.environ, EPC_DATA_DIR=temp, ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled')
        with (OUT / 'streamlit.log').open('w') as log:
            process = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/training_date_mount_app.py', '--server.address', '127.0.0.1',
                '--server.port', '8555', '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError('Synthetic server stopped')
                    try:
                        with urlopen(URL + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError('Synthetic server did not become ready')
                with sync_playwright() as playwright:
                    for engine, name in ((playwright.chromium, 'chromium'), (playwright.webkit, 'webkit')):
                        for width, scale in ((1365, 1), (545, 1), (390, 2)):
                            try:
                                exercise(engine, name, width, scale)
                            except Exception as error:
                                failures.append(f'{name}/{width}/{scale}: {error}')
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    if failures:
        raise AssertionError('\n'.join(failures))
    print('Training date placeholder and native press passed in both engines.')


if __name__ == '__main__':
    main()
