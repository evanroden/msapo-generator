"""Exercise final-PDF links in a disposable synthetic local browser session."""
from pathlib import Path
import os
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]


def main():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    url = f'http://127.0.0.1:{port}'
    with tempfile.TemporaryDirectory(prefix='synthetic-final-links-') as temp:
        (Path(temp) / 'synthetic-finished-pdf-only.marker').write_text('synthetic only')
        env = dict(os.environ, EPC_FINISHED_PDF_VIEWER_QA='1', EPC_FINISHED_LINK_QA='1',
                   EPC_VIEWER_QA_ROOT=temp, PYTHONDONTWRITEBYTECODE='1',
                   SMARTSHEET_API_MODE='disabled', ANTHROPIC_API_KEY='')
        with (Path(temp) / 'server.log').open('w') as log:
            process = subprocess.Popen(
                [sys.executable, '-m', 'streamlit', 'run',
                 'tests/fixtures/workspaces/finished_pdf_viewer_app.py',
                 '--server.address', '127.0.0.1', '--server.port', str(port),
                 '--server.headless', 'true', '--browser.gatherUsageStats', 'false'],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 35
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError('Synthetic viewer exited during startup')
                    try:
                        with urlopen(url + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.15)
                else:
                    raise RuntimeError('Synthetic viewer did not become healthy')
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch(headless=True)
                    try:
                        for width in (1300, 390):
                            page = browser.new_page(viewport={'width': width, 'height': 850})
                            errors = []
                            page.on('pageerror', lambda error: errors.append(str(error)))
                            page.goto(url, wait_until='domcontentloaded')
                            page.get_by_role('button', name='Create PDF A', exact=True).click()
                            expect(page.locator('.report-preview-status')).to_contain_text('Preview · 3 pages', timeout=90000)
                            if width < 600:
                                # The second visible page arrives on a later
                                # fragment render; the existing link must keep
                                # working after its original callback is retired.
                                expect(page.locator('figure[data-index="1"] img')).to_be_attached(timeout=30000)
                            assert page.locator('.report-preview').evaluate(
                                'panel => panel._previewState.pageCache.pages.size') == 0
                            page.get_by_role('button', name='Go to page 3').click(timeout=30000)
                            try:
                                expect(page.locator('.report-preview-position')).to_have_text('3 / 3', timeout=10000)
                            except AssertionError:
                                print(page.locator('.report-preview').evaluate('''panel => {
                                  const scroll = panel.querySelector('.report-preview-scroll');
                                  const figures = Array.from(scroll.querySelectorAll('figure'));
                                  return {scrollTop: scroll.scrollTop, scrollHeight: scroll.scrollHeight,
                                    clientHeight: scroll.clientHeight, offsetTop: scroll.offsetTop,
                                    figures: figures.map(item => ({index:item.dataset.index,
                                      top:item.offsetTop, height:item.clientHeight,
                                      rectTop:item.getBoundingClientRect().top})),
                                    state: panel._previewState};
                                }'''), flush=True)
                                raise
                            expect(page.locator('figure[data-index="2"] img')).to_be_visible(timeout=30000)
                            assert not errors, errors
                            print(f'Chromium {width}px: exact final-PDF link reached page 3')
                            page.close()
                    finally:
                        browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == '__main__':
    main()
