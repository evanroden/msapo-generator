"""Drive the ordinary guided first picker in a disposable synthetic workspace."""
from pathlib import Path
from hashlib import sha256
import argparse
import json
import os
import re
import time
from urllib.parse import urlsplit

parser=argparse.ArgumentParser(description='Synthetic local guided first-upload journey')
parser.add_argument('--source',type=Path,required=True)
parser.add_argument('--data-root',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
parser.add_argument('--url',default='http://127.0.0.1:18525/')
args=parser.parse_args()
source,data_root,out,url=args.source,args.data_root,args.output,args.url
parsed=urlsplit(url)
if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1':
    raise ValueError('This synthetic journey may only connect to a local test server.')
marker=data_root/'.msapo-synthetic-only'
if not marker.is_file() or marker.read_text(encoding='utf-8').strip() != 'synthetic-only':
    raise ValueError('A marked disposable synthetic data root is required.')
if not 84*1024*1024 < source.stat().st_size < 86*1024*1024:
    raise ValueError('Expected an invented 85 MiB source report.')
from playwright.sync_api import sync_playwright, expect

out.mkdir(exist_ok=True)

def mark(phase):
    with (out/'browser-phases.jsonl').open('a') as stream:
        stream.write(json.dumps({'phase':phase,'time':time.time()})+'\n')
    print('PHASE',phase,flush=True)

def idle(page):
    page.wait_for_function("""() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'""",timeout=120000)
    page.wait_for_timeout(400)

with sync_playwright() as p:
    launch_options={'headless':True,'args':['--no-sandbox']}
    if os.environ.get('CHROMIUM_BIN'):
        launch_options['executable_path']=os.environ['CHROMIUM_BIN']
    browser=p.chromium.launch(**launch_options)
    page=browser.new_page(viewport={'width':1280,'height':1000})
    page.route('**/*',lambda route: route.continue_() if urlsplit(route.request.url).hostname in ('127.0.0.1',None) else route.abort())
    try:
        page.goto(url,wait_until='domcontentloaded',timeout=90000)
        page.get_by_text('Start with a report',exact=True).wait_for(timeout=90000)
        assert page.get_by_role('button',name='Load known-value report',exact=True).count()==0
        mark('primary_picker_visible')
        upload=page.get_by_test_id('stFileUploader').filter(has_text='Starting report').locator('input[type=file]')
        upload.set_input_files(str(source),timeout=180000)
        page.get_by_text('File read. Detected sites and sections will be checked against the selected report before import.',exact=True).wait_for(timeout=120000)
        idle(page)
        mark('primary_report_analyzed')
        month=page.get_by_role('combobox',name='Reporting month',exact=True)
        print('MONTH BEFORE',month.input_value(),flush=True)
        if month.input_value() != 'September 2026':
            month.click()
            page.get_by_role('option',name='September 2026',exact=True).click()
            idle(page)
        print('MONTH AFTER',month.input_value(),flush=True)
        expect(page.locator('body')).to_contain_text('Target month: September 2026',timeout=120000)
        body=page.locator('body').inner_text()
        assert 'Recognized source sites: Demo North' in body
        assert 'Source month: 2026-08' in body
        assert 'Target month: September 2026' in body
        name=page.get_by_role('textbox',name='Your name',exact=True)
        name.fill('Synthetic reviewer')
        name.press('Tab')
        idle(page)
        proceed=page.get_by_role('button',name='Continue to this month’s updates',exact=True)
        expect(proceed).to_be_enabled(timeout=90000)
        mark('primary_ready_to_continue')
        proceed.click()
        page.get_by_role('textbox',name='Prepared by',exact=True).wait_for(timeout=120000)
        idle(page)
        mark('primary_editor_reached')
        activity=page.get_by_role('textbox',name='Activity summary',exact=True)
        expect(activity).to_have_count(1,timeout=90000)
        activity.fill('Synthetic primary-picker activity survives reopening.')
        activity.press('Tab')
        idle(page)
        confirm=page.get_by_role('button',name=re.compile(r'^Confirm (?:this picture|these [0-9]+ pictures)'))
        expect(confirm).to_have_count(1,timeout=90000)
        expect(confirm).to_be_enabled(timeout=90000)
        confirm.scroll_into_view_if_needed()
        confirm.click()
        idle(page)
        page.get_by_test_id('stExpander').locator('summary').filter(has_text='Shared report history').click()
        save=page.get_by_role('button',name='Save shared version',exact=True)
        expect(save).to_be_visible(timeout=90000)
        save.click(timeout=90000)
        manual=b'Synthetic primary-picker activity survives reopening.'
        for _ in range(240):
            snapshots=(x for x in data_root.rglob('2026-09.json') if 'snapshots' in x.parts)
            if any(manual in x.read_bytes() for x in snapshots):
                break
            page.wait_for_timeout(500)
        else:
            raise AssertionError('The shared snapshot did not retain the manual Activity edit.')
        idle(page)
        mark('primary_shared_version_saved')
        page.reload()
        page.get_by_role('textbox',name='Prepared by',exact=True).wait_for(timeout=120000)
        idle(page)
        expect(page.get_by_role('textbox',name='Activity summary',exact=True)).to_have_value('Synthetic primary-picker activity survives reopening.',timeout=90000)
        mark('primary_reopened')
        def file_sha(path):
            digest=sha256()
            with path.open('rb') as stream:
                while chunk:=stream.read(1024*1024):
                    digest.update(chunk)
            return digest.hexdigest()
        source_sha=file_sha(source)
        matches=[x for x in data_root.rglob('*.docx')
                 if 'library' in x.parts and 'imports' in x.parts
                 and x.stat().st_size==source.stat().st_size and file_sha(x)==source_sha]
        assert matches, 'The saved original must match the uploaded source byte-for-byte.'
        (out/'result.json').write_text(json.dumps({
            'synthetic_only':True,'route':'ordinary guided first picker',
            'source_bytes':source.stat().st_size,'saved_original_match':True,
            'editor':'reached','save':'passed','reopen':'passed','manual_activity':'retained',
        },indent=2)+'\n')
        mark('primary_source_byte_match')
    finally:
        (out/'body.txt').write_text(page.locator('body').inner_text(timeout=5000))
        browser.close()
        # A Streamlit session can still be releasing buffers after its browser
        # disconnects. Keep sampling that cleanup instead of ending exactly
        # when the last page assertion succeeds.
        mark('primary_browser_closed')
        time.sleep(2)
