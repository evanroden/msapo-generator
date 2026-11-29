"""Fresh-context shared reopen after qa_four_slot_hosted.py, synthetic QA only."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

parser = argparse.ArgumentParser()
parser.add_argument('prior', type=Path)
parser.add_argument('output', type=Path)
args = parser.parse_args()
if args.output.exists():
    raise SystemExit('Use a fresh output directory; evidence is never overwritten')
args.output.mkdir(parents=True)
url = 'https://msapo-generator.onrender.com/?workflow=monthly&monthly_qa=isolated'


def ready(page):
    page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')==='notRunning'""", timeout=60000)
    page.wait_for_timeout(600)


with sync_playwright() as pw:
    browser = pw.chromium.launch(executable_path='/usr/bin/google-chrome-stable', headless=True, args=['--no-sandbox'])
    context = browser.new_context(viewport={'width': 390, 'height': 844}, accept_downloads=True,
                                  storage_state=str(args.prior / 'storage.json'))
    page = context.new_page()
    try:
        page.goto(url, wait_until='domcontentloaded')
        page.get_by_role('textbox', name='Prepared by', exact=True).wait_for(timeout=60000)
        ready(page)
        page.get_by_test_id('stExpander').locator('summary').filter(has_text='Change report sites').click()
        ready(page)
        south = page.get_by_role('checkbox', name='Demo South', exact=True)
        if south.is_checked():
            south.locator('xpath=ancestor::label[1]').click()
            ready(page)
        chart = page.get_by_role('button', name='Edit chart', exact=True)
        expect(chart).to_have_count(1)
        chart.scroll_into_view_if_needed()
        page.screenshot(path=str(args.output / 'fresh390.png'))
        create = page.get_by_role('button', name='Create Word and PDF', exact=True)
        expect(create).to_be_enabled()
        create.scroll_into_view_if_needed()
        create.click()
        ready(page)
        anyway = page.get_by_role('button', name='Create anyway', exact=True)
        if anyway.count():
            anyway.click()
            ready(page)
        page.get_by_role('button', name='Download DOCX', exact=True).wait_for(timeout=60000)
        for label, suffix in [('Download DOCX', 'docx'), ('Download PDF', 'pdf')]:
            button = page.get_by_role('button', name=label, exact=True)
            button.scroll_into_view_if_needed()
            with page.expect_download() as event:
                button.click()
            event.value.save_as(str(args.output / ('ordinary-output.' + suffix)))
    finally:
        page.screenshot(path=str(args.output / 'last.png'))
        (args.output / 'last.txt').write_text(page.locator('body').inner_text())
        browser.close()
