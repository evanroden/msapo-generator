"""Unsaved entries in Purchase, Expense and Monthly, one section per page as people use them (#305).

Each entry is taken through every simulated window, zoom and fold shape, an
input method (Chromium), a lost connection and a late answer, on local synthetic
forms with real browser engines. Then every page change must show one page
alone (#1529). No real device, assistive technology or live app is used.

    python scripts/qa_layout_continuity.py [purchase] [expense] [monthly]
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'scripts')]

from dotenv import dotenv_values
from playwright.sync_api import expect, sync_playwright

from qa_device_metadata import browser_evidence
from workspace_browser_observations import CLIENT_INIT, CLIENT_SNAPSHOT
import workspace_layout_continuity as continuity
import workspace_page_changes as page_changes
from workspace_text_acceptance import exercise_larger_text
from workspace_touch_acceptance import exercise_touch_targets

OUT = ROOT / 'test-artifacts' / 'layout-continuity'
ENGINES = tuple(os.environ.get('LAYOUT_CONTINUITY_BROWSERS', 'chromium,webkit').split(','))
TEXT = 'Unblurred synthetic expense correction'  # the wording the Expense fixture looks for
EARLIER = 'Synthetic words that were sent first'
FORMS = {
    'purchase': ('po_app.py', 'po-adaptive-synthetic-', 8551, None),
    'expense': ('expense_app.py', 'expense-adaptive-synthetic-', 8552,
                ('.synthetic-expense-fixture', 'synthetic-only')),
    'monthly': ('monthly_app.py', 'monthly-dom-synthetic-', 8553,
                ('monthly-dom-synthetic-only.marker', 'synthetic-monthly-dom-v1')),
}


@contextmanager
def served(form):
    fixture, prefix, port, marker = FORMS[form]
    with tempfile.TemporaryDirectory(prefix=prefix) as storage:
        if marker:
            (Path(storage) / marker[0]).write_text(marker[1], encoding='ascii')
        env = {**os.environ, **{key: value for key, value in dotenv_values(ROOT / '.env.example').items()
                                if value is not None}}
        env.update(EPC_DATA_DIR=storage, ANTHROPIC_API_KEY='', SMARTSHEET_API_MODE='disabled',
                   PDF_BACKEND='libreoffice', EPC_MONTHLY_DOM_FIXTURE='1',
                   # The forms as people see them; GitHub's runners default to one long page.
                   EPC_FORM_PAGES='1', EPC_MONTHLY_PAGED_EDITOR='1')
        with (OUT / f'{form}-server.log').open('w') as log:
            process = subprocess.Popen(
                [sys.executable, '-m', 'streamlit', 'run', f'tests/fixtures/workspaces/{fixture}',
                 '--server.address', '127.0.0.1', '--server.port', str(port), '--server.headless', 'true',
                 '--browser.gatherUsageStats', 'false'], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                url = f'http://127.0.0.1:{port}'
                for _ in range(300):
                    if process.poll() is not None:
                        raise RuntimeError(f'The synthetic {form} form ended early')
                    try:
                        with urllib.request.urlopen(url + '/_stcore/health', timeout=1) as reply:
                            if reply.status == 200:
                                break
                    except OSError:
                        pass
                    time.sleep(.2)
                else:
                    raise RuntimeError(f'The synthetic {form} form did not start')
                yield url
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)


def number_after(page, words):
    return int(page.get_by_text(re.compile('^' + words + r': \d+$')).inner_text().rsplit(' ', 1)[1])


def choose(page, scope, title):
    picker = page.locator(scope).get_by_role('combobox', name=re.compile('^(Report|Form) page$'))
    picker.click()
    page.get_by_role('option', name=re.compile('· ' + title + '$')).click()
    return picker


def turn_to(page, form, title, key):
    picker = choose(page, f'.st-key-form_page_navigation_{form}_top', title)
    expect(picker).to_have_value(re.compile('· ' + title + '$'), timeout=60000)
    # The page being replaced can stay beside the new one for a moment.
    page.wait_for_function("""key => {
      const app = document.querySelector('[data-testid="stApp"]');
      const pages = document.querySelectorAll('.st-key-' + key);
      return app.getAttribute('data-test-script-state') === 'notRunning' &&
        pages.length === 1 && pages[0].getClientRects().length > 0;
    }""", arg=f'form_page_{form}_{key}', timeout=60000)
    return page.locator(f'.st-key-form_page_{form}_{key}')


def form_turns(page, form, *titles):
    """A round that ends where it began; the last but one step is Back."""
    scope = f'.st-key-form_page_navigation_{form}_top'
    turns = [(title, lambda title=title: choose(page, scope, title)) for title in titles]
    back = ('Back', lambda: page.locator(scope).get_by_role('button', name='Back', exact=True).click())
    return [*turns[:-1], back, turns[-1]]


class Purchase:
    pages = '[class*="st-key-form_page_purchase_"]'

    def turns(self, page):
        return form_turns(page, 'purchase', 'Generate and submit', 'Scope')

    def open(self, page):
        expect(page.locator('.epc-workspace')).to_be_attached(timeout=60000)
        continuity.idle(page)
        turn_to(page, 'purchase', 'Scope', 'scope')
        return page.get_by_label('Scope of Work', exact=True)

    def counts(self, page):
        return {'runs': number_after(page, 'Synthetic full-app run count'),
                'documents': number_after(page, 'Synthetic generation count')}

    def holds(self, page, text):
        expect(page.locator('[data-qa-purchase-scope]')).to_have_attribute(
            'data-qa-purchase-scope', sha256(text.encode()).hexdigest())

    answered = holds


class Expense:
    pages = '[class*="st-key-form_page_expense_"]'

    def turns(self, page):
        return form_turns(page, 'expense', 'Receipts', 'Generate', 'Report details', 'Expenses and coding')

    def open(self, page):
        expect(page.locator('.epc-workspace')).to_be_attached(timeout=60000)
        continuity.idle(page)
        turn_to(page, 'expense', 'Expenses and coding', 'review')
        return page.get_by_label('Description / business purpose *', exact=True).first

    def counts(self, page):
        return {'runs': number_after(page, 'Synthetic full app runs'),
                'documents': number_after(page, 'Synthetic expense generation count')}

    def holds(self, page, text):
        assert text == TEXT
        expect(page.locator('[data-qa-expense-draft-ack]')).to_have_attribute(
            'data-matches', re.compile(r'"first_description":\s*true'))

    def answered(self, page, text):
        assert text != TEXT
        expect(page.locator('[data-qa-expense-draft-ack]')).to_have_attribute(
            'data-matches', re.compile(r'"first_description":\s*false'))

    def number(self, page):
        """A number field takes its entry on being left as well, by its own component."""
        section = page.locator('.st-key-form_page_expense_review')
        toggle = section.get_by_text('Include reimbursable business mileage', exact=True)
        toggle.click()
        field = section.get_by_label('Business miles *', exact=True)
        expect(field).to_be_visible(timeout=60000)
        continuity.idle(page)
        return field


class Monthly:
    pages = ('[class*="st-key-epc_pair_monthly_"], .st-key-monthly_paged_source_workspace, '
             '[class*="_review_section"]')

    def turns(self, page):
        bar = '.epc-workspace:not([data-epc-retired-monthly]) .st-key-monthly_page_navigation_top'
        press = lambda scope, name: page.locator(scope).get_by_role('button', name=name, exact=True).click()
        return [('Organizational Chart', lambda: choose(page, bar, 'Organizational Chart')),
                ('Sources', lambda: press('.st-key-monthly_workflow_actions', 'Sources')),
                ('Monthly Activity Summary', lambda: choose(page, bar, 'Monthly Activity Summary')),
                ('Review and download', lambda: press('.st-key-monthly_workflow_actions', 'Review and download')),
                ('Back', lambda: press(bar, 'Back')),
                ('Next', lambda: press(bar, 'Next')),
                ('Sources again', lambda: press('.st-key-monthly_workflow_actions', 'Sources')),
                ('Cover', lambda: press(bar, 'Next'))]

    def open(self, page):
        page.get_by_role('button', name='Load known-value report', exact=True).click()
        expect(page.locator('.epc-workspace:not([data-epc-retired-monthly])')).to_be_attached(timeout=90000)
        continuity.idle(page)
        picker = page.get_by_role('combobox', name='Report page')
        picker.click()
        page.get_by_role('option', name=re.compile('Monthly Activity Summary$')).click()
        expect(picker).to_have_value(re.compile('Monthly Activity Summary$'), timeout=60000)
        field = page.get_by_role('textbox', name='Activity summary', exact=True)
        expect(field).to_be_visible(timeout=60000)
        continuity.idle(page)
        self.saved = self.counts(page)['drafts']
        return field

    def counts(self, page):
        server = page.evaluate(CLIENT_SNAPSHOT)['server']
        return {'runs': server['full_runs'], 'drafts': server['draft_hashes']}

    def holds(self, page, text):
        deadline = time.monotonic() + 20
        while self.counts(page)['drafts'] == self.saved and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert self.counts(page)['drafts'] != self.saved, 'The report draft did not take the text'
        self.saved = self.counts(page)['drafts']

    def answered(self, page, text):
        """The preview of these words is on the page, beside whatever is being typed by then."""
        self.holds(page, text)
        deadline = time.monotonic() + 90
        while not (seen := page.evaluate(CLIENT_SNAPSHOT)['server']['activity_preview'])['cache_current']:
            assert time.monotonic() < deadline, f'The preview never came: {seen}'
            page.wait_for_timeout(100)


def journey(browser, engine, form, url):
    context = browser.new_context(viewport={'width': 1440, 'height': 900})
    context.add_init_script(CLIENT_INIT)
    context.add_cookies([{'name': 'epc_device_id', 'value': secrets.token_hex(16), 'url': url}])
    outside = []

    def local_only(route):
        if route.request.url.startswith((url + '/', 'blob:', 'data:')):
            route.continue_()
        else:
            outside.append(route.request.url.split('?')[0])
            route.abort()

    context.route('**/*', local_only)
    page = context.new_page()
    page.set_default_timeout(30000)
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)[:300]))
    name = f'{form}-{engine}'
    try:
        connection = continuity.Connection(page)
        page.goto(url, wait_until='domcontentloaded')
        steps = {'purchase': Purchase, 'expense': Expense, 'monthly': Monthly}[form]()
        field = steps.open(page)
        counts = lambda: steps.counts(page)
        result = {'device': browser_evidence(page, engine=engine, input_method='scripted keyboard')}
        result['touch_targets'] = len(exercise_touch_targets(page, output=OUT, name=name))
        result['larger_text'] = len(exercise_larger_text(page, field, output=OUT, name=name))
        continuity.start_writing(page, field, connection, TEXT)
        result['shapes'] = continuity.through_shapes(page, field, connection, counts)
        continuity.typing_goes_on(page, field, TEXT)
        result['input_method'] = (
            continuity.compose_through_shapes(page, field, connection, counts, TEXT)
            if engine == 'chromium' else 'not simulated in this engine')
        page.screenshot(path=str(OUT / f'{name}-unsaved.png'))
        result['lost_connection'] = continuity.survive_lost_connection(page, field, connection)
        steps.holds(page, TEXT)
        result['late_answer'] = continuity.survive_late_answer(
            page, field, connection, EARLIER, TEXT, lambda: steps.answered(page, EARLIER))
        steps.holds(page, TEXT)
        if hasattr(steps, 'number'):
            field = steps.number(page)
            continuity.start_writing(page, field, connection, 12.5)
            result['lost_connection_number'] = continuity.survive_lost_connection(page, field, connection)
        for width, height in ((1440, 900), (390, 844)):
            page.set_viewport_size({'width': width, 'height': height})
            continuity.idle(page)
            result[f'page_changes_{width}'] = page_changes.open_alone(page, steps.pages, steps.turns(page))
        result['page_names'] = page_changes.names_are_readable(page, (
            (1440, 900, True), (1024, 768, True), (960, 600, True), (768, 1024, True), (512, 320, True),
            (390, 844, form != 'monthly')))
        assert not outside, f'The form asked for something outside itself: {outside}'
        assert not errors, errors
        return result
    finally:
        page.screenshot(path=str(OUT / f'{name}-last.png'))
        context.close()


def main(forms):
    OUT.mkdir(parents=True, exist_ok=True)
    report, failed = {'synthetic_only': True, 'physical_device': False}, []
    with sync_playwright() as playwright:
        for form in forms:
            with served(form) as url:
                for engine in ENGINES:
                    began = time.monotonic()
                    try:
                        with getattr(playwright, engine).launch() as browser:
                            report[f'{form}-{engine}'] = journey(browser, engine, form, url)
                        outcome = 'passed'
                    except Exception:
                        report[f'{form}-{engine}'] = {'failure': traceback.format_exc()[-4000:]}
                        failed.append(f'{form}-{engine}')
                        outcome = 'FAILED\n' + traceback.format_exc()[-4000:]
                    print(f'{form} in {engine}: {outcome} ({time.monotonic() - began:.0f} s)', flush=True)
                    (OUT / 'report.json').write_text(json.dumps(report, indent=2))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:] or tuple(FORMS)))
