"""MR-021 synthetic native-browser first useful image timings (Chromium/WebKit).

This uses the real isolated Monthly QA app, native upload, gallery and preview
worker. Headless CI browser timing is not physical-device/served acceptance.
No private inputs, external requests, false image stubs or paid reader calls.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlparse

from playwright.sync_api import TimeoutError as BrowserTimeout, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.monthly_navigation_diagnostic import _navigation_diagnostic
from scripts import qa_monthly_adaptive as qa
from scripts import qa_issue_page_gallery as gallery
from scripts import qa_monthly_live as live
from scripts import blank_start
from scripts import click_retry
from scripts import image_decode
from scripts.qa_monthly_picker_delivery import CLIENT_INIT as PICKER_CLIENT_INIT, PickerDelivery
from scripts.qa_preview_wait_diagnostics import capture_preview_wait, capture_preview_server_receipt
from scripts.workspace_browser_observations import CLIENT_INIT, CLIENT_SNAPSHOT
from scripts.qa_large_source_pdf import _large_source_pdf

URL = "http://127.0.0.1:8534"
OUT = ROOT / "test-artifacts" / "monthly-paged-preview-latency"
qa.URL = URL


def _ready(image):
    image.wait_for(state="visible", timeout=90000)
    expect(image).to_have_js_property("complete", True, timeout=30000)


def _decoded(image):
    started_ns = time.monotonic_ns()
    # complete + naturalWidth can precede the actual decoded pixel. Browser
    # decode() awaits the image decoder before the first-useful-page clock ends.
    # A re-render can swap the image mid-decode; the wait then covers decoding
    # the image the page shows now, and the attempts are recorded. Size and
    # source come from the element that was decoded (see image_decode).
    measured = image_decode.decode_current(image, _ready)
    return {"decode_ready_wait_ms": round((time.monotonic_ns() - started_ns) / 1_000_000, 3),
            "decode_attempts": measured["attempts"],
            "width": measured["width"],
            "height": measured["height"],
            "src_sha256": sha256(measured["src"].encode()).hexdigest(),
            "decoded_png_sha256": sha256(image.screenshot()).hexdigest()}


def _idle(page):
    """Wait until Streamlit has finished its current run, then two frames."""
    page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')
        ?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=90000)
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def _ensure_preview_gallery(page, issue, button):
    """Reopen the Evidence gallery when the source-file rerun collapsed it.

    Selecting a source file reruns the app; on a slow runner the section can
    come back in its default closed state (12 Dec hosted chromium, PR #1526).
    Reopening through the real controls is the user's own path; the clicks
    are counted by the caller and their time lands in the caller's recorded
    span. A preview button still missing with the gallery open is a genuine
    failure, not readiness.
    """
    _idle(page)
    # Scope to the expander summaries: the pair can hold several "Evidence"
    # texts (a plain get_by_text is not unique once evidence entries render).
    summary = issue.locator("summary").filter(has_text=re.compile(r"Evidence\s*$")).first
    evidence_details = summary.locator("xpath=ancestor::details[1]")
    gallery_summary = issue.locator("summary").filter(
        has_text=re.compile(r"Choose supporting pages by preview\s*$")).first
    details = gallery_summary.locator("xpath=ancestor::details[1]")
    clicks = 0
    if evidence_details.get_attribute("open") is None:
        summary.click()
        clicks += 1
        expect(evidence_details).to_have_attribute("open", "", timeout=30000)
        _idle(page)
    if details.get_attribute("open") is None:
        gallery_summary.evaluate("node => node.scrollIntoView({block: 'center'})")
        gallery_summary.click()
        clicks += 1
        expect(issue.get_by_role("combobox", name="Source file to inspect", exact=True)
               ).to_be_visible(timeout=30000)
        _idle(page)
    # With the gallery open, the chosen file's preview control must exist.
    expect(button).to_be_visible(timeout=30000)
    return clicks


def _open_preview(page, issue, label):
    """Open the gallery's large preview of `label`.

    Returns (measured click attempts, gallery reopen clicks): the first is
    the recorded gesture, the second any readiness work before it.
    """
    button = issue.get_by_role("button", name="Preview " + label, exact=True)
    caption = issue.get_by_text(label + " · Preview only; original and issue links are unchanged.",
                                exact=True)
    reopens = _ensure_preview_gallery(page, issue, button)

    def click():
        # Click only once the run that drew the gallery has finished, so the
        # button is not moving; a click lost anyway is retried (click_retry).
        _idle(page)
        button.click()

    def shown():
        try:
            expect(caption).to_be_visible(timeout=30000)
            return True
        except AssertionError:
            return False

    return (click_retry.click_until_shown(click, shown, report=lambda line: print(line, flush=True)),
            reopens)


def _snapshot(page, traffic):
    observed = page.evaluate(CLIENT_SNAPSHOT)
    server = observed["server"] or {}
    return {**traffic, "full_runs": server.get("full_runs"),
            "preview_fragment_runs": server.get("preview_fragment_runs"),
            "focus": observed["focus"]}


def _change_counts(before, after):
    keys = ("http_requests", "ws_sent", "ws_received", "full_runs",
            "preview_fragment_runs")
    return {key: (after[key] - before[key]
                  if before[key] is not None and after[key] is not None else None)
            for key in keys}


_ACTIVITY_PAGE = "Monthly Activity Summary"
_ISSUES_PAGE = "Equipment Performance Issues"


def _page_nav(page):
    return page.locator(".st-key-epc_workspace_monthly:not([data-epc-retired-monthly]) "
                        ".st-key-monthly_page_navigation_top")


def _report_page_label(title):
    if title in ("Sources", "Review and download"):
        return re.compile(r"^" + re.escape(title) + r"$")
    return re.compile(r"^\d+ of \d+ · " + re.escape(title) + r"$")


_PAGE_SURFACES = {
    "Cover": "cover", "Sources": "sources", "Review and download": "report_review",
    "Organizational Chart": "organization", _ACTIVITY_PAGE: "activity",
    _ISSUES_PAGE: "issues", "Proposals": "proposals",
}

_VISIBLE_PAGER_OPTION = r"""pattern => {
  const lists = [...document.querySelectorAll('[role=listbox]')].filter(n => n.getClientRects().length);
  if (lists.length !== 1) return null;
  const list = lists[0], bounds = list.getBoundingClientRect(), match = new RegExp(pattern);
  const items = [...list.querySelectorAll('[role=option]')].filter(n => match.test(n.textContent.trim()));
  if (items.length !== 1) return null;
  const item = items[0], r = item.getBoundingClientRect();
  const x = r.left + r.width / 2, y = r.top + r.height / 2;
  return x >= bounds.left && x < bounds.right && y >= bounds.top && y < bounds.bottom &&
    x >= 0 && x < innerWidth && y >= 0 && y < innerHeight &&
    item.contains(document.elementFromPoint(x, y))
      ? {x, y, id: item.id, text: item.textContent.trim()} : null;
}"""

_STABLE_PAGER_OPTION = r"""pattern => {
  const point = (""" + _VISIBLE_PAGER_OPTION + r""")(pattern);
  if (!point) { delete window.qaMonthlyPagerPoint; return null; }
  const hit = document.elementFromPoint(point.x, point.y).closest('[role=option]');
  const now = performance.now(), previous = window.qaMonthlyPagerPoint;
  if (!previous || previous.hit !== hit || previous.x !== point.x || previous.y !== point.y) {
    window.qaMonthlyPagerPoint = {...point, hit, since: now};
    return null;
  }
  return now - previous.since >= 150 ? point : null;
}"""


def _visible_report_option(page, options, label):
    """Find an actual stable hit target in Streamlit's virtualized listbox."""
    pattern = label.pattern
    if page.evaluate(_VISIBLE_PAGER_OPTION, pattern) is None:
        box = options.bounding_box()
        assert box, "The opened report page list has no bounds"
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.mouse.wheel(0, -1000)
        try:
            page.wait_for_function(_VISIBLE_PAGER_OPTION, arg=pattern, timeout=1200)
        except BrowserTimeout:
            # Some engines apply a smaller wheel delta or restore the selected
            # row after it. Position the list before choosing a native target.
            options.evaluate("node => { node.scrollTop = 0; }")
            try:
                page.wait_for_function(_VISIBLE_PAGER_OPTION, arg=pattern, timeout=1200)
            except BrowserTimeout:
                options.evaluate("node => { node.scrollTop = node.scrollHeight; }")
    page.evaluate("delete window.qaMonthlyPagerPoint")
    return page.wait_for_function(_STABLE_PAGER_OPTION, arg=pattern, timeout=5000).json_value()


def _open_report_page(page, title, *, events=None, delivery=None):
    """Use the real page picker and record any lost-open retries."""
    if delivery is not None:
        delivery.boundary("request", title)
    picker = _page_nav(page).get_by_role("combobox", name="Report page")
    expect(picker).to_be_visible(timeout=90000)
    event = {"target": title, "picker_clicks": 0, "option_click_attempts": 0,
             "option_clicks": 0, "dismissals": 0, "observed_after_error": False,
             "initial_value": picker.input_value()}
    try:
        if not _report_page_label(title).fullmatch(picker.input_value()):
            for attempt in range(3):
                _idle(page)
                if picker.get_attribute("aria-expanded") == "true":
                    page.keyboard.press("Escape")
                    event["dismissals"] += 1
                try:
                    picker.click(timeout=10000)
                    event["picker_clicks"] += 1
                    options = page.get_by_role("listbox")
                    expect(options).to_be_visible(timeout=5000)
                    point = _visible_report_option(page, options, _report_page_label(title))
                    event["matched_option"] = point["text"]
                    event["matched_id"] = point["id"]
                    event["matched_point"] = {"x": point["x"], "y": point["y"]}
                    page.mouse.move(point["x"], point["y"])
                    page.evaluate("""() => {
                      window.qaMonthlyPagerInput = [];
                      for (const name of ['pointerdown', 'click']) document.addEventListener(name, e => {
                        const option = e.target.closest('[role=option]');
                        window.qaMonthlyPagerInput.push([name, e.isTrusted, option?.textContent.trim() ?? null]);
                      }, {capture: true, once: true});
                    }""")
                    assert page.evaluate(_VISIBLE_PAGER_OPTION, _report_page_label(title).pattern) == point, \
                        "Report page option moved before the click"
                    event["option_click_attempts"] += 1
                    page.mouse.click(point["x"], point["y"])
                    event["option_clicks"] += 1
                    event["delivered"] = page.evaluate("window.qaMonthlyPagerInput")
                    assert ([row[:2] for row in event["delivered"]] == [["pointerdown", True], ["click", True]]
                            and all(row[2] and _report_page_label(title).fullmatch(row[2])
                                    for row in event["delivered"])), "Picker input hit a different option"
                except (BrowserTimeout, AssertionError):
                    if event["option_clicks"]:
                        raise  # A delivered selection must never be retried.
                    if _report_page_label(title).fullmatch(picker.input_value()):
                        event["observed_after_error"] = True
                        break
                    if attempt == 2:
                        raise
                    continue
                # Never retry a delivered selection: losing a page change is a
                # product failure, not a reason to hide another click here.
                expect(picker).to_have_value(_report_page_label(title), timeout=90000)
                break
        # A picker updates optimistically before the outgoing edit is saved and
        # its target editor mounts. Never start the next action on that old page.
        page.wait_for_function("""target => {
          const surfaces = [...document.querySelectorAll('[data-epc-monthly-surface]')]
            .filter(node => !node.closest('[data-epc-retired-monthly], [data-stale=true], [inert]'));
          return surfaces.length === 1 && surfaces[0].dataset.epcMonthlySurface === target &&
            document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning';
        }""", arg=_PAGE_SURFACES[title], timeout=90000)
        _idle(page)
        expect(picker).to_have_value(_report_page_label(title), timeout=90000)
    finally:
        if events is not None:
            events.append(event)
        if delivery is not None:
            delivery.boundary("boundary_end", title)


def _section_action(page, field, traffic, *, keyboard, expected_value, pager_events=None,
                    navigation_events=None, delivery=None):
    """Time the production pager's single Next to a focused Activity editor."""
    # The preceding page change can briefly mount an older widget value before
    # Streamlit restores the accepted edit. Compare with the known edit, never
    # treat that transient value as the baseline for preservation.
    expect(field).to_have_value(expected_value, timeout=90000)
    _open_report_page(page, "Organizational Chart", events=pager_events, delivery=delivery)
    # Positive readiness for the page just opened, then require the departed
    # page's editor to unmount: a page swap that never completes still
    # fails, a slow prune on a loaded runner does not.
    expect(page.locator(".st-key-epc_pair_monthly_organization")).to_be_visible(timeout=90000)
    _idle(page)
    expect(field).to_have_count(0, timeout=90000)
    control = _page_nav(page).get_by_role("button", name="Next", exact=True)
    control.scroll_into_view_if_needed()
    expect(control).to_be_enabled()
    expect(control).to_be_in_viewport(ratio=1)
    if keyboard:
        control.focus()
        expect(control).to_be_focused()
    before = _snapshot(page, traffic)
    attempt = {"input": "keyboard" if keyboard else "pointer", "phase": "before activation",
               "before": before}
    if navigation_events is not None:
        navigation_events.append(attempt)
    started = time.perf_counter()
    try:
        if keyboard:
            control.press("Enter")
        else:
            control.click()
        attempt["phase"] = "activation delivered to browser"
        expect(_page_nav(page).get_by_role("combobox", name="Report page")).to_have_value(
            _report_page_label(_ACTIVITY_PAGE), timeout=90000)
        attempt["phase"] = "page selected"
    finally:
        try:
            attempt["after"] = _snapshot(page, traffic)
            attempt["page"] = _page_nav(page).get_by_role("combobox", name="Report page").input_value(timeout=5000)
        except Exception as error:
            attempt["inspection_error"] = type(error).__name__
    immediate_value_current = field.input_value() == expected_value
    expect(field).to_have_value(expected_value, timeout=90000)
    saved_value_seconds = time.perf_counter() - started
    field.click()
    expect(field).to_be_focused()
    usable = time.perf_counter() - started
    assert field.input_value() == expected_value
    _idle(page)
    after = _snapshot(page, traffic)
    return {"input": "keyboard" if keyboard else "pointer",
            "click_to_usable_editor_seconds": round(usable, 4),
            "click_to_saved_value_seconds": round(saved_value_seconds, 4),
            "initial_value_current": immediate_value_current,
            "click_to_idle_seconds": round(time.perf_counter() - started, 4),
            "counts": _change_counts(before, after), "focus_before": before["focus"],
            "focus_after": after["focus"], "value_retained": True}


def _open_gallery_listbox(page, combobox, events):
    """Record lost opens; never repeat a delivered option selection."""
    event = {"picker_clicks": 0, "dismissals": 0}
    try:
        for attempt in range(3):
            _idle(page)
            if combobox.get_attribute("aria-expanded") == "true":
                page.keyboard.press("Escape")
                event["dismissals"] += 1
            try:
                combobox.click(timeout=10000)
                event["picker_clicks"] += 1
                expect(page.get_by_role("listbox")).to_be_visible(timeout=5000)
                return
            except (BrowserTimeout, AssertionError):
                if attempt == 2:
                    raise
    finally:
        events.append(event)


def _choose_option(page, combobox, value, events):
    """Preserve the original A88 gallery journey."""
    if combobox.input_value() == value:
        return
    _open_gallery_listbox(page, combobox, events)
    option = page.get_by_role("option", name=value, exact=True)
    if not option.count():
        page.get_by_role("listbox").evaluate("node => { node.scrollTop = node.scrollHeight; }")
    option.click()
    expect(combobox).to_have_value(value, timeout=90000)
    _idle(page)


def _choose_option_action(page, combobox, value, next_control, traffic, events):
    """Time real option selection until the next requested control is actionable."""
    _open_gallery_listbox(page, combobox, events)
    option = page.get_by_role("option", name=value, exact=True)
    expect(option).to_be_visible()
    before = _snapshot(page, traffic)
    started = time.perf_counter()
    option.click()
    next_control.click(trial=True, timeout=90000)
    usable = time.perf_counter() - started
    _idle(page)
    after = _snapshot(page, traffic)
    return {"option_to_usable_control_seconds": round(usable, 4),
            "option_to_idle_seconds": round(time.perf_counter() - started, 4),
            "counts": _change_counts(before, after), "focus_before": before["focus"],
            "focus_after": after["focus"]}


def _exercise(browser_type, engine):
    browser = browser_type.launch(headless=True)
    records = []
    try:
        for sequence in range(3):
            before_generation = None
            context = browser.new_context(viewport={"width": 1365, "height": 900})
            context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": URL}])
            external = []
            errors = []
            diagnostics = {"aborted_requests": external, "page_errors": errors, "failed_requests": [],
                           "console_errors": [], "blank_starts": [], "pager_requests": [],
                           "gallery_picker_requests": [], "navigation_attempts": []}
            context.route("**/*", lambda route: route.continue_()
                          if urlparse(route.request.url).scheme in {"data", "blob"}
                          or (urlparse(route.request.url).hostname == "127.0.0.1"
                              and urlparse(route.request.url).port == 8534)
                          else (external.append(route.request.url), route.abort()))
            delivery = PickerDelivery()
            context.add_init_script(CLIENT_INIT)
            context.add_init_script(PICKER_CLIENT_INIT)
            page = context.new_page()
            traffic = {"http_requests": 0, "ws_sent": 0, "ws_received": 0}

            def count(key):
                traffic[key] += 1

            def observe_socket(socket):
                socket.on("framesent", lambda _: count("ws_sent"))
                socket.on("framereceived", lambda _: count("ws_received"))
                address = urlparse(socket.url)
                if (address.hostname == "127.0.0.1" and address.port == 8534
                        and address.path == "/_stcore/stream"):
                    socket.on("framesent", delivery.sent)
                    socket.on("framereceived", delivery.received)

            page.on("request", lambda _: count("http_requests"))
            page.on("websocket", observe_socket)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("requestfailed", lambda request: diagnostics["failed_requests"].append(
                f"{request.method} {urlparse(request.url).path} {request.failure}"))
            page.on("console", lambda message: diagnostics["console_errors"].append(message.text[:300])
                    if message.type == "error" else None)
            page.on("console", lambda message: delivery.browser_message(message.text))
            try:
                blank_start_reloads, navigation_started = blank_start.open_app(page, URL, diagnostics)
                # Include initial app bootstrap separately from the press-to-image
                # measurement; neither is a physical-device/production sample.
                load_button = page.get_by_role("button", name="Load known-value report", exact=True)
                expect(load_button).to_be_visible(timeout=90000)
                first_interactive_seconds = time.perf_counter() - navigation_started
                start = time.perf_counter()
                start_ns = time.monotonic_ns()
                load_button.click()
                # QA captions live inside the collapsed "QA details" disclosure.
                live.open_qa_details(page)
                expect(page.get_by_text(re.compile(r"^QA fixture state: known-value prefill"))).to_be_visible(timeout=90000)
                expect(_page_nav(page).get_by_role("combobox", name="Report page")).to_have_value(
                    _report_page_label("Cover"), timeout=90000)
                _open_report_page(page, _ACTIVITY_PAGE, events=diagnostics["pager_requests"], delivery=delivery)
                field = page.locator(qa.ACTIVITY).get_by_role("textbox", name="Activity summary", exact=True)
                expect(field).to_be_visible(timeout=90000)
                qa.scroll_pair(page, qa.ACTIVITY)
                qa.current_image(page, qa.ACTIVITY)
                image = page.locator(qa.ACTIVITY).locator(".report-preview img").first
                first = _decoded(image)
                first_decoded_ns = time.monotonic_ns()
                preview_panel = page.locator(qa.ACTIVITY).locator(".report-preview").first
                before_layout = preview_panel.evaluate("(node) => JSON.parse(node._previewState.layout)")
                assert before_layout[3] is True and before_layout[4] is False
                before_generation = before_layout[0]
                first_seconds = time.perf_counter() - start

                # Browser upload-to-useful-thumbnail includes the native
                # clicks needed to reveal the requested evidence page. The
                # batch also carries a realistic-size 48-page photographic
                # PDF (#491 larger-file variant): it is ingested with the
                # batch, so the timed edit below runs with that large file
                # already present in the session. Ingestion is synchronous
                # (render_structured_uploads calls ingest_batch before the
                # file selector appears) and the gallery rasterizes only the
                # selected file's visible page group, also synchronously —
                # so no large-file page work runs concurrently with the edit;
                # what the edit measures is input latency while the ingested
                # large file is held in the session. Its page-1/page-40
                # thumbnails are timed separately, after the edit.
                alpha = gallery.source_pdf(f"latency-{sequence}-{engine}", 5)
                beta = gallery.source_pdf(f"control-{sequence}-{engine}", 2)
                large = _large_source_pdf(f"large-{sequence}-{engine}")
                activity = page.locator(qa.ACTIVITY)
                _open_report_page(page, "Sources", events=diagnostics["pager_requests"], delivery=delivery)
                manager = page.get_by_role("button", name="Manage source files", exact=True)
                if manager.count():
                    manager.click()
                uploader = page.get_by_test_id("stFileUploader").filter(has_text="Add source files")
                before_upload = _snapshot(page, traffic)
                upload_started = time.perf_counter()
                upload_started_ns = time.monotonic_ns()
                uploader.locator('input[type="file"]').set_input_files([
                    {"name": "synthetic-preview-latency.pdf", "mimeType": "application/pdf", "buffer": alpha},
                    {"name": "synthetic-preview-control.pdf", "mimeType": "application/pdf", "buffer": beta},
                    {"name": "synthetic-preview-large.pdf", "mimeType": "application/pdf", "buffer": large}])
                expect(page.get_by_role("combobox", name="File to review", exact=True)).to_be_visible(timeout=90000)
                review_selector_seconds = time.perf_counter() - upload_started
                upload_counts = _change_counts(before_upload, _snapshot(page, traffic))
                _idle(page)
                done = page.get_by_role("button", name="Done with source files", exact=True)
                expect(done).to_have_count(1, timeout=90000)
                done.click()
                _open_report_page(page, _ISSUES_PAGE, events=diagnostics["pager_requests"], delivery=delivery)
                issue = page.locator(gallery.ISSUES)
                qa.scroll_pair(page, gallery.ISSUES)
                gallery.open_gallery(issue)
                preview_clicks, preview_reopens = _open_preview(
                    page, issue, "synthetic-preview-latency.pdf · page 1")
                thumb = _decoded(issue.get_by_test_id("stImage").locator("img").first)
                thumbnail_decoded_ns = time.monotonic_ns()
                thumbnail_seconds = time.perf_counter() - upload_started

                _open_report_page(page, _ACTIVITY_PAGE, events=diagnostics["pager_requests"], delivery=delivery)
                # Newest rendered revision must win after a real edit. This
                # distinguishes a decoded old raster from a current result.
                qa.scroll_pair(page, qa.ACTIVITY)
                earlier = field.input_value()
                # The initial visible page can be a title/divider or part of
                # multi-page content and may remain byte-identical after an
                # edit elsewhere. Revision identity and ready/current state,
                # never a JPEG inequality, prove a newer result won.
                revised = (f"MR-021 CURRENT REVISION {engine}-{sequence}: synthetic only.\n"
                           + earlier)
                # Timed input latency (#491): from the edit commit through
                # the durable save to the current decoded preview, with the
                # large file already ingested in the session (see above).
                # The later aggregate compares navigation to the proposed
                # diagnostic target; it does not make this edit a new SLA.
                before_edit = _snapshot(page, traffic)
                edit_started = time.perf_counter()
                field.fill(revised)
                field.press("Tab")
                digest = sha256(revised.encode()).hexdigest()
                expect(page.get_by_text("QA durable Activity SHA256: " + digest, exact=True)).to_be_visible(timeout=90000)
                edit_durable_seconds = time.perf_counter() - edit_started
                update_started = time.perf_counter()
                qa.scroll_pair(page, qa.ACTIVITY)
                # Wait for a different *actual component generation* in ready
                # state. A stale old "Current" label or an unchanged title
                # page's JPEG cannot produce a false success.
                page.wait_for_function(
                    "old => {" + qa.DEEP + """
                    const pair = document.querySelector('.st-key-epc_pair_monthly_activity');
                    const panel = pair && deep(pair, '.report-preview')[0];
                    if (!panel?._previewState?.layout) return false;
                    const [generation, ticket, sizes, ready, stale] = JSON.parse(panel._previewState.layout);
                    return generation !== old && ready === true && stale === false &&
                      /^Current · [1-9]/.test(panel.querySelector('.report-preview-status')?.textContent || '') &&
                      [...panel.querySelectorAll('img')].some(img => img.complete && img.naturalWidth > 0);
                    }""", arg=before_generation, timeout=120000)
                qa.current_image(page, qa.ACTIVITY)
                latest_image = page.locator(qa.ACTIVITY).locator(".report-preview img").first
                latest = _decoded(latest_image)
                after_layout = preview_panel.evaluate("(node) => JSON.parse(node._previewState.layout)")
                assert after_layout[0] != before_generation and after_layout[3] is True and after_layout[4] is False
                assert field.input_value() == revised, "Manual edit was lost."
                edit_current_seconds = time.perf_counter() - edit_started
                # Capture the commit-to-current time here, next to the
                # input-to-current time: the record is appended only after
                # the large-file gallery section below, and measuring there
                # would fold that gallery work into this edit's time.
                edit_commit_seconds = time.perf_counter() - update_started
                edit_counts = _change_counts(before_edit, _snapshot(page, traffic))

                _open_report_page(page, _ISSUES_PAGE, events=diagnostics["pager_requests"], delivery=delivery)
                # Larger-file evidence latency: first page and a late page
                # of the 48-page photographic PDF, decoded in the gallery.
                # The gallery inspects one source file at a time and pages
                # through bounded ranges, so select the large file (and
                # the range holding page 40) through its real controls.
                qa.scroll_pair(page, gallery.ISSUES)
                gallery.open_gallery(issue)
                _choose_option(
                    page,
                    issue.get_by_role("combobox", name="Source file to inspect", exact=True),
                    "synthetic-preview-large.pdf", diagnostics["gallery_picker_requests"])
                large_first_clicks, large_first_reopens = _open_preview(
                    page, issue, "synthetic-preview-large.pdf · page 1")
                large_first = _decoded(issue.get_by_test_id("stImage").filter(
                    has_text="synthetic-preview-large.pdf · page 1 · Preview only; "
                             "use fullscreen to examine small details.").locator("img"))
                large_first_seconds = time.perf_counter() - upload_started
                ranges = issue.get_by_role("combobox", name="Pages to review", exact=True)
                _open_gallery_listbox(page, ranges, diagnostics["gallery_picker_requests"])
                expect(page.get_by_role("option").first).to_be_visible(timeout=30000)
                # The listbox renders progressively (and virtualizes long
                # lists): keep reading, scrolling it down, until the range
                # covering page 40 exists.
                target_range = None
                range_labels = []
                deadline = time.perf_counter() + 30
                while time.perf_counter() < deadline:
                    range_labels = [label.strip() for label in
                                    page.get_by_role("option").all_text_contents()]
                    for label in range_labels:
                        match = re.match(r"Pages\s+(\d+)\s*[–—-]\s*(\d+)\s+of\s+48", label)
                        if match and int(match.group(1)) <= 40 <= int(match.group(2)):
                            target_range = label
                            break
                    if target_range:
                        break
                    page.get_by_role("listbox").evaluate(
                        "node => { node.scrollTop = node.scrollHeight; }")
                    page.wait_for_timeout(300)
                page.keyboard.press("Escape")
                assert target_range, f"No page range covers page 40: {range_labels!r}"
                _choose_option(page, ranges, target_range, diagnostics["gallery_picker_requests"])
                large_late_clicks, large_late_reopens = _open_preview(
                    page, issue, "synthetic-preview-large.pdf · page 40")
                large_late = _decoded(issue.get_by_test_id("stImage").filter(
                    has_text="synthetic-preview-large.pdf · page 40 · Preview only; "
                             "use fullscreen to examine small details.").locator("img"))
                large_late_seconds = time.perf_counter() - upload_started

                # Do not insert extra navigation/trial clicks inside A88's
                # cumulative upload-to-page clocks or change their prior state.
                # This separate measured interaction phase starts with the
                # already-ingested report and completed original journey.
                file_dropdown = _choose_option_action(
                    page,
                    issue.get_by_role("combobox", name="Source file to inspect", exact=True),
                    "synthetic-preview-latency.pdf",
                    issue.get_by_role("button", name="Preview synthetic-preview-latency.pdf · page 1", exact=True),
                    traffic, diagnostics["gallery_picker_requests"])
                _open_report_page(page, _ACTIVITY_PAGE, events=diagnostics["pager_requests"], delivery=delivery)
                navigation_pairs = {}
                for keyboard in (False, True):
                    method = "keyboard" if keyboard else "pointer"
                    navigation_pairs[method] = [
                        _section_action(page, field, traffic, keyboard=keyboard,
                                        expected_value=revised,
                                        pager_events=diagnostics["pager_requests"],
                                        navigation_events=diagnostics["navigation_attempts"], delivery=delivery)
                        for _ in range(2)]
                assert field.input_value() == revised, "Manual edit was lost after navigation."
                assert not external and not errors, {"external": external, "pageerrors": errors}
                records.append({"index": sequence + 1, "cache_path": "cold",
                                 "navigation_to_first_interactive_seconds": round(first_interactive_seconds, 4),
                                 "blank_start_reloads": blank_start_reloads,
                                 "blank_starts": diagnostics["blank_starts"],
                                 "pager_requests": diagnostics["pager_requests"],
                                 "picker_delivery": list(delivery.events),
                                 "gallery_picker_requests": diagnostics["gallery_picker_requests"],
                                 "source_kind": "pdf",
                                 "browser_version": browser.version,
                                 "interactions": {"state": "after A88 gallery journey; held large source",
                                                  "navigation_pairs": navigation_pairs,
                                                  "file_dropdown": file_dropdown,
                                                  "upload_selection_to_review_selector_seconds": round(review_selector_seconds, 4),
                                                  "upload_to_review_selector_counts": upload_counts,
                                                  "edit_to_current_counts": edit_counts},
                                 "browser_stage_receipt": {
                                     "clock": "monotonic_ns",
                                     "first_decoded_browser_image": {
                                         "stage": "first_decoded_browser_image",
                                         "start_ms": 0,
                                         "end_ms": round((first_decoded_ns - start_ns) / 1_000_000, 3),
                                         "wall_ms": round((first_decoded_ns - start_ns) / 1_000_000, 3)},
                                     "upload_to_decoded_thumbnail_ms":
                                         round((thumbnail_decoded_ns - upload_started_ns) / 1_000_000, 3)},
                                 "fresh_report_press_to_decoded_section_seconds": round(first_seconds, 4),
                                "native_upload_to_requested_decoded_thumbnail_seconds": round(thumbnail_seconds, 4),
                                # More than 1 means a lost click was retried; that
                                # sample's upload-to-thumbnail time includes the wait.
                                "preview_click_attempts": preview_clicks,
                                # Real-control reopen clicks before the measured
                                # gesture; their time is inside the spans above.
                                "gallery_reopen_clicks": preview_reopens,
                                "edit_commit_to_current_section_seconds": round(edit_commit_seconds, 4),
                                "edit_input_to_durable_seconds": round(edit_durable_seconds, 4),
                                "edit_input_to_current_seconds": round(edit_current_seconds, 4),
                                "large_file": {
                                    "pages": 48,
                                    "bytes": len(large),
                                    "upload_sha256": sha256(large).hexdigest(),
                                    "upload_to_page1_decoded_thumbnail_seconds": round(large_first_seconds, 4),
                                    "upload_to_page40_decoded_thumbnail_seconds": round(large_late_seconds, 4),
                                    "page1_preview_click_attempts": large_first_clicks,
                                    "page1_gallery_reopen_clicks": large_first_reopens,
                                    "page40_preview_click_attempts": large_late_clicks,
                                    "page40_gallery_reopen_clicks": large_late_reopens,
                                    "page1_thumbnail": large_first,
                                    "page40_thumbnail": large_late},
                                "first_section_image": first, "thumbnail": thumb, "latest_section_image": latest,
                                "preview_generation_changed": before_generation != after_layout[0],
                                "manual_edit_retained": True, "upload_sha256": sha256(alpha).hexdigest(),
                                "second_upload_sha256": sha256(beta).hexdigest()})
                (OUT / f"{engine}-partial.json").write_text(
                    json.dumps({"partial_run": True, "engine": engine, "samples": records},
                               indent=2, sort_keys=True) + "\n")
            except Exception as exc:
                OUT.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(OUT / f"{engine}-{sequence + 1}-failure.png"))
                # Keep what the browser saw; a failed run writes no browser.json.
                failure = dict(diagnostics, error=str(exc)[:2000], url=page.url,
                               app_root_mounted=page.locator(blank_start.APP_ROOT).count() > 0,
                               picker_delivery=delivery.failure_evidence(page),
                               preview_wait=capture_preview_wait(page, before_generation))
                failure['preview_server_last_fragment'] = capture_preview_server_receipt(page)
                (OUT / f"{engine}-{sequence + 1}-failure.json").write_text(
                    json.dumps(failure, indent=2, sort_keys=True) + "\n")
                # The fixture contains only synthetic data. Keep pager evidence
                # in the job log when an artifact cannot be inspected directly.
                surfaces = page.locator("[data-epc-monthly-surface]")
                print("Synthetic pager diagnostics: " + json.dumps({
                    "requests": diagnostics["pager_requests"],
                    "surfaces": surfaces.evaluate_all(
                        "nodes => nodes.map(n => ({page:n.getAttribute('data-epc-monthly-surface'), "
                        "retired: Boolean(n.closest('[data-epc-retired-monthly]'))}))"),
                }, sort_keys=True), flush=True)
                print("Synthetic preview wait state: " + json.dumps(failure['preview_wait'], sort_keys=True), flush=True)
                raise
            finally:
                context.close()
    finally:
        browser.close()
    return records


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    # A failed second engine must never leave a previous complete run looking
    # current. Completed per-engine samples are explicitly partial evidence.
    for filename in ("browser.json", "chromium-completed.json", "webkit-completed.json",
                     "chromium-partial.json", "webkit-partial.json"):
        (OUT / filename).unlink(missing_ok=True)
    evidence = {"fixture": "real isolated Monthly QA native app", "upload_bytes_transport": "localhost Playwright",
                "backend_resources": "CI-host runner; not the 512MiB/0.5CPU Docker resource job",
                "upload_metric_boundary": "file-picker selection through gallery navigation and first decoded thumbnail; does NOT isolate transfer bytes",
                "large_file_boundary": "48-page photographic PDF in the same upload batch; page-1 and page-40 decoded thumbnails timed from batch selection; edit input latency timed with the large file already ingested in the session (ingestion is synchronous, so no large-file page work runs concurrently with the edit)",
                "interaction_metric_boundary": "single native Next to focused Activity editor; option selection to actionable next preview button; upload to review selector is not a separate durable receipt; HTTP/WS frame counts and synthetic fixture run deltas are separate",
                "latency_target": "navigation p95 <= 0.1 seconds is a proposed diagnostic; no visible wait is the separate acceptance requirement",
                "navigation_diagnostics": {},
                "browser_route": "paged-monthly-v1",
                "section_metric_boundary": "Load known-value report click through first decoded Activity image, including Cover-to-Activity page selection and Streamlit reruns",
                "browser_device": "headless desktop engine; not actual mobile Safari or Render",
                "commit": os.environ.get("GITHUB_SHA") or os.environ.get("MSAPO_SHA") or "unreported",
                "engines": {}}
    if os.environ.get("QA491_EXTERNAL_SERVER") == "1":
        # The same real synthetic Monthly app is served inside the separately
        # restricted production container. Browser Playwright stays on host;
        # actual Streamlit, LibreOffice and PyMuPDF share the 512-MiB/0.5-CPU cap.
        evidence["backend_resources"] = os.environ.get("QA491_BACKEND_RESOURCES", "Docker production image 512 MiB RAM, 0.5 CPU")
        with urllib.request.urlopen(URL + "/_stcore/health", timeout=10) as response:
            if response.status != 200:
                raise RuntimeError("The capped synthetic Monthly app is not healthy.")
        with sync_playwright() as playwright:
            for browser_type, name in ((playwright.chromium, "chromium"),
                                       (playwright.webkit, "webkit")):
                evidence["engines"][name] = _exercise(browser_type, name)
                evidence["navigation_diagnostics"][name] = _navigation_diagnostic(evidence["engines"][name])
                (OUT / f"{name}-completed.json").write_text(
                    json.dumps({"partial_run": True, "engine": name,
                                "samples": evidence["engines"][name]}, indent=2, sort_keys=True) + "\n")
        (OUT / "browser.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
        print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)
        return
    with tempfile.TemporaryDirectory(prefix="qa491-browser-") as directory:
        (Path(directory) / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1")
        env = dict(os.environ, EPC_DATA_DIR=directory, EPC_MONTHLY_DOM_FIXTURE="1",
                   EPC_MONTHLY_PAGED_EDITOR="1",
                   EPC_MONTHLY_PREVIEW_SERVER_OBSERVER="1",
                   ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled", PYTHONDONTWRITEBYTECODE="1")
        env.pop("EPC_MONTHLY_DOM_APPTEST", None)
        qa.URL = URL
        with (OUT / "streamlit.log").open("w") as log:
            server = subprocess.Popen([
                sys.executable, "-m", "streamlit", "run",
                "tests/fixtures/workspaces/monthly_app.py",
                "--server.address", "127.0.0.1", "--server.port", "8534",
                "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if server.poll() is not None:
                        raise RuntimeError("Synthetic Monthly browser fixture terminated")
                    try:
                        with urllib.request.urlopen(URL + "/_stcore/health", timeout=1) as check:
                            if check.status == 200:
                                break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise TimeoutError("Synthetic Monthly browser fixture failed health check")
                with sync_playwright() as playwright:
                    for browser_type, name in ((playwright.chromium, "chromium"),
                                               (playwright.webkit, "webkit")):
                        evidence["engines"][name] = _exercise(browser_type, name)
                        evidence["navigation_diagnostics"][name] = _navigation_diagnostic(evidence["engines"][name])
                        (OUT / f"{name}-completed.json").write_text(
                            json.dumps({"partial_run": True, "engine": name,
                                        "samples": evidence["engines"][name]}, indent=2, sort_keys=True) + "\n")
            finally:
                server.terminate()
                try:
                    server.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
                snapshot_path = Path(directory) / 'qa-preview-server-observer.json'
                if snapshot_path.is_file():
                    import shutil
                    shutil.copyfile(snapshot_path, OUT / 'uncapped-server-preview.json')
    (OUT / "browser.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
