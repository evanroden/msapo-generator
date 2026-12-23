"""Native issue-page choices through the existing isolated Monthly QA route.

Real source uploads, issue controls and reload; no injected draft/session state,
replacement save handler, live service, private source or paid reader.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse

import pymupdf
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import qa_monthly_live as live

ALPHA = "synthetic-alpha-equipment.pdf"
BETA = "synthetic-beta-equipment.pdf"
ISSUES = ".st-key-epc_pair_monthly_issues"


def open_paged_issues(page):
    """Use the real page selector, including after a browser reload."""
    picker = page.get_by_role("combobox", name="Report page").first
    expect(picker).to_be_visible(timeout=45000)
    picker.click()
    page.get_by_role("option", name=re.compile(r"Equipment Performance Issues")).click()


def source_pdf(label, pages):
    with pymupdf.open() as document:
        for number in range(1, pages + 1):
            page = document.new_page()
            page.insert_text((45, 65), "TEST ONLY - ALL RECORDS INVENTED")
            page.insert_text((45, 100), f"Synthetic {label} equipment inspection page {number}.")
            page.insert_text((45, 135), "September 2026; Demo North; follow-up remains open.")
        return document.tobytes()


def choose(page, control, value, record):
    def snapshot():
        return control.evaluate("""node => {
            const rect=node.getBoundingClientRect();
            const hit=document.elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2);
            return {node:window.__issueSelectId(node), connected:node.isConnected,
                rect:rect.toJSON(), expanded:node.getAttribute('aria-expanded'),
                readonly:node.readOnly, disabled:node.disabled, focused:document.activeElement===node,
                hit:{tag:hit?.tagName,node:window.__issueSelectId(hit),text:hit?.textContent?.slice(0,100)},
                running:document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state'),
                events:window.__issueSelectEvents.slice(-40)};
        }""")
    receipt = {"target": value}
    record["choices"].append(receipt)
    control.click()
    receipt["after_click"] = snapshot()
    try:
        page.get_by_role("option", name=value, exact=True).click()
    finally:
        receipt["after_option_attempt"] = snapshot()



def open_gallery(issue, rounds=10):
    evidence = issue.get_by_text("Evidence", exact=True)
    evidence_details = evidence.locator("xpath=ancestor::details[1]")
    if evidence_details.get_attribute("open") is None:
        # The source manager can start a full rerun as its Done click returns.
        # Wait for the real Issue summary to own the pointer after that rerun;
        # otherwise WebKit can scroll to the adjacent section during the click.
        # This wait stays inside the existing stopwatch and we click only once.
        evidence_summary = evidence.locator("xpath=ancestor::summary[1]")
        evidence_summary.evaluate("node => node.scrollIntoView({block: 'center', behavior: 'instant'})")
        evidence_summary.evaluate("""node => new Promise((resolve, reject) => {
            const deadline = performance.now() + 10000;
            let stable = 0, running = 0, missed = 0, last = {};
            const frame = () => {
                const app = node.closest('[data-testid="stApp"]');
                const r = node.getBoundingClientRect();
                const hit = document.elementFromPoint(r.left + r.width/2, r.top + r.height/2);
                last = {connected:node.isConnected,
                    appState:app?.getAttribute('data-test-script-state') ?? null,
                    globalAppState:document.querySelector('[data-testid="stApp"]')
                        ?.getAttribute('data-test-script-state') ?? null,
                    ownsHit:hit === node || node.contains(hit), hitTag:hit?.tagName ?? null,
                    rect:{left:r.left,top:r.top,width:r.width,height:r.height},
                    viewport:{width:innerWidth,height:innerHeight}, runningFrames:running, missedFrames:missed};
                if (!node.isConnected || performance.now() > deadline) {
                    const reason = node.isConnected ? 'deadline' : 'detached';
                    reject(new Error('Issue Evidence summary never received a stable native hit: '
                        + reason + ' ' + JSON.stringify(last)));
                    return;
                }
                if (app?.getAttribute('data-test-script-state') !== 'notRunning') {
                    running++;
                    stable = 0;
                } else {
                    if (r.width > 0 && r.height > 0 && (hit === node || node.contains(hit))) {
                        if (++stable >= 2) { resolve(); return; }
                    } else {
                        missed++;
                        stable = 0;
                        node.scrollIntoView({block:'center', behavior:'instant'});
                    }
                }
                requestAnimationFrame(frame);
            };
            requestAnimationFrame(frame);
        })""")
        if evidence_details.get_attribute("open") is None:
            evidence_summary.click()
        expect(evidence_details).to_have_attribute("open", "")
    summary = issue.get_by_text("Choose supporting pages by preview", exact=True)
    details = summary.locator("xpath=ancestor::details[1]")
    combobox = issue.get_by_role("combobox", name="Source file to inspect", exact=True)
    # A rerun after the source manager closes can shift the layout or move the
    # page: WebKit has landed on Training Summary and on Proposals with the
    # gallery still closed. Each round centers the summary, confirms it is in
    # view, clicks the native control only while the gallery is closed (never
    # a force-click), and gives the gallery a few seconds to appear.
    for _ in range(rounds):
        if details.get_attribute("open") is None:
            summary.evaluate("node => node.scrollIntoView({block: 'center'})")
            try:
                expect(summary).to_be_in_viewport(timeout=1500)
            except AssertionError:
                continue
            summary.click()
        try:
            expect(combobox).to_be_visible(timeout=3000)
            return
        except AssertionError:
            continue
    expect(combobox).to_be_visible()


def checkbox(issue, filename, number):
    return issue.get_by_role("checkbox", name=f"Include {filename} · page {number} as issue evidence", exact=True)


def tags(issue):
    # Read the existing canonical multiselect, not the gallery's UI mirrors.
    selected = issue.get_by_test_id("stMultiSelect").filter(has_text="Supporting source pages")
    return selected.locator("[data-tag]").all_text_contents()


def assert_tags(issue, expected):
    selected = issue.get_by_test_id("stMultiSelect").filter(has_text="Supporting source pages")
    expect(selected.locator("[data-tag]")).to_have_text(expected)


def browser_task(browser_type, name):
    from scripts import qa_monthly_adaptive as qa
    options = {"headless": True}
    if name == "playwright-webkit" and os.environ.get("EPC_QA_WEBKIT_EXECUTABLE"):
        options["executable_path"] = os.environ["EPC_QA_WEBKIT_EXECUTABLE"]
    browser = browser_type.launch(**options)
    context = browser.new_context(viewport={"width": 1365, "height": 900})
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": qa.URL}])
    external, errors = [], []

    def route(request):
        address = urlparse(request.request.url)
        if address.scheme in {"data", "blob"} or (address.hostname == "127.0.0.1" and address.port == urlparse(qa.URL).port):
            request.continue_()
        else:
            external.append(address.hostname)
            request.abort()

    context.route("**/*", route)
    context.add_init_script("""(() => {
        const ids=new WeakMap();let next=0;
        window.__issueSelectId=node=>{if(!node)return null;if(!ids.has(node))ids.set(node,++next);return ids.get(node)};
        window.__issueSelectEvents=[];
        for(const type of ['pointerdown','pointerup','click','focus','blur','keydown','input','change']){
            document.addEventListener(type,event=>{
                const box=event.target?.closest?.('[data-testid="stSelectbox"]');
                if(!box||!['Source file to inspect','Pages to review'].some(label=>box.textContent.includes(label)))return;
                const input=box.querySelector('[role="combobox"]');
                const items=window.__issueSelectEvents;
                items.push({type,trusted:event.isTrusted,node:window.__issueSelectId(input),
                    target:window.__issueSelectId(event.target),expanded:input?.getAttribute('aria-expanded'),
                    running:document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state'),
                    at:performance.now(),x:event.clientX??null,y:event.clientY??null,
                    rect:input?.getBoundingClientRect().toJSON(), connected:input?.isConnected,
                    focused:document.activeElement===input,
                    hitTag:document.elementFromPoint(event.clientX||0,event.clientY||0)?.tagName});
                if(items.length>200)items.shift();
            },{capture:true,passive:true});
        }
    })();""")
    page = context.new_page()
    from scripts.workspace_wire_observations import WireObservations
    wire = WireObservations(urlparse(qa.URL).port)
    wire.attach(page)
    page.set_default_timeout(30000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    output = qa.OUT / name
    output.mkdir(parents=True, exist_ok=True)
    alpha, beta = source_pdf("alpha", 5), source_pdf("beta", 2)
    from app.monthly_report_paged_editor import available as paged_available
    paged = paged_available()
    record = {"synthetic_only": True, "actual_route": "Monthly QA prefill, native file upload and issue editor",
              "editor": "paged" if paged else "scrolling",
              "inputs": {ALPHA: sha256(alpha).hexdigest(), BETA: sha256(beta).hexdigest()},
              "steps": [], "choices": [], "external": external, "errors": errors,
              "limits": ["No physical-device or production acceptance", "This journey checks selection and previews, not the separate report output gate"]}
    try:
        page.goto(qa.URL, wait_until="domcontentloaded")
        page.get_by_role("button", name="Load known-value report", exact=True).click()
        # QA captions live inside the collapsed "QA details" disclosure.
        live.open_qa_details(page)
        expect(page.get_by_text(re.compile(r"^QA fixture state: known-value prefill"))).to_be_visible(timeout=90000)
        if paged:
            page.get_by_role("button", name="Sources", exact=True).click()
            expect(page.get_by_test_id("stFileUploader").filter(has_text="Add source files")).to_be_visible(timeout=45000)
        else:
            expect(page.get_by_role("textbox", name="Activity summary", exact=True)).to_be_visible(timeout=45000)
        opener = page.get_by_role("button", name="Manage source files", exact=True)
        if opener.count():
            opener.click()
        upload = page.get_by_test_id("stFileUploader").filter(has_text="Add source files")
        upload.locator('input[type="file"]').set_input_files([
            {"name": ALPHA, "mimeType": "application/pdf", "buffer": alpha},
            {"name": BETA, "mimeType": "application/pdf", "buffer": beta},
        ])
        expect(page.get_by_role("combobox", name="File to review", exact=True)).to_be_visible(timeout=45000)
        page.get_by_role("button", name="Done with source files", exact=True).click()
        if paged:
            open_paged_issues(page)
            # Only the Sources/Review correction path owns the resident
            # source widgets. They must not replace the Issue editor's native
            # disclosure or canonical selection, even during a fast move.
            expect(page.locator(".st-key-monthly_paged_source_workspace")).to_have_count(0)
        issue = page.locator(ISSUES)
        qa.scroll_pair(page, ISSUES)
        open_gallery(issue)
        assert_tags(issue, [])

        # One visible-label pointer gesture; no force-click or second attempt.
        qa.set_checkbox(issue, f"Include {ALPHA} · page 1 as issue evidence", True, name)
        assert_tags(issue, [f"{ALPHA} · page 1"])
        # The semantic input is visually hidden but keyboard-focusable. Space
        # must deliver exactly one change to the same canonical multiselect.
        second = checkbox(issue, ALPHA, 2)
        second.focus()
        second.press("Space")
        expect(second).to_be_checked()
        assert_tags(issue, [f"{ALPHA} · page 1", f"{ALPHA} · page 2"])
        record["steps"].append({"stage": "pointer-and-keyboard", "selected": tags(issue)})

        choose(page, issue.get_by_role("combobox", name="Source file to inspect", exact=True), BETA, record)
        expect(checkbox(issue, BETA, 1)).not_to_be_checked()
        qa.set_checkbox(issue, f"Include {BETA} · page 1 as issue evidence", True, name)
        assert_tags(issue, [f"{ALPHA} · page 1", f"{ALPHA} · page 2", f"{BETA} · page 1"])
        choose(page, issue.get_by_role("combobox", name="Source file to inspect", exact=True), ALPHA, record)
        qa.set_checkbox(issue, f"Include {ALPHA} · page 1 as issue evidence", False, name)
        assert_tags(issue, [f"{ALPHA} · page 2", f"{BETA} · page 1"])
        choose(page, issue.get_by_role("combobox", name="Pages to review", exact=True), "Pages 5–5 of 5", record)
        qa.set_checkbox(issue, f"Include {ALPHA} · page 5 as issue evidence", True, name)
        expected = [f"{ALPHA} · page 2", f"{ALPHA} · page 5", f"{BETA} · page 1"]
        assert_tags(issue, expected)
        issue.get_by_role("button", name=f"Preview {ALPHA} · page 5", exact=True).click()
        expect(issue.get_by_text(f"{ALPHA} · page 5 · Preview only; original and issue links are unchanged.", exact=True)).to_be_visible()
        # More than one bounded thumbnail is intentionally visible. Target the
        # enlarged page-five image by its exact caption, not a generic image
        # locator which becomes ambiguous once preview candidates are shown.
        expect(issue.get_by_test_id("stImage").filter(
            has_text=f"{ALPHA} · page 5 · Preview only; use fullscreen to examine small details."
        ).locator("img")).to_be_visible()
        record["steps"].append({"stage": "file-identity-page-five-preview", "selected": tags(issue)})

        # Use the actual shared-history action, not a fixture save wrapper.
        history = page.get_by_test_id("stExpander").filter(
            has=page.locator("summary").get_by_text("Shared report history", exact=True))
        history.locator("summary").click()
        # Opening this tracked disclosure triggers a server rerun. The table
        # can still be absent while that rerun is loading even when an earlier
        # browser saved a version. The refresh control is emitted after either
        # the populated table or the explicit empty-history message, so wait
        # for it before taking the baseline. Do not treat a transiently absent
        # table as an empty history or change the one-new-version assertion.
        expect(history.get_by_role("button", name="Refresh shared history", exact=True)).to_be_visible(timeout=30000)
        table = history.get_by_role("table", name="Saved report versions")
        empty = history.get_by_text(re.compile(r"^No shared versions saved for "))
        expect(table.or_(empty)).to_be_visible(timeout=30000)
        versions = table.get_by_role("row")
        # Empty shared history deliberately has NO table, whereas nonempty
        # history includes a header row. Count saved versions, not table rows:
        # both an empty and a populated browser baseline must gain exactly one.
        before_save_rows = versions.count()
        assert before_save_rows == 0 or before_save_rows >= 2, (
            "History table has an incomplete header or no saved version")
        before_save_versions = max(0, before_save_rows - 1)
        expect(history.get_by_role("button", name="Save shared version", exact=True)).to_be_enabled()
        history.get_by_role("button", name="Save shared version", exact=True).click()
        expected_rows = before_save_versions + 2  # header plus one new version
        expect(versions).to_have_count(expected_rows, timeout=30000)
        record["steps"].append({"stage": "shared-version-saved-once",
                                "previous_versions": before_save_versions,
                                "saved_versions": before_save_versions + 1,
                                "selected": tags(issue)})

        # Reload the real product session; its existing snapshot/recovery path
        # must restore the exact selected associations, without test injection.
        page.reload(wait_until="domcontentloaded")
        if paged:
            expect(page.get_by_role("combobox", name="Report page").first).to_be_visible(timeout=45000)
            if not page.locator(ISSUES).count():
                open_paged_issues(page)
        issue = page.locator(ISSUES)
        # The reload re-renders the whole app; the issues pair (and its
        # multiselect) does not exist until that render lands, ~5s on a
        # slow host. Asserting tags immediately races that render and
        # reports the restored selections as lost. Wait for the control.
        expect(issue.get_by_test_id("stMultiSelect").filter(
            has_text="Supporting source pages")).to_have_count(1, timeout=45000)
        assert_tags(issue, expected)
        qa.scroll_pair(page, ISSUES)
        open_gallery(issue)
        expect(checkbox(issue, ALPHA, 1)).not_to_be_checked()
        expect(checkbox(issue, ALPHA, 2)).to_be_checked()
        page.set_viewport_size({"width": 545, "height": 757})
        choose(page, issue.get_by_role("combobox", name="Source file to inspect", exact=True), BETA, record)
        expect(checkbox(issue, BETA, 1)).to_be_checked()
        expect(checkbox(issue, BETA, 2)).not_to_be_checked()
        assert_tags(issue, expected)
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 2")
        record["steps"].append({"stage": "durable-reload-narrow", "selected": tags(issue)})
        page.screenshot(path=str(output / "reloaded-narrow.png"))
        assert not external and not errors
        expect(page.get_by_text("Monthly DOM blocked external attempts: 0", exact=True)).to_be_visible()
        record["result"] = "passed"
        qa.check(name, "Issue page native pointer/Space/file distinction/preview/reload", True)
    except Exception as exc:
        record["result"] = "failed"
        record["failure"] = {"type": type(exc).__name__, "message": str(exc)[:2000]}
        try:
            page.screenshot(path=str(output / "first-failure.png"))
        except Exception as screenshot_error:
            record["screenshot_error"] = str(screenshot_error)[:300]
        raise
    finally:
        record["wire"] = wire.snapshot()
        (output / "journey.json").write_text(json.dumps(record, indent=2) + "\n")
        context.close()
        browser.close()


def main():
    from scripts import qa_monthly_adaptive as qa
    # An independently allocated loopback port prevents a concurrent QA run
    # from being mistaken for this worktree's server. Keep every attempt.
    with socket.socket() as port_probe:
        port_probe.bind(("127.0.0.1", 0))
        port = port_probe.getsockname()[1]
    qa.URL = f"http://127.0.0.1:{port}"
    qa.OUT = ROOT / "test-artifacts" / "issue-page-gallery" / secrets.token_hex(6)
    qa.OUT.mkdir(parents=True)
    qa.REPORT = {"synthetic_only": True, "physical_device": False, "browsers": {}, "checks": []}
    failures = []
    completed = False
    with tempfile.TemporaryDirectory(prefix="monthly-dom-synthetic-") as temp:
        (Path(temp) / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1", encoding="ascii")
        env = dict(os.environ, EPC_DATA_DIR=temp, EPC_MONTHLY_DOM_FIXTURE="1",
                   ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled", PYTHONDONTWRITEBYTECODE="1")
        env.pop("EPC_MONTHLY_DOM_APPTEST", None)
        with (qa.OUT / "streamlit.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run",
                "tests/fixtures/workspaces/monthly_app.py", "--server.address", "127.0.0.1",
                "--server.port", str(port), "--server.headless", "true",
                "--browser.gatherUsageStats", "false"], cwd=ROOT, env=env,
                stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Own isolated Monthly fixture stopped during startup")
                    try:
                        with urllib.request.urlopen(qa.URL + "/_stcore/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("Own isolated Monthly fixture did not become ready")
                with sync_playwright() as playwright:
                    for browser_type, name in ((playwright.chromium, "chromium"),
                                               (playwright.webkit, "playwright-webkit")):
                        try:
                            browser_task(browser_type, name)
                        except Exception as exc:
                            failures.append({"browser": name, "type": type(exc).__name__, "message": str(exc)[:2000]})
                completed = True
            finally:
                process.terminate()
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                qa.REPORT["failures"] = failures
                qa.REPORT["result"] = "passed" if completed and not failures else "failed"
                (qa.OUT / "results.json").write_text(json.dumps(qa.REPORT, indent=2) + "\n")
    if failures:
        raise AssertionError("Native issue gallery failures: " + json.dumps(failures))


if __name__ == "__main__":
    main()
