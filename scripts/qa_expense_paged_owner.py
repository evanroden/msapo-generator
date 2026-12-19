"""Check native Expense page ownership while a real Streamlit render is held."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import traceback
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'test-artifacts' / 'pointer-controls' / 'expense-paged-owner'
PORT = int(os.environ.get('EPC_EXPENSE_OWNER_QA_PORT', '8522'))
URL = f'http://127.0.0.1:{PORT}'
HEADING = 'Generate the report and approval email'


class GenerateRenderHold:
    """Forward through the actual Generate heading; hold the remaining messages."""

    def __init__(self):
        self.armed = False
        self.paused = False
        self.pending = []
        self.path = None
        self.previous = None
        self.stream = None
        self.enabled = False

    def attach(self, socket):
        self.stream = socket
        socket.connect_to_server().on_message(self.receive)

    def receive(self, payload):
        if self.paused:
            self.pending.append(payload)
            return
        self.stream.send(payload)
        if not isinstance(payload, bytes):
            return
        message = ForwardMsg.FromString(payload)
        if message.WhichOneof('type') != 'delta':
            return
        delta = message.delta
        path = tuple(message.metadata.delta_path)
        kind = delta.WhichOneof('type')
        if kind == 'add_block' and delta.add_block.id.endswith('-form_page_expense_generate'):
            self.path = path
        if kind != 'new_element' or delta.new_element.WhichOneof('type') != 'markdown':
            return
        markup = delta.new_element.markdown.body
        if markup.startswith('<style>.st-key-form_page_expense_'):
            self.enabled = '.st-key-form_page_expense_review{display:none' in markup
        if (self.armed and self.enabled and self.path is not None and
                HEADING in markup and path == (*self.path, 0)):
            self.armed = False
            self.paused = True

    def arm(self):
        self.previous = self.path
        self.armed = True

    def release(self):
        self.armed = self.paused = False
        for payload in self.pending:
            self.stream.send(payload)
        self.pending.clear()


def select_page(page, label, section):
    picker = page.locator('.st-key-form_page_navigation_expense_top').get_by_role('combobox', name='Form page')
    picker.click()
    page.get_by_role('option', name=re.compile(r'· ' + label + r'$')).click()
    expect(page.locator(f'.st-key-form_page_expense_{section}:visible').first).to_be_visible()
    expect(picker).to_have_value(re.compile(r'· ' + label + r'$'))
    expect(page.get_by_test_id('stApp')).to_have_attribute('data-test-script-state', 'notRunning')


def measure(page):
    return page.evaluate('''() => {
        const visible = node => node.getClientRects().length && getComputedStyle(node).visibility==='visible';
        const owner = node => node.closest('[class*="st-key-form_page_expense_"]')?.className || null;
        const remove = [...document.querySelectorAll('button')]
            .filter(node => node.textContent.trim()==='Remove this receipt' && visible(node))
            .map(node => {
                const r = node.getBoundingClientRect();
                return {owner:owner(node), hit:node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))};
            });
        return {remove, generate:[...document.querySelectorAll('.st-key-form_page_expense_generate')].filter(visible).length,
            review:[...document.querySelectorAll('.st-key-form_page_expense_review')].filter(visible).length};
    }''')


def run(engine, name, width):
    key = f'{name}-{width}'
    with engine.launch() as browser:
        page = browser.new_page(viewport={'width':width, 'height':844}, is_mobile=width<600, has_touch=width<600)
        page.context.route('**/*', lambda route: route.continue_()
                           if route.request.url.startswith((URL+'/', 'blob:', 'data:')) else route.abort())
        gate = GenerateRenderHold()
        page.route_web_socket('**/_stcore/stream*', gate.attach)
        page.goto(URL)
        app = page.get_by_test_id('stApp')
        expect(page.locator('.epc-workspace')).to_have_attribute('data-epc-mode', 'compact' if width<600 else 'wide')
        select_page(page, 'Expenses and coding', 'review')
        receipt = page.locator('.st-key-form_page_expense_review').get_by_role('button', name='Remove this receipt', exact=True).first
        expect(receipt).to_be_visible()
        select_page(page, 'Generate', 'generate')
        marker = page.locator('[data-epc-page-open]:not([data-stale="true"] *)')
        expect(marker).to_have_count(1)
        generation = page.locator('.st-key-form_page_expense_generate')
        check = generation.get_by_role('checkbox', name=re.compile('I confirm this generated signature')).first
        gate.arm()
        try:
            # A native edit runs the app again, this time without the one-shot
            # scroll nonce. The server stops directly after rendering the same
            # Generate heading, before later deltas can mask stale children.
            check.locator('xpath=ancestor::label[1]').click()
            deadline = time.monotonic() + 10
            while not gate.paused and time.monotonic() < deadline:
                page.evaluate('() => new Promise(requestAnimationFrame)')
            assert gate.paused and gate.previous is not None, 'Did not capture the real Generate render'
            expect(generation.get_by_text(HEADING, exact=True).first).to_be_visible()
            generation.get_by_text(HEADING, exact=True).first.scroll_into_view_if_needed()
            page.screenshot(path=str(OUT / f'{key}-held-generate.png'))
            observed = measure(page)
            observed.update(before=gate.previous, held=gate.path, queued=len(gate.pending))
            (OUT / f'{key}-held.json').write_text(json.dumps(observed, indent=2))
            assert gate.pending and gate.path == gate.previous, observed
            assert observed['generate'] == 1 and not observed['review'] and not observed['remove'], observed
        finally:
            gate.release()
        expect(app).to_have_attribute('data-test-script-state', 'notRunning')
        expect(check).to_be_checked()
        expect(page.locator('[data-qa-expense-draft-ack]')).to_have_attribute(
            'data-matches', re.compile(r'"signature"\s*:\s*true'))
        page.locator('.st-key-form_page_navigation_expense_top').get_by_role('button', name='Back', exact=True).click()
        expect(receipt).to_be_visible()
        expect(app).to_have_attribute('data-test-script-state', 'notRunning')
        observed = measure(page)
        assert observed['review'] == 1 and not observed['generate'] and len(observed['remove']) == 2, observed


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    failures = []
    with TemporaryDirectory(prefix='expense-adaptive-synthetic-') as directory, (OUT / 'streamlit.log').open('w') as log:
        (Path(directory) / '.synthetic-expense-fixture').write_text('synthetic-only')
        env = dict(os.environ, EPC_DATA_DIR=directory, EPC_FORM_PAGES='1', ANTHROPIC_API_KEY='',
                   SMARTSHEET_API_MODE='disabled', PDF_BACKEND='libreoffice')
        server = subprocess.Popen([sys.executable, '-m', 'streamlit', 'run', 'tests/fixtures/workspaces/expense_app.py',
                                   '--server.address', '127.0.0.1', '--server.port', str(PORT), '--server.headless', 'true',
                                   '--browser.gatherUsageStats', 'false'], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, env=env)
        try:
            for _ in range(100):
                try:
                    with urlopen(URL+'/_stcore/health', timeout=1) as response:
                        if response.status == 200:
                            break
                except OSError:
                    time.sleep(.1)
            else:
                raise RuntimeError('Isolated synthetic Expense fixture did not start')
            with sync_playwright() as pw:
                for name in ('chromium','webkit'):
                    for width in (390,1440):
                        try:
                            run(getattr(pw,name),name,width)
                            print(f'{name} {width}: passed held Generate, accepted edit and Back', flush=True)
                        except Exception:
                            traceback.print_exc()
                            failures.append((name,width))
        finally:
            server.terminate()
            server.wait(timeout=15)
    if failures:
        raise AssertionError(f'Expense page ownership failed: {failures}')


if __name__ == '__main__':
    main()
