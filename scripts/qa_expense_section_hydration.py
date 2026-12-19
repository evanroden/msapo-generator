"""Reproduce an early Expense edit before required section controls mount."""
from pathlib import Path
import os
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.sync_api import expect, sync_playwright
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from scripts import qa_review_keyboard_u14 as qa


class HoldAfterAmount:
    """Delay actual server deltas after the first editable receipt amount."""

    def __init__(self):
        self.paused = self.fired = False
        self.pending = []
        self.socket = None

    def attach(self, socket):
        self.socket = socket
        socket.connect_to_server().on_message(self.receive)

    def receive(self, payload):
        if self.paused:
            self.pending.append(payload)
            return
        self.socket.send(payload)
        if not isinstance(payload, bytes):
            return
        message = ForwardMsg.FromString(payload)
        if message.WhichOneof("type") != "delta":
            return
        delta = message.delta
        if (not self.fired and delta.WhichOneof("type") == "new_element"
                and delta.new_element.WhichOneof("type") == "text_input"
                and delta.new_element.text_input.label == "Reimbursable amount *"):
            self.paused = self.fired = True

    def release(self):
        self.paused = False
        for payload in self.pending:
            self.socket.send(payload)
        self.pending.clear()


def full_run(page):
    return int(page.locator('[data-qa-expense-draft-ack]').get_attribute('data-full-run'))


def wait_after(page, previous):
    page.wait_for_function('''before =>
      Number(document.querySelector('[data-qa-expense-draft-ack]')?.getAttribute('data-full-run')) > before &&
      document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning'
    ''', arg=previous, timeout=60000)


def exercise(browser, engine):
    with qa.served('tests/fixtures/workspaces/expense_app.py', 'expense-adaptive-synthetic-hydration-', 8529) as url:
        page, errors, external = qa.new_page(browser, 8529)
        gate = HoldAfterAmount()
        page.route_web_socket('**/_stcore/stream*', gate.attach)
        try:
            page.goto(url, wait_until='domcontentloaded')
            amount = page.get_by_role('textbox', name='Reimbursable amount *', exact=True).first
            expect(amount).to_be_visible(timeout=45000)
            assert gate.paused, 'The real initial render did not reach the held amount field.'
            amount.fill('24.50')
            amount.press('Tab')
            gate.release()
            expect(page.get_by_test_id('stApp')).to_have_attribute('data-test-script-state', 'notRunning', timeout=60000)
            misc = page.get_by_role('radio', name='Miscellaneous', exact=True)
            expect(misc).to_have_count(2, timeout=60000)
            for radio in misc.all():
                expect(radio).to_have_attribute('aria-checked', 'true', timeout=30000)
            # A genuine operator choice must take precedence over the seeded
            # value and remain selected during subsequent unrelated reruns.
            chosen = page.get_by_role('radio', name='Entertainment', exact=True).first
            previous = full_run(page)
            chosen.click()
            # Start another ordinary edit immediately, without waiting for the
            # choice-triggered render to settle. Neither input may be lost.
            second_amount = page.get_by_role('textbox', name='Reimbursable amount *', exact=True).nth(1)
            second_amount.fill('19.75')
            second_amount.press('Tab')
            wait_after(page, previous)
            expect(chosen).to_have_attribute('aria-checked', 'true')
            expect(second_amount).to_have_value('19.75')
            contact = page.get_by_role('textbox', name='Entertainment contact name *', exact=True)
            previous = full_run(page)
            contact.fill('Synthetic business contact')
            contact.press('Tab')
            wait_after(page, previous)
            expect(chosen).to_have_attribute('aria-checked', 'true')
            expect(misc.nth(1)).to_have_attribute('aria-checked', 'true')
            confirmation = page.get_by_role('checkbox', name=re.compile(r'^I confirm this generated signature represents me'))
            qa.tab_to(page, confirmation)
            previous = full_run(page)
            page.keyboard.press('Space')
            wait_after(page, previous)
            expect(confirmation).to_be_checked()
            expect(chosen).to_have_attribute('aria-checked', 'true')
            expect(misc.nth(1)).to_have_attribute('aria-checked', 'true')
            expect(page.get_by_role('button', name='Generate expense report and email draft', exact=True)).to_be_enabled()
            assert not errors and not external, (errors, external)
            print(f'PASS {engine} early amount, required choices, explicit change and signature', flush=True)
        finally:
            gate.release()
            page.close()


def main():
    # This reproduces the hosted all-sections journey; the paged journey keeps
    # its separate tests. Only invented receipts in a temporary root are used.
    os.environ['EPC_FORM_PAGES'] = '0'
    qa.OUT = ROOT / 'test-artifacts' / 'expense-section-hydration'
    qa.OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        for engine in ('chromium', 'webkit'):
            browser = getattr(playwright, engine).launch(headless=True)
            try:
                exercise(browser, engine)
            finally:
                browser.close()


if __name__ == '__main__':
    main()
