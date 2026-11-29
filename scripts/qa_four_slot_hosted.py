"""Ordinary hosted synthetic-only acceptance. Needs Playwright and Chrome."""
import argparse
import sys,json,time,re
from pathlib import Path
from playwright.sync_api import sync_playwright,expect
parser=argparse.ArgumentParser()
parser.add_argument('sources', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--native-contacts', action='store_true')
args=parser.parse_args()
source=args.sources
out=args.output
if out.exists():
 raise SystemExit('Use a fresh output directory; evidence is never overwritten')
out.mkdir(parents=True)
url='https://msapo-generator.onrender.com/?workflow=monthly&monthly_qa=isolated'
# This fixed QA URL cannot read real reports or shared directories.
first='A-native-contact.docx' if args.native_contacts else 'A-north.docx'
second='B-native-contact.docx' if args.native_contacts else 'B-north.docx'
def ready(p):
 p.wait_for_function("""() => {
 const root=document.querySelector('[data-testid=stApp]');
 if(root?.getAttribute('data-test-script-state')!=='notRunning'){window.__r01idle=0;return false;}
 if(!window.__r01idle)window.__r01idle=Date.now();
 return Date.now()-window.__r01idle>350;
 }""",timeout=60000)

def settle(p):
 p.wait_for_timeout(200);ready(p)
def cap(p,n):
 ready(p);p.screenshot(path=str(out/(n+'.png')));(out/(n+'.txt')).write_text(p.locator('body').inner_text())
def unique_ready(p,label):
 x=p.get_by_role('button',name=label,exact=True);expect(x).to_have_count(1);expect(x).to_be_visible();return x
with sync_playwright() as pw:
 b=pw.chromium.launch(executable_path='/usr/bin/google-chrome-stable',headless=True,args=['--no-sandbox'])
 c=b.new_context(viewport={'width':1280,'height':1000},accept_downloads=True);p=c.new_page()
 try:
  p.goto(url,wait_until='domcontentloaded',timeout=65000)
  p.get_by_role('button',name='Load known-value report',exact=True).click()
  p.get_by_role('textbox',name='Prepared by',exact=True).wait_for(timeout=60000);ready(p)
  south=p.get_by_role('checkbox',name='Demo South',exact=True)
  south.locator('xpath=ancestor::label[1]').click();expect(south).not_to_be_checked();settle(p)
  expect(p.get_by_test_id('stFileUploader').filter(has_text='Starting report').last).to_be_visible(timeout=15000)
  upload=p.get_by_test_id('stFileUploader').filter(has_text='Starting report').last.locator('input[type=file]')
  upload.set_input_files(str(source/first));p.get_by_role('textbox',name='Your name',exact=True).wait_for(timeout=60000);ready(p)
  name=p.get_by_role('textbox',name='Your name',exact=True);name.fill('Synthetic R01 Reviewer');name.press('Tab');settle(p)
  for index,label in enumerate(['Keep as organization chart','Keep as daytime outage procedure','Keep as after-hours outage procedure','Keep as contact list']):
   p.get_by_role('radio',name=label,exact=True).nth(index).locator('xpath=ancestor::label[1]').click();settle(p)
  unique_ready(p,'Continue to this month’s updates').click();p.get_by_role('textbox',name='Prepared by',exact=True).wait_for(timeout=60000);ready(p)
  activity=p.get_by_role('textbox',name='Activity summary',exact=True);activity.scroll_into_view_if_needed();activity.fill('TEST ONLY - manually retained September inspection.');activity.press('Tab');settle(p);expect(activity).to_have_value('TEST ONLY - manually retained September inspection.')
  if args.native_contacts:
   p.get_by_role('button',name='Edit contacts',exact=True).click();settle(p)
   p.get_by_role('button',name='Edit contact',exact=True).click();settle(p)
   field=p.get_by_role('textbox',name='Phone',exact=True);field.fill('202-555-0199');field.press('Tab');settle(p)
   p.get_by_role('button',name='Close editing',exact=True).click();settle(p)
   savedpics=p.get_by_test_id('stExpander').locator('summary').filter(has_text='View or change saved contact pages');savedpics.click();settle(p)
   view=p.get_by_role('button',name='View or change pictures',exact=True)
   if view.count():view.click();settle(p)
   p.get_by_role('button',name='Remove this picture',exact=True).click();settle(p)
   cap(p,'first-source-manually-edited-contact-rows')
  cap(p,'first-source-imported')
  p.get_by_test_id('stExpander').locator('summary').filter(has_text='Use a different starting report').click();ready(p)
  upload=p.get_by_test_id('stFileUploader').filter(has_text='Starting report').last.locator('input[type=file]')
  upload.set_input_files(str(source/second));p.get_by_role('button',name='Continue to this month’s updates',exact=True).wait_for(timeout=60000);ready(p)
  for index,label in enumerate(['Keep as organization chart','Keep as daytime outage procedure','Keep as after-hours outage procedure','Keep as contact list']):
   p.get_by_role('radio',name=label,exact=True).nth(index).locator('xpath=ancestor::label[1]').click();settle(p)
  retry=p.get_by_role('button',name='Retry report page comparison',exact=True)
  if retry.count():
   cap(p,'initial-capacity-wait');retry.click();ready(p)
  go=p.get_by_role('button',name='Continue to this month’s updates',exact=True)
  labels=['organization chart','daytime outage procedure','after-hours outage procedure'] + ([] if args.native_contacts else ['facility contact page'])
  for label in labels:
   keep=unique_ready(p,'Keep current '+label+' and return to review');keep.scroll_into_view_if_needed();keep.click();settle(p);expect(go).to_be_disabled()
  if args.native_contacts:expect(p.get_by_role('button',name='Use incoming facility contact page',exact=True)).to_have_count(0)
  cap(p,'every-keep-blocks')
  for index,label in enumerate(labels):
   retry=p.get_by_role('button',name='Retry report page comparison',exact=True)
   if retry.count():retry.click();settle(p)
   use=unique_ready(p,'Use incoming '+label);use.scroll_into_view_if_needed();use.click();settle(p)
   if index<len(labels)-1:expect(go).to_be_disabled()
   else:expect(go).to_be_enabled()
  cap(p,'all-four-staged')
  go.click();expect(p.get_by_role('button',name='Continue to this month’s updates',exact=True)).to_have_count(0,timeout=60000);settle(p);cap(p,'replacement-imported-pending-review')
  review=p.get_by_role('button',name=re.compile(r'^Confirm (?:this picture|these [0-9]+ pictures)'))
  p.get_by_text(re.compile(r'^Check (?:this picture|these [0-9]+ pictures)$')).scroll_into_view_if_needed();settle(p)
  expect(review).to_be_enabled(timeout=15000);review.scroll_into_view_if_needed();cap(p,'incoming-needs-new-review')
  review.click();expect(p.get_by_text('All included pictures are ready. Change pictures in their report sections if needed.',exact=True)).to_be_visible(timeout=15000);settle(p)
  hist=p.get_by_test_id('stExpander').locator('summary').filter(has_text='Shared report history');hist.click();settle(p)
  save=p.get_by_role('button',name='Save shared version',exact=True);save.scroll_into_view_if_needed();save.click();settle(p);cap(p,'saved-shared')
  p.set_viewport_size({'width':390,'height':844});p.reload();p.get_by_role('textbox',name='Prepared by',exact=True).wait_for(timeout=60000);settle(p)
  sites=p.get_by_test_id('stExpander').locator('summary').filter(has_text='Change report sites');sites.click();settle(p)
  south=p.get_by_role('checkbox',name='Demo South',exact=True)
  if south.is_checked():south.locator('xpath=ancestor::label[1]').click();expect(south).not_to_be_checked();settle(p)
  chart=p.get_by_role('button',name='Edit chart',exact=True);expect(chart).to_have_count(1,timeout=15000);chart.scroll_into_view_if_needed();cap(p,'mobile-reopened-chart')
  c.storage_state(path=str(out/'storage.json'))
  create=p.get_by_role('button',name='Create Word and PDF',exact=True);expect(create).to_be_enabled();create.scroll_into_view_if_needed();cap(p,'ordinary-preflight');create.click();settle(p);cap(p,'after-create-click')
  anyway=p.get_by_role('button',name='Create anyway',exact=True)
  if anyway.count():anyway.click();settle(p);cap(p,'after-anyway-click')
  p.get_by_role('button',name='Download DOCX',exact=True).wait_for(timeout=45000);settle(p);cap(p,'ordinary-generated')
  for label,suffix in [('Download DOCX','docx'),('Download PDF','pdf')]:
   btn=p.get_by_role('button',name=label,exact=True);btn.scroll_into_view_if_needed()
   with p.expect_download() as ev:btn.click()
   ev.value.save_as(str(out/('ordinary-output.'+suffix)))
  c.storage_state(path=str(out/'storage.json'))
 finally:
  cap(p,'last-state');c.storage_state(path=str(out/'storage.json'));b.close()
