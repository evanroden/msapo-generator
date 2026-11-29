"""Fail-closed fencing around isolated acceptance, without retries or deploy writes.

A deployment can interrupt a run after its initial exact-build check. Preserve
that command's result, record observed main revisions, and never qualify a
superseded run. This does not diagnose why the browser command failed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys


class QualificationBlocked(RuntimeError):
    pass


def current_main():
    result = subprocess.run(
        ["git", "ls-remote", "origin", "refs/heads/main"],
        capture_output=True, text=True, timeout=30, check=True)
    fields = result.stdout.split()
    if len(fields) != 2 or fields[1] != "refs/heads/main" or not re.fullmatch(r"[0-9a-f]{40}", fields[0]):
        raise QualificationBlocked("Cannot verify current main revision")
    return fields[0]


def run_fenced(command, expected, destination, *, observe=current_main, run=subprocess.run):
    if not re.fullmatch(r"[0-9a-f]{40}", expected):
        raise QualificationBlocked("Exact expected full revision required")
    evidence = {"expected_commit": expected, "command": command, "result": "blocked"}
    try:
        evidence["main_before"] = observe()
        if evidence["main_before"] != expected:
            raise QualificationBlocked("Tested build superseded before acceptance stage")
        completed = run(command, check=False)
        evidence["command_returncode"] = completed.returncode
        # Check even after browser failure. An observation error must not erase
        # the original return code, and a changed main must never turn it green.
        evidence["main_after"] = observe()
        evidence["superseded"] = evidence["main_after"] != expected
        evidence["command_failed"] = completed.returncode != 0
        if completed.returncode:
            raise QualificationBlocked("Acceptance command failed; original result retained")
        if evidence["main_after"] != expected:
            raise QualificationBlocked("Tested build superseded during acceptance stage")
        evidence["result"] = "stage passed on current main"
    except Exception as exc:
        evidence["error"] = type(exc).__name__ + ": " + str(exc)
        raise
    finally:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(evidence, indent=2) + "\n")


def verify_served(expected):
    """Fresh read-only browser, not a stale marker in the prior test session."""
    from playwright.sync_api import sync_playwright
    from scripts.qa_public_build import running_code_marker
    url = os.environ.get("MONTHLY_QA_PUBLIC_URL", "https://msapo-generator.onrender.com").rstrip("/")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        try:
            page = browser.new_page()
            page.goto(url + "/?workflow=monthly&monthly_qa=isolated", wait_until="domcontentloaded", timeout=60000)
            observed = (running_code_marker(page).text_content() or "").strip()
            if observed != "Running code: " + expected:
                raise QualificationBlocked("Final fresh served build differs from tested commit")
        finally:
            browser.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=["first", "second", "preparer", "final"])
    args = parser.parse_args()
    expected = os.environ.get("MONTHLY_QA_EXPECTED_COMMIT", "").lower()
    destination = Path("test-artifacts/monthly-live-isolated") / (args.stage + "-build-fence.json")
    if args.stage == "final":
        command = [sys.executable, "-m", "scripts.qa_live_build_fence", "--verify-served", expected]
    else:
        module = "scripts.qa_monthly_preparer_live" if args.stage == "preparer" else "scripts.qa_monthly_live"
        os.environ["MONTHLY_QA_RUN_LABEL"] = args.stage
        command = [sys.executable, "-m", module]
    run_fenced(command, expected, destination)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--verify-served":
        verify_served(sys.argv[2])
    else:
        main()
