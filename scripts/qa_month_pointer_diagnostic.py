"""Standalone month-picker pointer diagnostic (manual, not wired into CI).

The gating fresh-Water journey commits the Reporting month through the keyboard
and never clicks the virtualized option row: under load the row's screen
position goes stale between actionability checks and click dispatch. This
diagnostic keeps measuring that pointer path separately, so a keyboard pass is
never mistaken for proof that real pointer navigation works.

Each iteration does the ordinary pre-start flow (contract, site), filters the
Reporting month listbox, captures option/listbox/viewport geometry plus the
element at the option's click point, attempts the pointer click, and then
checks whether the month actually committed (listbox closed, app rerun
completed, committed value shown). Months alternate so every iteration selects
a month that is not currently shown.

Run locally only:  python scripts/qa_month_pointer_diagnostic.py [--iters 6]
Exit 1 when a click landed but the selection did not commit, which is an app
problem; pointer misses are recorded as race evidence, not failures.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.contracts import RRH_CONTRACT as CONTRACT

OUT = ROOT / "test-artifacts" / "month-pointer-diagnostic"
PORT = 8533
URL = f"http://127.0.0.1:{PORT}/?workflow=monthly"
FIRST = "United Memorial Medical Center"
MONTHS = ("October 2026", "September 2026")

GEOMETRY = """opt => {
    const lb = opt.closest('[role="listbox"]');
    const r = opt.getBoundingClientRect();
    const lr = lb ? lb.getBoundingClientRect() : null;
    const cx = r.x + r.width / 2, cy = r.y + r.height / 2;
    const hit = document.elementFromPoint(cx, cy);
    return {option: {x: r.x, y: r.y, w: r.width, h: r.height},
            listbox: lr && {x: lr.x, y: lr.y, w: lr.width, h: lr.height},
            viewport: {w: innerWidth, h: innerHeight}, scrollY: scrollY,
            hitRole: hit ? (hit.getAttribute('role') || hit.tagName) : null,
            hitIsOption: hit === opt || (hit && hit.contains(opt)),
            hitCoversOption: !!(hit && !opt.contains(hit) && hit.contains(opt))};
}"""


def boot(base, log):
    env = {**os.environ, "EPC_DATA_DIR": str(base), "EPC_MONTHLY_DOM_FIXTURE": "1",
           "EPC_MONTHLY_FRESH_TASK": "1", "SMARTSHEET_API_MODE": "disabled",
           "ANTHROPIC_API_KEY": "test-key-not-used"}
    process = subprocess.Popen([sys.executable, "-m", "streamlit", "run",
        "tests/fixtures/workspaces/monthly_fresh_app.py", "--server.address", "127.0.0.1",
        "--server.port", str(PORT), "--server.headless", "true", "--browser.gatherUsageStats", "false"],
        cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
    for _ in range(300):
        if process.poll() is not None:
            raise RuntimeError("Month pointer diagnostic server stopped early")
        try:
            with urlopen(f"http://127.0.0.1:{PORT}/_stcore/health", timeout=1) as status:
                if status.status == 200:
                    return process
        except OSError:
            pass
        time.sleep(.1)
    raise RuntimeError("Month pointer diagnostic server did not start")


def iterate(pw, engine, iters):
    from playwright.sync_api import expect
    results = []
    with tempfile.TemporaryDirectory(prefix="month-pointer-") as directory:
        base = Path(directory)
        (base / "monthly-dom-synthetic-only.marker").write_text("synthetic-monthly-dom-v1", encoding="ascii")
        with (OUT / (engine + "-streamlit.log")).open("w") as log:
            process = boot(base, log)
            try:
                browser = getattr(pw, engine).launch(headless=True)
                try:
                    for i in range(iters):
                        value = MONTHS[i % 2]
                        entry = {"engine": engine, "iter": i, "value": value}
                        context = browser.new_context(viewport={"width": 1365, "height": 900})
                        page = context.new_page()
                        try:
                            page.goto(URL, wait_until="domcontentloaded")
                            page.get_by_role("button", name=CONTRACT, exact=True).click()
                            site = page.get_by_role("checkbox", name=FIRST, exact=True)
                            site.locator("xpath=ancestor::label[1]").click()
                            expect(page.locator(".st-key-monthly_report_identity_sites")).to_have_text(
                                "Site: " + FIRST, timeout=45000)
                            control = page.get_by_role("combobox", name="Reporting month", exact=True)
                            control.click()
                            expect(control).to_have_attribute("aria-expanded", "true", timeout=5000)
                            control.fill(value)
                            option = page.get_by_role("option", name=value, exact=True)
                            entry["geometry"] = option.evaluate(GEOMETRY)
                            try:
                                option.click(timeout=10000)
                                entry["click"] = "landed"
                            except Exception as exc:
                                entry["click"] = "missed"
                                entry["error"] = str(exc)[:600]
                                page.keyboard.press("Escape")
                            # A landed click must commit the selection; a missed
                            # click is race evidence and skips the commit check.
                            if entry["click"] == "landed":
                                expect(control).to_have_attribute("aria-expanded", "false", timeout=5000)
                                expect(page.locator('[data-testid="stApp"]')).to_have_attribute(
                                    "data-test-script-state", "notRunning", timeout=15000)
                                expect(control).to_have_value(value)
                                entry["committed"] = True
                        finally:
                            context.close()
                        results.append(entry)
                finally:
                    browser.close()
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--iters", type=int, default=6)
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    with sync_playwright() as pw:
        for engine in ("chromium", "webkit"):
            results.extend(iterate(pw, engine, args.iters))
    (OUT / "results.json").write_text(json.dumps(results, indent=2))
    landed = sum(1 for r in results if r.get("click") == "landed")
    missed = sum(1 for r in results if r.get("click") == "missed")
    print(json.dumps({"landed": landed, "missed": missed, "total": len(results)}, indent=2))
    print("Pointer misses are virtualized-row race evidence; see results.json")


if __name__ == "__main__":
    main()
