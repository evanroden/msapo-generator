"""Run Chromium and WebKit against the isolated off-screen preview fixture."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
import urllib.request

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
PORT = 8536
URL = f'http://127.0.0.1:{PORT}'


def main():
    results = []
    target = 'activity' if os.environ.get('MSAPO_PREVIEW_MULTIPAGE') == 'active' else 'water'
    query = 'active' if target == 'activity' else '1'
    with tempfile.TemporaryDirectory(prefix='monthly-offscreen-preview-') as directory:
        (Path(directory) / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
        env = dict(os.environ, EPC_DATA_DIR=directory, EPC_MONTHLY_DOM_FIXTURE='1',
                   ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled', PYTHONPATH=str(ROOT))
        with tempfile.TemporaryFile(mode='w+') as log:
            server = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/monthly_offscreen_preview_app.py', '--server.address', '127.0.0.1',
                '--server.port', str(PORT), '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if server.poll() is not None:
                        raise RuntimeError('Synthetic preview fixture stopped before starting.')
                    try:
                        with urllib.request.urlopen(URL + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise TimeoutError('Synthetic preview fixture did not become ready.')
                with sync_playwright() as playwright:
                    for name in os.environ.get('MSAPO_PREVIEW_ENGINES', 'chromium,webkit').split(','):
                        browser = getattr(playwright, name).launch(headless=True)
                        context = browser.new_context(viewport={'width': 1100, 'height': 700})
                        external = []
                        def route(request):
                            target = urlparse(request.request.url)
                            if target.scheme in {'data', 'blob'} or (target.hostname == '127.0.0.1' and target.port == PORT):
                                request.continue_()
                            else:
                                external.append(target.hostname)
                                request.abort()
                        context.route('**/*', route)
                        page = context.new_page()
                        try:
                            page.goto(URL + '?multipage=' + query, wait_until='domcontentloaded', timeout=60000)
                            page.get_by_role('button', name='Next test section').wait_for(timeout=60000)
                            pane = page.locator('.report-preview').first
                            pane.wait_for(state='attached', timeout=60000)
                            bounds = pane.bounding_box()
                            assert bounds and bounds['y'] > 700, 'Preview must start below the viewport.'
                            started = time.perf_counter()
                            timeline = []
                            deadline = started + 120
                            while time.perf_counter() < deadline:
                                raw = page.evaluate("() => document.querySelector('#offscreen-diagnostics')?.dataset.state || ''")
                                if raw:
                                    state = json.loads(raw)
                                    marker = [state['ready'], state['warmPages'], state['queue'],
                                              state['preparing'], state['running'], state['raster']]
                                    if not timeline or marker != timeline[-1]['state']:
                                        timeline.append({'seconds': round(time.perf_counter() - started, 3),
                                                         'state': marker})
                                    if (state['active'] == 'activity' and 'activity' in state['ready']
                                            and 'water' in state['ready'] and 'activity' in state['warm']
                                            and not state['visible'].get('activity')
                                            and state['pageCounts'].get(target, 0) >= 3
                                            and len(state['warmPages'][target]) == state['pageCounts'][target]):
                                        break
                                page.wait_for_timeout(500)
                            else:
                                raise TimeoutError('Synthetic preparation did not finish: ' + json.dumps(timeline))
                            seconds = time.perf_counter() - started
                            prepared = page.locator('#offscreen-diagnostics').get_attribute('data-state')
                            page_count = json.loads(prepared)['pageCounts'][target]
                            page.get_by_role('button', name='Next test section').click()
                            page.wait_for_function('''() => {
                                const element=document.querySelector('#offscreen-diagnostics');
                                if (!element) return false;
                                const state=JSON.parse(element.dataset.state);
                                return state.active==='water' && state.ready.includes('water');
                            }''', timeout=60000)
                            assert not external
                            results.append({'engine': name, 'current_and_next_ready_seconds': round(seconds, 3),
                                            'next_preview_reused': True,
                                            'multipage_section': target,
                                            'pages_prepared': page_count,
                                            'timeline': timeline})
                        finally:
                            context.close()
                            browser.close()
            except Exception:
                log.flush()
                log.seek(0)
                print(log.read()[-6000:], file=sys.stderr)
                raise
            finally:
                server.terminate()
                try:
                    server.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
    print(json.dumps({'fixture': 'isolated synthetic', 'physical_device': False, 'results': results}, indent=2))


if __name__ == '__main__':
    main()
