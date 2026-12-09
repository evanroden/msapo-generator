"""Local actual-PO DOM checks. Segment injection is simulation, never hardware proof."""
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse

from dotenv import dotenv_values
from playwright.sync_api import expect, sync_playwright
from qa_device_metadata import browser_evidence

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "test-artifacts" / "po-adaptive"
URL = "http://127.0.0.1:8519"
REPORT = {"synthetic_only": True, "native_hardware": False, "checks": [], "geometry": {}}


def check(name, value, detail=None):
    REPORT["checks"].append({"name": name, "passed": bool(value), "detail": detail})
    if not value:
        raise AssertionError(name + ": " + str(detail))


def settle(page, mode):
    page.wait_for_function("mode => document.querySelector('.epc-workspace')?.dataset.epcMode === mode", arg=mode)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def inject(page, segments):
    page.evaluate("""segments => {
        Object.defineProperty(window, 'viewport', {configurable:true,value:{segments}});
        window.dispatchEvent(new Event('resize'));
    }""", segments)


def geometry(page):
    return page.locator(".epc-workspace").evaluate("""root => ({
        mode:root.dataset.epcMode,root:root.getBoundingClientRect().toJSON(),
        pairs:[...root.querySelectorAll('.epc-workspace-pair')].map(pair=>({
            id:pair.querySelector('[data-epc-pair]').dataset.epcPair, active:pair.dataset.epcActive,
            pair:pair.getBoundingClientRect().toJSON(),
            preview:pair.querySelector('.epc-workspace-reference').getBoundingClientRect().toJSON(),
            top:parseFloat(getComputedStyle(pair.querySelector('.epc-workspace-reference')).top)
        }))})""")


def capture(page, browser, name):
    observed = geometry(page)
    REPORT["geometry"][browser + "-" + name] = observed
    page.screenshot(path=str(OUT / (browser + "-" + name + ".png")))
    return observed


def preview_position(reference):
    """Read the current stacked page and retained reading position."""
    return reference.locator(".report-preview").evaluate("""panel => ({
        page:panel._previewState.page,
        offset:panel._previewState.offset,
        label:panel.querySelector('.report-preview-position').textContent,
        scrollTop:panel.querySelector('.report-preview-scroll').scrollTop,
        scope:panel._previewState.scope
    })""")


def full_app_runs(page):
    return int(page.get_by_text(re.compile(r"^Synthetic full-app run count: ")).inner_text().rsplit(": ",1)[1])


def scroll_preview_to_page(reference, index):
    """Scroll genuine source/result pages; dispatch the normal passive event."""
    reference.locator('.report-preview-scroll').evaluate("""(scroll, index) => {
        const figure=scroll.querySelector('figure[data-index="'+index+'"]');
        if (!figure) throw Error('The expected generated/source page is missing');
        scroll.scrollTop=figure.offsetTop-scroll.offsetTop+12;
        scroll.dispatchEvent(new Event('scroll',{bubbles:true}));
    }""", index)
    expect(reference.locator('.report-preview-position')).to_have_text(
        re.compile(r'^'+str(index+1)+r' /'), timeout=20000)


def wait_preview_ack(reference, *, image, page_number):
    loaded = reference.locator(f'img[alt="{image} — page {page_number + 1}"]')
    expect(loaded).to_be_visible()
    expect(loaded).to_have_js_property("complete", True)
    assert loaded.evaluate("node=>node.naturalWidth>0"), "Selected original/result page is not decoded"
    # Wait on the actual fragment's request acknowledgment. The old assertion
    # read state.timer, a removed private implementation field that was always
    # undefined after invocation-local cleanup was introduced.
    expect(reference.locator('[data-qa-preview-ack]').last).to_have_attribute(
        'data-request-pages', re.compile(r'(^|,)' + str(page_number) + r'(,|$)'))
    reference.locator(".report-preview").evaluate("""async (panel, expected) => {
        const deadline=performance.now()+15000;
        while (performance.now()<deadline) {
            const state=panel._previewState;
            if (state.page===expected.page &&
                JSON.parse(state.sent||'{}').pages?.includes(expected.page)) return;
            await new Promise(resolve=>requestAnimationFrame(resolve));
        }
        throw new Error('Preview scroll never acknowledged requested page');
    }""", {"page":page_number})


def exercise(engine, name):
    browser = engine.launch(headless=True)
    page = browser.new_page(viewport={"width":1440,"height":900})
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    from qa_po_diagnostics import PODiagnostics
    diagnostics = PODiagnostics(OUT / "diagnostics", name)
    try:
        diagnostics.start(page)
        REPORT.setdefault('environments', {})[name] = browser_evidence(page, engine=name, input_method='Playwright pointer/keyboard and semantic labels; simulated fold segments')
        exercise_page(page, name, errors)
    except Exception:
        diagnostics.failure_snapshot(page)
        page.screenshot(path=str(OUT / (name + "-failure.png")))
        raise
    finally:
        diagnostics.close()
        browser.close()


def exercise_page(page, name, errors):
    blocked=[]
    def local_request(route):
        parsed=urlparse(route.request.url)
        # First-party Streamlit v2 modules may use blob URLs in WebKit.
        # Those are browser-local bytes, not an external reader/network route.
        if parsed.scheme in {'blob','data'} or (parsed.hostname=='127.0.0.1' and parsed.port==8519):
            route.continue_()
        else:
            blocked.append(parsed.scheme+':'+(parsed.hostname or 'external'))
            route.abort()
    page.route("**/*", local_request)
    REPORT.setdefault('blocked_external',{})[name]=blocked
    page.goto(URL, wait_until="domcontentloaded")
    page.wait_for_selector(".st-key-epc_pair_purchase_review")
    settle(page, "wide")
    for label in ("Review scope, inclusions, and exclusions", "Change a value the tool already filled"):
        page.get_by_text(label, exact=True).click()
    review = page.locator(".st-key-epc_pair_purchase_review")
    package = page.locator(".st-key-epc_pair_purchase_package")
    scope = page.get_by_label("Scope of Work", exact=True)
    # This real source is lazily rasterized. Assert the accessible document
    # panel AND decoded first page, not merely the first visual page frame.
    source_panel = review.locator(".report-preview")
    expect(source_panel).to_be_visible()
    source_panel.scroll_into_view_if_needed()
    # This fixture selects invented sample text. Its decoded raster must
    # identify itself as a sample, not masquerade as an original upload.
    first_source_page = review.locator(".report-preview img").first
    try:
        expect(first_source_page).to_be_visible(timeout=30000)
        expect(first_source_page).to_have_attribute("alt", re.compile(r"^Synthetic sample quote — page 1$"))
        check(name + " visible original page decoded", first_source_page.evaluate("node=>node.complete && node.naturalWidth>0"))
    except Exception:
        # Synthetic-only structural receipt, including the actual alt/title.
        # Captures first failures instead of retrying an invisible test step.
        REPORT.setdefault("first_source_diagnostics", {})[name] = source_panel.evaluate("""panel => ({
            title:panel.querySelector(".report-preview-status")?.textContent,
            figures:panel.querySelectorAll("figure").length,
            images:[...panel.querySelectorAll("img")].map(n=>({alt:n.alt,complete:n.complete,
                naturalWidth:n.naturalWidth,visible:!!n.getClientRects().length})),
            scriptState:document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state')
        })""")
        raise
    check(name + " exactly one authoritative scope editor", scope.count() == 1)
    # Summary cards must size against the editor pane, not the outer viewport.
    # 669px open portrait has a ~330px editor beside its reference.
    page.set_viewport_size({"width":669,"height":885})
    settle(page, "wide")
    cards = page.locator(".po-summary-metrics .metric-card")
    expect(cards).to_have_count(3)
    card_boxes = cards.evaluate_all("nodes=>nodes.map(n=>n.getBoundingClientRect().toJSON())")
    check(name + " portrait summary cards remain readable", all(box["width"] >= 150 for box in card_boxes), card_boxes)
    amounts = page.locator(".po-summary-metrics .metric-card").last.locator(".metric-value")
    check(name + " portrait amount stays on one line", amounts.evaluate("n=>n.getBoundingClientRect().height<=parseFloat(getComputedStyle(n).lineHeight)+1"))
    page.screenshot(path=str(OUT / (name + "-portrait-summary.png")))
    page.set_viewport_size({"width":1440,"height":900})
    settle(page, "wide")

    page.locator('[data-testid="stMain"]').evaluate("node => {node.scrollTop=650}")
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
    wide = capture(page, name, "wide-source")
    check(name + " source pins within long review", abs(wide["pairs"][0]["preview"]["top"] - wide["pairs"][0]["top"]) <= 3, wide["pairs"][0])
    scope.click()
    scope.fill("Synthetic typing without blur; preserve this through book and tabletop.")
    scope.evaluate("node=>{node.setSelectionRange(10,16);window.__qaPOScopeNode=node;}")
    def scope_state():
        return scope.evaluate("""node=>({text:node.value,start:node.selectionStart,end:node.selectionEnd,
            same_node:node===window.__qaPOScopeNode,connected:node.isConnected,
            focused:document.activeElement===node})""")
    before = scope_state()
    check(name + " focused native scope baseline", before["same_node"] and before["focused"], before)
    generation = page.get_by_text(re.compile(r"^Synthetic generation count: \d+$"))
    resize_runs = full_app_runs(page)
    resize_generation = generation.inner_text()
    check(name + " resize starts before package generation",
          resize_generation == "Synthetic generation count: 0", resize_generation)
    inject(page, [{"x":0,"y":0,"width":650,"height":900},{"x":690,"y":0,"width":750,"height":900}])
    settle(page, "book")
    book = capture(page, name, "book")
    check(name + " asymmetric book clearance", book["pairs"][0]["preview"]["left"] >= 693, book["pairs"][0])
    book_state = scope_state()
    check(name + " book retains exact native scope node and unblurred selection",
          book_state == before, {"before": before, "after": book_state})
    inject(page, [{"x":0,"y":0,"width":1440,"height":380},{"x":0,"y":410,"width":1440,"height":490}])
    settle(page, "tabletop")
    table = capture(page, name, "tabletop-review")
    active = [pair for pair in table["pairs"] if pair["active"] == "true"]
    check(name + " one upper matching source", len(active) == 1 and active[0]["id"] == "purchase_review" and active[0]["preview"]["bottom"] <= 383, active)
    check(name + " lower work surface", table["root"]["top"] >= 413 and table["root"]["bottom"] <= 903, table["root"])
    after = scope_state()
    check(name + " tabletop retains exact native scope node and unblurred selection",
          before == after, {"before": before, "after": after})
    inject(page, None); settle(page, "wide")
    unfolded = scope_state()
    check(name + " unfolded scope retains exact native editor state",
          unfolded == before, {"before": before, "after": unfolded})
    expect(page.get_by_test_id("stApp")).to_have_attribute("data-test-script-state", "notRunning")
    after_runs, after_generation = full_app_runs(page), generation.inner_text()
    check(name + " scope layout transitions avoid full reruns and package generation",
          after_runs == resize_runs and after_generation == resize_generation,
          {"full_runs_before": resize_runs, "full_runs_after": after_runs,
           "generation_before": resize_generation, "generation_after": after_generation})
    # Long, explicitly reviewed synthetic scope produces a real multipage
    # MSAPO with the repository template, not a fabricated preview document.
    reviewed_scope = "Synthetic reviewed PO scope for adaptive acceptance." + "\n" + "\n".join(
        f"{number + 1}. Inspect invented pump assembly and record synthetic verification details for review."
        for number in range(55))
    scope.fill(reviewed_scope); scope.press("Tab")
    requester = page.get_by_label("Your name (Requester / Asset Manager) *", exact=True)
    requester.fill("Synthetic Browser Reviewer"); requester.press("Tab")
    page.get_by_role("button", name="Generate both files and Smartsheet link", exact=True).click()
    page.get_by_text("Synthetic generation count: 1", exact=True).wait_for(timeout=150000)
    package.locator('img[alt^="Generated MSAPO — page "]').first.wait_for()
    check(name + " package viewer has no navigation/zoom/enlarge toolbar",
          package.locator('.report-preview-tools, [data-action="previous"], '
                          '[data-action="next"], [data-action="enlarge"], '
                          'select[aria-label="Preview zoom"]').count() == 0)
    scroll_preview_to_page(package,1)
    wait_preview_ack(package,image="Generated MSAPO",page_number=1)
    output_view = preview_position(package)
    # Normal scrolling requests a bounded raster in its fragment, never
    # replaying a PO business mutation or generating another form.
    app_runs = full_app_runs(page)
    scroll_preview_to_page(package,0)
    wait_preview_ack(package,image="Generated MSAPO",page_number=0)
    scroll_preview_to_page(package,1)
    wait_preview_ack(package,image="Generated MSAPO",page_number=1)
    check(name + " preview scrolling avoids full-app reruns",full_app_runs(page)==app_runs,
          {"before":app_runs,"after":full_app_runs(page)})
    # The selected synthetic sample remains in the earlier correction pair.
    # A genuine uploaded original uses a different truthful source label.
    check(name + " obsolete Compare original quote switch removed",
          page.get_by_label("Compare original quote", exact=True).count() == 0)
    # The earlier source viewer is lazy. Scroll the actual reference pane
    # into the viewport before expecting a decoded page from its fragment.
    # A permanently visible pane must still load: no retries or forced DOM clicks.
    review.locator(".epc-workspace-reference").scroll_into_view_if_needed()
    review.locator('img[alt^="Synthetic sample quote — page "]').first.wait_for()
    scroll_preview_to_page(review,1)
    wait_preview_ack(review,image="Synthetic sample quote",page_number=1)
    package.scroll_into_view_if_needed()
    wait_preview_ack(package,image="Generated MSAPO",page_number=1)
    returned_view = preview_position(package)
    check(name + " earlier quote inspection restores output reading page and scope",
          all(returned_view[key]==output_view[key] for key in ("page","scope","label")),
          {"before":output_view,"after":returned_view})
    check(name + " earlier quote inspection restores output reading offset",
          abs(returned_view["offset"]-output_view["offset"])<=3 and
          abs(returned_view["scrollTop"]-output_view["scrollTop"])<=3,
          {"before":output_view,"after":returned_view})
    check(name + " earlier quote inspection never regenerates",
          page.get_by_text("Synthetic generation count: 1", exact=True).count() == 1)
    inject(page, [{"x":0,"y":0,"width":1440,"height":380},{"x":0,"y":410,"width":1440,"height":490}])
    settle(page, "tabletop")
    page.locator(".epc-workspace").evaluate("""root=>{
       const pair=root.querySelector('.st-key-epc_pair_purchase_package');
       root.scrollTop+=pair.getBoundingClientRect().top-root.getBoundingClientRect().top+70;
    }""")
    page.wait_for_function("document.querySelector('.st-key-epc_pair_purchase_package').dataset.epcActive==='true'")
    capture(page, name, "tabletop-package")
    inject(page, None); settle(page, "wide")
    page.set_viewport_size({"width":390,"height":844}); settle(page, "compact")
    check(name + " compact reflow", page.evaluate("document.documentElement.scrollWidth<=document.documentElement.clientWidth+2"))
    package.get_by_role("button", name="View preview", exact=True).click()
    check(name + " local preview opens", package.locator(".epc-workspace-reference").is_visible())
    package.get_by_role("button", name="Back to editing", exact=True).click()
    check(name + " local editing return", package.locator(".epc-workspace-reference").is_hidden())
    capture(page, name, "compact")
    from workspace_touch_acceptance import exercise_touch_targets
    REPORT.setdefault('touch_targets',{})[name]=exercise_touch_targets(page,output=OUT,name=name)
    from workspace_text_acceptance import exercise_larger_text
    REPORT.setdefault('larger_text',{})[name]=exercise_larger_text(page,scope,output=OUT,name=name)
    check(name + " no browser errors", not errors, errors)
    check(name + " zero external browser requests", not blocked, blocked)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    failures = []
    renderer = shutil.which("libreoffice") or shutil.which("soffice")
    if not renderer:
        raise RuntimeError("PO actual-output browser acceptance requires LibreOffice")
    REPORT["renderer"] = subprocess.check_output([renderer,"--version"],text=True).strip()
    REPORT["output_builder"] = "app.document_generator.build_msapo_pdf"
    with tempfile.TemporaryDirectory(prefix="po-adaptive-synthetic-") as temp:
        env = dict(os.environ, **{k:v for k,v in dotenv_values(ROOT / ".env.example").items() if v is not None})
        env.update(EPC_DATA_DIR=temp, ANTHROPIC_API_KEY="test-key-not-used", SMARTSHEET_API_MODE="disabled")
        log = (OUT / "streamlit.log").open("w")
        process = subprocess.Popen([sys.executable,"-m","streamlit","run","tests/fixtures/workspaces/po_app.py","--server.address","127.0.0.1","--server.port","8519","--server.headless","true","--browser.gatherUsageStats","false"],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if process.poll() is not None: raise RuntimeError("Synthetic PO app stopped")
                try:
                    with urllib.request.urlopen(URL + "/_stcore/health", timeout=1) as response:
                        if response.status == 200: break
                except OSError: pass
                time.sleep(.1)
            with sync_playwright() as p:
                for engine, name in ((p.chromium, "chromium"), (p.webkit, "playwright-webkit")):
                    try:
                        exercise(engine, name)
                    except Exception as exc:
                        import traceback
                        failures.append({"browser": name, "error": str(exc), "traceback": traceback.format_exc()})
        finally:
            process.terminate(); process.wait(timeout=15); log.close()
            evidence = Path(temp) / "evidence"
            if evidence.exists():
                shutil.copytree(evidence, OUT / "actual-msapo", dirs_exist_ok=True)
            REPORT["failures"] = failures
            (OUT / "geometry-and-results.json").write_text(json.dumps(REPORT, indent=2))
    if failures:
        raise AssertionError("Actual PO DOM failures: " + "; ".join(failure["browser"] + ": " + failure["error"] for failure in failures))


if __name__ == "__main__": main()
