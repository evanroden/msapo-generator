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

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import qa_monthly_adaptive as qa
from scripts import qa_issue_page_gallery as gallery
from scripts import qa_monthly_live as live
from scripts import blank_start
from scripts import click_retry
from scripts import image_decode

URL = "http://127.0.0.1:8534"
OUT = ROOT / "test-artifacts" / "monthly-preview-latency"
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


def _open_preview(page, issue, label):
    """Open the gallery's large preview of `label`; return the clicks taken."""
    button = issue.get_by_role("button", name="Preview " + label, exact=True)
    caption = issue.get_by_text(label + " · Preview only; original and issue links are unchanged.",
                                exact=True)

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

    return click_retry.click_until_shown(click, shown, report=lambda line: print(line, flush=True))


def _large_source_pdf(label, pages=48):
    """Realistic-size evidence PDF: many pages, each with a photograph.

    Distinct page text keeps every page a separate evidence page; a small
    set of photo-like JPEGs cycles so generation stays fast while the file
    remains multi-megabyte like a real equipment-inspection bundle.

    The frames are deliberately photo-like (smooth gradient, equipment
    shapes, mild sensor noise), not pure random noise: a noise frame makes
    the app's local OCR burn the whole 90-second ingest budget on the first
    20 pages (several seconds per page) and hallucinate text from the noise,
    so the upload never reaches the source-review controls inside the
    journey's 90-second wait. A real photograph reads in well under a
    second; these frames do the same (~0.3 s per page at the mild noise
    level used here) while staying multi-megabyte.
    """
    import pymupdf
    from PIL import Image, ImageDraw
    import random as _random
    from io import BytesIO as _BytesIO

    frames = []
    for seed in range(8):
        rng = _random.Random(9100 + seed)
        frame = Image.new("RGB", (1600, 1200))
        draw = ImageDraw.Draw(frame)
        for y in range(1200):
            base = (120 + int(60 * y / 1200), 140 + int(40 * y / 1200),
                    150 + int(30 * y / 1200))
            draw.line([(0, y), (1600, y)], fill=base)
        draw.rectangle([200, 300, 700, 950], fill=(90, 100, 110),
                       outline=(40, 45, 55), width=6)
        draw.rectangle([750, 450, 1400, 900], fill=(150, 160, 165),
                       outline=(60, 65, 70), width=6)
        draw.rectangle([300, 150, 1300, 280], fill=(70, 80, 95),
                       outline=(30, 35, 45), width=4)
        for _ in range(24):
            x0 = rng.randint(100, 1400)
            y0 = rng.randint(100, 1000)
            draw.ellipse([x0, y0, x0 + rng.randint(40, 140),
                          y0 + rng.randint(40, 120)],
                         fill=(rng.randint(60, 200), rng.randint(60, 200),
                               rng.randint(60, 200)))
        noise = Image.frombytes(
            "L", (400, 300), rng.randbytes(400 * 300)).resize((1600, 1200))
        frame = Image.blend(frame, Image.merge("RGB", (noise, noise, noise)), 0.06)
        raw = _BytesIO()
        frame.save(raw, format="JPEG", quality=92)
        frames.append(raw.getvalue())
        frame.close()
    with pymupdf.open() as document:
        for number in range(1, pages + 1):
            page = document.new_page()
            page.insert_text((45, 65), "TEST ONLY - ALL RECORDS INVENTED")
            page.insert_text((45, 100), f"Synthetic {label} equipment inspection page {number}.")
            page.insert_text((45, 135), "September 2026; Demo North; follow-up remains open.")
            page.insert_image(pymupdf.Rect(45, 160, 545, 535),
                              stream=frames[(number - 1) % len(frames)])
        return document.tobytes()


def _choose_option(page, combobox, value):
    """Select a gallery combobox option through its real control."""
    _idle(page)
    combobox.click()
    page.get_by_role("option", name=value, exact=True).click()
    _idle(page)


def _exercise(browser_type, engine):
    browser = browser_type.launch(headless=True)
    records = []
    try:
        for sequence in range(3):
            context = browser.new_context(viewport={"width": 1365, "height": 900})
            context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": URL}])
            external = []
            errors = []
            diagnostics = {"aborted_requests": external, "page_errors": errors, "failed_requests": [],
                           "console_errors": [], "blank_starts": []}
            context.route("**/*", lambda route: route.continue_()
                          if urlparse(route.request.url).scheme in {"data", "blob"}
                          or (urlparse(route.request.url).hostname == "127.0.0.1"
                              and urlparse(route.request.url).port == 8534)
                          else (external.append(route.request.url), route.abort()))
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.on("requestfailed", lambda request: diagnostics["failed_requests"].append(
                f"{request.method} {urlparse(request.url).path} {request.failure}"))
            page.on("console", lambda message: diagnostics["console_errors"].append(message.text[:300])
                    if message.type == "error" else None)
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
                field = page.get_by_role("textbox", name="Activity summary", exact=True)
                expect(field).to_be_visible(timeout=90000)
                qa.scroll_pair(page, qa.ACTIVITY)
                qa.current_image(page, qa.ACTIVITY)
                image = page.locator(qa.ACTIVITY).locator(".report-preview img").first
                first = _decoded(image)
                first_decoded_ns = time.monotonic_ns()
                preview_panel = page.locator(qa.ACTIVITY).locator(".report-preview").first
                before_layout = preview_panel.evaluate("(node) => JSON.parse(node._previewState.layout)")
                assert before_layout[2] is True and before_layout[3] is False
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
                manager = page.get_by_role("button", name="Manage source files", exact=True)
                if manager.count():
                    manager.click()
                uploader = page.get_by_test_id("stFileUploader").filter(has_text="Add source files")
                upload_started = time.perf_counter()
                upload_started_ns = time.monotonic_ns()
                uploader.locator('input[type="file"]').set_input_files([
                    {"name": "synthetic-preview-latency.pdf", "mimeType": "application/pdf", "buffer": alpha},
                    {"name": "synthetic-preview-control.pdf", "mimeType": "application/pdf", "buffer": beta},
                    {"name": "synthetic-preview-large.pdf", "mimeType": "application/pdf", "buffer": large}])
                expect(page.get_by_role("combobox", name="File to review", exact=True)).to_be_visible(timeout=90000)
                page.get_by_role("button", name="Done with source files", exact=True).click()
                issue = page.locator(gallery.ISSUES)
                qa.scroll_pair(page, gallery.ISSUES)
                gallery.open_gallery(issue)
                preview_clicks = _open_preview(page, issue, "synthetic-preview-latency.pdf · page 1")
                thumb = _decoded(issue.get_by_test_id("stImage").locator("img").first)
                thumbnail_decoded_ns = time.monotonic_ns()
                thumbnail_seconds = time.perf_counter() - upload_started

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
                # Reported as measurements only — no latency target.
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
                    const [generation, sizes, ready, stale] = JSON.parse(panel._previewState.layout);
                    return generation !== old && ready === true && stale === false &&
                      /^Current · [1-9]/.test(panel.querySelector('.report-preview-status')?.textContent || '') &&
                      [...panel.querySelectorAll('img')].some(img => img.complete && img.naturalWidth > 0);
                    }""", arg=before_generation, timeout=120000)
                qa.current_image(page, qa.ACTIVITY)
                latest_image = page.locator(qa.ACTIVITY).locator(".report-preview img").first
                latest = _decoded(latest_image)
                after_layout = preview_panel.evaluate("(node) => JSON.parse(node._previewState.layout)")
                assert after_layout[0] != before_generation and after_layout[2] is True and after_layout[3] is False
                assert field.input_value() == revised, "Manual edit was lost."
                edit_current_seconds = time.perf_counter() - edit_started
                # Capture the commit-to-current time here, next to the
                # input-to-current time: the record is appended only after
                # the large-file gallery section below, and measuring there
                # would fold that gallery work into this edit's time.
                edit_commit_seconds = time.perf_counter() - update_started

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
                    "synthetic-preview-large.pdf")
                large_first_clicks = _open_preview(
                    page, issue, "synthetic-preview-large.pdf · page 1")
                large_first = _decoded(issue.get_by_test_id("stImage").filter(
                    has_text="synthetic-preview-large.pdf · page 1 · Preview only; "
                             "use fullscreen to examine small details.").locator("img"))
                large_first_seconds = time.perf_counter() - upload_started
                ranges = issue.get_by_role("combobox", name="Pages to review", exact=True)
                ranges.click()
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
                _choose_option(page, ranges, target_range)
                large_late_clicks = _open_preview(
                    page, issue, "synthetic-preview-large.pdf · page 40")
                large_late = _decoded(issue.get_by_test_id("stImage").filter(
                    has_text="synthetic-preview-large.pdf · page 40 · Preview only; "
                             "use fullscreen to examine small details.").locator("img"))
                large_late_seconds = time.perf_counter() - upload_started
                assert not external and not errors, {"external": external, "pageerrors": errors}
                records.append({"index": sequence + 1, "cache_path": "cold",
                                 "navigation_to_first_interactive_seconds": round(first_interactive_seconds, 4),
                                 "blank_start_reloads": blank_start_reloads,
                                 "blank_starts": diagnostics["blank_starts"],
                                 "source_kind": "pdf",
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
                                    "page40_preview_click_attempts": large_late_clicks,
                                    "page1_thumbnail": large_first,
                                    "page40_thumbnail": large_late},
                                "first_section_image": first, "thumbnail": thumb, "latest_section_image": latest,
                                "preview_generation_changed": before_generation != after_layout[0],
                                "manual_edit_retained": True, "upload_sha256": sha256(alpha).hexdigest(),
                                "second_upload_sha256": sha256(beta).hexdigest()})
            except Exception as exc:
                OUT.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(OUT / f"{engine}-{sequence + 1}-failure.png"))
                # Keep what the browser saw; a failed run writes no browser.json.
                failure = dict(diagnostics, error=str(exc)[:2000], url=page.url,
                               app_root_mounted=page.locator(blank_start.APP_ROOT).count() > 0)
                (OUT / f"{engine}-{sequence + 1}-failure.json").write_text(
                    json.dumps(failure, indent=2, sort_keys=True) + "\n")
                raise
            finally:
                context.close()
    finally:
        browser.close()
    return records


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    evidence = {"fixture": "real isolated Monthly QA native app", "upload_bytes_transport": "localhost Playwright",
                "backend_resources": "CI-host runner; not the 512MiB/0.5CPU Docker resource job",
                "upload_metric_boundary": "file-picker selection through gallery navigation and first decoded thumbnail; does NOT isolate transfer bytes",
                "large_file_boundary": "48-page photographic PDF in the same upload batch; page-1 and page-40 decoded thumbnails timed from batch selection; edit input latency timed with the large file already ingested in the session (ingestion is synchronous, so no large-file page work runs concurrently with the edit)",
                "latency_target": "none — measurements only (owner decision 2026-11-28: benchmark-only, no invented SLA)",
                "section_metric_boundary": "button press through decoded first image, including Streamlit rerun",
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
        (OUT / "browser.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
        print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)
        return
    with tempfile.TemporaryDirectory(prefix="qa491-browser-") as directory:
        (Path(directory) / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1")
        env = dict(os.environ, EPC_DATA_DIR=directory, EPC_MONTHLY_DOM_FIXTURE="1",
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
            finally:
                server.terminate()
                try:
                    server.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)
    (OUT / "browser.json").write_text(json.dumps(evidence, indent=2, sort_keys=True) + "\n")
    print(json.dumps(evidence, indent=2, sort_keys=True), flush=True)


if __name__ == "__main__":
    main()
