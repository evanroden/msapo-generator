"""Local actual expense UI browser checks; synthetic bytes, no external actions."""
from __future__ import annotations
import json
import os
import re
import shutil
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import traceback
import urllib.request
from urllib.parse import urlparse

import pymupdf as fitz
from dotenv import dotenv_values
from openpyxl import load_workbook
from playwright.sync_api import sync_playwright, expect
from qa_device_metadata import browser_evidence

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/'test-artifacts'/'expense-adaptive'
OUT.mkdir(parents=True,exist_ok=True)
URL='http://127.0.0.1:8518'
EVIDENCE={'synthetic_only':True,'browser_evidence':'Chromium and Playwright WebKit; injected segments are not hardware','checks':[]}


def check(name,passed,details=None):
    EVIDENCE['checks'].append({'name':name,'passed':bool(passed),'details':details})
    if not passed: raise AssertionError(name+': '+str(details))


def mode(page,expected):
    page.wait_for_function("expected=>document.querySelector('.epc-workspace')?.dataset.epcMode===expected",arg=expected)
    page.evaluate('()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')


def inject(page,segments):
    page.evaluate("segments=>{Object.defineProperty(window,'viewport',{configurable:true,value:{segments}});window.dispatchEvent(new Event('resize'));}",segments)


def set_toggle(container,label,value,name):
    control=container.get_by_label(label,exact=True)
    # Streamlit 1.61 React Aria intentionally clips the semantic input inside
    # VisuallyHidden. The enclosing label is the normal pointer target.
    target=control.locator('xpath=ancestor::label[1]')
    target.scroll_into_view_if_needed()
    geometry=control.evaluate("""node=>{
        const label=node.closest('label'), r=label.getBoundingClientRect();
        const hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
        return {input:node.getBoundingClientRect().toJSON(),label:r.toJSON(),
                inputClip:getComputedStyle(node).clip,parentClip:getComputedStyle(node.parentElement).clip,
                labelCenterHit:hit?.tagName,labelOwnsHit:Boolean(hit && label.contains(hit))};
    }""")
    if control.is_checked()!=value:
        target.click()
    expect(control).to_be_checked(checked=value)
    check(name+' normal label pointer toggles intended input',control.is_checked()==value,geometry)


# One synchronous observation of the CURRENT image, not separate assertions
# that can straddle a native component image replacement or JPEG decode.
_LOADED_PAGE_READY = r"""expected => {
 const deep=(root,selector)=>{
   const nodes=[],pending=[root];let roots=0,elements=0;
   while(pending.length){
     if(++roots>64)return [];
     const current=pending.pop();
     nodes.push(...current.querySelectorAll(selector));
     for(const element of current.querySelectorAll('*')){
       if(++elements>8192)return [];
       if(element.shadowRoot)pending.push(element.shadowRoot);
     }
   }
   return nodes;
 };
 const markers=Array.from(document.querySelectorAll('[data-epc-pair]'))
   .filter(node=>node.dataset.epcPair===expected.owner);
 if(markers.length!==1)return false;
 const pair=markers[0].closest('.epc-workspace-pair');
 if(!pair || !pair.isConnected)return false;
 const panels=deep(pair,'.report-preview');
 if(panels.length!==1 || panels[0]._previewState?.scope!==expected.scope)return false;
 const figures=deep(panels[0],'figure[data-index="'+expected.index+'"]');
 if(figures.length!==1)return false;
 const images=deep(figures[0],'img');
 if(images.length!==1)return false;
 const image=images[0],src=image.getAttribute('src'),style=getComputedStyle(image);
 const rect=image.getBoundingClientRect();
 return image.isConnected && image.getClientRects().length>0 && rect.width>0 && rect.height>0
   && style.visibility!=='hidden' && style.visibility!=='collapse' && style.display!=='none'
   && /^data:image\/jpeg;base64,.+/.test(src||'') && image.currentSrc===src
   && image.complete===true && image.naturalWidth>0 && image.naturalHeight>0;
}"""


def loaded_page(pair,index):
    deadline=time.monotonic()+5
    expected=pair.evaluate("""pair => {
 const deep=(root,selector)=>{
   const nodes=[],pending=[root];let roots=0,elements=0;
   while(pending.length){
     if(++roots>64)return [];
     const current=pending.pop();
     nodes.push(...current.querySelectorAll(selector));
     for(const element of current.querySelectorAll('*')){
       if(++elements>8192)return [];
       if(element.shadowRoot)pending.push(element.shadowRoot);
     }
   }
   return nodes;
 };
      const markers=pair.querySelectorAll('[data-epc-pair]');
      const panels=deep(pair,'.report-preview');
      if(markers.length!==1 || panels.length!==1 || !panels[0]._previewState?.scope)
        throw Error('Expected one current preview owner and scope');
      return {owner:markers[0].dataset.epcPair,scope:panels[0]._previewState.scope};
    }""",timeout=5000)
    expected['index']=index
    # Playwright expect's prior default was 5 seconds per assertion. This one
    # combined wait uses the same 5-second bound, with no post-timeout retry.
    remaining=(deadline-time.monotonic())*1000
    if remaining<=0:
        raise AssertionError('Current preview readiness deadline expired')
    pair.page.wait_for_function(_LOADED_PAGE_READY,arg=expected,timeout=remaining)
    check(f'loaded preview page {index+1}',True)


def finalized_draft_match(page, key):
    page.wait_for_function("""key => {
        const ack=document.querySelector('[data-qa-expense-draft-ack]');
        const app=document.querySelector('[data-testid="stApp"]');
        if (!ack || !app || app.getAttribute('data-test-script-state')!=='notRunning') return false;
        try {return JSON.parse(ack.dataset.matches||'{}')[key]===true;}
        catch (_) {return false;}
    }""", arg=key, timeout=30000)


def tabletop_reference(page, pair, title, name):
    expect(pair).to_have_attribute('data-epc-active','true')
    heading=pair.locator('.epc-context-title')
    expect(heading).to_have_text(title)
    expect(heading).to_be_visible()
    observed=pair.evaluate("""pair=>{
        const ref=pair.querySelector('.epc-workspace-reference');
        const title=ref.querySelector('.epc-context-title');
        const box=ref.getBoundingClientRect(), label=title.getBoundingClientRect();
        const hit=document.elementFromPoint(label.left+label.width/2,label.top+label.height/2);
        return {reference:box.toJSON(),title:label.toJSON(),
            unobscured:Boolean(hit&&title.contains(hit)),
            hidden:[...pair.closest('.epc-workspace').querySelectorAll('.epc-workspace-pair:not([data-epc-active="true"]) .epc-workspace-reference')]
                .map(node=>({display:getComputedStyle(node).display,rects:node.getClientRects().length}))};
    }""")
    check(name+' upper title fits active reference',
          observed['title']['top']>=observed['reference']['top'] and
          observed['title']['bottom']<=observed['reference']['bottom'] and observed['unobscured'],observed)
    # A hidden wrapper alone was insufficient: Streamlit child visibility
    # overrides leaked an inactive Mileage caption across the receipt preview.
    check(name+' inactive reference descendants cannot overlap active source',
          all(x['display']=='none' and x['rects']==0 for x in observed['hidden']),observed)




def preview_diagnostics(page):
    """Bounded geometry/readiness only; never receipt bytes or entered values."""
    return page.evaluate("""() => {
      const deep=(root,selector)=>{
        const nodes=[...root.querySelectorAll(selector)];
        for (const element of root.querySelectorAll('*'))
          if (element.shadowRoot) nodes.push(...deep(element.shadowRoot,selector));
        return nodes;
      };
      const rect=node=>node?.getBoundingClientRect().toJSON()||null;
      const root=document.querySelector('.epc-workspace');
      const draft=document.querySelector('[data-qa-expense-draft-ack]');
      return {mode:root?.dataset.epcMode,root:rect(root),rootScroll:root?.scrollTop,
        draft:draft?{ready:draft.dataset.ready,fullRun:draft.dataset.fullRun,
                     matches:JSON.parse(draft.dataset.matches)}:null,
        viewport:{width:innerWidth,height:innerHeight},
        pairs:[...document.querySelectorAll('.epc-workspace-pair')].slice(0,24).map(pair=>{
          const panel=deep(pair,'.report-preview')[0];
          const state=panel?._previewState;
          let sent=null;
          try {const value=JSON.parse(state?.sent||'null');
            if(value) sent={visible:value.visible,pages:value.pages?.slice(0,2),dpi:value.dpi,generation:value.generation};
          } catch (_) {}
          return {id:pair.querySelector('[data-epc-pair]')?.dataset.epcPair,
            active:pair.dataset.epcActive,pair:rect(pair),
            reference:rect(pair.querySelector('.epc-workspace-reference')),panel:rect(panel),
            state:state?{page:state.page,visible:state.visible,sent,scope:state.scope,restore:state.restore}:null,
            images:deep(pair,'.report-preview figure').slice(0,2).map(figure=>{
              const image=figure.querySelector('img');return {index:figure.dataset.index,
                loaded:Boolean(image?.complete&&image.naturalWidth>0),width:image?.naturalWidth,height:image?.naturalHeight};
            }),
            acknowledgments:[...pair.querySelectorAll('[data-qa-preview-ack]')].slice(-2).map(node=>({
              key:node.dataset.qaPreviewAck,count:node.dataset.count,pages:node.dataset.requestPages}))};
        })};
    }""")


def scroll_preview_to_page(pair, index):
    """Move through actual source/output pages using natural scrolling."""
    pair.locator('.report-preview-scroll').evaluate("""(scroll,index)=>{
        const figure=scroll.querySelector('figure[data-index="'+index+'"]');
        if (!figure) throw Error('Expected real preview page not present');
        scroll.scrollTop=figure.offsetTop-scroll.offsetTop+12;
        scroll.dispatchEvent(new Event('scroll',{bubbles:true}));
    }""",index)
    expect(pair.locator('.report-preview-position')).to_have_text(
        re.compile(r'^'+str(index+1)+r' /'),timeout=30000)


def preview_position(pair):
    return pair.locator('.report-preview').evaluate("""panel=>({
        page:panel._previewState.page,
        offset:panel._previewState.offset,scope:panel._previewState.scope,
        scrollTop:panel.querySelector('.report-preview-scroll').scrollTop,
        label:panel.querySelector('.report-preview-position').textContent
    })""")


def pane_changes_around_scroll(packet, index, back, name):
    """The space above the preview changes in the same moment as the reader scrolls."""
    moments = packet.locator('[class*="st-key-epc_preview_slot_"]').evaluate("""async (slot,[panel,index,back])=>{
        const scroll=panel.querySelector('.report-preview-scroll');
        const seen=()=>({height:scroll.clientHeight,scrollTop:scroll.scrollTop,
            label:panel.querySelector('.report-preview-position').textContent});
        const read=index=>{
            const figure=scroll.querySelector('figure[data-index="'+index+'"]');
            scroll.scrollTop=figure.offsetTop-scroll.offsetTop+12;
            scroll.dispatchEvent(new Event('scroll',{bubbles:true}));
            return seen();
        };
        const settled=()=>new Promise(resolve=>setTimeout(()=>resolve(seen()),900));
        const scrolled=read(index);
        slot.style.marginTop='3px';
        const afterChange=await settled();
        // This observer hears of the size after the preview's own, and scrolls
        // before the preview handles the size in the next frame.
        const scrolledBack=new Promise((resolve,reject)=>{
            const observer=new ResizeObserver(()=>{
                if (scroll.clientHeight===scrolled.height) {observer.disconnect();resolve(read(back));}
            });
            observer.observe(scroll);
            setTimeout(()=>reject(Error('The preview pane did not take its former size again')),10000);
        });
        slot.style.marginTop='';
        return [scrolled,afterChange,await scrolledBack,await settled()];
    }""",[packet.locator('.report-preview').element_handle(),index,back])
    heights=[moment['height'] for moment in moments]
    for when, page, (before, after) in (('right after',index,moments[:2]),('just before',back,moments[2:])):
        check(f'{name} pane that changes its size {when} a scroll keeps the page of the reader',
              heights[0]==heights[2]==heights[3]!=heights[1]
              and abs(before['scrollTop']-after['scrollTop'])<=3
              and before['label']==after['label'] and after['label'].startswith(f'{page+1} /'),
              {'before':before,'after':after,'heights':heights})


def active_section(page, pair):
    pair.evaluate("""pair=>{const root=pair.closest('.epc-workspace');
        root.scrollTop+=pair.getBoundingClientRect().top-root.getBoundingClientRect().top+80;}
    """)
    expect(pair).to_have_attribute('data-epc-active','true')


def inspect_downloads(page, packet, name):
    packet.get_by_text('Other file and email options',exact=True).click()
    saved = {}
    for label, suffix in (('Download completed Excel report','xlsx'),('Download combined PDF packet','pdf')):
        with page.expect_download() as operation:
            packet.get_by_role('button',name=label,exact=True).click()
        download = operation.value
        path = OUT / f'{name}-actual-expense.{suffix}'
        download.save_as(path)
        saved[suffix] = path.read_bytes()
    workbook = load_workbook(BytesIO(saved['xlsx']),data_only=False)
    form=workbook['EXPENSE REIMBURSEMENT']
    check(name+' actual workbook preserves split lines and editable formulas',
          [form[f'H{row}'].value for row in (24,25,26)]==[13.25,11.25,24.5]
          and form['Q60'].value=='=H18+H39+H59'
          and form['C24'].value=='Unblurred synthetic expense correction'
          and form['C25'].value=='Synthetic split second reimbursement line',
          {'amounts':[form[f'H{row}'].value for row in (24,25,26)],'total_formula':form['Q60'].value})
    check(name+' each two-page receipt attached once despite split',len(workbook['RECEIPTS']._images)==4)
    with fitz.open(stream=saved['pdf'],filetype='pdf') as document:
        check(name+' real packet starts with signed form then original receipt pages',
              len(document)==5 and 'REIMBURSEMENT OF EXPENSES' in document[0].get_text()
              and 'Synthetic Employee' in document[0].get_text()
              and '49.00' in document[0].get_text()
              and all('Receipt 1 of 2' in document[i].get_text() for i in (1,2))
              and all('Receipt 2 of 2' in document[i].get_text() for i in (3,4)),
              {'pages':len(document),'expected_total':'49.00'})
    EVIDENCE.setdefault('generated_artifacts',{})[name]={suffix:sha256(raw).hexdigest() for suffix,raw in saved.items()}


def packet_journey(page, first, name):
    # Finish the existing split using normal controls, then invoke the actual
    # production generation button. The fixture calls the genuine builder.
    description=first.get_by_label('Description / business purpose *',exact=True)
    description.first.press('Tab')
    description.nth(1).fill('Synthetic split second reimbursement line')
    description.nth(1).press('Tab')
    amount=first.get_by_label('Reimbursable amount *',exact=True).nth(1)
    amount.fill('11.25');amount.press('Tab')
    confirmation='I confirm this generated signature represents me and will review it again before sending the Outlook draft.'
    set_toggle(page,confirmation,True,name+' generated signature')
    # Keep the edits above rapid. One post-batch server receipt distinguishes
    # checked/client values from the canonical draft completing its full run.
    draft_ack=page.locator('[data-qa-expense-draft-ack]')
    expect(draft_ack).to_have_attribute('data-ready','true')
    check(name+' rapid edits acknowledged in canonical draft',True,
          {'full_run':draft_ack.get_attribute('data-full-run'),
           'matches':json.loads(draft_ack.get_attribute('data-matches'))})
    generate=page.get_by_role('button',name='Generate expense report and email draft',exact=True)
    expect(generate).to_be_enabled()
    generate.click()
    page.get_by_text('Synthetic expense generation count: 1',exact=True).wait_for(timeout=150000)
    packet=page.locator('.st-key-epc_pair_expense_packet')
    packet.scroll_into_view_if_needed()
    packet.locator('img[alt="Generated expense packet — page 1"]').wait_for(timeout=30000)
    loaded_page(packet,0)
    inspect_downloads(page,packet,name)
    scroll_preview_to_page(packet,1)
    expect(packet.locator('.report-preview-position')).to_have_text('2 / 5')
    expect(packet.locator('[data-qa-preview-ack]')).to_have_attribute('data-request-pages',re.compile(r'(^|,)1(,|$)'))
    loaded_page(packet,1)
    pane_changes_around_scroll(packet,2,1,name+' packet')
    loaded_page(packet,1)
    before=preview_position(packet)
    app_runs=page.get_by_text(re.compile(r'^Synthetic full app runs:')).text_content()
    # Receipt inspection is deliberate navigation in the SAME ordered editor.
    # No synthetic compare control or fabricated packet is added to the app.
    inject(page,[{'x':0,'y':0,'width':1440,'height':420},{'x':0,'y':440,'width':1440,'height':560}]);mode(page,'tabletop')
    active_section(page,packet)
    tabletop_reference(page,packet,'Generated expense packet',name+' packet')
    loaded_page(packet,1)
    page.screenshot(path=str(OUT/f'{name}-actual-packet-tabletop.png'))
    active_section(page,first)
    tabletop_reference(page,first,'Receipt 1',name+' temporary receipt inspection')
    loaded_page(first,1)
    active_section(page,packet)
    tabletop_reference(page,packet,'Generated expense packet',name+' packet return')
    loaded_page(packet,1)
    inject(page,None);mode(page,'wide')
    after=preview_position(packet)
    check(name+' temporary source inspection restores exact generated packet view',
          all(before[key]==after[key] for key in ('page','scope','label'))
          and abs(before['offset']-after['offset'])<=3
          and abs(before['scrollTop']-after['scrollTop'])<=3,{'before':before,'after':after})
    check(name+' packet and receipt view changes cause no full rerun or generation',
          app_runs==page.get_by_text(re.compile(r'^Synthetic full app runs:')).text_content()
          and page.get_by_text('Synthetic expense generation count: 1',exact=True).count()==1)
    page.screenshot(path=str(OUT/f'{name}-actual-packet-wide.png'))
    phone_resize_before_adapter(page, packet, name+'-packet')
    # A real content correction still invalidates the old generated files.
    edited=first.get_by_label('Reimbursable amount *',exact=True).first
    edited.fill('12.25');edited.press('Tab')
    expect(packet).to_have_count(0)
    expect(page.get_by_role('button',name='Download combined PDF packet',exact=True)).to_have_count(0)
    check(name+' substantive edit withholds obsolete packet without regenerating',
          page.get_by_text('Synthetic expense generation count: 1',exact=True).count()==1)



def phone_resize_before_adapter(page, pair, name):
    """Hold one real layout transition so both engines probe the pre-measure frame."""
    original = dict(page.viewport_size)
    reference = pair.locator('.epc-workspace-reference')
    expect(reference).to_be_visible()
    page.evaluate("""() => new Promise(resolve => {
        const frame = window.requestAnimationFrame;
        const cancel = window.cancelAnimationFrame;
        const held = new Map();
        let released = false;
        window.requestAnimationFrame = callback => {
            const id = frame.call(window, stamp => {
                if (released) callback(stamp);
                else held.set(id, callback);
            });
            return id;
        };
        window.cancelAnimationFrame = id => {held.delete(id); cancel.call(window, id);};
        window.__qaReleaseExpenseFrames = () => {
            released = true;
            window.requestAnimationFrame = frame;
            window.cancelAnimationFrame = cancel;
            for (const callback of held.values()) frame.call(window, callback);
            delete window.__qaReleaseExpenseFrames;
        };
        // Drain callbacks queued before the hook at the original desktop
        // size. Any new measurement they enqueue runs through the hook.
        frame.call(window, () => frame.call(window, resolve));
    })""")
    try:
        page.set_viewport_size({'width':390,'height':844})
        observed = pair.evaluate("""pair => {
            const box = selector => pair.querySelector(selector).getBoundingClientRect().toJSON();
            return {mode:pair.closest('.epc-workspace').dataset.epcMode,
                row:box('.epc-workspace-row'), editor:box('.epc-editor-column'),
                preview:box('.epc-workspace-reference')};
        }""")
        reference.evaluate("node=>node.scrollIntoView({block:'start',inline:'nearest'})")
        page.screenshot(path=str(OUT/f'{name}-phone-before-adapter.png'))
        row, editor, preview = (observed[key] for key in ('row','editor','preview'))
        check(name+' native phone resize wins while adapter still reports wide',
              observed['mode']=='wide' and row['width']>240
              and all(abs(box['left']-row['left'])<=1 and abs(box['width']-row['width'])<=1
                      for box in (editor,preview))
              and preview['top']>=editor['bottom']-1, observed)
    finally:
        page.evaluate('() => window.__qaReleaseExpenseFrames?.()')
        try:
            mode(page,'compact')
        finally:
            page.set_viewport_size(original)
            mode(page,'wide')


def portrait_continuity(page, first, name):
    """Exercise real Expense fields beside their source through portrait reflow."""
    original = dict(page.viewport_size)
    field = first.get_by_label('Description / business purpose *', exact=True).first
    expect(field).to_be_focused()
    before = field.evaluate("""node => {
        window.__expensePortraitField = node;
        return {value:node.value,start:node.selectionStart,end:node.selectionEnd};
    }""")
    source_before = preview_position(first)
    try:
        for width, height in ((669,885),(885,669),(669,420),(390,844),(320,700),(669,885)):
            page.set_viewport_size({'width':width,'height':height})
            mode(page,'compact' if width < 600 else 'wide')
            page.wait_for_function('''() => {
                const node=window.__expensePortraitField,box=node?.getBoundingClientRect();
                return box && box.top>=0 && box.bottom<=innerHeight-7;
            }''')
            expect(field).to_be_focused()
            observed = field.evaluate("""node => ({same:node===window.__expensePortraitField,
                value:node.value,start:node.selectionStart,end:node.selectionEnd})""")
            check(name+f' portrait {width}x{height} retains exact native editing state',
                  observed.pop('same') and observed == before, observed)
            editor = first.locator('.epc-workspace-editor').bounding_box()
            reference = first.locator('.epc-workspace-reference').bounding_box()
            source_after = preview_position(first)
            check(name+f' portrait {width}x{height} keeps matching source beside editor',
                  (width < 600 or editor['x']+editor['width'] <= reference['x']+2)
                  and source_before['page']==source_after['page']
                  and source_before['scope']==source_after['scope']
                  and page.evaluate('document.documentElement.scrollWidth<=innerWidth+2'),
                  {'editor':editor,'reference':reference,'source':source_after})
            if width >= 600:
                loaded_page(first,1)
            page.screenshot(path=str(OUT/f'{name}-portrait-{width}-{height}.png'))
    finally:
        page.set_viewport_size(original)
        mode(page,'wide')


def run(browser_type,name):
    browser=browser_type.launch(headless=True)
    page=browser.new_page(viewport={'width':1440,'height':1000})
    EVIDENCE.setdefault('environments',{})[name]=browser_evidence(page,engine=name,input_method='Playwright pointer/keyboard and semantic labels; simulated fold segments')
    from workspace_wire_observations import WireObservations
    wire=WireObservations(8518)
    wire.attach(page)
    errors=[];page.on('pageerror',lambda e:errors.append(getattr(e,'stack',None) or str(e)))
    blocked=[]
    def local_request(route):
        parsed=urlparse(route.request.url)
        if parsed.scheme in {'blob','data'} or (parsed.hostname=='127.0.0.1' and parsed.port==8518):
            route.continue_()
        else:
            blocked.append(parsed.scheme+':'+(parsed.hostname or 'external'))
            route.abort()
    page.context.route('**/*',local_request)
    EVIDENCE.setdefault('blocked_external',{})[name]=blocked
    try:
        page.goto(URL)
        mode(page,'wide')
        pairs=page.locator('.epc-workspace-pair:has([data-epc-pair^="expense_receipt_"])')
        expect(pairs).to_have_count(2)
        first=pairs.nth(0);second=pairs.nth(1)
        first.scroll_into_view_if_needed()
        expect(first.get_by_text('Preview · 2 pages',exact=True)).to_be_visible()
        loaded_page(first,0)
        set_toggle(first,'Split this receipt into multiple reimbursement lines',True,name+' receipt split')
        # A checked toggle precedes the new split editor's completed full run.
        # In Chromium39078873458 the amount edit began in that transition;
        # the retained wire/receipt has only two full runs and no amount ack.
        # Establish the actual two-line editor before its first amount edit.
        # Keep the later deliberate rapid/unblurred edit batch unchanged.
        expect(first.get_by_label('Reimbursable amount *',exact=True)).to_have_count(2)
        finalized_draft_match(page,'split')
        check(name+' completed draft contains split before entering its line amounts',True)
        amount=first.get_by_label('Reimbursable amount *',exact=True).first
        amount.fill('13.25');amount.press('Tab')
        # Native blur queues the complete expense editor rerun. Navigating a
        # lazy receipt raster before this accepted edit is acknowledged can
        # interleave a stale source fragment with the full response (WebKit
        # first-attempt run 38606086144). Wait for the actual server-side
        # synthetic edit receipt and completed render, not a fixed sleep or a
        # retry of the preview assertion. Do not substitute UI input_value.
        finalized_draft_match(page,'first_amount')
        check(name+' first amount acknowledged by finalized expense draft before receipt navigation', True)
        source=first.locator('.epc-workspace-reference')
        editor=first.locator('.epc-workspace-editor')
        bounds={'editor':editor.bounding_box(),'source':source.bounding_box()}
        check(name+' expense fields left of original source',bounds['editor']['x']<bounds['source']['x'],bounds)
        check(name+' no report-preview toolbar in receipt pane',
              first.locator('.report-preview-tools, [data-action="previous"], '
                            '[data-action="next"], [data-action="enlarge"], '
                            'select[aria-label="Preview zoom"]').count()==0)
        scroll_preview_to_page(first,1)
        expect(first.locator('.report-preview-position')).to_have_text('2 / 2')
        loaded_page(first,1)
        acknowledgement=first.locator('[data-qa-preview-ack]')
        expect(acknowledgement).to_have_attribute('data-request-pages','1')
        # Scrolling pages changes only bounded raster fragments.
        counter=page.get_by_text(re.compile(r'^Synthetic full app runs:')).text_content()
        fragment_count=acknowledgement.get_attribute('data-count')
        scroll_preview_to_page(first,0)
        expect(acknowledgement).not_to_have_attribute('data-count',fragment_count)
        expect(acknowledgement).to_have_attribute('data-request-pages','0')
        loaded_page(first,0)
        check(name+' normal preview scroll avoids full-app rerun',
              counter==page.get_by_text(re.compile(r'^Synthetic full app runs:')).text_content())
        scroll_preview_to_page(first,1)
        expect(acknowledgement).to_have_attribute('data-request-pages','1')
        loaded_page(first,1)
        inject(page,[{'x':0,'y':0,'width':640,'height':1000},{'x':672,'y':0,'width':768,'height':1000}]);mode(page,'book')
        pane=first.locator('.report-preview').bounding_box()
        scroll_accessible=first.locator('.report-preview-scroll').evaluate(
            'node=>node.clientHeight>0 && node.scrollHeight>node.clientHeight')
        # A normally scrolling document may extend below the fold; unlike the
        # removed enlargement modal, it need not fit its full height onscreen.
        check(name+' book preview clears fold and all pages remain scroll-reachable',
              pane['x']>=678 and pane['x']+pane['width']<=1440 and
              pane['y']>=0 and pane['y']<1000 and scroll_accessible,
              {'pane':pane,'scroll_accessible':scroll_accessible})
        expect(first.locator('.report-preview-position')).to_have_text('2 / 2')
        description=first.get_by_label('Description / business purpose *',exact=True).first
        description.fill('Unblurred synthetic expense correction')
        description.evaluate('node=>{node.setSelectionRange(4,9);window.__qaExpenseDescriptionNode=node;}')
        def description_state():
            return description.evaluate("""node=>({value:node.value,start:node.selectionStart,end:node.selectionEnd,
                same_node:node===window.__qaExpenseDescriptionNode,connected:node.isConnected,
                focused:document.activeElement===node})""")
        current=description_state()
        check(name+' focused native expense description baseline',
              current['same_node'] and current['focused'],current)
        run_receipt=page.get_by_text(re.compile(r'^Synthetic full app runs:'))
        generation_receipt=page.get_by_text(re.compile(r'^Synthetic expense generation count: \d+$'))
        resize_runs=run_receipt.inner_text()
        resize_generation=generation_receipt.inner_text()
        check(name+' resize starts before expense package generation',
              resize_generation=='Synthetic expense generation count: 0',resize_generation)
        page.screenshot(path=str(OUT/f'{name}-expense-book.png'))
        inject(page,[{'x':0,'y':0,'width':1440,'height':420},{'x':0,'y':440,'width':1440,'height':560}]);mode(page,'tabletop')
        after=description_state()
        check(name+' tabletop retains exact native expense editor and unblurred selection',
              current==after,{'before':current,'after':after})
        expect(first.locator('.report-preview-position')).to_have_text('2 / 2')
        tabletop_reference(page,first,'Receipt 1',name)
        loaded_page(first,1)
        expect(page.get_by_test_id('stApp')).to_have_attribute('data-test-script-state','notRunning')
        after=description_state()
        check(name+' same expense editor survives settled tabletop reference',
              current==after,{'before':current,'after':after})
        after_runs,after_generation=run_receipt.inner_text(),generation_receipt.inner_text()
        check(name+' expense layout transition avoids full reruns and package generation',
              after_runs==resize_runs and after_generation==resize_generation,
              {'full_runs_before':resize_runs,'full_runs_after':after_runs,
               'generation_before':resize_generation,'generation_after':after_generation})
        page.screenshot(path=str(OUT/f'{name}-expense-tabletop.png'))
        pane=first.locator('.report-preview').bounding_box()
        clip=first.locator('.epc-workspace-reference').bounding_box()
        # The upper segment clips a potentially long scrollable preview; the
        # visible reference boundary, not the entire inner document, must fit.
        check(name+' visible tabletop preview stays in upper segment',
              clip['y']>=0 and clip['y']+clip['height']<=414+2 and
              pane['x']>=clip['x']-2 and pane['y']>=clip['y']-2,
              {'pane':pane,'visible_clip':clip})
        expect(first.locator('.report-preview-position')).to_have_text('2 / 2')
        page.locator('.epc-workspace').evaluate("root=>{const n=root.querySelectorAll('.epc-workspace-pair')[1];root.scrollTop+=n.getBoundingClientRect().top-root.getBoundingClientRect().top+80;}")
        expect(second).to_have_attribute('data-epc-active','true')
        tabletop_reference(page,second,'Receipt 2',name)
        loaded_page(second,0)
        check(name+' second receipt shows its own source',second.locator('.epc-workspace-reference').is_visible())
        inject(page,None);mode(page,'wide')
        expect(amount).to_have_value('13.25')
        check(name+' split preserved',first.get_by_label('Split this receipt into multiple reimbursement lines',exact=True).is_checked())
        portrait_continuity(page,first,name)
        phone_resize_before_adapter(page,first,name+'-receipt')
        packet_journey(page,first,name)
        mileage=browser.new_page(viewport={'width':1180,'height':820})
        wire.attach(mileage)
        mileage.goto(URL+'?mileage_only=1');mode(mileage,'wide')
        check(name+' mileage-only has no fabricated receipt',mileage.locator('[data-epc-pair^="expense_receipt_"]').count()==0)
        set_toggle(mileage,'Include reimbursable business mileage',True,name+' mileage')
        expect(mileage.get_by_label('Business miles *',exact=True)).to_be_visible()
        check(name+' mileage-only has actual trip review',mileage.get_by_text('Current trips and reimbursement',exact=True).count()==1)
        mileage.screenshot(path=str(OUT/f'{name}-mileage-only.png'))
        from workspace_touch_acceptance import exercise_touch_targets
        EVIDENCE.setdefault('touch_targets',{})[name]=exercise_touch_targets(page,output=OUT,name=name)
        from workspace_text_acceptance import exercise_larger_text
        EVIDENCE.setdefault('larger_text',{})[name]=exercise_larger_text(page,first.get_by_label('Reimbursable amount *',exact=True).first,output=OUT,name=name)
        check(name+' no browser errors',not errors,errors)
        check(name+' zero external browser requests',not blocked,blocked)
    except Exception:
        try:
            EVIDENCE.setdefault('failure_diagnostics',{})[name]=preview_diagnostics(page)
            page.screenshot(path=str(OUT/f'{name}-failure.png'))
        except Exception as capture_error:
            EVIDENCE.setdefault('failure_capture_errors',{})[name]=str(capture_error)[:500]
        raise
    finally:
        (OUT/f'{name}-wire.json').write_text(json.dumps(wire.snapshot(),indent=2))
        browser.close()


def main():
    renderer=shutil.which('libreoffice') or shutil.which('soffice')
    if not renderer: raise RuntimeError('Expense actual-output browser acceptance requires LibreOffice Calc')
    EVIDENCE['renderer']=subprocess.check_output([renderer,'--version'],text=True).strip()
    EVIDENCE['output_builder']='app.expense_report.build_expense_package'
    with tempfile.TemporaryDirectory(prefix='expense-adaptive-synthetic-') as temp:
        (Path(temp)/'.synthetic-expense-fixture').write_text('synthetic-only')
        env=dict(os.environ,**{key:value for key,value in dotenv_values(ROOT/'.env.example').items() if value is not None})
        env.update(EPC_DATA_DIR=temp,ANTHROPIC_API_KEY='test-key-not-used',SMARTSHEET_API_MODE='disabled',PDF_BACKEND='libreoffice')
        with (OUT/'streamlit.log').open('w') as log:
            process=subprocess.Popen([sys.executable,'-m','streamlit','run','tests/fixtures/workspaces/expense_app.py','--server.address','127.0.0.1','--server.port','8518','--server.headless','true','--browser.gatherUsageStats','false'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(100):
                    if process.poll() is not None:raise RuntimeError('Synthetic expense fixture stopped')
                    try:
                        with urllib.request.urlopen(URL+'/_stcore/health',timeout=1) as result:
                            if result.status==200:break
                    except OSError:pass
                    time.sleep(.1)
                failures=[]
                with sync_playwright() as p:
                    for browser_type,name in ((p.chromium,'chromium'),(p.webkit,'playwright-webkit')):
                        try:
                            run(browser_type,name)
                        except Exception as exc:
                            # Independent fresh first attempts; preserve failures
                            # while allowing the other engine to collect evidence.
                            failures.append({'engine':name,'error':str(exc),'traceback':traceback.format_exc()})
                EVIDENCE['failures']=failures
                if failures:
                    raise AssertionError('Expense browser acceptance failed: '+', '.join(failure['engine'] for failure in failures))
            finally:
                process.terminate();process.wait(timeout=15)
                evidence=Path(temp)/'evidence'
                if evidence.exists(): shutil.copytree(evidence,OUT/'actual-packets',dirs_exist_ok=True)
                (OUT/'results.json').write_text(json.dumps(EVIDENCE,indent=2))


if __name__=='__main__':main()
