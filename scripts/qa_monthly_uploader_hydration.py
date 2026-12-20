"""Measure real native uploader loading in disposable Chromium and WebKit sessions."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse
from urllib.request import urlopen

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "test-artifacts" / "monthly-uploader-hydration"


def port_number():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


def geometry(page):
    return page.evaluate('''() => [0,1,2].map(i => {
      const node = document.querySelector('.st-key-hydration_upload_' + i);
      const button = [...document.querySelectorAll('button')].find(
        item => item.textContent.includes('Following control ' + i));
      const box = node.getBoundingClientRect(), after = button.getBoundingClientRect();
      return {width:box.width, height:box.height, following_y:after.y,
              kind:node.firstElementChild?.getAttribute('data-testid')};
    })''')


def run_case(browser, engine, width, touch, url, *, narrow=False):
    context = browser.new_context(viewport={"width": width, "height": 1000}, has_touch=touch)
    page = context.new_page()
    held, external = [], []

    def route(request):
        parsed = urlparse(request.request.url)
        if parsed.hostname != "127.0.0.1":
            external.append(parsed.hostname or parsed.scheme)
            request.abort()
        elif "/FileUploader." in parsed.path and parsed.path.endswith(".js"):
            held.append(request)
        else:
            request.continue_()

    context.route("**/*", route)
    try:
        page.goto(url + ("?narrow=1" if narrow else ""), wait_until="domcontentloaded")
        for index in range(3):
            expect(page.locator(f'.st-key-hydration_upload_{index} > [data-testid="stSkeleton"]')).to_be_visible(timeout=30000)
        page.wait_for_function('''() => document.fonts.status === 'loaded' &&
            [...document.querySelectorAll('style')].some(style =>
              style.textContent.includes('.st-key-hydration_upload_2'))''', timeout=30000)
        page.wait_for_function('''() => document.querySelectorAll('button').length >= 3 &&
          document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning' ''', timeout=30000)
        before = geometry(page)
        assert len(held) == 1, f"Expected one held native module, got {len(held)}"
        held.pop().continue_()
        expect(page.locator('[data-testid="stFileUploader"]')).to_have_count(3, timeout=30000)
        page.evaluate('''() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))''')
        after = geometry(page)
        for original, mounted in zip(before, after):
            assert original["kind"] == "stSkeleton" and mounted["kind"] == "stFileUploader"
            for field in ("width", "height", "following_y"):
                assert abs(original[field] - mounted[field]) <= 2, (engine, width, touch, before, after)
        if width == 390 and not touch:
            text = page.get_by_role("textbox", name="Keep this edit", exact=True)
            text.fill("Synthetic edit retained")
            text.press("Tab")
            content = b"synthetic upload only"
            page.locator('.st-key-hydration_upload_0 input[type="file"]').set_input_files(
                {"name": "synthetic.pdf", "mimeType": "application/pdf", "buffer": content})
            digest = hashlib.sha256(content).hexdigest()
            expect(page.get_by_text(f"Received synthetic.pdf: {digest}", exact=True)).to_be_visible(timeout=30000)
            expect(text).to_have_value("Synthetic edit retained")
        assert not external, f"Unexpected external browser requests: {external}"
        return {"engine": engine, "width": width, "touch_emulated": touch, "narrow_panel": narrow,
                "before": before, "after": after}
    finally:
        for request in held:
            request.continue_()
        context.close()


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    results = {"synthetic_only": True, "physical_device": False, "cases": []}
    port = port_number()
    url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="monthly-uploader-synthetic-") as temp:
        Path(temp, "uploader-hydration-synthetic-only.marker").write_text(
            "synthetic-uploader-hydration-v1", encoding="ascii")
        env = dict(os.environ, EPC_DATA_DIR=temp, EPC_UPLOADER_HYDRATION_FIXTURE="1",
                   ANTHROPIC_API_KEY="", SMARTSHEET_API_MODE="disabled", PYTHONDONTWRITEBYTECODE="1")
        with (OUT / "streamlit.log").open("w", encoding="utf-8") as log:
            process = subprocess.Popen([sys.executable, "-m", "streamlit", "run",
                "tests/fixtures/workspaces/uploader_hydration_app.py", "--server.address", "127.0.0.1",
                "--server.port", str(port), "--server.headless", "true", "--browser.gatherUsageStats", "false"],
                cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 30
                while True:
                    if process.poll() is not None:
                        raise RuntimeError("Synthetic uploader fixture stopped during startup")
                    try:
                        with urlopen(url + "/_stcore/health", timeout=1) as response:
                            if response.status == 200:
                                break
                    except OSError:
                        pass
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Synthetic uploader fixture did not start")
                    time.sleep(.1)
                with sync_playwright() as playwright:
                    for engine in ("chromium", "webkit"):
                        browser = getattr(playwright, engine).launch(headless=True)
                        try:
                            for touch in (False, True):
                                for width in (320, 390, 600, 1100):
                                    results["cases"].append(run_case(browser, engine, width, touch, url))
                                    print(f"PASS {engine} width={width} touch={touch}", flush=True)
                                results["cases"].append(run_case(browser, engine, 1100, touch, url, narrow=True))
                                print(f"PASS {engine} narrow panel touch={touch}", flush=True)
                        finally:
                            browser.close()
                results["result"] = "passed"
            finally:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                results.setdefault("result", "failed")
                (OUT / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
