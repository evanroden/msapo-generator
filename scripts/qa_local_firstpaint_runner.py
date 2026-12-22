"""Repeat one synthetic first-paint scenario with bounded diagnostics."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request

from playwright.sync_api import sync_playwright

from scripts import qa_local_firstpaint_diagnostic as qa


def main():
    qa.OUT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='preview-firstpaint-diagnostic-') as data:
        env = dict(os.environ, EPC_DATA_DIR=data, ANTHROPIC_API_KEY='test-key-not-used')
        with (qa.OUT / 'streamlit.log').open('w') as log:
            process = subprocess.Popen([
                sys.executable, '-m', 'streamlit', 'run',
                'tests/fixtures/workspaces/preview_mount_app.py',
                '--server.address', '127.0.0.1', '--server.port', '8528',
                '--server.headless', 'true', '--browser.gatherUsageStats', 'false',
            ], cwd=qa.ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError('Synthetic preview fixture stopped')
                    try:
                        with urllib.request.urlopen(qa.URL + '/_stcore/health', timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        pass
                    time.sleep(.1)
                else:
                    raise RuntimeError('Synthetic preview fixture did not become healthy')
                with sync_playwright() as playwright:
                    for index in range(3):
                        qa.exercise(playwright.chromium, f'chromium-adapter-inside-{index}',
                                    'adapter', 'inside', True)
                        print(f'PASS unchanged cold/reload assertions, repetition {index + 1}', flush=True)
            finally:
                process.terminate()
                process.wait(timeout=15)


if __name__ == '__main__':
    main()
