from pathlib import Path
import argparse
import hashlib
import json
import os
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect
import re
import time

parser = argparse.ArgumentParser(description="Synthetic isolated 85 MiB Starting Report browser check")
parser.add_argument("--source", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--data-root", type=Path, required=True)
parser.add_argument("--url", default="http://127.0.0.1:18522/?workflow=monthly&monthly_qa=isolated")
args = parser.parse_args()
source, out, url = args.source, args.output, args.url
parsed = urlsplit(url)
if parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or "monthly_qa=isolated" not in parsed.query:
    raise ValueError("This synthetic check only runs against local isolated QA.")
if not 84 * 1024 * 1024 < source.stat().st_size < 86 * 1024 * 1024:
    raise ValueError("Expected an invented 85 MiB source report.")
out.mkdir(parents=True, exist_ok=True)

def mark(phase):
    record = {'time': time.time(), 'phase': phase}
    with (out / 'browser-phases.jsonl').open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record) + '\n')
    print(f"BROWSER PHASE {phase} {record['time']:.6f}", flush=True)

with sync_playwright() as pw:
    launch_options = {'headless': True, 'args': ['--no-sandbox']}
    if os.environ.get('CHROMIUM_BIN'):
        launch_options['executable_path'] = os.environ['CHROMIUM_BIN']
    browser = pw.chromium.launch(**launch_options)
    page = browser.new_page(viewport={'width': 1280, 'height': 1000})
    page.route('**/*', lambda route: route.continue_() if urlsplit(route.request.url).hostname in ('127.0.0.1', None) else route.abort())
    try:
        page.goto(url, wait_until='domcontentloaded', timeout=90000)
        page.get_by_role('button', name='Load known-value report', exact=True).click()
        page.get_by_role('textbox', name='Prepared by', exact=True).wait_for(timeout=90000)
        page.get_by_test_id('stExpander').locator('summary').filter(has_text='Change report sites').click()
        south = page.get_by_role('checkbox', name='Demo South', exact=True)
        if south.is_checked():
            south.locator('xpath=ancestor::label[1]').click()
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        page.wait_for_timeout(800)
        mark('ready_to_attach')
        upload = page.get_by_test_id('stFileUploader').filter(has_text='Starting report').last.locator('input[type=file]')
        upload.set_input_files(str(source), timeout=180000)
        mark('attached')
        name = page.get_by_role('textbox', name='Your name', exact=True)
        name.wait_for(timeout=90000)
        name.fill('Synthetic reviewer')
        name.press('Tab')
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        page.wait_for_timeout(500)
        if page.get_by_text('The starting report does not clearly name its sites.', exact=False).count():
            source_north = page.get_by_role('checkbox', name='Demo North', exact=True).last
            if not source_north.is_checked():
                source_north.locator('xpath=ancestor::label[1]').click()
            page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
            page.wait_for_timeout(500)
        proceed = page.get_by_role('button', name='Continue to this month’s updates', exact=True)
        proceed.wait_for(timeout=90000)
        mark('ready_to_continue')
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        body = page.locator('body').inner_text()
        assert 'Recognized source sites: Demo North' in body
        assert 'Source month: 2026-08' in body
        assert 'Target month: September 2026' in body
        mark('continuing')
        proceed.click(timeout=90000)
        page.get_by_role('textbox', name='Prepared by', exact=True).wait_for(timeout=90000)
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        mark('editor_reached')
        activity = page.get_by_role('textbox', name='Activity summary', exact=True)
        expect(activity).to_have_count(1, timeout=90000)
        activity.fill('Synthetic next-month activity is retained after reopening.')
        activity.press('Tab')
        page.wait_for_timeout(500)
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        review = page.get_by_role('button', name=re.compile(r'^Confirm (?:this picture|these [0-9]+ pictures)'))
        expect(review).to_have_count(1, timeout=45000)
        expect(review).to_be_enabled(timeout=45000)
        review.scroll_into_view_if_needed()
        review.click()
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        page.get_by_test_id('stExpander').locator('summary').filter(has_text='Shared report history').click()
        save = page.get_by_role('button', name='Save shared version', exact=True)
        save.scroll_into_view_if_needed()
        save.click()
        # The page can briefly report idle before the save rerun starts. Wait
        # for the actual shared snapshot, including the deliberate edit.
        manual = b'Synthetic next-month activity is retained after reopening.'
        for _ in range(240):
            snapshots = (path for path in args.data_root.rglob('2026-09.json') if 'snapshots' in path.parts)
            if any(manual in path.read_bytes() for path in snapshots):
                break
            page.wait_for_timeout(500)
        else:
            raise AssertionError('The shared snapshot did not persist the typed Activity edit.')
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        mark('shared_version_saved')
        page.reload()
        page.get_by_role('textbox', name='Prepared by', exact=True).wait_for(timeout=90000)
        page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
        expect(page.get_by_role('textbox', name='Activity summary', exact=True)).to_have_value('Synthetic next-month activity is retained after reopening.', timeout=90000)
        mark('reopened')
        def file_sha(path):
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                while chunk := stream.read(1024 * 1024):
                    digest.update(chunk)
            return digest.hexdigest()
        source_sha = file_sha(source)
        saved = [path for path in args.data_root.rglob('*.docx')
                 if 'library' in path.parts and 'imports' in path.parts
                 and path.stat().st_size == source.stat().st_size and file_sha(path) == source_sha]
        assert saved, 'The saved original must match the uploaded source byte-for-byte.'
        (out / 'result.json').write_text(json.dumps({
            'synthetic_only': True, 'source_bytes': source.stat().st_size,
            'source_sha256': source_sha, 'saved_original_match': True,
            'editor': 'reached', 'save': 'passed', 'reopen': 'passed',
            'manual_activity': 'retained',
        }, indent=2) + '\n')
        mark('source_byte_match')
    finally:
        try:
            (out/'body.txt').write_text(page.locator('body').inner_text(timeout=5000))
            page.screenshot(path=str(out/'screen.png'), full_page=True, timeout=15000)
        except Exception as exc:
            print('EVIDENCE_ERROR', type(exc).__name__, str(exc)[:200], flush=True)
        browser.close()
