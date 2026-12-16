"""Real Monthly app DOM, actual generated previews, synthetic data only.

This starts the production QA/guided workflow on localhost:8520, using fresh
cookie namespaces in one ephemeral data root. It does not visit Render. Both
engines run once; failures retain screenshots, measured DOM and status evidence.
No retry-until-green, fake preview, source-only assertion or hardware claim.
"""
from __future__ import annotations

import hashlib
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
from urllib.parse import urlparse
import urllib.request

from playwright.sync_api import expect, sync_playwright
from qa_device_metadata import browser_evidence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.workspace_browser_observations import CLIENT_INIT, CLIENT_SNAPSHOT
from scripts.monthly_sequential_navigation import navigate_sections, section_order
from scripts import qa_monthly_live as live
OUT = ROOT / "test-artifacts" / "monthly-adaptive"
URL = "http://127.0.0.1:8520"
ACTIVITY = ".st-key-epc_pair_monthly_activity"
SCORECARDS = ".st-key-epc_pair_monthly_scorecards"
EMPTY = ".st-key-epc_pair_monthly_mbcx"
TOLERANCE = 4  # CSS pixels, after two animation frames and actual mode acknowledgment.
REPORT = {
    "synthetic_only": True,
    "actual_workflow": "monthly_report_testing_ui.render -> render_guided_workflow",
    "fixture": "unchanged production known-value prepare, then real editor edits",
    "native_preview": "production section jobs, DOCX/PDF conversion and raster store",
    "posture_evidence": "injected segment geometry; not physical hardware/Safari",
    "tolerance_css_px": TOLERANCE,
    "browsers": {},
    "checks": [],
}

# Traverse component shadow roots for diagnostics; Playwright locators already
# pierce open shadow roots, but ordinary document.querySelector does not.
DEEP = """function deep(root,selector) {
 const result=[...root.querySelectorAll(selector)];
 for(const node of root.querySelectorAll('*')) if(node.shadowRoot)
   result.push(...deep(node.shadowRoot,selector));
 return result;
} """


def check(browser, name, passed, detail=None):
    REPORT["checks"].append({"browser": browser, "name": name,
                             "passed": bool(passed), "detail": detail})
    print(("PASS " if passed else "FAIL ") + browser + " " + name, flush=True)
    if not passed:
        raise AssertionError(name + ": " + str(detail))


def set_checkbox(container, label, selected, browser):
    control = container.get_by_role("checkbox", name=label, exact=True)
    # The locked Streamlit runtime wraps its semantic input in React Aria
    # VisuallyHidden. Click the visible semantic label just as a user does;
    # direct check() targets the clipped input and scrolls to the wrong box.
    target = control.locator("xpath=ancestor::label[1]")
    target.scroll_into_view_if_needed()
    observed = control.evaluate("""node => {
      const label=node.closest('label'), rect=label.getBoundingClientRect();
      const hit=document.elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2);
      return {input:node.getBoundingClientRect().toJSON(),label:rect.toJSON(),
        parentClip:getComputedStyle(node.parentElement).clip,
        hitTag:hit?.tagName,labelOwnsHit:Boolean(hit&&label.contains(hit))};
    }""")
    if control.is_checked() != selected:
        target.click()
    expect(control).to_be_checked(checked=selected)
    check(browser, "normal label pointer sets " + label, control.is_checked() == selected, observed)


def exercise_site_selection(page, browser):
    """Real pointer and keyboard input must change the server-selected sites.

    The public Cloud Browser observed a label click with no state transition
    while Space worked. This runs actual Playwright mouse input once in each
    engine; no DOM click(), state injection or retry/fallback can mask failure.
    """
    north = page.get_by_role("checkbox", name="Demo North", exact=True)
    south = page.get_by_role("checkbox", name="Demo South", exact=True)
    activity = page.get_by_role("textbox", name="Activity summary", exact=True)
    original = activity.input_value()
    disclosure = page.get_by_text("Change report sites", exact=True)
    label = south.locator("xpath=ancestor::label[1]")
    if not label.is_visible() and disclosure.count():
        disclosure.click()
    label.scroll_into_view_if_needed()
    page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')
      ?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=45000)
    expect(north).to_be_checked()
    expect(south).to_be_checked()
    diagnostics = south.evaluate("""node => {
      const label=node.closest('label'), rect=label.getBoundingClientRect();
      const hit=document.elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2);
      window.__siteSelectionEvents=[];
      const events=['pointerdown','pointerup','mousedown','mouseup','click','keydown','keyup','focusin'];
      const listener=event=>{
        if(window.__siteSelectionEvents.length<30) window.__siteSelectionEvents.push({
          type:event.type,trusted:event.isTrusted,target:event.target.tagName,
          pointerType:event.pointerType||'',key:event.key||'',checked:node.checked});
      };
      for(const type of events) label.addEventListener(type,listener,true);
      window.__siteSelectionCleanup=()=>{for(const type of events) label.removeEventListener(type,listener,true);};
      return {checked:node.checked,disabled:node.disabled,input:node.getBoundingClientRect().toJSON(),
        label:rect.toJSON(),parentClip:getComputedStyle(node.parentElement).clip,
        hitTag:hit?.tagName,labelOwnsHit:Boolean(hit&&label.contains(hit)),
        pressable:label.getAttribute('data-react-aria-pressable')};
    }""")
    REPORT["browsers"].setdefault(browser, {})["site_selection"] = diagnostics
    try:
        # The disclosure and report/preview reruns can move the label after a
        # saved coordinate is sampled. Click the ACTUAL live label once using
        # Playwright's native pointer actionability/geometry, not DOM click(),
        # not a cached pixel, and never a retry/fallback to keyboard input.
        # An earlier failed main artifact showed the old y=505 sample versus
        # the same site at y=638 in its screenshot, with zero label events.
        expect(label).to_be_visible()
        label.click()
        expect(south).not_to_be_checked()
        expect(page.locator(".st-key-monthly_report_identity_sites")).to_contain_text("Site: Demo North", timeout=45000)
        expect(activity).to_have_count(0)
        check(browser, "native mouse unchecks a site and the server opens its exact single-site selection", True)
        # Move to a genuine unselected widget state using normal browser
        # pointer actions. A single label click must then start that site;
        # no synthetic session-state patch or keyboard fallback is permitted.
        north_label = north.locator("xpath=ancestor::label[1]")
        north_label.click()
        expect(north).not_to_be_checked()
        expect(page.get_by_text("Select at least one site to continue.", exact=True)).to_be_visible(timeout=45000)
        check(browser, "both sites can be deselected by native pointer", True)
        label.click()
        expect(south).to_be_checked()
        expect(north).not_to_be_checked()
        expect(page.locator(".st-key-monthly_report_identity_sites")).to_contain_text("Site: Demo South", timeout=45000)
        check(browser, "one native label click starts from zero selected sites", True)
        north_label.click()
        expect(north).to_be_checked()
        expect(south).to_be_checked()
        expect(page.locator(".st-key-monthly_report_identity_sites")).to_contain_text("Sites: Demo North; Demo South", timeout=45000)
        expect(activity).to_have_value(original, timeout=45000)
        # Deliberately exercise keyboard separately, not as a failed-click
        # fallback. Existing combined-report draft returns after restoration.
        south.press("Space")
        expect(south).not_to_be_checked()
        south.press("Space")
        expect(south).to_be_checked()
        expect(activity).to_have_value(original, timeout=45000)
        check(browser, "keyboard works independently and combined draft returns intact", True)
        capture(page, browser, "site-selection-zero-pointer-keyboard")
    finally:
        diagnostics["events"] = page.evaluate("window.__siteSelectionEvents||[]")
        diagnostics["after"] = south.evaluate("""node=>({checked:node.checked,disabled:node.disabled,
          focused:document.activeElement===node,scriptState:document.querySelector('[data-testid="stApp"]')
          ?.getAttribute('data-test-script-state')})""")
        page.evaluate("window.__siteSelectionCleanup?.()")


def frames(page):
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def mode(page, expected):
    page.wait_for_function("wanted => document.querySelector('.epc-workspace')?.dataset.epcMode===wanted",
                           arg=expected, timeout=20000)
    frames(page)


def inject(page, segments):
    page.evaluate("""segments => {
      Object.defineProperty(window,'viewport',{configurable:true,value:{segments}});
      window.dispatchEvent(new Event('resize'));
    }""", segments)


def snapshot(page, *, ready_pair=None):
    script = "wanted => {" + DEEP + """
      const rect=n=>n?.getBoundingClientRect().toJSON() || null;
      const root=document.querySelector('.epc-workspace');
      const ids={}; for(const n of document.querySelectorAll('[id]'))
        ids[n.id]=(ids[n.id]||0)+1;
      const observed = {
        mode:root?.dataset.epcMode, reason:root?.dataset.epcReason,
        viewport:{width:innerWidth,height:innerHeight},
        root:rect(root), rootScroll:root?.scrollTop,
        main:rect(document.querySelector('[data-testid="stMain"]')),
        nav:rect(document.querySelector('.st-key-monthly_report_navigation')),
        duplicateIds:Object.entries(ids).filter(([,n])=>n>1),
        pairs:[...document.querySelectorAll('.epc-workspace-pair')].map(pair=>{
          const ref=pair.querySelector('.epc-workspace-reference');
          const surface=deep(pair,'.report-preview')[0];
          const editor=pair.querySelector('.epc-workspace-editor');
          return {key:pair.querySelector('[data-epc-pair]')?.dataset.epcPair,
            active:pair.dataset.epcActive,pair:rect(pair),reference:rect(ref),
            editor:rect(editor),stickyTop:ref?parseFloat(getComputedStyle(ref).top):null,
            surface:rect(surface),status:deep(pair,'.report-preview-status')[0]?.textContent,
            page:deep(pair,'.report-preview-position')[0]?.textContent,
            images:deep(pair,'.report-preview img').map(n=>({alt:n.alt,loaded:n.complete&&n.naturalWidth>0,
              width:n.naturalWidth,height:n.naturalHeight})),
            heading:pair.querySelector('[data-epc-title]')?.dataset.epcTitle};
        }),
        qaStatus:[...document.querySelectorAll('[data-testid="stCaptionContainer"]')]
          .map(n=>n.textContent).filter(t=>/^(QA |Current fixture:|Monthly DOM )/.test(t)),
        alerts:[...document.querySelectorAll('[data-testid="stAlert"]')].map(n=>n.textContent),
        inputCount:[...document.querySelectorAll('textarea')].filter(n=>n.getAttribute('aria-label')==='Activity summary').length
      };
      if (wanted) {
        const target=observed.pairs.find(pair=>pair.key===wanted);
        if (!target?.surface || !target.images.some(image=>image.loaded)) return false;
      }
      return observed;
    }"""
    if ready_pair is not None:
        # A fragment may replace image nodes after current_image returns.
        # Wait and capture the same real DOM state atomically, within the
        # existing image-ready ceiling, rather than sampling a loading gap.
        handle = page.wait_for_function(script, arg=ready_pair, timeout=20000)
        try:
            return handle.json_value()
        finally:
            handle.dispose()
    return page.evaluate(script, None)


def capture(page, name, label, *, ready_pair=None):
    observed = snapshot(page, ready_pair=ready_pair)
    observed["runtime_observations"] = page.evaluate(CLIENT_SNAPSHOT)
    REPORT["browsers"].setdefault(name, {}).setdefault("states", {})[label] = observed
    page.screenshot(path=str(OUT / f"{name}-{label}.png"), timeout=30000)
    (OUT / "results.json").write_text(json.dumps(REPORT, indent=2))
    return observed


def pair_state(observed, key):
    return next(p for p in observed["pairs"] if p["key"] == "monthly_" + key)


def scroll_pair(page, selector, inset=130, *, preview=False):
    # Python's notRunning receipt can precede the workspace component mounting
    # its layout classes after reload. A mode receipt alone can precede the
    # requested pair's discovery; require that row's actual CSS and surfaces
    # before this one scroll. In compact mode an
    # open preview follows the editor; moving the SECTION top into view would
    # move that preview back below the viewport.
    page.wait_for_function("""wanted => {""" + DEEP + r"""
      const pair=document.querySelector(wanted.selector);
      const root=pair?.closest('.epc-workspace');
      const mode=root?.dataset.epcMode;
      if(!['wide','book','tabletop','compact'].includes(mode))return false;
      if(!pair.classList.contains('epc-workspace-pair'))return false;
      const editor=pair.querySelector('.epc-workspace-editor');
      const reference=pair.querySelector('.epc-workspace-reference');
      const editColumn=editor?.closest('.epc-editor-column');
      const refColumn=reference?.closest('.epc-reference-column');
      const row=editColumn?.parentElement;
      if(!row||row!==refColumn?.parentElement||!row.classList.contains('epc-workspace-row'))return false;
      const rowStyle=getComputedStyle(row);
      const columns=rowStyle.gridTemplateColumns?.trim().split(/\s+/);
      if(rowStyle.display!=='grid'||columns?.length!==(['compact','tabletop'].includes(mode)?1:2))return false;
      if(!editor.getClientRects().length||editor.getBoundingClientRect().width<=0)return false;
      if(mode==='compact'){
        if(Math.abs(editColumn.getBoundingClientRect().width-row.getBoundingClientRect().width)>2)return false;
        const closed=pair.dataset.epcPreviewOpen!=='true';
        if(closed&&(getComputedStyle(refColumn).display!=='none'||reference.getClientRects().length))return false;
        if(!closed&&!reference.getClientRects().length)return false;
      }
      const scroll=mode==='tabletop'||root.dataset.epcConfined==='true'
        ?root:document.querySelector('[data-testid="stMain"]');
      if(!scroll)return false;
      let target=pair;
      if(wanted.preview&&mode==='compact'){
        if(pair.dataset.epcPreviewOpen!=='true')return false;
        target=deep(pair,'.report-preview')[0];
        if(!target||!target.getClientRects().length)return false;
      }
      const top=scroll===root?root.getBoundingClientRect().top:0;
      scroll.scrollTop+=target.getBoundingClientRect().top-top-wanted.inset;
      return true;
    }""", arg={"selector": selector, "inset": inset, "preview": preview}, timeout=20000)
    frames(page)
    if preview:
        expect(page.locator(selector).locator('.report-preview')).to_be_in_viewport(ratio=0.5)


# A decoded divider can precede the viewer's automatic selected-page mount.
# Check the intended page and its current status in the same browser evaluation.
CURRENT_IMAGE_READY = r"""
 const pair=document.querySelector(wanted.selector);
 if (!pair) return false;
 let images=deep(pair,'.report-preview img');
 if (wanted.selected_page != null) {
   const status=deep(pair,'.report-preview-status')[0]?.textContent || '';
   const position=deep(pair,'.report-preview-position')[0]?.textContent || '';
   if (!/^Current · [1-9]\d* pages?$/.test(status) ||
       !position.startsWith(wanted.selected_page + ' /')) return false;
   images=deep(pair,'.report-preview figure[data-index="' +
     (wanted.selected_page - 1) + '"] img');
 }
 return images.some(n=>n.complete && n.naturalWidth>0);
"""


def current_image(page, selector, *, selected_page=None):
    pair = page.locator(selector)
    status = pair.locator(".report-preview-status")
    expect(status).to_have_text(re.compile(r"^Current · [1-9]\d* pages?$"), timeout=120000)
    image_selector = (".report-preview img" if selected_page is None else
                      f'.report-preview figure[data-index="{selected_page - 1}"] img')
    image = pair.locator(image_selector).first
    image.wait_for(state="visible", timeout=45000)
    expect(image).to_have_js_property("complete", True, timeout=20000)
    wanted = {"selector": selector}
    if selected_page is not None:
        wanted["selected_page"] = selected_page
    page.wait_for_function("wanted => {" + DEEP + CURRENT_IMAGE_READY + "}",
                           arg=wanted, timeout=20000)
    return pair


def editor_state(field):
    return field.evaluate("n=>({value:n.value,start:n.selectionStart,end:n.selectionEnd,focused:document.activeElement===n,identity:n===window.__monthlyActivityNode})")


def exercise_section_navigation(page, browser, field):
    """Native sequential controls, including the confined Review boundary."""
    selector = page.locator(".epc-section-progress")
    expect(selector).to_have_count(1)
    expect(page.locator(".epc-section-selector, .epc-review-shortcut")).to_have_count(0)
    entries = section_order(page)
    navigate_sections(page, entries[0]['id'])
    for entry in entries[1:]:
        navigate_sections(page, entry['id'])
    for entry in reversed(entries[:-1]):
        navigate_sections(page, entry['id'], keyboard=True)
    check(browser, "Back and Next visit every editor and Review in report order", True)
    navigation_receipt(page, browser + " before tabletop mode entry")
    inject(page, [{"x": 0, "y": 0, "width": 1440, "height": 380},
                  {"x": 0, "y": 410, "width": 1440, "height": 490}])
    mode(page, "tabletop")
    navigate_sections(page, "monthly_activity")
    expect(selector).to_be_in_viewport(ratio=1)
    expect(selector).to_have_attribute("data-section", "monthly_activity")
    field.evaluate("n=>{window.__monthlyNavigationNode=n;}")
    before_field = field.evaluate("n=>({value:n.value,start:n.selectionStart,end:n.selectionEnd})")
    before_offset = page.locator(ACTIVITY).evaluate("n=>n.getBoundingClientRect().top-n.closest('.epc-workspace').getBoundingClientRect().top")
    before_runtime = page.evaluate(CLIENT_SNAPSHOT)["server"]
    navigation_receipt(page, browser + " first tabletop Activity reading line")
    navigate_sections(page, "report_review")
    mode(page, "compact")
    expect(page.locator("#report-review")).to_be_in_viewport()
    check(browser, "Review exits only the confined display and stays reachable", page.evaluate("""() => {
      const root=document.querySelector('.epc-workspace'), main=document.querySelector('[data-testid="stMain"]');
      return root.dataset.epcReviewOpen==='true' && root.dataset.epcReason==='review-navigation' &&
        root.dataset.epcConfined!=='true' && !main.classList.contains('epc-workspace-scroll-owner');
    }"""))
    expect(selector).to_be_in_viewport()
    capture(page, browser, "sequential-tabletop-review")
    navigate_sections(page, "monthly_activity")
    mode(page, "tabletop")
    after_offset = page.locator(ACTIVITY).evaluate("n=>n.getBoundingClientRect().top-n.closest('.epc-workspace').getBoundingClientRect().top")
    navigation_receipt(page, browser + " sequential tabletop Activity return")
    check(browser, "sequential return restores actual lower-editor reading position", abs(after_offset-before_offset) <= TOLERANCE,
          {"before": before_offset, "after": after_offset})
    check(browser, "sequential navigation preserves the same native Activity input and pending selection",
          field.evaluate("n=>n===window.__monthlyNavigationNode") and
          field.evaluate("n=>({value:n.value,start:n.selectionStart,end:n.selectionEnd})") == before_field)
    after_runtime = page.evaluate(CLIENT_SNAPSHOT)["server"]
    check(browser, "section navigation avoids full reruns and report changes",
          before_runtime["full_runs"] == after_runtime["full_runs"] and
          before_runtime["draft_hashes"] == after_runtime["draft_hashes"],
          {"before": before_runtime, "after": after_runtime})
    capture(page, browser, "sequential-tabletop-return")
    inject(page, None)
    mode(page, "wide")


def navigation_receipt(page, label):
    """Read-only geometry/state evidence; never correct or retry navigation."""
    value = page.evaluate("""() => {
        const rect = selector => document.querySelector(selector)?.getBoundingClientRect().toJSON();
        const root = document.querySelector('.epc-workspace');
        const active = document.activeElement;
        return {nav:rect('.st-key-monthly_report_navigation'),row:rect('.epc-section-navigation'),
            activity:rect('.st-key-epc_pair_monthly_activity'),organization:rect('.st-key-epc_pair_monthly_organization'),
            review:rect('#report-review'),header:rect('[data-testid="stHeader"]'),
            root:rect('.epc-workspace'),dataset:{...root?.dataset},
            navSpace:getComputedStyle(root).getPropertyValue('--epc-nav-space'),
            navMinHeight:getComputedStyle(document.querySelector('.st-key-monthly_report_navigation')).minHeight,
            section:document.querySelector('.epc-section-progress')?.dataset.section,
            navigationActive:root?._epcWorkspace?.navigationActive,activePreview:root?._epcWorkspace?.active,
            focus:{tag:active?.tagName,id:active?.id,text:active?.textContent?.slice(0,100)},
            mainScroll:document.querySelector('[data-testid="stMain"]')?.scrollTop,rootScroll:root?.scrollTop};
    }""")
    print('NAVIGATION RECEIPT ' + label + ' ' + json.dumps(value), flush=True)
    return value


def exercise_sequential_review(page, browser, field, layout):
    """Real pointer and keyboard activation of the final sequential Review."""
    progress = page.locator(".epc-section-progress")
    review = page.locator(".epc-section-next")
    for action in ("pointer", "keyboard"):
        entries = section_order(page)
        navigate_sections(page, entries[-2]['id'])
        expect(review).to_have_text("Review")
        expect(review).to_be_enabled()
        expect(review).to_be_in_viewport(ratio=1)
        boxes = page.evaluate("""() => {
            const rect = selector => document.querySelector(selector).getBoundingClientRect().toJSON();
            return {back:rect('.epc-section-back'),progress:rect('.epc-section-progress'),review:rect('.epc-section-next'),
                    viewport:document.documentElement.clientWidth};
        }""")
        check(browser, layout + " Review has an uncropped separate touch target",
              boxes["review"]["height"] >= 44 and boxes["back"]["height"] >= 44
              and boxes["back"]["right"] <= boxes["progress"]["left"]
              and boxes["progress"]["right"] <= boxes["review"]["left"]
              and boxes["review"]["right"] <= boxes["viewport"] + 2, boxes)
        value = field.input_value()
        if action == "pointer":
            review.click()
        else:
            back = page.locator(".epc-section-back")
            back.focus()
            back.press("Tab")
            expect(review).to_be_focused()
            review.press("Enter")
        expect(progress).to_have_attribute("data-section", "report_review")
        expect(page.locator("#report-review")).to_be_in_viewport()
        check(browser, layout + " " + action + " Review focuses its heading", page.evaluate(
            "document.querySelector('#report-review').contains(document.activeElement)"))
        navigate_sections(page, "monthly_activity", keyboard=action == "keyboard")
        expect(field).to_have_value(value)
        page.wait_for_function("document.querySelector('.st-key-epc_pair_monthly_activity').contains(document.activeElement)")
        expect(progress).to_have_attribute("data-section", "monthly_activity")
        navigation_receipt(page, browser + " " + layout + " " + action + " sequential return")
    capture(page, browser, layout + "-sequential-review-return")


def navigation_hit_is_valid(sample, review):
    """Require the visible navigation band and native target, outside capsule."""
    x, y = sample['point']
    band, target, capsule = (sample[key] for key in ('band', 'target', 'capsule'))
    return bool(sample['connected'] and sample['owns_hit']
                and sample['mode'] == 'wide' and sample['review_open'] == review
                and sample['wrapper_position'] == 'sticky'
                and (sample['capsule_position'] == 'fixed') == review
                and band['left'] < x < band['right']
                and band['top'] < y < band['bottom']
                and target['left'] < x < target['right']
                and target['top'] < y < target['bottom']
                and x >= capsule['right'] + 8
                and 0 < x < sample['viewport']['width']
                and 0 < y < sample['viewport']['height'])


def navigation_hit_activated(receipt, kind, before_open=None):
    """One native gesture must reach the original control and change its UI."""
    events = receipt['events']
    return bool(receipt['same_node'] and receipt['connected']
                and [event['type'] for event in events] == ['pointerdown', 'pointerup', 'click']
                and all(event['trusted'] and event['owned'] for event in events)
                and (receipt['focused'] if kind == 'textarea'
                     else kind == 'summary' and isinstance(before_open, bool)
                     and isinstance(receipt['details_open'], bool)
                     and receipt['details_open'] != before_open))


def exercise_navigation_click_through(page, browser, field):
    """Actual controls beneath unused sticky/fixed navigation, never forced clicks.

    Use a short wide viewport so the existing Review expander can naturally
    scroll under the navigation without adding filler or changing any styles.
    This verifies Chromium/WebKit, not physical touch or Safari hardware.
    """
    viewport = page.viewport_size
    page.set_viewport_size({'width': 1440, 'height': 480})
    mode(page, 'wide')
    original_value = field.input_value()
    original_hashes = page.evaluate(CLIENT_SNAPSHOT)['server']['draft_hashes']
    receipts = REPORT['browsers'].setdefault(browser, {}).setdefault('navigation_hit_through', [])

    def probe(control, phase, *, review, kind):
        expect(control).to_have_count(1)
        # One setup scroll, not a click rescue. The fresh sample below must
        # prove the target is genuinely behind the existing navigation row.
        setup = control.evaluate("""node => {
          const main=document.querySelector('[data-testid="stMain"]');
          const row=document.querySelector('.epc-section-navigation').getBoundingClientRect();
          const target=node.getBoundingClientRect();
          const before=main.scrollTop,requested=target.top+target.height/2-(row.top+row.height/2);
          main.scrollTop += requested;
          return {before,requested,applied:main.scrollTop-before,after:main.scrollTop,
            maximum:main.scrollHeight-main.clientHeight};
        }""")
        frames(page)
        before = control.evaluate("""node => {
          const root=document.querySelector('.epc-workspace');
          const nav=document.querySelector('.st-key-monthly_report_navigation');
          const outer=nav.closest('[data-testid="stLayoutWrapper"]');
          const row=nav.querySelector('.epc-section-navigation');
          const target=node.getBoundingClientRect(), wrapper=outer.getBoundingClientRect();
          const capsule=row.getBoundingClientRect();
          const reviewOpen=root.dataset.epcReviewOpen==='true',rootBox=root.getBoundingClientRect();
          // Review's fixed child escapes the editor; its sticky parent may
          // correctly be offscreen. Use the actual report width and fixed
          // capsule height for the formerly full-width Review strip.
          const band=reviewOpen ? {left:rootBox.left,right:rootBox.right,top:capsule.top,bottom:capsule.bottom}
            : wrapper.toJSON();
          const left=Math.max(target.left+8,band.left+8,capsule.right+8);
          const right=Math.min(target.right-8,band.right-8,innerWidth-8);
          const top=Math.max(target.top+4,band.top+4,0);
          const bottom=Math.min(target.bottom-4,band.bottom-4,innerHeight);
          const x=(left+right)/2,y=(top+bottom)/2,hit=document.elementFromPoint(x,y);
          return {point:[x,y],target:target.toJSON(),wrapper:wrapper.toJSON(),capsule:capsule.toJSON(),band,
            intersection:{left,right,top,bottom},scroll_top:document.querySelector('[data-testid="stMain"]').scrollTop,
            viewport:{width:innerWidth,height:innerHeight},connected:node.isConnected,
            owns_hit:Boolean(hit&&node.contains(hit)),hit_tag:hit?.tagName,
            mode:root.dataset.epcMode,review_open:reviewOpen,
            wrapper_position:getComputedStyle(outer).position,capsule_position:getComputedStyle(row).position,
            wrapper_pointer_events:getComputedStyle(outer).pointerEvents,
            capsule_pointer_events:getComputedStyle(row).pointerEvents,
            details_open:node.closest('details')?.open??null};
        }""")
        evidence = {'phase': phase, 'setup_scroll': setup, 'before': before}
        receipts.append(evidence)
        check(browser, phase+' has an actual target beneath the unused navigation area',
              navigation_hit_is_valid(before, review), before)
        control.evaluate("""node => {
          const events=[],types=['pointerdown','pointerup','click'];
          const observe=event=>events.push({type:event.type,trusted:event.isTrusted,
            owned:node.contains(event.target),target_tag:event.target?.tagName});
          for(const type of types)document.addEventListener(type,observe,true);
          window.__monthlyNavigationHit={node,events,
            stop:()=>{for(const type of types)document.removeEventListener(type,observe,true);}};
        }""")
        # Coordinate input cannot auto-scroll the target out from under the
        # overlay as locator.click() could. Exactly one gesture per action.
        page.mouse.click(*before['point'])
        frames(page)
        after = control.evaluate("""node => {
          const probe=window.__monthlyNavigationHit;
          const result={events:probe.events,same_node:probe.node===node,connected:probe.node.isConnected,
            focused:document.activeElement===node,details_open:node.closest('details')?.open??null};
          probe.stop();delete window.__monthlyNavigationHit;return result;
        }""")
        evidence['after'] = after
        check(browser, phase+' delivers one trusted native activation',
              navigation_hit_activated(after, kind, before['details_open']), after)
        capture(page, browser, 'navigation-hit-through-'+phase)

    navigate_sections(page, 'monthly_activity')
    probe(field, 'editor-before-review', review=False, kind='textarea')
    expect(field).to_have_value(original_value)
    navigate_sections(page, 'report_review')
    summary = page.locator('summary').filter(has_text='Sections without new updates (optional)')
    # The second gesture deliberately restores the original disclosure state;
    # it is not a retry and only runs after the first activation is proven.
    probe(summary, 'review-disclosure-toggle', review=True, kind='summary')
    probe(summary, 'review-disclosure-restore', review=True, kind='summary')
    navigate_sections(page, 'monthly_activity')  # Real Back controls, every arrival checked.
    probe(field, 'editor-after-back', review=False, kind='textarea')
    expect(field).to_have_value(original_value)
    check(browser, 'navigation hit-through leaves report content unchanged',
          page.evaluate(CLIENT_SNAPSHOT)['server']['draft_hashes'] == original_hashes)
    # Restore only after success. A failure retains the failing viewport for
    # the existing harness's screenshot/DOM capture; no retry or fallback.
    page.set_viewport_size(viewport)
    mode(page, 'wide')
    navigate_sections(page, 'monthly_activity')


def exercise_natural_review_navigation(page, browser, field, layout):
    """Observe ordinary page scrolling across Review, without using the sequential controls."""
    selector = page.locator(".epc-section-progress")
    field.evaluate("n=>{window.__monthlyNaturalNavigationNode=n;}")
    before_field = field.evaluate("n=>({value:n.value,start:n.selectionStart,end:n.selectionEnd})")
    before_runtime = page.evaluate(CLIENT_SNAPSHOT)["server"]
    page.evaluate("""() => {
      const main=document.querySelector('[data-testid="stMain"]');
      const review=document.querySelector('#report-review');
      const nav=document.querySelector('.epc-section-navigation');
      const header=document.querySelector('[data-testid="stHeader"]');
      const line=Math.max(main.getBoundingClientRect().top,header?.getBoundingClientRect().bottom||0)+nav.getBoundingClientRect().height+12;
      main.scrollTop+=review.getBoundingClientRect().top-line+16;
    }""")
    page.wait_for_function("document.querySelector('.epc-workspace')?.dataset.epcReviewOpen==='true'")
    frames(page)
    expect(selector).to_be_in_viewport()
    expect(selector).to_have_attribute("data-section", "report_review")
    capture(page, browser, "sequential-natural-review-" + layout)
    # Return Activity to the navigation's own reading line, as the tabletop
    # check does; a fixed inset ignores the navigation's measured height.
    navigation_receipt(page, browser + " " + layout + " before natural reverse")
    reading_line = page.evaluate("""() => {
      const header=document.querySelector('[data-testid="stHeader"]');
      const nav=document.querySelector('.epc-section-navigation');
      return Math.max(0, header?.getBoundingClientRect().bottom || 0) + nav.getBoundingClientRect().height;
    }""")
    scroll_pair(page, ACTIVITY, inset=max(0, reading_line - 4))
    page.wait_for_function("document.querySelector('.epc-workspace')?.dataset.epcReviewOpen==='false'")
    expect(selector).to_be_in_viewport()
    navigation_receipt(page, browser + " " + layout + " after natural reverse")
    expect(selector).to_have_attribute("data-section", "monthly_activity")
    after_runtime = page.evaluate(CLIENT_SNAPSHOT)["server"]
    check(browser, layout + " natural Review and reverse scroll retain navigation and native input",
          field.evaluate("n=>n===window.__monthlyNaturalNavigationNode") and
          field.evaluate("n=>({value:n.value,start:n.selectionStart,end:n.selectionEnd})") == before_field and
          before_runtime["full_runs"] == after_runtime["full_runs"] and
          before_runtime["draft_hashes"] == after_runtime["draft_hashes"],
          {"before": before_runtime, "after": after_runtime})


def reading_state(field):
    return field.evaluate("""node => {
      const rect=node.getBoundingClientRect();
      let owner=node.parentElement;
      while(owner && !(owner.scrollHeight>owner.clientHeight && /auto|scroll/.test(getComputedStyle(owner).overflowY)))
        owner=owner.parentElement;
      owner=owner||document.scrollingElement;
      return {y:rect.y,height:rect.height,scrollTop:node.scrollTop,scrollLeft:node.scrollLeft,
        start:node.selectionStart,end:node.selectionEnd,focused:document.activeElement===node,
        sameNode:node===window.__monthlyActivityNode,
        owner:{testid:owner.dataset.testid||'',top:owner.scrollTop,height:owner.clientHeight}};
    }""")


def exercise_viewport_clearance(page, name, field):
    field.click()
    field.evaluate("n=>{window.__monthlyActivityNode=n;n.setSelectionRange(6,17)}")
    before = editor_state(field)
    # The same authoritative editor must clear persistent navigation when
    # the usable viewport shrinks, without blur, text or selection loss.
    for appearance in ("dark", "light"):
        page.emulate_media(color_scheme=appearance)
        for label, width, height in (("portrait",669,885),("keyboard-height",669,250),("phone",390,844)):
            page.set_viewport_size({"width":width,"height":height})
            page.wait_for_function("""() => document.querySelector('.epc-workspace')?.dataset.epcMode ===
                (innerWidth <= 540 || innerHeight < 400 ? 'compact' : 'wide')""")
            frames(page)
            check(name, appearance + " " + label + " keeps native editing state",editor_state(field) == before)
            if label == "keyboard-height":
                clearance=field.evaluate("""n=>({field:n.getBoundingClientRect().toJSON(),
                    nav:document.querySelector('.epc-section-navigation').getBoundingClientRect().toJSON()})""")
                check(name, appearance + " short viewport editor clears navigation",
                      clearance["field"]["top"] >= clearance["nav"]["bottom"] + 8, clearance)
            nav_colors=page.locator('.epc-section-navigation').evaluate("""n=>{
                const names=['.epc-section-back','.epc-section-progress','.epc-section-next'];
                return {background:getComputedStyle(n).backgroundColor,
                    controls:names.map(s=>({selector:s,color:getComputedStyle(n.querySelector(s)).color}))};
            }""")
            if appearance == "dark":
                check(name, "dark " + label + " navigation has paired dark surface and light text",
                    nav_colors["background"] == "rgb(32, 52, 44)" and
                    all(c["color"] in ("rgb(237, 245, 240)","rgb(184, 210, 200)") for c in nav_colors["controls"]),nav_colors)
            capture(page,name,appearance+"-"+label+"-native-editor")
    page.set_viewport_size({"width":1440,"height":900})
    inject(page,[{"x":0,"y":0,"width":1440,"height":380},{"x":0,"y":410,"width":1440,"height":490}])
    mode(page,"tabletop")
    for height in (850,900):
        page.set_viewport_size({"width":1440,"height":height})
        mode(page,"tabletop")
        frames(page)
        clearance=field.evaluate("""n=>({field:n.getBoundingClientRect().toJSON(),
            nav:document.querySelector('.epc-section-navigation').getBoundingClientRect().toJSON()})""")
        check(name, "owned tabletop root keeps editor below its own navigation " + str(height),
              clearance["field"]["top"] >= clearance["nav"]["bottom"] + 8,clearance)
        check(name,"owned tabletop resize keeps native editing state",editor_state(field)==before)
        capture(page,name,"tabletop-resize-clearance-"+str(height))
    inject(page,None)
    page.set_viewport_size({"width":1440,"height":900})
    mode(page,"wide")


def exercise(browser_type, name):
    browser = browser_type.launch(headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    attempts, errors = [], []
    context.add_init_script(CLIENT_INIT)
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": URL}])
    context.add_init_script("""window.__monthlyShareAttempts=[];
      Object.defineProperty(navigator,'share',{configurable:true,value:()=>{
        window.__monthlyShareAttempts.push('share');
        return Promise.reject(new Error('Native sharing is forbidden in synthetic QA'));
      }});""")

    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in {"data", "blob"} or (parsed.hostname == "127.0.0.1" and parsed.port == 8520):
            request.continue_()
        else:
            attempts.append(parsed.scheme + ":" + (parsed.hostname or "external"))
            request.abort()

    context.route("**/*", route)
    page = context.new_page()
    REPORT.setdefault('environments', {})[name] = browser_evidence(page, engine=name, input_method='Playwright pointer/keyboard and label hit targets; simulated viewports')
    from workspace_wire_observations import WireObservations
    wire = WireObservations(8520)
    wire.attach(page)
    page.set_default_timeout(20000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(URL, wait_until="domcontentloaded")
        page.get_by_role("button", name="Load known-value report", exact=True).click()
        # QA captions live inside the collapsed "QA details" disclosure.
        live.open_qa_details(page)
        expect(page.get_by_text(re.compile(r"^QA fixture state: known-value prefill"))).to_be_visible(timeout=90000)
        page.get_by_role("textbox", name="Activity summary", exact=True).wait_for(timeout=60000)
        page.wait_for_selector(".epc-workspace-row", timeout=30000)
        mode(page, "wide")
        page.get_by_role("button", name="Compare fixture facts", exact=True).click()
        expect(page.get_by_text(re.compile(r"^QA comparison completed: known-value prefill · 18/18"))).to_be_visible(timeout=60000)
        check(name, "actual known-value pipeline independently checks 18/18", True)
        exercise_site_selection(page, name)
        # The actual Monthly navigation was missing from the generic system
        # appearance fixture. Check its enabled/disabled controls and progress
        # under live OS appearance changes, without changing report content.
        for scheme in ("dark","light","dark","light"):
            page.emulate_media(color_scheme=scheme)
            if scheme == "dark":
                nav=page.locator('.epc-section-navigation')
                expect(nav).to_have_css("background-color","rgb(32, 52, 44)")
                for selector in ('.epc-section-back','.epc-section-progress','.epc-section-next'):
                    color=nav.locator(selector).evaluate("n=>getComputedStyle(n).color")
                    check(name,"Monthly dark navigation readable "+selector,
                          color in ("rgb(237, 245, 240)","rgb(184, 210, 200)"),color)
                capture(page,name,"monthly-dark-native-navigation")


        field = page.get_by_role("textbox", name="Activity summary", exact=True)
        # Site-selection setup leaves focus in the upper form. Scroll once on
        # entry; later strict navigation cannot rescue unreachable controls.
        page.locator('.epc-section-navigation').scroll_into_view_if_needed()
        navigate_sections(page, "monthly_activity")
        exercise_viewport_clearance(page, name, field)
        # The generic Activity section puts its title on the content page,
        # rather than creating a divider-only page. Tall portrait panes must
        # still align that sole page at the top. The longer edit below exercises
        # continuation pages separately.
        page.set_viewport_size({"width":669,"height":885})
        mode(page,"wide")
        scroll_pair(page, ACTIVITY)
        current_image(page, ACTIVITY, selected_page=1)
        page.wait_for_function("""() => {
            function all(root,selector) {let nodes=[...root.querySelectorAll(selector)];
                for(const n of root.querySelectorAll('*'))if(n.shadowRoot)nodes.push(...all(n.shadowRoot,selector));return nodes;}
            const root=document.querySelector('.st-key-epc_pair_monthly_activity');
            const scroll=all(root,'.report-preview-scroll')[0], figures=all(root,'figure');
            return figures.length===1 && Math.abs(figures[0].getBoundingClientRect().top-scroll.getBoundingClientRect().top)<4;
        }""")
        capture(page,name,"portrait-single-content-page-aligned")
        page.set_viewport_size({"width":1440,"height":900})
        mode(page,"wide")
        original = field.input_value()
        # Edit the actual authoritative field, not an oracle or a mocked parser.
        # Repeated explicitly synthetic notes yield genuine multipage section PDF.
        long_text = original + "\n\n" + "\n\n".join(
            f"Synthetic layout note {n:02d}: TEST ONLY. The invented September strainer cleaning and inspection record is repeated to exercise native paragraph wrapping and continuation pages."
            for n in range(1, 41))
        field.fill(long_text)
        field.press("Tab")
        digest = hashlib.sha256(long_text.encode()).hexdigest()
        expect(page.get_by_text("QA durable Activity SHA256: " + digest, exact=True)).to_be_visible(timeout=60000)
        # Genuine controls make a long editing section without synthetic padding,
        # alternate editors, forced preview height or eager rendering all sections.
        # First-file intake is now open on entry. Exercise a genuine native
        # dismissal before the existing reopen assertion; do not skip the
        # source-manager action or alter the geometry task that follows it.
        done = page.locator(ACTIVITY).get_by_role("button", name="Done with source files", exact=True)
        expect(done).to_be_visible()
        done.click()
        manager = page.locator(ACTIVITY).get_by_role("button", name="Manage source files", exact=True)
        manager.click()
        expect(page.locator(ACTIVITY).get_by_text("Read source files, check their pages, or match spreadsheet columns.", exact=True)).to_be_visible()
        check(name, "native source-manager button opens the broad file tools", True)
        check(name, "vendor pages have no competing Activity checkbox",
              page.locator(ACTIVITY).get_by_role("checkbox", name="Add reviewed vendor service pages", exact=True).count() == 0)
        scroll_pair(page, ACTIVITY)
        actual = current_image(page, ACTIVITY, selected_page=2)
        baseline = capture(page, name, "actual-activity-current", ready_pair="monthly_activity")
        activity = pair_state(baseline, "activity")
        check(name, "actual generated Activity imagery is mounted", bool(activity["surface"]) and any(i["loaded"] for i in activity["images"]), activity)
        check(name, "Activity preview is its section output", all(activity["heading"] in i["alt"] for i in activity["images"]), activity["images"])
        check(name, "long text produced real multiple preview pages", int(activity["page"].split("/")[1]) >= 2, activity["page"])
        check(name, "first real Activity preview opens after its identified title divider",
              activity["page"].startswith("2 /"), activity["page"])
        duplicates = baseline["duplicateIds"]
        framework = [item for item in duplicates if "glide" in item[0].lower()]
        REPORT["browsers"][name]["framework_duplicate_ids"] = framework
        application = [item for item in duplicates if item not in framework]
        check(name, "document IDs unique apart from reported framework glide IDs", not application, application)
        check(name, "one authoritative Activity editor", page.get_by_role("textbox", name="Activity summary", exact=True).count() == 1)

        # All measurements are from the production section/preview/nav wrappers.
        page.locator(ACTIVITY).evaluate("""pair=>{
          const ref=pair.querySelector('.epc-workspace-reference');
          const main=document.querySelector('[data-testid="stMain"]');
          const top=parseFloat(getComputedStyle(ref).top);
          main.scrollTop+=ref.getBoundingClientRect().top-top+48;
        }""")
        frames(page)
        pinned = capture(page, name, "actual-activity-pinned")
        ap = pair_state(pinned, "activity")
        check(name, "natural Activity has a usable sticky interval", ap["pair"]["bottom"] - ap["stickyTop"] - ap["reference"]["height"] >= 16, ap)
        check(name, "own preview pins below measured navigation", abs(ap["reference"]["top"] - ap["stickyTop"]) <= TOLERANCE and ap["reference"]["top"] >= pinned["nav"]["bottom"] - TOLERANCE, {"activity": ap, "nav": pinned["nav"]})
        check(name, "real shadow viewer fits available height", ap["surface"]["bottom"] <= 900 + TOLERANCE and ap["surface"]["height"] > 100, ap)
        check(name, "preview remains right of its single editor", ap["reference"]["left"] > ap["pair"]["left"] + 200, ap)
        # All pages belong to a single normal scrollport: no page, zoom,
        # fit or enlarge application controls should exist in any workflow.
        controls = actual.locator(
            '.report-preview-tools, [data-action="previous"], [data-action="next"], '
            '[data-action="enlarge"], select[aria-label="Preview zoom"]')
        check(name, "no preview page/zoom/enlarge toolbar", controls.count() == 0)
        preview_scroll = actual.locator(".report-preview-scroll")
        preview_scroll.press("Home")
        expect(actual.locator(".report-preview-position")).to_have_text(re.compile(r"^1 /"))
        divider_image = actual.locator('figure[data-index="0"] img')
        expect(divider_image).to_be_visible(timeout=30000)
        expect(divider_image).to_have_js_property('complete', True)
        check(name, "native keyboard still reaches the retained divider page",
              divider_image.evaluate('node=>node.naturalWidth>0'))
        distance = preview_scroll.evaluate("""node => {
          const second=node.querySelector('figure[data-index="1"]');
          if (!second) throw Error('The real report has no second preview page');
          return second.offsetTop-node.offsetTop+16-node.scrollTop;
        }""")
        preview_scroll.hover()
        page.mouse.wheel(0, distance)
        expect(actual.locator(".report-preview-position")).to_have_text(
            re.compile(r"^2 /"), timeout=20000)
        before_view = pair_state(snapshot(page), "activity")
        check(name, "natural continuous preview scroll advances to page two",
              before_view["page"].startswith("2 /"), before_view["page"])
        page.locator(ACTIVITY).evaluate("""pair=>{
          const main=document.querySelector('[data-testid="stMain"]');
          main.scrollTop+=pair.getBoundingClientRect().bottom-220;
        }""")
        frames(page)
        boundary = capture(page, name, "actual-forward-boundary")
        old = pair_state(boundary, "activity")
        next_section = pair_state(boundary, "scorecards")
        check(name, "preview releases within its own section", old["reference"]["bottom"] <= old["pair"]["bottom"] + TOLERANCE, old)
        check(name, "next preview arrives in normal section order", next_section["pair"]["top"] >= old["pair"]["bottom"] - TOLERANCE and next_section["reference"]["top"] >= old["reference"]["bottom"] - TOLERANCE, {"previous": old, "next": next_section})
        scroll_pair(page, ACTIVITY)
        current_image(page, ACTIVITY)
        returned = pair_state(capture(page, name, "actual-reverse-boundary"), "activity")
        check(name, "return preserves output reading page", returned["page"] == before_view["page"],
              {"before": before_view, "returned": returned})
        returned_image = actual.locator('figure[data-index="1"] img')
        expect(returned_image).to_be_visible(timeout=30000)
        expect(returned_image).to_have_js_property('complete', True)
        check(name, "returned selected page actually decoded", returned_image.evaluate('n=>n.naturalWidth>0'))
        updates = page.evaluate(CLIENT_SNAPSHOT)['server']
        previous_updates = baseline['runtime_observations']['server']
        check(name, "preview scrolling and section scrolling avoid full-app reruns",
              updates['full_runs'] == previous_updates['full_runs'],
              {'before':previous_updates,'after':updates})
        check(name, "actual Monthly preview requests run inside fragments",
              updates['preview_fragment_runs'] > previous_updates['preview_fragment_runs'],
              {'before':previous_updates['preview_fragment_runs'],'after':updates['preview_fragment_runs']})

        # Keep one unblurred native input/node alive through all display changes.
        field.click()
        field.fill(long_text + "\nSynthetic unblurred transition marker.")
        field.evaluate("n=>{window.__monthlyActivityNode=n;n.setSelectionRange(6,17)}")
        before = editor_state(field)
        page.set_viewport_size({"width": 1280, "height": 900})
        mode(page, "wide")
        check(name, "unblurred input survives resize", editor_state(field) == before)
        page.set_viewport_size({"width": 1440, "height": 900})
        inject(page, [{"x": 0, "y": 0, "width": 650, "height": 900}, {"x": 690, "y": 0, "width": 750, "height": 900}])
        # The real setup sidebar puts the app at x=380. A 650px first
        # segment leaves less than the required 360px editor width. Its
        # honest compact fallback is required, not a failed book layout.
        mode(page, "compact")
        check(name, "sidebar-constrained segment uses honest fallback", editor_state(field) == before)
        inject(page, [{"x": 0, "y": 0, "width": 820, "height": 900}, {"x": 860, "y": 0, "width": 580, "height": 900}])
        mode(page, "book")
        # A layout acknowledgment alone can precede the visible raster receipt.
        # The selected actual page must survive/recover without blurring input.
        book_image = actual.locator('figure[data-index="1"] img')
        expect(book_image).to_be_visible(timeout=30000)
        expect(book_image).to_have_js_property('complete', True)
        check(name, "book selected native page actually decoded", book_image.evaluate('n=>n.naturalWidth>0'))
        book = capture(page, name, "actual-book")
        check(name, "unblurred input focus and selection survive book", editor_state(field) == before)
        check(name, "actual book preview clears measured crease", pair_state(book, "activity")["reference"]["left"] >= 860 - TOLERANCE, pair_state(book, "activity"))
        inject(page, [{"x": 0, "y": 0, "width": 1440, "height": 380}, {"x": 0, "y": 410, "width": 1440, "height": 490}])
        mode(page, "tabletop")
        current_image(page, ACTIVITY)
        expect(actual.locator('figure[data-index="1"] img')).to_be_visible(timeout=30000)
        expect(actual.locator('figure[data-index="1"] img')).to_have_js_property('complete', True)
        check(name, "tabletop selected native page actually decoded",
              actual.locator('figure[data-index="1"] img').evaluate('n=>n.naturalWidth>0'))
        title = actual.locator('.epc-context-title')
        expect(title).to_have_text('Monthly Activity Summary')
        check(name, "tabletop title is clear of persistent chrome", title.evaluate('''n=>{
            const r=n.getBoundingClientRect(), hit=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);
            return Boolean(hit&&n.contains(hit));
        }'''))
        tabletop = capture(page, name, "actual-tabletop")
        check(name, "unblurred input focus and selection survive tabletop", editor_state(field) == before)
        active = [p for p in tabletop["pairs"] if p["active"] == "true"]
        check(name, "tabletop shows matching Activity above lower editor", len(active) == 1 and active[0]["key"] == "monthly_activity" and active[0]["reference"]["bottom"] <= 380 + TOLERANCE, active)
        check(name, "one lower working scroll root", tabletop["root"]["top"] >= 410 - TOLERANCE and tabletop["root"]["bottom"] <= 900 + TOLERANCE, tabletop["root"])
        inject(page, None)
        mode(page, "wide")
        check(name, "unblurred input survives unfolding", editor_state(field) == before)
        field.press("Tab")
        committed = before["value"]
        expect(page.get_by_text("QA durable Activity SHA256: " + hashlib.sha256(committed.encode()).hexdigest(), exact=True)).to_be_visible(timeout=60000)
        current_image(page, ACTIVITY)
        exercise_section_navigation(page, name, field)
        exercise_sequential_review(page, name, field, "wide")
        exercise_natural_review_navigation(page, name, field, "wide")
        exercise_navigation_click_through(page, name, field)

        scroll_pair(page, EMPTY)
        frames(page)
        empty = pair_state(capture(page, name, "actual-short-empty-section"), "mbcx")
        check(name, "empty section avoids fabricated screenful padding", empty["pair"]["height"] < 1600, empty)
        # Match the same mounted editor at narrow phone, tablet and desktop
        # widths. No alternate mobile report/state or synthetic DOM activation.
        # Layout-only changes must not rerun the app or touch the report
        # (#305): no full run means no assembly, model call or saved write.
        resize_runtime = page.evaluate(CLIENT_SNAPSHOT)["server"]
        for width in (360, 768):
            page.set_viewport_size({"width": width, "height": 844})
            page.wait_for_function("""() => ['wide', 'book', 'compact'].includes(
                document.querySelector('.epc-workspace')?.dataset.epcMode)""")
            scroll_pair(page, ACTIVITY, inset=80)
            frames(page)
            nav_bounds = page.locator(".epc-section-navigation").bounding_box()
            check(name, f"{width}px native navigation is horizontally reachable",
                  bool(nav_bounds) and nav_bounds["x"] >= -TOLERANCE
                  and nav_bounds["x"] + nav_bounds["width"] <= width + TOLERANCE,
                  nav_bounds)
            check(name, f"{width}px viewport has no document horizontal overflow",
                  page.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth+2"))
            check(name, f"{width}px resize preserves the one edited native Activity field",
                  field.count() == 1 and field.input_value() == committed)
        page.set_viewport_size({"width": 390, "height": 844})
        mode(page, "compact")
        scroll_pair(page, ACTIVITY, inset=80)
        expect(page.locator(".epc-section-progress")).to_be_in_viewport()
        check(name, "compact still has one current Activity editor", field.count() == 1 and field.input_value() == committed)
        after_resize = page.evaluate(CLIENT_SNAPSHOT)["server"]
        check(name, "phone, tablet and compact resizes avoid full reruns and report changes",
              after_resize["full_runs"] == resize_runtime["full_runs"]
              and after_resize["draft_hashes"] == resize_runtime["draft_hashes"],
              {"before": resize_runtime, "after": after_resize})
        check(name, "compact contains whole-page horizontal overflow", page.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth+2"))
        exercise_sequential_review(page, name, field, "compact")
        navigation_runs = page.evaluate(CLIENT_SNAPSHOT)['server']['full_runs']
        for action in ("pointer", "keyboard"):
            field.click()
            field.press("Control+End")
            frames(page)
            prior_reading = reading_state(field)
            check(name, action + " return starts in the existing scrolled native editor",
                  prior_reading['sameNode'] and prior_reading['focused'] and prior_reading['scrollTop'] > 0,
                  prior_reading)
            open_preview = page.locator(ACTIVITY).get_by_role("button", name="View preview", exact=True)
            if action == "pointer":
                open_preview.click()
            else:
                open_preview.press("Enter")
            current_image(page, ACTIVITY)
            reference = page.locator(ACTIVITY).locator(".epc-workspace-reference")
            expect(reference).to_have_attribute("role", "group")
            expect(reference).to_have_attribute("aria-label", "Monthly Activity Summary preview")
            expect(reference).to_be_focused()
            check(name, action + " preview transfers focus to its named native reference",
                  reference.evaluate("n=>document.activeElement===n && n.tabIndex===-1"))
            back = page.locator(ACTIVITY).get_by_role("button", name="Back to editing", exact=True)
            if action == "pointer":
                back.click()
            else:
                expect(reference).to_have_css("outline-style", "solid")
                expect(reference).to_have_css("outline-width", "3px")
                # Native Tab from the focused preview group reaches Back; a
                # direct locator.press() alone would not prove the focus order.
                page.keyboard.press("Tab")
                expect(back).to_be_focused()
                back.press("Enter")
            frames(page)
            returned_reading = reading_state(field)
            check(name, action + " preview return keeps native node, caret and inner reading position",
                  returned_reading['sameNode'] and field.input_value() == committed
                  and (returned_reading['start'], returned_reading['end']) == (prior_reading['start'], prior_reading['end'])
                  and abs(returned_reading['scrollTop'] - prior_reading['scrollTop']) <= TOLERANCE
                  and abs(returned_reading['scrollLeft'] - prior_reading['scrollLeft']) <= TOLERANCE,
                  {'before':prior_reading,'returned':returned_reading})
            check(name, action + " preview return restores the editing field reading position",
                  abs(returned_reading['y'] - prior_reading['y']) <= TOLERANCE,
                  {'before':prior_reading,'returned':returned_reading})
            check(name, action + " preview return uses the intended native focus",
                  returned_reading['focused'] == (action == "keyboard"), returned_reading)
        check(name, "preview entry and return do not submit the unchanged report",
              page.evaluate(CLIENT_SNAPSHOT)['server']['full_runs'] == navigation_runs)
        capture(page, name, "actual-compact-return")
        exercise_natural_review_navigation(page, name, field, "compact")
        expect(page.get_by_text("Monthly DOM blocked external attempts: 0", exact=True)).to_be_visible()
        check(name, "zero external browser requests or sharing", not attempts and not page.evaluate("window.__monthlyShareAttempts.length"), attempts)
        from workspace_touch_acceptance import exercise_touch_targets
        REPORT.setdefault('touch_targets',{})[name]=exercise_touch_targets(page,output=OUT,name=name)
        from workspace_text_acceptance import exercise_larger_text
        REPORT.setdefault('larger_text',{})[name]=exercise_larger_text(page,field,output=OUT,name=name)
        check(name, "no uncaught browser errors", not errors, errors)
    except Exception as exc:
        REPORT["browsers"].setdefault(name, {})["failure"] = {"type": type(exc).__name__, "message": str(exc)[:3000], "traceback": traceback.format_exc(), "browser_errors": errors, "blocked_external": attempts}
        try:
            capture(page, name, "failure")
        except Exception as capture_error:
            REPORT["browsers"][name]["capture_failure"] = str(capture_error)[:500]
        raise
    finally:
        (OUT / (name + "-wire.json")).write_text(json.dumps(wire.snapshot(), indent=2))
        context.close()
        browser.close()


def _failure_site(exc):
    """Name the innermost QA script line that failed, so an intermittent
    browser failure in CI identifies its exact step without the artifacts."""
    import traceback
    frames = [frame for frame in traceback.extract_tb(exc.__traceback__)
              if "/scripts/" in frame.filename.replace("\\", "/")]
    # The innermost frame is often a shared helper such as check(); the one
    # before it names the actual step, so show both.
    return " [at " + " <- ".join(
        f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}: {(frame.line or '').strip()[:120]}"
        for frame in reversed(frames[-2:])) + "]" if frames else ""


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    failures = []
    completed = False
    with tempfile.TemporaryDirectory(prefix="monthly-dom-synthetic-") as temp:
        (Path(temp) / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1", encoding="ascii")
        env = dict(os.environ, EPC_DATA_DIR=temp, EPC_MONTHLY_DOM_FIXTURE="1", ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled", PYTHONDONTWRITEBYTECODE="1")
        env.pop("EPC_MONTHLY_DOM_APPTEST", None)
        with (OUT / "streamlit.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "tests/fixtures/workspaces/monthly_app.py", "--server.address", "127.0.0.1", "--server.port", "8520", "--server.headless", "true", "--browser.gatherUsageStats", "false"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Actual Monthly synthetic fixture stopped during startup")
                    try:
                        with urllib.request.urlopen(URL + "/_stcore/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("Actual Monthly fixture health not ready")
                with sync_playwright() as playwright:
                    for browser_type, name in ((playwright.chromium, "chromium"), (playwright.webkit, "playwright-webkit")):
                        try:
                            exercise(browser_type, name)
                        except Exception as exc:
                            failures.append(name + ": " + type(exc).__name__ + ": " + str(exc)[:300] + _failure_site(exc))
                completed = True
            finally:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                REPORT["failures"] = failures
                REPORT["result"] = "passed" if completed and not failures else "failed"
                (OUT / "results.json").write_text(json.dumps(REPORT, indent=2))
    if failures:
        raise AssertionError("Actual Monthly DOM failures: " + "; ".join(failures))


if __name__ == "__main__":
    main()
