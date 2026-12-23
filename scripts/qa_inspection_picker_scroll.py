"""Synthetic native inspection picker: scroll, dismiss, select and reopen."""
import argparse
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.qa_inspection_review_browser import distinct_input, free_port, settled


def exercise(browser, url, *, keyboard):
    context = browser.new_context(viewport={"width": 1280, "height": 700})
    context.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16), "url": url}])
    page = context.new_page()
    page.set_default_timeout(30000)
    try:
        page.goto(url, wait_until="domcontentloaded")
        settled(page, "v=>v.sources===0 && v.decisions===0")
        page.locator('input[type="file"]').set_input_files({
            "name": "synthetic-distinct.xlsx",
            "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            "buffer": distinct_input()})
        settled(page, "v=>v.sources===1 && v.originals_valid && v.decisions===0")
        panel = page.get_by_test_id("stExpander").filter(has=page.get_by_text("Inspection measurements", exact=True))
        if not panel.evaluate("n=>(n.matches('details')?n:n.querySelector('details')).open"):
            panel.locator("summary").click()
        page.get_by_role("button", name="Review current inspection files", exact=True).click()
        settled(page, "v=>v.decisions===0")
        page.get_by_role("button", name="Review as separate readings", exact=True).click()
        settled(page, "v=>v.decisions===1")
        picker = page.get_by_role("combobox", name="Reading to review", exact=True)
        expect(picker).to_have_value(re.compile(r"A2:F2\s+·\s+Needs review$"))
        page.get_by_role("button", name="Mark reading ready", exact=True).click()
        before_scroll = settled(page, "v=>v.decisions===2")
        reviewed_value = re.compile(r"A2:F2\s+·\s+Reviewed$")
        expect(picker).to_have_value(reviewed_value)
        picker.scroll_into_view_if_needed()
        picker.click()
        expect(picker).to_have_attribute("aria-expanded", "true")
        expect(picker).to_be_focused()
        original_picker = picker.element_handle()
        main = page.get_by_test_id("stMain")
        scroll = main.evaluate("n=>({top:n.scrollTop,max:n.scrollHeight-n.clientHeight})")
        assert scroll["max"] > 100
        bounds = main.bounding_box()
        page.mouse.move(bounds["x"] + bounds["width"] - 20, bounds["y"] + bounds["height"] / 2)
        page.mouse.wheel(0, 90 if scroll["top"] < scroll["max"] - 100 else -90)
        page.wait_for_function("top=>document.querySelector('[data-testid=stMain]').scrollTop!==top",
                               arg=scroll["top"], timeout=5000)
        # Remaining open is not enough: scrolling must keep the same focused
        # native input and cannot apply or discard any report decision.
        assert settled(page, "v=>v.decisions===2") == before_scroll
        assert picker.evaluate("(input, original) => input === original && input.isConnected", original_picker)
        expect(picker).to_have_attribute("aria-expanded", "true")
        expect(picker).to_be_focused()
        expect(picker).to_have_value(reviewed_value)
        option = page.get_by_role("listbox").get_by_role("option").filter(has_text="A3:F3")
        expect(option).to_be_in_viewport()
        if keyboard:
            target = option.get_attribute("id")
            if picker.get_attribute("aria-activedescendant") != target:
                page.keyboard.press("ArrowDown")
            expect(picker).to_have_attribute("aria-activedescendant", target)
            page.keyboard.press("Enter")
        else:
            option.click()
        expect(picker).to_have_attribute("aria-expanded", "false")
        expect(picker).to_have_value(re.compile(r"A3:F3\s+·\s+Needs review$"))
        assert settled(page, "v=>v.decisions===2")["decisions"] == 2
        # A selected label may update before its new native form arrives.
        expect(page.get_by_role("textbox", name="Reading", exact=True)).to_have_value("32")
        page.get_by_role("button", name="Mark reading ready", exact=True).click()
        settled(page, "v=>v.decisions===3")
        picker.scroll_into_view_if_needed()
        picker.click()
        expect(picker).to_have_attribute("aria-expanded", "true")
        page.keyboard.press("Escape")
        expect(picker).to_have_attribute("aria-expanded", "false")
        page.get_by_role("button", name="Save synthetic report", exact=True).click()
        saved = settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint")
        page.reload(wait_until="domcontentloaded")
        reopened = settled(page, "v=>v.revision===1 && v.saved_fingerprint===v.fingerprint")
        assert reopened == saved and reopened["decisions"] == 3
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--browser", choices=("chromium", "webkit", "both"), default="both")
    args = parser.parse_args()
    checkout = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    expected_checkout = os.environ.get("GITHUB_SHA")
    assert not expected_checkout or checkout == expected_checkout, (checkout, expected_checkout)
    print(f"Synthetic inspection picker checkout: {checkout}", flush=True)
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="inspection-picker-synthetic-") as directory:
        base = Path(directory)
        (base / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1")
        env = dict(os.environ, EPC_DATA_DIR=str(base), EPC_MONTHLY_DOM_FIXTURE="1",
                   EPC_INSPECTION_REVIEW_FIXTURE="1", ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled")
        with (base / "streamlit.log").open("w") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run",
                "tests/fixtures/workspaces/inspection_review_app.py", "--server.address", "127.0.0.1",
                "--server.port", str(port), "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise RuntimeError(f"Synthetic inspection fixture exited {process.returncode}: "
                                           + (base / "streamlit.log").read_text(errors="replace")[-2000:])
                    try:
                        if urlopen(url + "/_stcore/health", timeout=1).status == 200:
                            break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("Synthetic inspection fixture did not become healthy: "
                                       + (base / "streamlit.log").read_text(errors="replace")[-2000:])
                with sync_playwright() as playwright:
                    names = ("chromium", "webkit") if args.browser == "both" else (args.browser,)
                    for name in names:
                        browser = getattr(playwright, name).launch(headless=True)
                        try:
                            exercise(browser, url, keyboard=False)
                            exercise(browser, url, keyboard=True)
                        finally:
                            browser.close()
                        print(f"PASS {name}: synthetic scroll, pointer, keyboard, Escape and reopen", flush=True)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    main()
