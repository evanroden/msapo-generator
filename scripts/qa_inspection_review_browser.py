"""Native synthetic inspection upload, conflict review, reopen and output."""
from hashlib import sha256
from io import BytesIO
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
import traceback
from urllib.parse import urlparse
from urllib.request import urlopen

import pymupdf
from docx import Document
from openpyxl import Workbook
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "test-artifacts" / "inspection-review-browser"
HEADERS = ("Site", "Equipment ID", "Inspection date", "Reading", "Unit", "Note")


def inputs():
    first = ("Demo North", "DRIVE-1", "2026-09-12", "24", "Hz", "Inspected")
    second = ("Demo North", "DRIVE-2", "2026-09-13", "7", "Hz", "Checked")
    book = Workbook()
    sheet = book.active
    sheet.title = "Synthetic inspections"
    sheet.append(HEADERS)
    sheet.append(first)
    sheet.append(second)
    workbook = BytesIO()
    book.save(workbook)
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((30, 30), "Inspection readings", fontsize=10)
    xs = (30, 100, 185, 270, 335, 380, 555)
    for number, row in enumerate((HEADERS, (*first[:3], "25", *first[4:]))):
        top = 55 + number * 25
        for column, value in enumerate(row):
            page.draw_rect(pymupdf.Rect(xs[column], top, xs[column + 1], top + 25))
            page.insert_text((xs[column] + 3, top + 15), str(value), fontsize=7)
    pdf = document.tobytes()
    document.close()
    return workbook.getvalue(), pdf


def named_input():
    book = Workbook()
    sheet = book.active
    sheet.title = "Synthetic inspections"
    sheet.append(("Site", "Equipment ID", "Inspection date", "Measurement type", "Reading", "Unit", "Note"))
    sheet.append(("Demo North", "DRIVE-3", "2026-09-12", "Voltage", "24", "V", "Inspected"))
    sheet.append(("Demo North", "DRIVE-3", "2026-09-12", "Current", "2", "A", "Inspected"))
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def distinct_input():
    book = Workbook()
    sheet = book.active
    sheet.title = "Synthetic inspections"
    sheet.append(HEADERS)
    sheet.append(("Demo North", "DRIVE-4", "2026-09-12", "31", "Hz", "First reading"))
    sheet.append(("Demo North", "DRIVE-4", "2026-09-12", "32", "Hz", "Second reading"))
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def free_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


# Accepting a reading runs the page twice. Between the two runs it reports
# notRunning with the new receipt already drawn, and a click made there is lost
# when the second run moves the button. Require the state to hold.
SETTLED = r'''([predicate, call]) => {
    const element = document.querySelector('[data-inspection-receipt]');
    const ready = element && !document.querySelector('[data-stale="true"]') &&
        document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning' &&
        Function('v', 'return (' + predicate + ')(v)')(JSON.parse(element.getAttribute('data-inspection-receipt')));
    if (!ready || window.__inspectionSettled?.call !== call) {
        window.__inspectionSettled = ready ? {call, since: performance.now()} : null;
        return false;
    }
    return performance.now() - window.__inspectionSettled.since >= 400;
}'''


def settled(page, predicate):
    page.wait_for_function(SETTLED, arg=[predicate, secrets.token_hex(8)], timeout=45000)
    assert page.get_by_test_id("stException").count() == 0
    return json.loads(page.locator("[data-inspection-receipt]").get_attribute("data-inspection-receipt"))


# This is the appended disposable-fixture output oracle, not the production
# Generate action. Streamlit can report notRunning while controls above it are
# still skeletons; their hydration can move the helper during a native click.
OUTPUT_READY = r'''wanted => {
    if (!['127.0.0.1', 'localhost'].includes(location.hostname)) return false;
    const element = document.querySelector('[data-inspection-receipt]');
    const main = document.querySelector('[data-testid="stMain"]');
    if (!element || !main || document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') !== 'notRunning') return false;
    let receipt;
    try { receipt = JSON.parse(element.getAttribute('data-inspection-receipt')); } catch { return false; }
    if (receipt.fingerprint !== wanted.fingerprint || receipt.revision !== wanted.revision ||
        !receipt.valid || !receipt.originals_valid) return false;
    const inFlow = node => node.isConnected && [...node.getClientRects()].some(r => r.width > 0 && r.height > 0) &&
        getComputedStyle(node).visibility !== 'hidden';
    const button = [...main.querySelectorAll('button')].find(node => node.textContent.trim() === 'Generate synthetic Word and PDF');
    return !!button && !button.disabled && inFlow(button) &&
        ![...main.querySelectorAll('[data-testid="stSkeleton"]')].some(inFlow);
}'''


def click_ready_synthetic_output(page, receipt):
    """Wait for the exact fixture state, then perform one ordinary output click."""
    deadline = time.monotonic() + 30
    page.wait_for_function(OUTPUT_READY, arg={key: receipt[key] for key in ('fingerprint', 'revision')}, timeout=30000)
    remaining = (deadline - time.monotonic()) * 1000
    if remaining <= 0:
        raise TimeoutError('Synthetic inspection output readiness exhausted click deadline')
    page.get_by_role('button', name='Generate synthetic Word and PDF', exact=True).click(timeout=remaining)


def select(page, label, text):
    control = page.get_by_role("combobox", name=label, exact=True)
    picker = page.get_by_test_id("stSelectbox").filter(has=control)
    button = picker.get_by_role("button", name="Open", exact=True)
    # Finish bringing the control into view before opening its scroll-dismissed popup.
    control.scroll_into_view_if_needed()
    expect(button).to_be_in_viewport(ratio=1)
    button.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    button.click()
    expect(control).to_have_attribute("aria-expanded", "true")
    page.get_by_role("listbox").get_by_role("option").filter(has_text=text).click()


def select_next_by_keyboard(page, control, previous, target):
    # Finish native scrolling before opening the popup. A focus-triggered
    # scroll that lands after ArrowDown dismisses the open list in WebKit.
    control.scroll_into_view_if_needed()
    expect(control).to_be_in_viewport(ratio=1)
    control.focus()
    expect(control).to_be_focused()
    control.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
    page.keyboard.press("ArrowDown")
    expect(control).to_have_attribute("aria-expanded", "true")
    options = page.get_by_role("listbox").get_by_role("option")
    prior = options.filter(has_text=previous)
    expect(prior).to_have_attribute("aria-selected", "true")
    option = options.filter(has_text=target)
    target_id = option.get_attribute("id")
    if control.get_attribute("aria-activedescendant") != target_id:
        page.keyboard.press("ArrowDown")
    expect(control).to_have_attribute("aria-activedescendant", target_id)
    page.keyboard.press("Enter")
    expect(control).to_have_attribute("aria-expanded", "false")
    expect(control).to_have_value(re.compile(re.escape(target)))


def validate(word, pdf):
    doc = Document(BytesIO(word))
    cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
    assert cells.count("DRIVE-1") == cells.count("DRIVE-2") == 1
    assert "27" in cells and "7" in cells and not {"24", "25", "26"} & set(cells)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        text = "\n".join(page.get_text() for page in document)
    assert text.count("DRIVE-1") == text.count("DRIVE-2") == 1
    lines = {line.strip() for line in text.splitlines()}
    assert {"27", "7"} <= lines and not {"24", "25", "26"} & lines
    return {"word_sha256": sha256(word).hexdigest(), "pdf_sha256": sha256(pdf).hexdigest()}


def exercise(browser, name, url, originals):
    out = OUT / name
    out.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": url}])
    record = {"browser": name, "synthetic": True, "passed": False, "errors": [], "external": []}
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in ("data", "blob") or parsed.hostname in {"127.0.0.1", "localhost"}:
            request.continue_()
        else:
            record["external"].append(parsed.hostname or parsed.scheme)
            request.abort()
    context.route("**/*", route)
    context.tracing.start(screenshots=True, snapshots=True)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda error: record["errors"].append(str(error)))
    try:
        page.goto(url, wait_until="domcontentloaded")
        settled(page, "v=>v.sources===0 && v.decisions===0")
        page.locator('input[type="file"]').set_input_files([
            {"name": "synthetic.xlsx", "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "buffer": originals[0]},
            {"name": "synthetic.pdf", "mimeType": "application/pdf", "buffer": originals[1]},
        ])
        settled(page, "v=>v.sources===2 && v.originals_valid && v.decisions===0")
        panel = page.get_by_test_id("stExpander").filter(has=page.get_by_text("Inspection measurements", exact=True))
        expect(panel).to_have_count(1)
        if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            panel.locator("summary").click()
        page.get_by_role("button", name="Review current inspection files", exact=True).click()
        settled(page, "v=>v.decisions===0")
        page.get_by_role("button", name="Accept these 1 readings", exact=True).click()
        settled(page, "v=>v.decisions===1")
        select(page, "Reading to review", "DRIVE-1")
        settled(page, "v=>v.decisions===1")
        select(page, "Original reading", "synthetic.pdf")
        expect(page.get_by_role("textbox", name="Reading", exact=True)).to_have_value("25")
        page.get_by_role("button", name="Mark reading ready", exact=True).click()
        settled(page, "v=>v.decisions===2")
        page.get_by_role("button", name="Add reviewed inspection tables to Activity", exact=True).click()
        included = settled(page, "v=>v.tables.length===2 && v.valid")
        rows = [row for table in included["tables"] for row in table["rows"]]
        assert sorted((row[1], row[3]) for row in rows) == [("DRIVE-1", "25"), ("DRIVE-2", "7")]
        assert included["text"] == "Keep this synthetic note."
        # A later correction must invalidate the included table until the
        # reviewed change is deliberately included, not export stale rows.
        page.get_by_role("textbox", name="Reading", exact=True).fill("26")
        page.get_by_role("button", name="Mark reading ready", exact=True).click()
        settled(page, "v=>v.decisions===2 && !v.valid")
        page.get_by_role("button", name="Add reviewed inspection tables to Activity", exact=True).click()
        corrected = settled(page, "v=>v.tables.length===2 && v.valid && "
                            "v.tables.some(t=>t.rows.some(r=>r[1]==='DRIVE-1' && r[3]==='26'))")
        assert corrected["text"] == included["text"]
        # The fixture makes a controlled synthetic table edit to represent a
        # legacy/manual edit; the review and confirmation use the real UI.
        page.get_by_role("button", name="QA simulate a manual inspection edit", exact=True).click()
        settled(page, "v=>!v.valid && v.tables.some(t=>t.rows.some(r=>r[1]==='DRIVE-1' && r[3]==='27'))")
        page.get_by_role("button", name="Review inspection table changes", exact=True).click()
        keep = page.get_by_role("button", name="Keep reviewed inspection changes", exact=True)
        # An unchecked submit cannot approve the edited table.
        keep.click()
        expect(page.get_by_text("Check the confirmation after comparing these changes with the original inspection evidence.", exact=True)).to_be_visible()
        settled(page, "v=>!v.valid && v.tables.some(t=>t.rows.some(r=>r[1]==='DRIVE-1' && r[3]==='27'))")
        label = "I checked these changes against the original inspection evidence"
        page.get_by_text(label, exact=True).click()
        expect(page.get_by_role("checkbox", name=label, exact=True)).to_be_checked()
        # Submit immediately: the checkbox is part of this action, not an
        # earlier rerun whose completion can race this click in WebKit.
        keep.click()
        settled(page, "v=>v.valid && v.tables.some(t=>t.rows.some(r=>r[1]==='DRIVE-1' && r[3]==='27'))")
        page.get_by_role("button", name="Save synthetic report", exact=True).click()
        baseline = settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint")
        page.set_viewport_size({"width": 545, "height": 757})
        page.reload(wait_until="domcontentloaded")
        assert settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint") == baseline
        click_ready_synthetic_output(page, baseline)
        output = {}
        for kind in ("Word", "PDF"):
            button = page.get_by_role("button", name="Download synthetic " + kind, exact=True)
            expect(button).to_be_visible(timeout=120000)
            with page.expect_download(timeout=120000) as event:
                button.click()
            path = out / ("inspection.docx" if kind == "Word" else "inspection.pdf")
            event.value.save_as(path)
            output[kind] = path.read_bytes()
        record["outputs"] = validate(output["Word"], output["PDF"])
        assert not record["errors"] and not record["external"]
        record["passed"] = True
        page.screenshot(path=str(out / "reopened.png"), full_page=True)
    except Exception as error:
        record["first_failure"] = str(error)
        record["traceback"] = traceback.format_exc()
        page.screenshot(path=str(out / "first-failure.png"), full_page=True)
        (out / "first-failure.html").write_text(page.content())
        raise
    finally:
        (out / "result.json").write_text(json.dumps(record, indent=2))
        context.tracing.stop(path=str(out / "trace.zip"))
        context.close()


def exercise_named(browser, name, url, original):
    out = OUT / (name + "-named")
    out.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": url},
                         {"name": "inspection_two_sections", "value": "1", "url": url}])
    errors, external = [], []
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in ("data", "blob") or parsed.hostname in {"127.0.0.1", "localhost"}:
            request.continue_()
        else:
            external.append(parsed.hostname or parsed.scheme)
            request.abort()
    context.route("**/*", route)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    context.tracing.start(screenshots=True, snapshots=True)
    try:
        page.goto(url, wait_until="domcontentloaded")
        settled(page, "v=>v.sources===0 && v.decisions===0")
        page.locator('input[type="file"]').set_input_files({
            "name": "synthetic-named.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "buffer": original})
        settled(page, "v=>v.sources===1 && v.originals_valid && v.decisions===0")
        panel = page.get_by_test_id("stExpander").filter(has=page.get_by_text("Inspection measurements", exact=True))
        if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            panel.locator("summary").click()
        page.get_by_role("button", name="Review current inspection files", exact=True).click()
        settled(page, "v=>v.decisions===0")
        page.get_by_role("button", name="Accept these 2 readings", exact=True).click()
        settled(page, "v=>v.decisions===2")
        # This report prints both sections, so the reviewer chooses one.
        expect(page.get_by_role("button", name="Add reviewed inspection tables to Activity", exact=True)).to_be_visible()
        page.get_by_role("button", name="Add reviewed inspection tables to Equipment Performance Issues", exact=True).click()
        included = settled(page, "v=>v.tables.length===1 && v.valid")
        assert included["tables_in"] == ["equipment_issues"]
        table, = included["tables"]
        assert table["columns"] == ["Facility", "Equipment", "Date", "Measurement", "Reading", "Unit", "Note"]
        assert {(row[3], row[4], row[5]) for row in table["rows"]} == {("Voltage", "24", "V"), ("Current", "2", "A")}
        page.get_by_role("button", name="Save synthetic report", exact=True).click()
        baseline = settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint")
        page.reload(wait_until="domcontentloaded")
        assert settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint") == baseline
        click_ready_synthetic_output(page, baseline)
        output = {}
        for kind in ("Word", "PDF"):
            button = page.get_by_role("button", name="Download synthetic " + kind, exact=True)
            expect(button).to_be_visible(timeout=120000)
            with page.expect_download(timeout=120000) as event:
                button.click()
            path = out / ("inspection.docx" if kind == "Word" else "inspection.pdf")
            event.value.save_as(path)
            output[kind] = path.read_bytes()
        doc = Document(BytesIO(output["Word"]))
        cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
        assert cells.count("DRIVE-3") == 2 and all(item in cells for item in ("Voltage", "24", "Current", "2"))
        with pymupdf.open(stream=output["PDF"], filetype="pdf") as document:
            text = "\n".join(page.get_text() for page in document)
            printed = [page.get_text() for page in document if "DRIVE-3" in page.get_text()]
        assert text.count("DRIVE-3") == 2 and all(item in text for item in ("Voltage", "24", "Current", "2"))
        assert len(printed) == 1 and "Equipment Performance Issues" in printed[0]
        assert "Keep this synthetic note." in text and "Keep this synthetic note." not in printed[0]
        assert not errors and not external
    except Exception:
        page.screenshot(path=str(out / "first-failure.png"), full_page=True)
        (out / "first-failure.html").write_text(page.content())
        raise
    finally:
        context.tracing.stop(path=str(out / "trace.zip"))
        context.close()


def exercise_distinct(browser, name, url, original, *, keyboard=False):
    out = OUT / (name + ("-distinct-keyboard" if keyboard else "-distinct"))
    out.mkdir(parents=True, exist_ok=True)
    context = browser.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=True)
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": url},
                         {"name": "inspection_slow_selection", "value": "1", "url": url}])
    errors, external = [], []
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in ("data", "blob") or parsed.hostname in {"127.0.0.1", "localhost"}:
            request.continue_()
        else:
            external.append(parsed.hostname or parsed.scheme)
            request.abort()
    context.route("**/*", route)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    context.tracing.start(screenshots=True, snapshots=True)
    try:
        page.goto(url, wait_until="domcontentloaded")
        settled(page, "v=>v.sources===0 && v.decisions===0")
        page.locator('input[type="file"]').set_input_files({
            "name": "synthetic-distinct.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "buffer": original})
        settled(page, "v=>v.sources===1 && v.originals_valid && v.decisions===0")
        panel = page.get_by_test_id("stExpander").filter(has=page.get_by_text("Inspection measurements", exact=True))
        if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            panel.locator("summary").click()
        page.get_by_role("button", name="Review current inspection files", exact=True).click()
        settled(page, "v=>v.decisions===0")
        page.get_by_role("button", name="Review as separate readings", exact=True).click()
        settled(page, "v=>v.decisions===1")  # The explicit separation marker.
        picker = page.get_by_role("combobox", name="Reading to review", exact=True)
        expect(picker).to_have_value(re.compile(r"A2:F2\s+·\s+Needs review$"))
        picker_id = picker.get_attribute("id")
        # Streamlit can retain the outgoing stale form during a rerun. The
        # journey must act on the one current, token-bearing native form,
        # without waiting out the deliberately running second-reading case.
        current_form = panel.locator(
            '[data-testid="stForm"]:not([data-stale="true"], [data-stale="true"] *, [inert], [inert] *)'
        ).filter(has=page.locator('[data-enfra-inspection-token]'))
        for index, (location, reading) in enumerate((("A2:F2", "31"), ("A3:F3", "32")), 2):
            if index == 3 and keyboard:
                select_next_by_keyboard(page, picker, "A2:F2", location)
            else:
                select(page, "Reading to review", location)
            expect(current_form).to_have_count(1)
            expect(current_form.get_by_role("textbox", name="Reading", exact=True)).to_have_value(reading)
            if index == 3:
                # The disposable fixture deliberately holds the selection
                # rerun open after streaming these real form controls.
                expect(current_form.get_by_role("textbox", name="Note", exact=True)).to_have_value("Second reading")
                expect(page.get_by_test_id("stApp")).to_have_attribute("data-test-script-state", "running")
                before_guard = page.evaluate("window.__enfraInspectionSubmitGuard.stats.queued")
            current_form.get_by_role("button", name="Mark reading ready", exact=True).click()
            if index == 3:
                page.wait_for_function("n=>window.__enfraInspectionSubmitGuard.stats.queued===n+1", arg=before_guard)
            settled(page, f"v=>v.decisions==={index}")
            if index == 3:
                assert page.evaluate("window.__enfraInspectionSubmitGuard.stats.delivered") >= 1
            expect(picker).to_have_value(re.compile(rf"{re.escape(location)}\s+·\s+Reviewed$"))
            expect(picker).to_have_attribute("id", picker_id)
        page.get_by_role("button", name="Add reviewed inspection tables to Activity", exact=True).click()
        included = settled(page, "v=>v.tables.length===1 && v.valid")
        assert {row[3] for row in included["tables"][0]["rows"]} == {"31", "32"}
        page.get_by_role("button", name="Save synthetic report", exact=True).click()
        baseline = settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint")
        page.reload(wait_until="domcontentloaded")
        assert settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint") == baseline
        click_ready_synthetic_output(page, baseline)
        output = {}
        for kind in ("Word", "PDF"):
            button = page.get_by_role("button", name="Download synthetic " + kind, exact=True)
            expect(button).to_be_visible(timeout=120000)
            with page.expect_download(timeout=120000) as event:
                button.click()
            path = out / ("inspection.docx" if kind == "Word" else "inspection.pdf")
            event.value.save_as(path)
            output[kind] = path.read_bytes()
        doc = Document(BytesIO(output["Word"]))
        cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
        assert cells.count("DRIVE-4") == 2 and all(value in cells for value in
            ("31", "32", "First reading", "Second reading"))
        with pymupdf.open(stream=output["PDF"], filetype="pdf") as document:
            text = "\n".join(page.get_text() for page in document)
        assert text.count("DRIVE-4") == 2 and all(value in text for value in
            ("31", "32", "First reading", "Second reading"))
        assert not errors and not external
    except Exception:
        page.screenshot(path=str(out / "first-failure.png"), full_page=True)
        (out / "first-failure.html").write_text(page.content())
        raise
    finally:
        context.tracing.stop(path=str(out / "trace.zip"))
        context.close()


def exercise_save_next_after_scroll(browser, name, url, original, *, keyboard=False):
    """A real page scroll must not prevent saving and reaching the next reading."""
    out = OUT / (name + ("-save-next-keyboard" if keyboard else "-save-next-pointer"))
    out.mkdir(parents=True, exist_ok=True)
    viewport = {"width": 1280, "height": 600} if keyboard else {"width": 390, "height": 720}
    context = browser.new_context(viewport=viewport, accept_downloads=True)
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": url}])
    errors, external = [], []
    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.scheme in ("data", "blob") or parsed.hostname in {"127.0.0.1", "localhost"}:
            request.continue_()
        else:
            external.append(parsed.hostname or parsed.scheme)
            request.abort()
    context.route("**/*", route)
    page = context.new_page()
    page.set_default_timeout(30000)
    page.on("pageerror", lambda error: errors.append(str(error)))
    context.tracing.start(screenshots=True, snapshots=True)
    try:
        page.goto(url, wait_until="domcontentloaded")
        settled(page, "v=>v.sources===0 && v.decisions===0")
        page.locator('input[type="file"]').set_input_files({
            "name": "synthetic-distinct.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "buffer": original})
        settled(page, "v=>v.sources===1 && v.originals_valid && v.decisions===0")
        panel = page.get_by_test_id("stExpander").filter(has=page.get_by_text("Inspection measurements", exact=True))
        if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            panel.locator("summary").click()
        page.get_by_role("button", name="Review current inspection files", exact=True).click()
        settled(page, "v=>v.decisions===0")
        page.get_by_role("button", name="Review as separate readings", exact=True).click()
        settled(page, "v=>v.decisions===1")
        picker = page.get_by_role("combobox", name="Reading to review", exact=True)
        # The receipt can update before Streamlit replaces the conflict form
        # with the first separate-reading form.  Wait for the actual reading
        # identity, then type into that form rather than its outgoing sibling.
        expect(picker).to_have_value(re.compile(r"A2:F2\s+·\s+Needs review$"))
        reading = page.get_by_role("textbox", name="Reading", exact=True)
        expect(reading).to_have_value("31")
        reading.fill("31.5")
        expect(reading).to_have_value("31.5")
        picker.scroll_into_view_if_needed()
        picker.click()
        expect(picker).to_have_attribute("aria-expanded", "true")
        main = page.get_by_test_id("stMain")
        dimensions = main.evaluate("n=>({top:n.scrollTop,max:n.scrollHeight-n.clientHeight})")
        assert dimensions["max"] > 20, "Synthetic review must have a scrollable main pane"
        bounds = main.bounding_box()
        assert bounds
        page.mouse.move(bounds["x"] + bounds["width"] - 20, bounds["y"] + bounds["height"] / 2)
        page.mouse.wheel(0, 220 if dimensions["top"] < dimensions["max"] - 20 else -220)
        page.wait_for_function("top=>document.querySelector('[data-testid=stMain]').scrollTop!==top",
                               arg=dimensions["top"], timeout=5000)
        expect(picker).to_have_attribute("aria-expanded", "true")
        picker.press("Escape")
        expect(picker).to_have_attribute("aria-expanded", "false")
        action = page.get_by_role("button", name="Mark ready and review next", exact=True)
        action.scroll_into_view_if_needed()
        # Navigation and a dismissed picker must not lose an unsubmitted edit.
        expect(reading).to_have_value("31.5")
        if keyboard:
            action.focus()
            expect(action).to_be_focused()
            page.keyboard.press("Enter")
        else:
            action.click()
        settled(page, "v=>v.decisions===2")
        expect(picker).to_have_value(re.compile(r"A3:F3\s+·\s+Needs review$"))
        expect(reading).to_have_value("32")
        form = reading.locator('xpath=ancestor::*[@data-testid="stForm"][1]')
        # Wait for the one-shot focus transition before interacting with the
        # newly mounted form, including on a narrow pointer/touch layout.
        expect(form).to_be_focused()
        if keyboard:
            page.keyboard.press("Tab")
            expect(page.get_by_role("textbox", name="Equipment", exact=True)).to_be_focused()
        page.get_by_role("button", name="Mark reading ready", exact=True).click()
        settled(page, "v=>v.decisions===3")
        page.get_by_role("button", name="Add reviewed inspection tables to Activity", exact=True).click()
        included = settled(page, "v=>v.tables.length===1 && v.valid")
        assert {row[3] for row in included["tables"][0]["rows"]} == {"31.5", "32"}
        if not keyboard:
            click_ready_synthetic_output(page, included)
            output = {}
            for kind in ("Word", "PDF"):
                download = page.get_by_role("button", name="Download synthetic " + kind, exact=True)
                expect(download).to_be_visible(timeout=120000)
                with page.expect_download(timeout=120000) as event:
                    download.click()
                path = out / ("inspection.docx" if kind == "Word" else "inspection.pdf")
                event.value.save_as(path)
                output[kind] = path.read_bytes()
            doc = Document(BytesIO(output["Word"]))
            cells = [cell.text for table in doc.tables for row in table.rows for cell in row.cells]
            assert "31.5" in cells and "32" in cells
            with pymupdf.open(stream=output["PDF"], filetype="pdf") as document:
                text = "\n".join(p.get_text() for p in document)
            assert "31.5" in text and "32" in text
        assert not errors and not external
    except Exception:
        page.screenshot(path=str(out / "first-failure.png"), full_page=True)
        (out / "first-failure.html").write_text(page.content())
        raise
    finally:
        context.tracing.stop(path=str(out / "trace.zip"))
        context.close()


def exercise_focus_guard(browser):
    """A new pointer/key interaction cancels an outstanding autofocus."""
    import ast

    source = ast.parse((ROOT / "app/monthly_report_inspection_review_ui.py").read_text())
    html = next(ast.literal_eval(node.value) for node in source.body
                if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "_FOCUS_NEXT_FORM"
                        for target in node.targets))
    script = html.removeprefix("<script>").removesuffix("</script>")
    page = browser.new_page()
    try:
        for interaction in ("none", "pointerdown", "keydown"):
            page.set_content('<div data-testid="stExpander"><div data-testid="stForm">'
                             '<input aria-label="Reading"><span data-enfra-inspection-token="synthetic"></span>'
                             '</div></div>')
            focused = page.evaluate("""([source, interaction]) => new Promise(resolve => {
                const owner = document.querySelector('[data-testid=stExpander]');
                const script = document.createElement('script'); script.textContent = source;
                owner.appendChild(script);
                if (interaction === 'pointerdown')
                    document.body.dispatchEvent(new PointerEvent('pointerdown', {bubbles:true}));
                if (interaction === 'keydown')
                    document.body.dispatchEvent(new KeyboardEvent('keydown', {bubbles:true, key:'Tab'}));
                requestAnimationFrame(() => requestAnimationFrame(() =>
                    resolve(document.activeElement?.getAttribute('data-testid') || document.activeElement?.tagName)));
            })""", [script, interaction])
            assert focused == ("stForm" if interaction == "none" else "BODY"), interaction
    finally:
        page.close()


def exercise_focus_freshness(browser):
    """Mixed stale children and late receipts cannot send focus to an old form."""
    import ast

    source = ast.parse((ROOT / "app/monthly_report_inspection_review_ui.py").read_text())
    html = next(ast.literal_eval(node.value) for node in source.body
                if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == "_FOCUS_NEXT_FORM"
                        for target in node.targets))
    script = html.removeprefix("<script>").removesuffix("</script>")
    page = browser.new_page()
    try:
        for waiting in ("none", "reading", "receipt", "field", "ambiguous"):
            page.set_content('''<div data-testid="stExpander">
              <div id="old" data-testid="stForm">
                <div data-stale="true"><input aria-label="Reading" value="unsent old edit"></div>
                <div data-stale="true"><span data-enfra-inspection-token="old"></span></div>
              </div>
              <div id="current" data-testid="stForm">
                <div id="other-field-owner" data-stale="false"><input aria-label="Equipment" value="new equipment"></div>
                <div id="reading-owner" data-stale="false"><input aria-label="Reading" value="new reading"></div>
                <div id="receipt-owner" data-stale="false"><span data-enfra-inspection-token="new"></span></div>
              </div></div>''')
            state = page.evaluate("""([source, waiting]) => new Promise(resolve => {
                const owner = document.querySelector('[data-testid=stExpander]');
                const old = document.querySelector('#old');
                if (waiting === 'reading') document.querySelector('#reading-owner').dataset.stale = 'true';
                if (waiting === 'receipt') document.querySelector('#receipt-owner').dataset.stale = 'true';
                if (waiting === 'field') document.querySelector('#other-field-owner').dataset.stale = 'true';
                if (waiting === 'ambiguous') old.querySelectorAll('[data-stale]').forEach(n => n.dataset.stale = 'false');
                const script = document.createElement('script'); script.textContent = source; owner.appendChild(script);
                requestAnimationFrame(() => requestAnimationFrame(() => {
                    const before = document.activeElement?.id || document.activeElement?.tagName;
                    if (waiting === 'reading') document.querySelector('#reading-owner').dataset.stale = 'false';
                    if (waiting === 'receipt') document.querySelector('#receipt-owner').dataset.stale = 'false';
                    if (waiting === 'field') document.querySelector('#other-field-owner').dataset.stale = 'false';
                    if (waiting === 'ambiguous') old.querySelectorAll('[data-stale]').forEach(n => n.dataset.stale = 'true');
                    requestAnimationFrame(() => requestAnimationFrame(() => resolve({
                        before, after:document.activeElement?.id || document.activeElement?.tagName,
                        oldValue:old.querySelector('input').value,
                        oldHidden:old.hidden || old.hasAttribute('inert') || getComputedStyle(old).display === 'none',
                    })));
                }));
            })""", [script, waiting])
            assert state['before'] == ('current' if waiting == 'none' else 'BODY'), (waiting, state)
            assert state['after'] == 'current', (waiting, state)
            assert state['oldValue'] == 'unsent old edit' and not state['oldHidden'], (waiting, state)
            assert page.get_by_role('textbox', name='Reading', exact=True).count() == 2
        # A person editing the outgoing form keeps their focus and value; the
        # helper does not disable, hide, replay or move any of its controls.
        page.set_content('''<div data-testid="stExpander">
          <div id="old" data-testid="stForm"><div data-stale="true">
            <input aria-label="Reading"><button id="old-action">Review old value</button></div>
            <div data-stale="true"><span data-enfra-inspection-token="old"></span></div></div>
          <div id="current" data-testid="stForm"><input aria-label="Reading" value="new reading">
            <span data-enfra-inspection-token="new"></span></div></div>''')
        old_input = page.locator('#old input')
        old_input.fill('unsent user edit')
        page.evaluate("""source => new Promise(resolve => {
            const script = document.createElement('script'); script.textContent = source;
            document.querySelector('[data-testid=stExpander]').appendChild(script);
            requestAnimationFrame(() => requestAnimationFrame(resolve));
        })""", script)
        expect(old_input).to_be_focused()
        expect(old_input).to_have_value('unsent user edit')
        assert page.get_by_role('textbox', name='Reading', exact=True).count() == 2
        page.keyboard.press('Tab')
        expect(page.locator('#old-action')).to_be_focused()
    finally:
        page.close()


def exercise_submit_guard(browser):
    """A fast real click is deferred only for the same scope and values."""
    import ast
    source = ast.parse((ROOT / 'app/monthly_report_inspection_review_ui.py').read_text())
    html = next(ast.literal_eval(node.value) for node in source.body
                if isinstance(node, ast.Assign)
                and any(isinstance(target, ast.Name) and target.id == '_SUBMIT_GUARD'
                        for target in node.targets))
    script = html.removeprefix('<script>').removesuffix('</script>')
    # The exact hosted WebKit failure edited a stale Reading input before the
    # current input mounted. Check that the old control remains in layout and
    # keeps any existing edit, but a new gesture reaches only the fresh input.
    stale_page = browser.new_page()
    try:
        stale_page.set_content('''<div data-testid="stForm" id="old-form">
          <span data-enfra-inspection-token="old"></span>
          <div id="old-owner"><input aria-label="Reading" value="31"></div></div>
          <div data-testid="stForm" id="new-form">
            <span data-enfra-inspection-token="new"></span>
            <div><input aria-label="Reading" value="31"></div></div>
          <div data-testid="stForm"><div data-stale="true">
            <input aria-label="Unrelated" value="untouched"></div></div>''')
        stale_page.add_script_tag(content=script)
        old = stale_page.locator('#old-form input')
        old.fill('30.9')
        stale_page.locator('#old-owner').evaluate("node => node.dataset.stale = 'true'")
        expect(old).to_be_focused()
        expect(old).to_have_value('30.9')
        old.blur()
        expect(old).to_be_hidden()
        expect(stale_page.get_by_role('textbox', name='Unrelated')).to_be_visible()
        reading = stale_page.get_by_role('textbox', name='Reading', exact=True)
        expect(reading).to_have_count(1)
        reading.fill('31.5')
        expect(stale_page.locator('#new-form input')).to_have_value('31.5')
        expect(old).to_have_value('30.9')
        assert old.evaluate("node => node.getBoundingClientRect().height > 0")
    finally:
        stale_page.close()
    markup = '''<div data-testid="stApp" data-test-script-state="running">
      <details open data-testid="stExpander"><summary>Inspection measurements</summary>
      <form data-testid="stForm"><span hidden data-enfra-inspection-token="'''+('a' * 64)+'''"
      data-enfra-inspection-defaults='{"Reading":"32"}'></span>
      <input aria-label="Reading" value="32"><button type="submit">Mark reading ready</button></form>
      </details><button id="outside">Other action</button></div>'''
    for scenario in ('deliver', 'scope', 'hydration', 'input', 'outside', 'untrusted', 'preedit',
                     'partial', 'duplicate', 'stale', 'timeout', 'hidden', 'keyboard'):
        page = browser.new_page()
        try:
            page.set_content(markup)
            page.evaluate("""() => { window.submissions = 0; window.submittedReading = '';
                document.querySelector('form').addEventListener('submit', e => {
                    e.preventDefault(); window.submissions++; window.submittedReading = document.querySelector('input').value;
                }); }""")
            page.add_script_tag(content=script)
            button = page.get_by_role('button', name='Mark reading ready', exact=True)
            if scenario == 'untrusted':
                button.evaluate('button => button.click()')
                assert page.evaluate('window.submissions') == 0
                assert page.evaluate('window.__enfraInspectionSubmitGuard.stats.queued') == 0
            if scenario == 'preedit':
                page.get_by_role('textbox', name='Reading').fill('31.5')
            if scenario == 'partial':
                # A half-rendered field was never edited by the reviewer.
                page.evaluate("document.querySelector('input').value = '31'")
                button.click()
                assert page.evaluate('window.__enfraInspectionSubmitGuard.stats.queued') == 0
                assert page.evaluate('window.submissions') == 0
                expect(page.locator('[data-enfra-inspection-notice]')).to_contain_text('choose the action again')
                page.evaluate("document.querySelector('input').value = '32'; document.querySelector('[data-testid=stApp]').setAttribute('data-test-script-state', 'notRunning')")
                button.click()
                assert page.evaluate('window.submissions') == 1
                continue
            if scenario == 'keyboard':
                button.focus()
                page.keyboard.press('Enter')
            else:
                button.click()
            assert page.evaluate('window.__enfraInspectionSubmitGuard.stats.queued') == 1
            if scenario == 'scope':
                page.evaluate("document.querySelector('[data-enfra-inspection-token]').setAttribute('data-enfra-inspection-token', 'b'.repeat(64))")
            elif scenario == 'hydration':
                page.evaluate("document.querySelector('input').value = '33'")
            elif scenario == 'duplicate':
                page.evaluate("let m=document.querySelector('[data-enfra-inspection-token]'); m.parentNode.appendChild(m.cloneNode())")
            elif scenario == 'stale':
                page.evaluate("document.querySelector('[data-testid=stForm]').setAttribute('data-stale', 'true')")
            elif scenario == 'timeout':
                page.evaluate("Object.defineProperty(performance, 'now', {value:() => 1e9})")
            elif scenario == 'hidden':
                page.evaluate("Object.defineProperty(document, 'visibilityState', {configurable:true, value:'hidden'})")
            elif scenario == 'input':
                page.get_by_role('textbox', name='Reading').fill('33')
            elif scenario == 'outside':
                page.locator('#outside').click()
            page.evaluate("document.querySelector('[data-testid=stApp]').setAttribute('data-test-script-state', 'notRunning')")
            if scenario in ('deliver', 'untrusted', 'preedit', 'keyboard'):
                page.wait_for_function('window.__enfraInspectionSubmitGuard.stats.delivered === 1')
                assert page.evaluate('window.submissions') == 1
                assert page.evaluate('window.submittedReading') == ('31.5' if scenario == 'preedit' else '32')
            else:
                page.wait_for_function('window.__enfraInspectionSubmitGuard.stats.cancelled === 1')
                assert page.evaluate('window.submissions') == 0
                expect(page.locator('[data-enfra-inspection-notice]')).to_contain_text('choose the action again')
                # No stale action is replayed; the user may decide again after
                # inspecting the current form, and that click submits once.
                if scenario == 'stale':
                    page.evaluate("document.querySelector('[data-testid=stForm]').removeAttribute('data-stale')")
                if scenario == 'hidden':
                    page.evaluate("Object.defineProperty(document, 'visibilityState', {configurable:true, value:'visible'})")
                button.click()
                assert page.evaluate('window.submissions') == 1
        finally:
            page.close()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    originals = inputs()
    with tempfile.TemporaryDirectory(prefix="inspection-review-synthetic-") as directory:
        base = Path(directory)
        (base / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1")
        env = dict(os.environ, EPC_DATA_DIR=str(base), EPC_MONTHLY_DOM_FIXTURE="1",
                   EPC_INSPECTION_REVIEW_FIXTURE="1", ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled")
        with (OUT / "streamlit.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run",
                "tests/fixtures/workspaces/inspection_review_app.py", "--server.address", "127.0.0.1",
                "--server.port", str(port), "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError("Synthetic server stopped")
                    try:
                        with urlopen(url + "/_stcore/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("Synthetic server did not become healthy")
                failures = []
                with sync_playwright() as playwright:
                    for name in ("chromium", "webkit"):
                        browser = getattr(playwright, name).launch(headless=True)
                        try:
                            exercise_focus_guard(browser)
                            exercise_focus_freshness(browser)
                            exercise_submit_guard(browser)
                            exercise(browser, name, url, originals)
                            exercise_named(browser, name, url, named_input())
                            exercise_distinct(browser, name, url, distinct_input())
                            exercise_distinct(browser, name, url, distinct_input(), keyboard=True)
                            exercise_save_next_after_scroll(browser, name, url, distinct_input())
                            exercise_save_next_after_scroll(browser, name, url, distinct_input(), keyboard=True)
                            print(f"PASS {name} inspection review and post-save pointer/keyboard", flush=True)
                        except Exception as error:
                            traceback.print_exc()
                            failures.append(f"{name}: {type(error).__name__}: {error}")
                        finally:
                            browser.close()
                if failures:
                    raise AssertionError("; ".join(failures))
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    print("PASS synthetic inspection review, saved reopen and actual Word/PDF")


if __name__ == "__main__":
    main()
