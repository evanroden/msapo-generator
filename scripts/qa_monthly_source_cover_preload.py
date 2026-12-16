"""Run one browser engine against an isolated synthetic Sources-to-Cover flow."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--engine', choices=('chromium', 'webkit'), required=True)
    parser.add_argument('--edit-during', action='store_true')
    args = parser.parse_args()
    engine = args.engine
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    with tempfile.TemporaryDirectory(prefix='monthly-source-cover-') as directory:
        (Path(directory) / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
        env = dict(os.environ, EPC_DATA_DIR=directory, EPC_MONTHLY_DOM_FIXTURE='1',
                   ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled', PYTHONPATH=str(ROOT))
        if args.edit_during:
            env['EPC_SYNTHETIC_SLOW_COVER'] = '1'
        with tempfile.TemporaryFile(mode='w+') as log:
            server = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/monthly_source_cover_preload_app.py',
                '--server.address', '127.0.0.1', '--server.port', str(port),
                '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    if server.poll() is not None:
                        raise RuntimeError('Synthetic preview fixture stopped before starting.')
                    try:
                        with urlopen(url + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise TimeoutError('Synthetic preview fixture did not become ready.')
                with sync_playwright() as playwright:
                    browser = getattr(playwright, engine).launch(headless=True)
                    context = browser.new_context(viewport={'width': 1100, 'height': 700})
                    external, errors = [], []
                    def route(request):
                        target = urlparse(request.request.url)
                        if target.scheme in {'data', 'blob'} or (target.hostname == '127.0.0.1' and target.port == port):
                            request.continue_()
                        else:
                            external.append(target.hostname)
                            request.abort()
                    context.route('**/*', route)
                    page = context.new_page()
                    page.on('pageerror', lambda error: errors.append(str(error)))
                    try:
                        page.goto(url, wait_until='domcontentloaded', timeout=60000)
                        if args.edit_during:
                            page.wait_for_function('''() => {
                                const node=document.querySelector('#source-cover-diagnostics');
                                if (!node) return false;
                                const state=JSON.parse(node.dataset.state);
                                return state.page==='sources' && state.running;
                            }''', timeout=60000)
                            old_ticket = ''
                        else:
                            page.wait_for_function('''() => {
                                const node=document.querySelector('#source-cover-diagnostics');
                                if (!node) return false;
                                const state=JSON.parse(node.dataset.state);
                                return state.page==='sources' && state.ticket && state.warm;
                            }''', timeout=120000)
                            old = page.locator('#source-cover-diagnostics').get_attribute('data-state')
                            old_ticket = json.loads(old)['ticket']
                        page.get_by_label('Prepared by').fill('Synthetic revised reviewer')
                        page.get_by_label('Prepared by').press('Tab')
                        page.wait_for_function('''old => {
                            const node=document.querySelector('#source-cover-diagnostics');
                            if (!node) return false;
                            const state=JSON.parse(node.dataset.state);
                            return state.page==='sources' && state.ticket && state.ticket!==old && state.warm &&
                                state.generation>=2 && state.result_generation===state.generation;
                        }''', arg=old_ticket, timeout=120000)
                        new = json.loads(page.locator('#source-cover-diagnostics').get_attribute('data-state'))['ticket']
                        started = time.perf_counter()
                        page.get_by_role('button', name='Open cover').click()
                        page.wait_for_function('''ticket => {
                            const node=document.querySelector('#source-cover-diagnostics');
                            if (!node) return false;
                            const state=JSON.parse(node.dataset.state);
                            return state.page==='cover' && state.ticket===ticket && state.cached;
                        }''', arg=new, timeout=60000)
                        page.locator('.report-preview figure img').first.wait_for(state='visible', timeout=60000)
                        assert page.get_by_label('Prepared by').input_value() == 'Synthetic revised reviewer'
                        assert not external and not errors, (external, errors)
                        print(json.dumps({'engine': engine, 'synthetic_only': True,
                            'first_page_warm_before_click': True, 'changed_preparer_rebuilt': True,
                            'edit_during_conversion': args.edit_during,
                            'cover_ready_seconds': round(time.perf_counter() - started, 3)}))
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
                    server.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


if __name__ == '__main__':
    main()
