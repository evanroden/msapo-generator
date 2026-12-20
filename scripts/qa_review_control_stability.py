"""Exercise actual Review controls as a held synthetic draft preview arrives."""
import os
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.workspace_wire_observations import WireObservations


def port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


def wait_for_preview_start(page, marker, seconds):
    """Keep Playwright callbacks flowing while waiting for the held renderer."""
    deadline = time.monotonic() + seconds
    while not marker.exists() and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    return marker.exists()


def main():
    with tempfile.TemporaryDirectory(prefix="review-stability-") as temp:
        base = Path(temp)
        (base / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1")
        address = f"http://127.0.0.1:{port()}"
        paged = os.environ.get("EPC_REVIEW_STABILITY_PAGED", "0") == "1"
        require_active = os.environ.get("EPC_REVIEW_REQUIRE_ACTIVE", "0") == "1"
        env = dict(os.environ, EPC_DATA_DIR=temp, EPC_MONTHLY_DOM_FIXTURE="1",
                   EPC_MONTHLY_LOGO_REFRESH_TASK="1", EPC_MONTHLY_PAGED_EDITOR="1" if paged else "0",
                   ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled")
        with (base / "streamlit.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run",
                "tests/fixtures/workspaces/monthly_review_stability_app.py", "--server.address", "127.0.0.1",
                "--server.port", address.rsplit(":", 1)[1], "--server.headless", "true",
                "--browser.gatherUsageStats", "false"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while True:
                    if process.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("Synthetic server did not start")
                    try:
                        with urlopen(address + "/_stcore/health", timeout=1):
                            break
                    except OSError:
                        time.sleep(.1)
                with sync_playwright() as playwright:
                    for name in ("chromium", "webkit"):
                        for width in ((1365,) if require_active else (1365, 390)):
                            browser = getattr(playwright, name).launch(headless=True)
                            context = browser.new_context(viewport={"width": width, "height": 900})
                            token = secrets.token_hex(16)
                            started = base / ("preview-started-" + token)
                            release = base / ("preview-release-" + token)
                            context.add_cookies([{"name": "epc_device_id", "value": token, "url": address}])
                            external, errors, console_errors = [], [], []
                            def route(request):
                                parsed = urlparse(request.request.url)
                                if parsed.scheme in ("data", "blob") or (parsed.hostname == "127.0.0.1" and parsed.port == int(address.rsplit(":", 1)[1])):
                                    request.continue_()
                                else:
                                    external.append(parsed.hostname)
                                    request.abort()
                            context.route("**/*", route)
                            page = context.new_page()
                            wire = WireObservations(int(address.rsplit(":", 1)[1]))
                            wire.attach(page)
                            page.on("pageerror", lambda error: errors.append(str(error)))
                            page.on("crash", lambda: errors.append("Browser page crashed"))
                            page.on("console", lambda message: console_errors.append(message.text)
                                    if message.type == "error" else None)
                            page.set_default_timeout(60000)
                            page.goto(address + "/?workflow=monthly&logo_mode=omit")
                            page.get_by_role("button", name="Create synthetic omit logo report", exact=True).click()
                            page.locator("[data-enfra-logo-refresh]").last.wait_for(state="attached")
                            if paged:
                                if require_active:
                                    image = page.locator(".report-preview img").first
                                    image.wait_for(state="visible", timeout=90000)
                                    image.evaluate("image => image.decode()")
                                    assert image.evaluate("image => image.naturalWidth > 0")
                                page.get_by_role("button", name="Review and download", exact=True).click()
                            preview = page.get_by_role("button", name="Preview current draft", exact=True)
                            preview.scroll_into_view_if_needed()
                            states = {"before_preview": page.evaluate("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')")}
                            states["surfaces"] = page.evaluate('''() => [...document.querySelectorAll('[data-epc-monthly-surface]')]
                                .map(node => ({page:node.dataset.epcMonthlySurface,
                                               stale:!!node.closest('[data-stale="true"]')}))''')
                            if not wait_for_preview_start(page, started, 0 if paged else 5):
                                preview.click()
                            if not wait_for_preview_start(page, started, 30):
                                # The fixture is disposable synthetic data. Preserve
                                # the first failure before the temporary server exits.
                                evidence = ROOT / "test-artifacts" / "review-control-stability"
                                evidence.mkdir(parents=True, exist_ok=True)
                                stem = f"{'paged' if paged else 'scroll'}-{name}-{width}-preview-start"
                                try:
                                    page.screenshot(path=str(evidence / f"{stem}.png"), timeout=5000)
                                except Exception as error:
                                    states["screenshot_error"] = str(error)
                                try:
                                    (evidence / f"{stem}.html").write_text(page.content())
                                    states["preview_timeout"] = page.evaluate("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')")
                                except Exception as error:
                                    states["page_evidence_error"] = str(error)
                                (evidence / f"{stem}.json").write_text(json.dumps({
                                    "stage": "preview did not begin", "states": states, "errors": errors,
                                    "console_errors": console_errors, "external": external,
                                    "url": page.url, "wire": wire.snapshot()}, indent=2))
                                (evidence / f"{stem}-server.log").write_text(
                                    (base / "streamlit.log").read_text(errors="replace")[-100000:])
                                raise AssertionError("preview did not begin")
                            states["preview_started"] = page.evaluate("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')")
                            button = page.get_by_role("button", name="Create Word and PDF", exact=True)
                            button.scroll_into_view_if_needed()
                            before = button.bounding_box()
                            assert button.is_enabled()
                            # Observe the real pointer target but intercept the
                            # final click: this check must not save a report.
                            page.evaluate('''() => {
                              window.__reviewPointer = [];
                              for (const type of ['pointerdown','pointerup','click'])
                                document.addEventListener(type, event => {
                                  const label=event.target.closest('button')?.innerText.trim() || '';
                                  window.__reviewPointer.push([type,label]);
                                  if(type==='click') {
                                    event.preventDefault(); event.stopImmediatePropagation();
                                  }
                                }, true);
                            }''')
                            page.mouse.move(before["x"] + before["width"] / 2, before["y"] + before["height"] / 2)
                            page.mouse.down()
                            states["pointer_down"] = page.evaluate("document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state')")
                            release.touch()
                            try:
                                page.get_by_text("Open selected page larger", exact=True).wait_for(state="visible")
                                page.wait_for_timeout(500)
                                after = button.bounding_box(timeout=5000)
                            except Exception:
                                evidence = ROOT / "test-artifacts" / "review-control-stability"
                                evidence.mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=str(evidence / f"{'paged' if paged else 'scroll'}-{name}-{width}.png"))
                                (evidence / f"{'paged' if paged else 'scroll'}-{name}-{width}.html").write_text(page.content())
                                (evidence / f"{'paged' if paged else 'scroll'}-{name}-{width}.json").write_text(
                                    json.dumps({"errors": errors, "console_errors": console_errors,
                                                "external": external, "url": page.url,
                                                "pointer": page.evaluate("window.__reviewPointer || []"),
                                                "states": states, "wire": wire.snapshot()}, indent=2))
                                raise
                            page.mouse.up()
                            events = page.evaluate("window.__reviewPointer")
                            displacement = abs(after["y"] - before["y"])
                            print("paged" if paged else "scroll", name, width, "before", before,
                                  "after", after, "shift", displacement, flush=True)
                            assert displacement <= 2, "Preview arrival moved the Create control"
                            assert ["pointerdown", "Create Word and PDF"] in events, events
                            assert ["pointerup", "Create Word and PDF"] in events, events
                            assert ["click", "Create Word and PDF"] in events, events
                            assert not external and not errors, (external, errors)
                            context.close()
                            browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    main()
