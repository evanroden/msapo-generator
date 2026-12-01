"""Actual native single-date Training journey, with an unpatched browser baseline.

Run in the existing independently permitted CI synthetic harness only. The
compatibility patch is installed in the same way as the production Docker image.
No runtime input writes, substitute widgets, fake labels, or suppressed live
regions are used. Browser assertions observe DOM accessibility state; they are
not a claim of a human screen-reader/audio or physical-device test.
"""
from __future__ import annotations

from contextlib import contextmanager
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen
from zipfile import ZipFile

import pymupdf
import streamlit
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import patch_streamlit_date_input as compat
from scripts import qa_monthly_live as live
from scripts.qa_training_date_delivery import TrainingDateDelivery
from scripts.qa_training_frontend_delivery import TrainingFrontendDelivery
from scripts.qa_training_observer_checks import require_no_native_window_errors
from scripts.workspace_training_reference import (
    OBSERVED_INPUT_CONTENT_WIDTH, NATIVE_INPUT_HORIZONTAL_PADDING, REFERENCE_FORM_READY,
)

OUT = ROOT / "test-artifacts" / "monthly-training-date"
PORT = 8535
URL = f"http://127.0.0.1:{PORT}"
TITLE = "Synthetic hospital emergency preparedness and life safety refresher"
PARTICIPANT = "Synthetic Person North"
ROW = [TITLE, "2026-09-15", "In person", PARTICIPANT, ""]
RECEIPT = '[data-enfra-training-receipt]'
READY = """() => Boolean(document.querySelector('.epc-workspace')?.dataset.epcFullRender) &&
 document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')==='notRunning'"""
DATE_EVENTS = """(() => {
  const events = [], nodes = new WeakMap(); let sequence = 0;
  window.__enfraTrainingDateEvents = events;
  for (const type of ['focus','beforeinput','input','change','blur','keydown']) {
    document.addEventListener(type, event => {
      const target = event.target;
      if (!target?.matches?.('[data-testid="stDateInputField"]')) return;
      if (!nodes.has(target)) nodes.set(target, ++sequence);
      events.push({type, at:performance.now(), trusted:event.isTrusted, node:nodes.get(target),
        value:target.value.slice(0,20), start:target.selectionStart, end:target.selectionEnd,
        focused:target===document.activeElement, inputType:event.inputType||null,
        data:typeof event.data==='string'?event.data.slice(0,16):null,
        key:type==='keydown'?event.key:null});
      if (events.length > 80) events.shift();
    }, {capture:true,passive:true});
  }
})();"""


def _date_input_state(field):
    return field.evaluate("""input=>({value:input.value,start:input.selectionStart,
      end:input.selectionEnd,focused:input===document.activeElement})""")


def replace_date(page, field, value, stage):
    """Replace text through the actual input's normal keyboard edit sequence.

    Atomic ``fill`` selects and inserts before the locked mask refreshes its
    animation-frame selection cache. A partial date can therefore keep its old
    month even when beforeinput has the correct selected range. Deletion and
    each typed character run the native change handler, which synchronously
    updates that cache. The pointer focus/mouseup handlers also defer a cursor
    restore to the next frame, so observe their completion before selecting.
    This is the initial edit, never a rescue after submit.
    """
    observation = {"stage": stage, "requested": value,
                   "method": "keyboard-select-all-delete-type"}
    live.EVIDENCE["phase"] = "date-replacement:" + stage
    try:
        observation["before"] = _date_input_state(field)
        field.click()
        observation["focused_before_replacement"] = _date_input_state(field)
        assert observation["focused_before_replacement"]["focused"]
        if observation["before"]["value"]:
            observation["focus_frames"] = field.evaluate("""input=>new Promise((resolve,reject)=>{
              const deadline=setTimeout(()=>reject(new Error('Native date focus did not finish two visible frames.')),1000);
              const frames=[],read=()=>({value:input.value,start:input.selectionStart,
                end:input.selectionEnd,focused:input===document.activeElement});
              requestAnimationFrame(()=>{frames.push(read());
                requestAnimationFrame(()=>{frames.push(read());clearTimeout(deadline);resolve(frames)});
              });
            })""")
            assert observation["focus_frames"][0] == observation["focus_frames"][1], "Native date focus/caret must settle before replacement."
            assert observation["focus_frames"][1]["focused"]
            assert observation["focus_frames"][1]["value"] == observation["before"]["value"]
        else:
            # Empty focus can defer only cursor0. Its0..0 selection is already
            # unchanged by that callback, so a frame budget is no prerequisite.
            observation["focus_frames_not_required"] = "empty-input-selection-0-0"
        field.press("ControlOrMeta+A")
        observation["selected"] = _date_input_state(field)
        assert observation["selected"]["start"] == 0
        assert observation["selected"]["end"] == len(observation["selected"]["value"])
        field.press("Backspace")
        observation["after_delete"] = _date_input_state(field)
        expect(field).to_have_value("")
        field.press_sequentially(value)
        observation["after_type"] = _date_input_state(field)
        expect(field).to_have_value(value)
        field.press("Tab")
        observation["after_tab"] = _date_input_state(field)
        expect(field).to_have_value(value)
    finally:
        try:
            observation["events"] = page.evaluate("()=>(window.__enfraTrainingDateEvents||[]).splice(0)")
        except Exception as exc:
            observation["observation_error"] = str(exc)[:300]
        live.EVIDENCE.setdefault("date_replacements", []).append(observation)


def receipt(page):
    nodes = page.locator(RECEIPT)
    return json.loads(nodes.last.get_attribute("data-enfra-training-receipt")) if nodes.count() else None


def await_events(page, rows, baseline):
    live.EVIDENCE["phase"] = "await-training-events:" + str(len(rows))
    page.wait_for_function("""expected=>{
      const nodes=document.querySelectorAll('[data-enfra-training-receipt]');
      if(!nodes.length)return false;
      const state=JSON.parse(nodes[nodes.length-1].dataset.enfraTrainingReceipt);
      const matches=part=>part&&JSON.stringify(part.events)===JSON.stringify(expected.rows)&&
        part.matrix===expected.matrix&&part.notes===expected.notes&&part.unrelated===expected.unrelated;
      return matches(state.working)&&matches(state.durable)&&
        state.standing===expected.standing&&state.working_fingerprint===state.durable_fingerprint&&
        document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')==='notRunning';
    }""", arg={**baseline["working"], "standing": baseline["standing"], "rows": rows}, timeout=25000)
    live.EVIDENCE.setdefault("receipts", []).append(receipt(page))


def open_form(page):
    live.EVIDENCE["phase"] = "open-training-form"
    summary = page.locator('[data-testid="stExpander"] summary').filter(has=page.get_by_text("Add completed training", exact=True))
    expect(summary).to_have_count(1)
    if not summary.evaluate("el => el.closest('details')?.open ?? el.getAttribute('aria-expanded')==='true'"):
        summary.click()
    date = page.locator('[data-testid="stDateInput"]').filter(has=page.get_by_text("Training date", exact=True))
    expect(date).to_have_count(1)
    field = date.get_by_test_id("stDateInputField")
    expect(field).to_be_visible()
    return date, field


def submit_form(page, submit, stage):
    live.EVIDENCE["phase"] = "submit-training:" + stage
    capture_form(page, "before-submit:" + stage, require_participant=True)
    before = page.locator(".epc-workspace").get_attribute("data-epc-full-render")
    assert before, "A native full-editor receipt must precede the submission."
    submit.click()
    page.wait_for_function("""before=>{
        const current=document.querySelector('.epc-workspace')?.dataset.epcFullRender;
        return current&&current!==before&&document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')==='notRunning';
    }""", arg=before, timeout=25000)


def capture_form(page, stage, *, require_participant=False):
    """Read the real native selection; never restore it or repeat its action."""
    observed = page.evaluate("() => window.__enfraTrainingFormObservation?.capture() || null")
    live.EVIDENCE.setdefault("form_retention", []).append({"stage": stage, "observation": observed})
    if require_participant:
        assert observed and observed["state"]["selected"] == ["expected-participant"], (
            "The selected Training participant was lost at " + stage)


def record_date(page, date, stage):
    values = {"stage": stage, "input": date.get_by_test_id("stDateInputField").input_value(),
              "announcements": date.locator('[aria-live="assertive"]').all_text_contents(),
              "active": page.evaluate("() => ({tag:document.activeElement?.tagName,role:document.activeElement?.getAttribute('role')})")}
    live.EVIDENCE.setdefault("date_states", []).append(values)
    return values


def record_date_control(page, date, stage):
    """Observe the real clear control without bypassing its accessible state."""
    observed = {"stage": stage}
    try:
        observed["accessibility"] = date.aria_snapshot(timeout=1000)
    except Exception as exc:
        observed["accessibility_error"] = str(exc)[:300]
    try:
        observed["dom"] = date.evaluate("""root => ({
      controls: Array.from(root.querySelectorAll('[role="button"]')).slice(0,4).map(el=>({
        tag:el.tagName, role:el.getAttribute('role'), name:el.getAttribute('aria-label'),
        title:el.getAttribute('title'), tabIndex:el.tabIndex,
        focused:el===document.activeElement,
        hiddenAncestors:(()=>{const result=[];for(let n=el;n;n=n.parentElement){
          const style=getComputedStyle(n);
          if(n.hidden||n.inert||n.getAttribute('aria-hidden')==='true'||
             style.display==='none'||style.visibility==='hidden')
            result.push({tag:n.tagName, testid:n.dataset.testid||null,
              ariaHidden:n.getAttribute('aria-hidden'), inert:Boolean(n.inert),
              hidden:n.hidden, display:style.display, visibility:style.visibility});
        }return result.slice(0,8)})()
      })),
      openListboxes:document.querySelectorAll('[role="listbox"]').length,
      active:{tag:document.activeElement?.tagName,role:document.activeElement?.getAttribute('role')}
    })""")
    except Exception as exc:
        observed["dom_error"] = str(exc)[:300]
    live.EVIDENCE.setdefault("date_controls", []).append(observed)
    return observed


def no_second_date(date):
    expect(date.locator('[aria-live="assertive"]')).not_to_contain_text("second date")


def selected_date(date, expected):
    expect(date.locator('[aria-live="assertive"]')).to_have_text(f"Selected date is {expected}.")
    no_second_date(date)


def select_day(page, field, day):
    live.EVIDENCE["phase"] = f"calendar-day:{day}"
    field.click()
    cell = page.get_by_role("gridcell", name=re.compile(rf"September {day}(?:st|nd|rd|th) 2026"))
    expect(cell).to_have_count(1)
    cell.click()
    expect(field).to_have_value(f"2026/09/{day:02d}")
    expect(cell).not_to_be_visible()


def export_and_check(page, stage, included):
    live.EVIDENCE["phase"] = "output:" + stage
    live.request_qa_generation(page, stage)
    word = live.download(page, "Download isolated QA DOCX", stage + ".docx")
    pdf = live.download(page, "Download isolated QA PDF", stage + ".pdf")
    with ZipFile(BytesIO(word)) as archive:
        from lxml import etree
        xml = etree.fromstring(archive.read("word/document.xml"))
        words = "\n".join(xml.xpath('//*[local-name()="t"]/text()'))
        session_rows = []
        for row in xml.xpath('//*[local-name()="tr"]'):
            cells = ["".join(cell.xpath('.//*[local-name()="t"]/text()'))
                     for cell in row.xpath('./*[local-name()="tc"]')]
            if TITLE in cells:
                session_rows.append(cells)
        assert session_rows == [ROW] if included else not session_rows
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        printed = "\n".join(page.get_text() for page in document)
    # Native table cells wrap at their normal width. Preserve the exact word
    # sequence while allowing PDF extraction's typographic line breaks.
    for label, text in (("DOCX", words), ("PDF", " ".join(printed.split()))):
        assert (TITLE in text) == included, f"{label} must reflect the deliberate monthly session inclusion."
        if included:
            assert "2026-09-15" in text and PARTICIPANT in text
    live.EVIDENCE.setdefault("outputs", []).append({"stage": stage, "included": included,
        "docx_bytes": len(word), "docx_sha256": sha256(word).hexdigest(),
        "pdf_bytes": len(pdf), "pdf_sha256": sha256(pdf).hexdigest()})


def capture_observers(page, stage):
    """Retain each document before reload without masking its primary result."""
    observation = {"stage": stage}
    try:
        observation["evidence"] = page.evaluate("() => window.__enfraTrainingObserverEvidence || null")
    except Exception as exc:
        observation["diagnostic_error"] = str(exc)[:300]
    records = live.EVIDENCE.setdefault("observer_documents", [])
    records.append(observation)
    if len(records) > 4:
        records.pop(0)


def enter_topic_and_participant(page, *, original_input=None):
    """Use one native input and the widget's ordinary manual-menu opening.

    The earlier fill-only failure has no participant event/node evidence and
    remains unclassified. This is one initial pointer/filter/selection path;
    no retry or replacement input may rescue a lost menu or filter.
    """
    observation = {"method": "one-native-input-pointer-open-filter-select"}
    field = None
    try:
        participants = page.locator('[data-testid="stMultiSelect"]').filter(has=page.get_by_text("Participants", exact=True))
        expect(participants).to_have_count(1)
        locator = participants.get_by_role("combobox")
        expect(locator).to_have_count(1)
        field = original_input if original_input is not None else locator.element_handle()
        assert field is not None
        observation["before_topic"] = field.evaluate("""input=>{
          const events=[], workspace=input.closest('.epc-workspace'), app=input.closest('[data-testid="stApp"]'),
            details=input.closest('details'), content=details?.querySelector('[data-testid="stExpanderDetails"]');
          const read=()=>({connected:input.isConnected,focused:input===document.activeElement,
            value:input.value.slice(0,160),expanded:input.getAttribute('aria-expanded'),
            rect:{x:input.getBoundingClientRect().x,y:input.getBoundingClientRect().y,
              width:input.getBoundingClientRect().width,height:input.getBoundingClientRect().height},
            expander:details?{open:details.open,height:details.style.height,overflow:details.style.overflow,
              scrollTop:details.scrollTop,clientHeight:details.clientHeight,scrollHeight:details.scrollHeight,
              contentInert:content?.hasAttribute('inert')??null,
              animations:details.getAnimations().map(a=>({playState:a.playState,currentTime:a.currentTime}))}:null,
            popup:{controls:input.getAttribute('aria-controls'),
              options:document.getElementById(input.getAttribute('aria-controls'))?.querySelectorAll('[role="option"]').length??0},
            fullRender:workspace?.dataset.epcFullRender||null,
            scriptState:app?.getAttribute('data-test-script-state')||null});
          const record=(type,event)=>{events.push({at:performance.now(),type,...read(),
            trusted:event?.isTrusted??null,inputType:event?.inputType||null,
            data:typeof event?.data==='string'?event.data.slice(0,160):null,
            eventTime:event?.timeStamp??null,eventTarget:event?.target?.tagName||null,
            eventTestId:event?.target?.getAttribute?.('data-testid')||null,
            key:type==='keydown'?event.key:null,
            scrollTop:event?.target===document?document.scrollingElement?.scrollTop:event?.target?.scrollTop,
            scrollLeft:event?.target===document?document.scrollingElement?.scrollLeft:event?.target?.scrollLeft});
            if(events.length>60)events.shift();};
          const handlers=['pointerdown','mousedown','pointerup','mouseup','click','keydown',
            'focus','beforeinput','input','change','blur'].map(type=>{
            const handler=event=>record(type,event);input.addEventListener(type,handler,{capture:true,passive:true});
            return [type,handler];
          });
          const mutations=new MutationObserver(records=>record('attributes:'+Array.from(new Set(records.map(r=>r.attributeName))).join(',')));
          mutations.observe(input,{attributes:true,attributeFilter:['aria-expanded','aria-controls']});
          if(details)mutations.observe(details,{attributes:true,attributeFilter:['open','style']});
          if(content)mutations.observe(content,{attributes:true,attributeFilter:['inert']});
          if(workspace)mutations.observe(workspace,{attributes:true,attributeFilter:['data-epc-full-render']});
          if(app)mutations.observe(app,{attributes:true,attributeFilter:['data-test-script-state']});
          const scroll=event=>{if(event.target===window||event.target===document||
            event.target?.contains?.(input))record('ancestor-scroll',event);};
          window.addEventListener('scroll',scroll,{capture:true,passive:true});
          window.__enfraTrainingParticipantEvidence={events};
          window.__enfraTrainingParticipantDispose=()=>{mutations.disconnect();
            window.removeEventListener('scroll',scroll,true);
            for(const [type,handler] of handlers)input.removeEventListener(type,handler,{capture:true});};
          record('bound-original-input');return read();
        }""")
        assert observation["before_topic"]["connected"]
        page.get_by_role("textbox", name="Training topic", exact=True).fill(TITLE)
        assert field.evaluate("input=>input.isConnected"), "Participants input must survive topic entry."
        field.click()
        page.wait_for_function("""input=>input.isConnected&&input===document.activeElement&&
          input.getAttribute('aria-expanded')==='true'""", arg=field, timeout=5000)
        observation["opened"] = field.evaluate("input=>({connected:input.isConnected,focused:input===document.activeElement,value:input.value,expanded:input.getAttribute('aria-expanded')})")
        field.fill(PARTICIPANT)
        page.wait_for_function("""({input,value})=>input.isConnected&&input===document.activeElement&&
          input.getAttribute('aria-expanded')==='true'&&input.value===value""", arg={"input": field, "value": PARTICIPANT}, timeout=5000)
        observation["filtered"] = field.evaluate("input=>({connected:input.isConnected,focused:input===document.activeElement,value:input.value,expanded:input.getAttribute('aria-expanded')})")
        option = page.get_by_role("option", name=PARTICIPANT, exact=True)
        expect(option).to_have_count(1)
        expect(option).to_be_visible()
        option.click()
        expect(participants.locator('[data-tag]')).to_have_text([PARTICIPANT])
        assert field.evaluate("input=>input.isConnected"), "Participants input must survive option selection."
    finally:
        try:
            if field is not None:
                observation["final"] = field.evaluate("input=>({connected:input.isConnected,focused:input===document.activeElement,value:input.value,expanded:input.getAttribute('aria-expanded')})")
            observation["native"] = page.evaluate("""()=>{const result=window.__enfraTrainingParticipantEvidence||null;
              window.__enfraTrainingParticipantDispose?.();delete window.__enfraTrainingParticipantDispose;
              delete window.__enfraTrainingParticipantEvidence;return result;}""")
        except Exception as exc:
            observation["observation_error"] = str(exc)[:300]
        live.EVIDENCE.setdefault("participant_selection", []).append(observation)


def reference_position_observation(original_input):
    """Read only the original native control and its existing scroll ancestors."""
    try:
        return original_input.evaluate("""input=>{
          const rect=input.getBoundingClientRect();
          const ancestors=[];
          for(let node=input.parentElement;node&&ancestors.length<12;node=node.parentElement) {
            if(node.scrollHeight>node.clientHeight||node.scrollTop) {
              ancestors.push({tag:node.tagName,testid:node.getAttribute('data-testid'),
                scrollTop:node.scrollTop,scrollHeight:node.scrollHeight,clientHeight:node.clientHeight,
                overflowY:getComputedStyle(node).overflowY});
            }
          }
          const root=document.scrollingElement;
          return {at:performance.now(),connected:input.isConnected,
            rect:{x:rect.x,y:rect.y,width:rect.width,height:rect.height},
            windowScrollY:window.scrollY,windowHeight:window.innerHeight,
            rootScrollTop:root?.scrollTop,rootScrollHeight:root?.scrollHeight,
            rootClientHeight:root?.clientHeight,fonts:document.fonts?.status||null,
            script:document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')||null,
            ancestors};
        }""")
    except Exception as error:
        # A detached original handle is evidence, not permission to re-find it.
        return {"observation_error": type(error).__name__}


def reference_scroll_plan(before, observed):
    """Preserve780 where reachable; never manufacture negative native scroll."""
    from math import isfinite
    assert observed.get("connected") is True, "Original reference input detached"
    rect = observed["rect"]
    for key in ("x", "y", "width", "height"):
        assert type(before[key]) in (int, float) and isfinite(before[key])
        assert type(rect[key]) in (int, float) and isfinite(rect[key])
        assert abs(before[key] - rect[key]) <= 1, "Original reference geometry changed before positioning"
    scrolls = [row for row in observed["ancestors"]
               if row["overflowY"] in ("auto", "scroll", "overlay")]
    assert scrolls and scrolls[0]["testid"] == "stMain", "Unknown native reference scroll owner"
    owner = scrolls[0]
    for key in ("scrollTop", "scrollHeight", "clientHeight"):
        assert type(owner[key]) in (int, float) and isfinite(owner[key])
    maximum = owner["scrollHeight"] - owner["clientHeight"]
    top = owner["scrollTop"]
    assert owner["clientHeight"] > 0 and 0 <= top <= maximum, "Invalid native scroll bounds"
    requested = before["y"] - 780
    delta = min(max(requested, -top), maximum - top)
    target = before["y"] - delta
    assert 0 <= target and target + before["height"] <= observed["windowHeight"], "Reference target is not in the native viewport"
    return {"desired_top": 780, "target_top": target, "wheel_delta": delta,
            "requested_delta": requested, "tolerance": 1,
            "reason": ("native-top-boundary" if requested < -top else
                       "native-bottom-boundary" if requested > maximum - top else
                       "desired-reachable")}


LAYOUT_QUIESCENCE = """phase=>{
  const root=document.scrollingElement;
  const main=document.querySelector('[data-testid="stMain"]');
  const key='__qaReferenceLayoutQuiescence_'+phase;
  const now=performance.now();
  const sample={at:now,rootScrollHeight:root?root.scrollHeight:null,
    mainScrollHeight:main?main.scrollHeight:null,
    fonts:document.fonts?document.fonts.status:null,
    animations:document.getAnimations?document.getAnimations().filter(a=>a.playState==='running').length:0};
  const state=window[key]||(window[key]={samples:[],stableSince:null});
  state.samples.push(sample);
  if(state.samples.length>200) state.samples.shift();
  const prev=state.samples[state.samples.length-2];
  const settled=prev&&sample.fonts==='loaded'&&sample.animations===0&&
    sample.rootScrollHeight===prev.rootScrollHeight&&
    sample.mainScrollHeight===prev.mainScrollHeight;
  state.stableSince=settled?(state.stableSince??prev.at):null;
  // Late widget mounts were observed ~290 ms after the opening wait; a
  // shorter quiet window can still snapshot a moving layout.
  return settled&&(now-state.stableSince)>=500;
}"""


def wait_for_reference_layout_quiescence(page, live, phase):
    """Measure and wheel only after late content can no longer move the reference.

    The native participant area can keep mounting after the opening wait
    finishes; one observed run grew the root scrollHeight 1550 to 1635 after
    the scroll plan snapshot, leaving the reference 65 px from any reachable
    target. Samples are retained as evidence either way.
    """
    live.EVIDENCE["phase"] = phase
    try:
        page.wait_for_function(LAYOUT_QUIESCENCE, arg=phase, timeout=5000)
    finally:
        live.EVIDENCE[phase.replace("-", "_")] = page.evaluate(
            "(key)=>window[key]||null", arg="__qaReferenceLayoutQuiescence_" + phase)


def exercise_participant_reference(browser_type, engine):
    """One independent production-widget reference, never an acceptance substitute."""
    live.ROOT = OUT / "native-participant-reference" / engine
    live.ROOT.mkdir(parents=True, exist_ok=True)
    live.EVIDENCE = {"synthetic_only": True, "browser": engine,
        "scope": "production Training editor without workspace/preview; diagnostic only",
        "checks": {}, "events": [], "artifacts": {}, "tested_checkout":
        subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()}
    browser = browser_type.launch(headless=True)
    context = browser.new_context(viewport={"width": 1365, "height": 900})
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": URL}])
    attempts, errors = [], []
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in {"data", "blob"} or parsed.hostname == "127.0.0.1" and parsed.port == PORT:
            request.continue_()
        else:
            attempts.append(parsed.hostname)
            request.abort()
    context.route("**/*", route)
    page = context.new_page()
    page.add_init_script((ROOT / "scripts/qa_training_observer_diagnostics.js").read_text())
    page.set_default_timeout(20000)
    page.on("pageerror", lambda error: errors.append(str(error)[:500]))
    try:
        live.EVIDENCE["phase"] = "validate-pinned-native-reference-frontend"
        frontend = TrainingFrontendDelivery()
        frontend.attach(page)
        live.EVIDENCE["frontend_delivery"] = frontend.receipts
        live.EVIDENCE["phase"] = "open-native-participant-reference"
        page.goto(URL + "/?training_reference=native", wait_until="domcontentloaded")
        expect(page.locator('[data-enfra-training-native-reference="native-editor-only"]')).to_have_count(1)
        assert page.locator('.epc-workspace,.report-preview-surface').count() == 0
        open_form(page)
        participants = page.locator('[data-testid="stMultiSelect"]').filter(has=page.get_by_text("Participants", exact=True))
        field = participants.get_by_role("combobox")
        expect(field).to_have_count(1)
        original_input = field.element_handle()
        assert original_input is not None
        live.EVIDENCE["phase"] = "wait-native-reference-form-opening"
        # The locked native expander animates a clipped fixed height for 500 ms.
        # A visible input is not proof that this temporary scroll container has
        # finished opening. Position the independent reference only after the
        # native finish handler restores its full height and clears overflow.
        # This does not alter the ordinary full Training journey's entry path.
        live.EVIDENCE["reference_form_before_positioning"] = original_input.evaluate("""input=>{
          const details=input.closest('details');return {at:performance.now(),height:details.style.height,
            overflow:details.style.overflow,scrollTop:details.scrollTop,
            clientHeight:details.clientHeight,scrollHeight:details.scrollHeight,
            animations:details.getAnimations().map(a=>({playState:a.playState,currentTime:a.currentTime}))};
        }""")
        page.wait_for_function(REFERENCE_FORM_READY, arg=original_input, timeout=5000)
        live.EVIDENCE["reference_form_opening_finished"] = original_input.evaluate(REFERENCE_FORM_READY)
        assert live.EVIDENCE["reference_form_opening_finished"]
        # Prefer the later screenshot's top~780 where native scroll bounds
        # permit it. WebKit can already start above780 at scrollTop0: retain
        # that reachable native origin, explicitly recorded rather than claiming780.
        # Geometry at the native error itself was not independently recorded.
        # No spacer, viewport event, refinding after typing or rescue gesture.
        # Measure nothing until the layout is quiet: a snapshot taken before
        # the wait keeps stale geometry and fails the drift assertion later.
        wait_for_reference_layout_quiescence(page, live, "wait-reference-layout-quiescence-before-positioning")
        before = field.bounding_box()
        assert before is not None
        live.EVIDENCE["reference_position_before_wheel"] = reference_position_observation(original_input)
        plan = reference_scroll_plan(before, live.EVIDENCE["reference_position_before_wheel"])
        live.EVIDENCE["reference_scroll_plan"] = plan
        live.EVIDENCE["reference_wheel_delta"] = plan["wheel_delta"]
        live.EVIDENCE["phase"] = "reference-scroll-positioning"
        try:
            page.mouse.move(before["x"] + before["width"] / 2, 400)
            page.mouse.wheel(0, plan["wheel_delta"])
            wait_for_reference_layout_quiescence(page, live, "wait-reference-layout-quiescence-after-wheel")
            live.EVIDENCE["phase"] = "reference-scroll-positioning"
            page.wait_for_function("""({input,target})=>input.isConnected&&Math.abs(input.getBoundingClientRect().top-target)<=1""",
                                   arg={"input": original_input, "target": plan["target_top"]}, timeout=5000)
        finally:
            live.EVIDENCE["reference_position_after_wait"] = reference_position_observation(original_input)
        positioned = original_input.bounding_box()
        expected_input_width = OBSERVED_INPUT_CONTENT_WIDTH[engine] + NATIVE_INPUT_HORIZONTAL_PADDING
        live.EVIDENCE["reference_geometry"] = {"before_scroll": before, "positioned": positioned,
            "original_87_input_content_width": OBSERVED_INPUT_CONTENT_WIDTH[engine],
            "native_input_horizontal_padding": NATIVE_INPUT_HORIZONTAL_PADDING,
            "expected_input_border_width": expected_input_width, "desired_input_top": 780,
            "target_input_top": plan["target_top"], "position_reason": plan["reason"]}
        assert positioned is not None and abs(positioned["width"] - expected_input_width) <= 1
        live.EVIDENCE["phase"] = "reference-one-native-participant-pointer-selection"
        enter_topic_and_participant(page, original_input=original_input)
        frontend.require()
        live.screenshot(page, "native-participant-reference-selected")
        assert not errors and not attempts
    except Exception as exc:
        live.EVIDENCE["failure"] = {"type": type(exc).__name__, "message": str(exc)[:2000]}
        try:
            live.screenshot(page, "native-participant-reference-first-failure")
        except Exception:
            pass
        raise
    finally:
        capture_observers(page, "final-native-participant-reference")
        native_error_failure = None
        if sys.exc_info()[0] is None:
            try:
                documents = live.EVIDENCE.get("observer_documents", ())
                origins = [origin for document in documents for origin in
                           (document.get("evidence") or {}).get("origins", ())]
                assert not any(origin["owner"] in {"workspace-layout", "report-preview"} for origin in origins), "Native reference must not mount app observers."
                require_no_native_window_errors(documents)
            except AssertionError as exc:
                native_error_failure = exc
                live.EVIDENCE["failure"] = {"type": type(exc).__name__,
                    "stage": "terminal-native-window-errors", "message": str(exc)[:2000]}
        live.EVIDENCE["browser_errors"] = errors
        live.EVIDENCE["external_requests"] = attempts
        (live.ROOT / "results.json").write_text(json.dumps(live.EVIDENCE, indent=2) + "\n")
        context.close()
        browser.close()
        if native_error_failure is not None:
            raise native_error_failure


def exercise(browser_type, engine, *, patched):
    scope = "repaired" if patched else "unpatched-baseline"
    live.ROOT = OUT / scope / engine
    live.ROOT.mkdir(parents=True, exist_ok=True)
    live.EVIDENCE = {"synthetic_only": True, "browser": engine, "scope": scope,
                     "checks": {}, "events": [], "artifacts": {}, "tested_checkout":
                     subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()}
    browser = browser_type.launch(headless=True)
    context = browser.new_context(viewport={"width": 1365, "height": 900})
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": URL}])
    attempts, errors, date_responses = [], [], []
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in {"data", "blob"} or parsed.hostname == "127.0.0.1" and parsed.port == PORT:
            request.continue_()
        else:
            attempts.append(parsed.hostname)
            request.abort()
    context.route("**/*", route)
    page = context.new_page()
    page.add_init_script(DATE_EVENTS + "\n" + (ROOT / "scripts/qa_training_observer_diagnostics.js").read_text())
    TrainingDateDelivery(lambda row: live.EVIDENCE.setdefault("date_wire", []).append(row)).attach(page)
    page.set_default_timeout(20000)
    started = time.monotonic()
    def page_error(error):
        message = str(error)[:500]
        errors.append(message)
        records = live.EVIDENCE.setdefault("browser_error_events", [])
        records.append({"message": message, "phase": live.EVIDENCE.get("phase"),
                        "elapsed_seconds": time.monotonic() - started})
        if len(records) > 8:
            records.pop(0)
    page.on("pageerror", page_error)
    page.on("response", lambda response: date_responses.append(response) if "/DateInput." in response.url and response.url.endswith(".js") else None)
    try:
        frontend = None
        if patched:
            live.EVIDENCE["phase"] = "validate-pinned-repaired-frontend"
            frontend = TrainingFrontendDelivery()
            frontend.attach(page)
            live.EVIDENCE["frontend_delivery"] = frontend.receipts
        live.EVIDENCE["phase"] = "open-synthetic-server"
        page.goto(URL, wait_until="domcontentloaded")
        live.EVIDENCE["phase"] = "load-synthetic-fixture"
        live.load_fixture(page, "prefill")
        page.wait_for_function(READY, timeout=25000)
        date, field = open_form(page)
        expect(field).to_have_value("")
        if patched:
            live.EVIDENCE["phase"] = "enter-topic-and-participant"
            page.evaluate((ROOT / "scripts/qa_training_form_observations.js").read_text())
            # A multiselect deliberately keeps its popup open after selection.
            # Complete these existing entry actions before the date's normal
            # pointer/keyboard sequence, keeping the later clear assertion
            # independent of the other widget's open-popup state.
            # No extra dismissal gesture or hidden-control click is added.
            enter_topic_and_participant(page)
            capture_form(page, "participant-selected", require_participant=True)
        replace_date(page, field, "2026/09/14", "typed-single-date")
        if patched:
            capture_form(page, "after-typed-date", require_participant=True)
        expect(field).to_have_value("2026/09/14")
        assert len(date_responses) == 1
        asset = date_responses[0]
        asset_hash = sha256(asset.body()).hexdigest()
        live.EVIDENCE["date_asset"] = {"url": asset.url, "sha256": asset_hash}
        assert (asset_hash != compat.ORIGINAL_SHA256) == patched
        if patched:
            expected = json.loads((OUT / "compatibility-patch.json").read_text())
            assert asset_hash == expected["patched_sha256"] and expected["bundle"] in asset.url
            frontend.require()
        if not patched:
            expect(date.locator('[aria-live="assertive"]')).to_contain_text("Select the second date.")
            record_date(page, date, "single-date-announced-as-range")
            live.screenshot(page, "observed-scalar-announcement-defect")
            assert not errors and not attempts
            return
        selected_date(date, "2026/09/14")
        record_date(page, date, "typed-single-date")
        select_day(page, field, 15)
        capture_form(page, "after-one-calendar-selection", require_participant=True)
        selected_date(date, "2026/09/15")
        record_date(page, date, "one-calendar-selection-closes")
        live.screenshot(page, "correct-single-date-announcement")
        live.EVIDENCE["phase"] = "keyboard-calendar-selection"
        field.click()
        field.press("ArrowDown")
        page.wait_for_function("() => document.activeElement?.getAttribute('role')==='gridcell'")
        page.keyboard.press("ArrowRight")
        page.keyboard.press("Enter")
        expect(field).to_have_value("2026/09/16")
        selected_date(date, "2026/09/16")
        capture_form(page, "after-keyboard-calendar-selection", require_participant=True)
        record_date(page, date, "keyboard-single-selection")
        baseline = receipt(page)
        assert baseline and baseline["working"] == baseline["durable"]
        record_date_control(page, date, "before-native-clear")
        clear = date.get_by_role("button", name="Clear value", exact=True)
        expect(clear).to_have_count(1)
        expect(clear).to_be_visible()
        live.EVIDENCE["phase"] = "native-clear-date"
        clear.click()
        expect(field).to_have_value("")
        expect(date.locator('[aria-live="assertive"]')).to_have_text("")
        # Mouse Clear retains native input focus, rather than opening another
        # calendar that can intercept the next form action's pointer release.
        expect(field).to_be_focused()
        expect(page.locator('[data-baseweb="calendar"]')).to_have_count(0)
        record_date(page, date, "cleared-date")
        submit = page.get_by_role("button", name="Add completed training", exact=True)
        submit_form(page, submit, "missing-date")
        expect(page.get_by_text("Choose a date in September 2026", exact=True)).to_be_visible()
        await_events(page, baseline["working"]["events"], baseline)
        for value, stage in (("2026/09/", "partial-date"), ("2026/08/31", "before-month"), ("2026/10/01", "after-month")):
            date, field = open_form(page)
            replace_date(page, field, value, stage)
            record_date(page, date, stage)
            no_second_date(date)
            submit_form(page, submit, stage)
            expect(page.get_by_text("Choose a date in September 2026", exact=True)).to_be_visible()
            await_events(page, baseline["working"]["events"], baseline)
        date, field = open_form(page)
        replace_date(page, field, "2026/09/14", "valid-date-before-calendar")
        select_day(page, field, 15)
        no_second_date(date)
        submit_form(page, submit, "valid-date")
        await_events(page, [*baseline["working"]["events"], ROW], baseline)
        capture_observers(page, "before-added-session-reload")
        live.EVIDENCE["phase"] = "reload-added-session"
        page.reload(wait_until="domcontentloaded")
        await_events(page, [*baseline["working"]["events"], ROW], baseline)
        added = page.get_by_role("button", name=f"Remove session: {TITLE} · 2026-09-15", exact=True)
        added.scroll_into_view_if_needed()
        live.screenshot(page, "desktop-session-card")
        export_and_check(page, "session-added", True)
        live.EVIDENCE["phase"] = "narrow-session-card"
        page.set_viewport_size({"width": 390, "height": 844})
        added.scroll_into_view_if_needed()
        expect(added).to_be_visible()
        assert page.evaluate("() => document.documentElement.scrollWidth<=innerWidth+1"), "Training must not cause whole-page narrow overflow."
        live.screenshot(page, "narrow-session-card")
        live.EVIDENCE["phase"] = "remove-monthly-session"
        added.click()
        await_events(page, baseline["working"]["events"], baseline)
        capture_observers(page, "before-removed-session-reload")
        live.EVIDENCE["phase"] = "reload-removed-session"
        page.reload(wait_until="domcontentloaded")
        await_events(page, baseline["working"]["events"], baseline)
        export_and_check(page, "session-removed", False)
        assert not errors and not attempts
        live.screenshot(page, "training-date-session-output-complete")
    except Exception as exc:
        live.EVIDENCE["failure"] = {"type": type(exc).__name__, "message": str(exc)[:2000]}
        try:
            live.EVIDENCE["last_receipt"] = receipt(page)
            live.EVIDENCE["date_dom"] = page.locator('[data-testid="stDateInput"]').all_text_contents()
            if date.count() == 1:
                record_date_control(page, date, "first-failure")
            live.screenshot(page, "first-failure")
        except Exception:
            pass
        raise
    finally:
        if patched:
            try:
                capture_form(page, "final")
            except Exception as exc:
                live.EVIDENCE["form_observation_error"] = str(exc)[:300]
        capture_observers(page, "final")
        native_error_failure = None
        # Do not mask an earlier input/business/output failure. On success the
        # final snapshot must also check native window errors from every prior
        # document: Chromium may not surface them as Playwright pageerror.
        if sys.exc_info()[0] is None:
            try:
                require_no_native_window_errors(live.EVIDENCE.get("observer_documents", ()))
            except AssertionError as exc:
                native_error_failure = exc
                live.EVIDENCE["failure"] = {"type": type(exc).__name__,
                    "stage": "terminal-native-window-errors", "message": str(exc)[:2000]}
        live.EVIDENCE["browser_errors"] = errors
        live.EVIDENCE["external_requests"] = attempts
        (live.ROOT / "results.json").write_text(json.dumps(live.EVIDENCE, indent=2) + "\n")
        context.close()
        browser.close()
        if native_error_failure is not None:
            raise native_error_failure


@contextmanager
def server(stage):
    with tempfile.TemporaryDirectory(prefix="monthly-training-date-") as temp:
        (Path(temp) / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1", encoding="ascii")
        env = dict(os.environ, EPC_DATA_DIR=temp, EPC_MONTHLY_DOM_FIXTURE="1", EPC_MONTHLY_TRAINING_TASK="1",
                   ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled", PYTHONDONTWRITEBYTECODE="1")
        env.pop("EPC_MONTHLY_DOM_APPTEST", None)
        with (OUT / (stage + "-streamlit.log")).open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run", "tests/fixtures/workspaces/monthly_app.py",
                "--server.address", "127.0.0.1", "--server.port", str(PORT), "--server.headless", "true",
                "--browser.gatherUsageStats", "false"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Guarded synthetic Training server stopped")
                    try:
                        with urlopen(URL + "/_stcore/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("Guarded synthetic Training server did not become healthy")
                yield
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    static = Path(streamlit.__file__).parent / "static"
    asset = static / "static" / "js" / compat.BUNDLE_NAME
    assert sha256(asset.read_bytes()).hexdigest() == compat.ORIGINAL_SHA256, "Baseline requires the exact unpatched locked wheel."
    assert compat.INDEX_BUNDLE.encode() in (static / "index.html").read_bytes(), "Baseline must actually select the unpatched entry."
    failures = []
    with sync_playwright() as playwright:
        with server("baseline"):
            for name, engine in (("chromium", playwright.chromium), ("playwright-webkit", playwright.webkit)):
                try:
                    exercise(engine, name, patched=False)
                except Exception as exc:
                    failures.append("baseline " + name + ": " + str(exc)[:300])
        if failures:
            raise AssertionError("The planned scalar-date baseline was not established: " + "; ".join(failures))
        patch_receipt = compat.patch_bundle(static, installed_version=version("streamlit"))
        (OUT / "compatibility-patch.json").write_text(json.dumps(patch_receipt, indent=2) + "\n")
        # Fresh server and browser contexts avoid reusing the original static
        # cache; the widget protocol/control itself remains the production one.
        with server("repaired"):
            for name, engine in (("chromium", playwright.chromium), ("playwright-webkit", playwright.webkit)):
                try:
                    exercise_participant_reference(engine, name)
                except Exception as exc:
                    failures.append("native participant reference " + name + ": " + str(exc)[:300])
            for name, engine in (("chromium", playwright.chromium), ("playwright-webkit", playwright.webkit)):
                try:
                    exercise(engine, name, patched=True)
                except Exception as exc:
                    failures.append("repaired " + name + ": " + str(exc)[:300])
    if failures:
        raise AssertionError("Native Training date failures: " + "; ".join(failures))
    print("PASS actual scalar-date accessibility state, one-date entry, session durable add/remove and Word/PDF output in both engines")


if __name__ == "__main__":
    main()
