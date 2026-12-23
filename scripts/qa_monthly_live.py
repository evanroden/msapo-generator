"""Bounded public-browser acceptance using ONLY server-isolated invented QA data.

Run after a green CI main commit has auto-deployed to the public Render URL.
Never inspect or mutate a real report/contract, or send private data. Screenshots
and downloads are synthetic and retained only as temporary CI artifacts.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time
from datetime import datetime, timezone
from zipfile import ZipFile
from urllib.parse import parse_qs, urlparse

import pymupdf
from playwright.sync_api import sync_playwright, expect, TimeoutError as BrowserTimeout


URL = os.environ.get("MONTHLY_QA_PUBLIC_URL", "https://msapo-generator.onrender.com").rstrip("/")
EXPECTED = os.environ.get("MONTHLY_QA_EXPECTED_COMMIT", "").lower()
RUN_LABEL = os.environ.get("MONTHLY_QA_RUN_LABEL", "single")
if not re.fullmatch(r"[a-z0-9-]{1,24}", RUN_LABEL):
    raise ValueError("Invalid synthetic QA run label.")
ROOT = Path("test-artifacts/monthly-live-isolated") / RUN_LABEL
ROOT.mkdir(parents=True, exist_ok=True)
EVIDENCE = {"expected_commit": EXPECTED, "public_url": URL, "run_label": RUN_LABEL,
            "checks": {}, "events": [], "artifacts": {}, "synthetic_only": True}
STATE = re.compile(r"^QA fixture state: (empty|known-value prefill|original-source replay) · "
                   r"generation ([0-9a-f]{12}) · revision (\d+)$")


def checkpoint(name: str, passed: bool, detail: str = "") -> None:
    EVIDENCE["checks"][name] = {"passed": bool(passed), "detail": detail[:400]}
    print(("PASS" if passed else "FAIL") + " " + name + (" — " + detail[:120] if detail else ""), flush=True)
    if not passed:
        raise AssertionError(name + ": " + detail)


def screenshot(page, name):
    p = ROOT / (name + ".png")
    page.screenshot(path=str(p), full_page=False, timeout=30000)
    EVIDENCE["artifacts"][name + ".png"] = {"bytes": p.stat().st_size}
    return p


def event(stage: str, **details) -> None:
    """Only action stages, opaque IDs and revisions; never private payloads."""
    EVIDENCE["events"].append({
        "at_utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "stage": stage, **details,
    })
    print("QA EVENT " + stage + " " + json.dumps(details, sort_keys=True), flush=True)


def reset_readiness_diagnostics(page) -> dict:
    """Bounded allowlisted metadata only; never serialize DOM or session state."""
    try:
        return page.evaluate("""() => {
            const nodes = document.querySelectorAll('[data-monthly-qa-reset-readiness]');
            const hex = value => typeof value === 'string' && value.length === 12 &&
                /^[0-9a-f]{12}$/.test(value) ? value : null;
            return {receipt_count: nodes.length, receipts: [...nodes].slice(0, 8).map(node => ({
                stale: Boolean(node.closest('[data-stale="true"]')),
                status: ['ready', 'busy', 'unavailable'].includes(node.dataset.monthlyQaResetReadiness)
                    ? node.dataset.monthlyQaResetReadiness : 'invalid',
                generation: hex(node.dataset.generation),
                observation: hex(node.dataset.observation)
            }))};
        }""")
    except Exception:
        # Do not mask the original failure or retain potentially private errors.
        return {"unavailable": True}


def state_diagnostics(page, action: str, error: Exception) -> None:
    # Never write a full page dump or internal exception paths. Only already
    # synthetic QA status captions and alert *kinds* may reach CI artifacts.
    captions = page.get_by_text(re.compile(
        r"^(QA fixture state:|QA fixture action|QA reset acknowledged:|QA comparison completed:|QA generation action|QA working report SHA256:|QA working Activity SHA256:|QA durable Activity SHA256:|QA Activity callback |Current fixture:)"
    )).all_text_contents()
    alerts = page.locator('[data-testid="stAlert"]').all_text_contents()
    safe_alerts = [
        "fixture install error" if "fixture could not be installed" in item.casefold()
        else "reset error" if "reset" in item.casefold()
        else "other alert"
        for item in alerts[-5:]
    ]
    diagnostics = {
        "action": action, "error_type": type(error).__name__,
        "qa_status": captions[-12:], "alert_kinds": safe_alerts,
        "reset_readiness": reset_readiness_diagnostics(page),
    }
    # Synthetic QA only: diagnose visible-editor hydration against the
    # server-acknowledged Activity journal without recording any source text.
    # The existing strict pass/fail assertions remain unchanged.
    if action.startswith("activity-"):
        try:
            editors = page.get_by_role("textbox", name="Activity summary", exact=True)
            diagnostics["activity_widget_count"] = editors.count()
            if editors.count():
                displayed = editors.first.input_value(timeout=3000)
                diagnostics["visible_activity_sha256"] = hashlib.sha256(
                    displayed.encode("utf-8")).hexdigest()
                diagnostics["visible_activity_length"] = len(displayed)
            for label, key in (
                ("QA working Activity SHA256:", "working_activity_sha256"),
                ("QA durable Activity SHA256:", "durable_activity_sha256"),
            ):
                matched = page.get_by_text(re.compile(
                    r"^" + re.escape(label) + r" [0-9a-f]{64}$"
                )).all_text_contents()
                diagnostics[key] = matched[-1].split(": ", 1)[1] if matched else None
        except Exception:
            # Diagnostics must never obscure or downgrade the primary failure.
            diagnostics["activity_hashes_unavailable"] = True
    EVIDENCE.setdefault("diagnostics", []).append(diagnostics)
    screenshot(page, "not-ready-" + action)


def open_qa_details(page, *, timeout=45000):
    """Browser diagnostics intentionally opt into the collapsed QA disclosure."""
    # A fixture callback's new captions can be readable before its full render
    # replaces the disclosure. Open only after that render is idle, otherwise
    # the old expanded node can disappear underneath receipt validation.
    page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning'""",
                           timeout=timeout)
    label = page.get_by_text("QA details", exact=True).first
    label.wait_for(timeout=timeout)
    # Trial activation scrolls and checks actionability without toggling. Unlike
    # scroll_into_view_if_needed, it reacquires a disclosure replaced mid-scroll.
    label.click(trial=True, timeout=timeout)
    status = page.get_by_text(re.compile(r"^QA fixture state: ")).first
    # A click only toggles. If a rerun restores or replaces the disclosure
    # around the click (WebKit has no scroll anchoring and repaints later),
    # one blind click can leave it closed for good. So click only while the
    # disclosure is actually closed, and look again after each rerun settles.
    deadline = time.monotonic() + timeout / 1000
    while not status.is_visible():
        if time.monotonic() > deadline:
            status.wait_for(timeout=1)  # raises the usual Playwright timeout
        if not label.evaluate("node => Boolean(node.closest('details')?.open)"):
            label.click()
        try:
            status.wait_for(timeout=3000)
        except BrowserTimeout:
            # A rerun replaced the disclosure. Let it settle, find the new
            # one and look again rather than clicking a stale node.
            page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning'""",
                                   timeout=timeout)
            label = page.get_by_text("QA details", exact=True).first
            label.wait_for(timeout=timeout)
            label.click(trial=True, timeout=timeout)

def await_fixture_state(page, mode: str, *, previous_generation: str | None = None,
                        timeout: int = 45000) -> dict:
    """Wait for a committed, generation-bound state, not an always-visible button."""
    if mode not in ("empty", "known-value prefill", "original-source replay"):
        raise ValueError("Invalid fixture state.")
    locator = page.get_by_text(re.compile(r"^QA fixture state: ")).first
    different = ("(?!" + re.escape(previous_generation) + r"\b)"
                 if previous_generation else "")
    revision = "0" if mode == "empty" else r"[1-9]\d*"
    pattern = re.compile(r"^QA fixture state: " + re.escape(mode) +
                         r" · generation " + different +
                         r"[0-9a-f]{12} · revision " + revision + r"$")
    try:
        # First require the requested callback's committed state. Script-idle
        # alone may still describe the preceding render before dispatch begins.
        expect(locator).to_have_text(pattern, timeout=timeout)
        open_qa_details(page, timeout=timeout)
        locator.wait_for(timeout=timeout)
        expect(locator).to_have_text(pattern, timeout=timeout)
        observed = locator.text_content() or ""
        matched = STATE.fullmatch(observed)
        if not matched or matched[1] != mode:
            raise AssertionError("QA status did not match the requested fixture.")
    except (AssertionError, BrowserTimeout) as exc:
        state_diagnostics(page, mode.replace(" ", "-"), exc)
        raise
    return {"mode": matched[1], "generation": matched[2], "revision": int(matched[3])}


def load_fixture(page, mode: str, *, previous_generation: str | None = None) -> dict:
    label = "Load known-value report" if mode == "prefill" else "Replay synthetic source files"
    expected = "known-value prefill" if mode == "prefill" else "original-source replay"
    event("fixture_requested", mode=mode, generation=previous_generation)
    page.get_by_role("button", name=label, exact=True).click()
    state = await_fixture_state(page, expected)
    receipt = page.get_by_text(re.compile(
        r"^QA fixture action accepted and committed: " + mode + r" · action [0-9a-f]{12} · revision "
    )).first
    try:
        receipt.wait_for(timeout=15000)
        text = receipt.text_content() or ""
        match = re.search(r"action ([0-9a-f]{12}) · revision (\d+)", text)
        if (not match or int(match[2]) != state["revision"]
                or (previous_generation and state["generation"] != previous_generation)):
            raise AssertionError("Fixture action was not committed in the expected QA generation.")
    except (AssertionError, BrowserTimeout) as exc:
        state_diagnostics(page, "fixture-receipt-" + mode, exc)
        raise
    event("fixture_committed", mode=mode, action=match[1],
          generation=state["generation"], revision=state["revision"])
    return state


QA_DETAILS_OWNER = '.st-key-_qa_details_disclosure'
QA_CURRENT_DETAILS_OWNER = QA_DETAILS_OWNER + ':not([data-stale="true"], [data-stale="true"] *)'
QA_CURRENT_DETAILS_ELEMENT = ('[data-testid="stElementContainer"][data-stale="false"]'
                              ':not([data-stale="true"] *)')


def current_qa_detail_elements(page, *, timeout=25000):
    """Resolve one rendered QA owner, not outgoing Streamlit delta elements."""
    # Keep the uniqueness condition in this live locator. A second current
    # panel can appear after the initial count but before an action/assertion.
    unambiguous = page.locator("html").filter(has_not=page.locator(QA_CURRENT_DETAILS_OWNER).nth(1))
    panel = unambiguous.locator(QA_CURRENT_DETAILS_OWNER)
    expect(panel).to_have_count(1, timeout=timeout)
    return panel.locator(QA_CURRENT_DETAILS_ELEMENT)


def report_fingerprint(details, kind):
    return details.get_by_text(re.compile(r"^QA " + kind + r" report SHA256: [0-9a-f]{64}$"))


# Return presence/counts and booleans only. Neither page text nor any receipt
# value leaves the browser through this observation, including on failure.
QA_SWITCH_RECEIPT_STATE = """({owner, currentOwner, currentElement, expected, snapshot}) => {
    const state = document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state');
    const owners = [...document.querySelectorAll(owner)];
    const current = owners.filter(node => node.matches(currentOwner));
    const open = current.filter(node => node.querySelector('details')?.open);
    const receipts = Object.fromEntries(['working', 'durable'].map(kind => {
        const prefix = `QA ${kind} report SHA256: `;
        const captions = owners.flatMap(node => [...node.querySelectorAll('p')])
            .filter(node => node.textContent.trim().startsWith(prefix));
        const live = captions.filter(node => current.includes(node.closest(owner)) &&
            node.closest('[data-testid="stElementContainer"]')?.matches(currentElement));
        const matching = live.filter(node => node.textContent.trim() === prefix + expected);
        const visible = matching.filter(node => node.closest('details')?.open &&
            node.getBoundingClientRect().width > 0 && node.getBoundingClientRect().height > 0 &&
            getComputedStyle(node).visibility === 'visible');
        return [kind, {total: captions.length, stale: captions.filter(node =>
            node.closest('[data-stale="true"]')).length, current: live.length,
            exact: matching.length, exact_visible: visible.length}];
    }));
    const ready = state === 'notRunning' && current.length === 1 && open.length === 1 &&
        Object.values(receipts).every(item => item.current === 1 && item.exact_visible === 1);
    if (!snapshot) return ready;
    return {script: ['running', 'notRunning', 'rerunRequested'].includes(state) ? state : 'unknown',
        total_owners: owners.length, current_owners: current.length, open_current_owners: open.length,
        receipts, ready};
}"""


def assert_unchanged_receipts_after_switch(page, working, durable, before, *, timeout=25000):
    """Wait once for a fresh, unambiguous QA receipt pair after file navigation."""
    if not re.fullmatch(r"[0-9a-f]{64}", before):
        raise ValueError("The pre-switch synthetic fingerprint is invalid.")
    args = {"owner": QA_DETAILS_OWNER, "currentOwner": QA_CURRENT_DETAILS_OWNER,
            "currentElement": QA_CURRENT_DETAILS_ELEMENT, "expected": before, "snapshot": False}
    phase = "wait_for_fresh_pair"
    try:
        # File selection can hide the old form or show script-idle before
        # both QA captions return as current. Observe; don't click or rerun.
        page.wait_for_function(QA_SWITCH_RECEIPT_STATE, arg=args, timeout=timeout)
        phase = "assert_fresh_pair"
        expect(working).to_have_text("QA working report SHA256: " + before)
        expect(working).to_be_visible()
        expect(durable).to_have_text("QA durable report SHA256: " + before)
        expect(durable).to_be_visible()
    except (AssertionError, BrowserTimeout):
        try:
            state = page.evaluate(QA_SWITCH_RECEIPT_STATE, {**args, "snapshot": True})
        except Exception:
            state = {"unavailable": True}
        EVIDENCE["receipt_switch_failure"] = {"phase": phase, **state}
        print("QA receipt switch first failure: " + json.dumps(EVIDENCE["receipt_switch_failure"]), flush=True)
        # The assertions may include caption values in their default error.
        raise AssertionError(f"Unchanged current QA receipt pair failed at {phase} after file selection.") from None


def await_reset_admissible(page, from_state: dict, *, timeout: int = 40000) -> None:
    """Wait before the one native reset; do not mistake script-idle for job-idle."""
    deadline = time.monotonic() + timeout / 1000

    def remaining():
        budget = int((deadline - time.monotonic()) * 1000)
        if budget <= 0:
            raise BrowserTimeout("Synthetic reset readiness did not become idle in time.")
        return budget

    address, expected_origin = urlparse(page.url), urlparse(URL)
    query = parse_qs(address.query)
    if ((address.scheme, address.netloc) != (expected_origin.scheme, expected_origin.netloc)
            or query.get("workflow") != ["monthly"] or query.get("monthly_qa") != ["isolated"]):
        raise AssertionError("Reset readiness left the isolated synthetic route.")
    from scripts.qa_public_build import running_code_marker
    expect(running_code_marker(page, timeout=remaining())).to_have_text(
        "Running code: " + EXPECTED, timeout=remaining())
    state = await_fixture_state(page, from_state["mode"], timeout=remaining())
    if state["generation"] != from_state["generation"]:
        raise AssertionError("Reset readiness belongs to another fixture generation.")
    # Full-script idle is only a prerequisite; it is NOT worker readiness.
    # Require a fresh server observation after it, covering previews admitted
    # below the QA controls during this full render.
    page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning'""",
                           timeout=remaining())
    # Count ALL receipts, including stale copies awaiting retirement. A stale
    # ready copy must not outvote a current busy copy or authorize any click.
    receipt_predicate = """({generation, prior}) => {
        const receipts = [...document.querySelectorAll('[data-monthly-qa-reset-readiness]')];
        if (receipts.length !== 1) return false;
        const node = receipts[0];
        if (node.closest('[data-stale="true"]') ||
            node.dataset.generation !== generation ||
            !/^[0-9a-f]{12}$/.test(node.dataset.observation || '')) return false;
        if (!['ready', 'busy', 'unavailable'].includes(node.dataset.monthlyQaResetReadiness) ||
            node.dataset.observation.length !== 12 ||
            (prior !== null && node.dataset.observation === prior)) return false;
        return {observation: node.dataset.observation, status: node.dataset.monthlyQaResetReadiness};
    }"""
    receipt = page.wait_for_function(
        receipt_predicate, arg={"generation": from_state["generation"], "prior": None},
        timeout=remaining()).json_value()
    while True:
        # No unsolicited timer: each read-only server probe follows a real
        # native button click after full-script idle in this same context.
        page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning'""",
                               timeout=remaining())
        probe = current_qa_detail_elements(page, timeout=remaining()).get_by_role(
            "button", name="Check reset readiness", exact=True)
        expect(probe).to_have_count(1, timeout=remaining())
        probe.click(timeout=remaining())
        receipt = page.wait_for_function(
            receipt_predicate, arg={"generation": from_state["generation"], "prior": receipt["observation"]},
            timeout=remaining()).json_value()
        if receipt["status"] == "ready":
            # Metadata may arrive before its fragment finishes. Never start a
            # full-app Reset until that run is idle and this exact observation
            # is still the sole current receipt.
            page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'notRunning'""",
                                   timeout=remaining())
            confirmed = page.wait_for_function(
                receipt_predicate, arg={"generation": from_state["generation"], "prior": None},
                timeout=remaining()).json_value()
            if confirmed == receipt:
                break
            # A full render superseded the observation. Obtain another native
            # probe rather than accepting possibly early readiness from it.
            receipt = confirmed
            if receipt["status"] == "ready":
                continue
        if receipt["status"] != "busy":
            raise AssertionError("Synthetic reset readiness is unavailable for this generation.")
        page.wait_for_timeout(min(250, remaining()))
    # Recheck ownership after waiting. The server repeats its active-worker
    # guard on the click, so a job starting after this receipt still fails safe.
    state = await_fixture_state(page, from_state["mode"], timeout=remaining())
    if state["generation"] != from_state["generation"]:
        raise AssertionError("The fixture changed while waiting for reset readiness.")


def await_reset_transition(page, from_state: dict, *, timeout: int = 40000) -> dict:
    """Fail promptly on an explicit refusal; keep the original ack deadline."""
    started = time.monotonic()
    pattern = (r"^QA fixture state: empty · generation (?!" +
               re.escape(from_state["generation"]) + r"\b)[0-9a-f]{12} · revision 0$")
    outcome = page.wait_for_function(r"""pattern => {
        const alerts = [...document.querySelectorAll('[data-testid="stAlert"]')];
        if (alerts.some(node => /Test reset rejected:|Isolated reset could not be confirmed\./.test(node.textContent || '')))
            return 'rejected';
        const expected = new RegExp(pattern);
        return [...document.querySelectorAll('p')].some(node => expected.test(node.textContent || '')) ? 'empty' : false;
    }""", arg=pattern, timeout=timeout).json_value()
    if outcome == "rejected":
        raise AssertionError("The guarded synthetic reset was explicitly refused; no retry was attempted.")
    remaining = max(1, timeout - int((time.monotonic() - started) * 1000))
    return await_fixture_state(page, "empty", previous_generation=from_state["generation"],
                               timeout=remaining)


def reset_fixture(page, from_state: dict, stage: str) -> dict:
    try:
        await_reset_admissible(page, from_state)
    except (AssertionError, BrowserTimeout) as exc:
        state_diagnostics(page, "reset-readiness-" + stage, exc)
        raise
    event("reset_requested", stage_id=stage, generation=from_state["generation"])
    page.get_by_role("button", name="Reset this test only", exact=True).click()
    # The Replay button existed before reset. Its visibility provided ZERO
    # evidence that reset was acknowledged, causing an apparent lost click.
    try:
        state = await_reset_transition(page, from_state, timeout=40000)
    except (AssertionError, BrowserTimeout) as exc:
        state_diagnostics(page, "reset-" + stage, exc)
        raise
    ack = page.get_by_text(re.compile(
        r"^QA reset acknowledged: empty fixture · generation " + state["generation"] +
        r" · action [0-9a-f]{12}"
    )).first
    try:
        ack.wait_for(timeout=15000)
        receipt = ack.text_content() or ""
        match = re.search(r"action ([0-9a-f]{12})", receipt)
        if not match:
            raise AssertionError("Reset acknowledgment lacks a new action identifier.")
        page.get_by_text("Choose known-value prefill or source replay", exact=False).wait_for(timeout=15000)
        if page.get_by_text(re.compile(r"^Current fixture:")).count():
            raise AssertionError("An old fixture remained mounted after acknowledged reset.")
        if page.get_by_role("button", name="Download isolated QA DOCX", exact=True).count():
            raise AssertionError("An old export remained available after reset.")
    except (AssertionError, BrowserTimeout) as exc:
        state_diagnostics(page, "reset-" + stage, exc)
        raise
    event("reset_acknowledged", stage_id=stage, action=match[1],
          generation=state["generation"], revision=state["revision"])
    return state


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def download(page, label, filename):
    with page.expect_download(timeout=60000) as task:
        page.get_by_role("button", name=label, exact=True).click()
    saved = ROOT / filename
    task.value.save_as(str(saved))
    raw = saved.read_bytes()
    EVIDENCE["artifacts"][filename] = {"bytes": len(raw), "sha256": sha(raw)}
    return raw


def open_until_matching(page):
    # Render cold starts and GitHub auto-deploy can lag a successful main CI.
    deadline = time.monotonic() + 10 * 60
    last = "not checked"
    address = URL + "/?workflow=monthly&monthly_qa=isolated"
    while time.monotonic() < deadline:
        try:
            page.goto(address, wait_until="domcontentloaded", timeout=65000)
            from scripts.qa_public_build import running_code_marker
            label = running_code_marker(page).text_content() or ""
            last = label.strip()
            if last == "Running code: " + EXPECTED:
                return last
        except Exception as exc:
            last = type(exc).__name__ + ": " + str(exc)[:160]
        print("Waiting for tested commit to be served: " + last, flush=True)
        time.sleep(12)
    raise AssertionError("Served build not verified within deployment window: " + last)


def request_qa_generation(page, stage):
    """Require a new action receipt for the visible report, then its completion."""
    # QA captions live inside the collapsed "QA details" disclosure; the
    # generation receipt wait below needs it open, including after a reload.
    open_qa_details(page)
    state_text = page.get_by_text(re.compile(r"^QA fixture state: ")).first.text_content() or ""
    state = STATE.fullmatch(state_text)
    if state is None:
        raise AssertionError("No committed QA report identity before generation.")
    fingerprint = (page.get_by_text(re.compile(r"^QA working report SHA256: [0-9a-f]{64}$"))
                   .last.text_content() or "").split(": ")[-1]
    prior = page.get_by_text(re.compile(r"^QA generation action ")).all_text_contents()
    prior_id = re.search(r"action ([0-9a-f]{12})", prior[-1])[1] if prior else ""
    event("generation_requested", stage_id=stage, generation=state[2], revision=int(state[3]),
          fingerprint=fingerprint[:12])
    page.get_by_role("button", name="Generate QA Word and PDF", exact=True).click()
    pattern = (r"^QA generation action (accepted|completed|rejected): action " +
               (r"(?!" + prior_id + r"\b)" if prior_id else "") +
               r"([0-9a-f]{12}) · generation " + state[2] + r" · revision " + state[3] +
               r" · fingerprint " + fingerprint[:12] + r" · received ")
    receipt = page.get_by_text(re.compile(pattern)).last
    try:
        receipt.wait_for(timeout=25000)
        accepted = re.match(pattern, receipt.text_content() or "")
        if accepted is None:
            raise AssertionError("QA generation receipt does not match the intended report.")
        action = accepted[2]
        event("generation_acknowledged", stage_id=stage, action=action, state=accepted[1])
        final_pattern = (r"^QA generation action (completed|rejected): action " + action +
                         r" · generation " + state[2] + r" · revision " + state[3] +
                         r" · fingerprint " + fingerprint[:12] + r" · received ")
        final = page.get_by_text(re.compile(final_pattern)).last
        final.wait_for(timeout=175000)
        completed = (final.text_content() or "").startswith("QA generation action completed:")
        checkpoint(stage + " generation completed for accepted revision", completed,
                   final.text_content() or "")
        event("generation_completed", stage_id=stage, action=action)
    except (BrowserTimeout, AssertionError) as exc:
        state_diagnostics(page, "generation-" + stage, exc)
        raise


def click_native_checkbox_label(scope, name):
    """Deliver one pointer gesture to the native visible label, not its clipped input."""
    checkbox = scope.get_by_role("checkbox", name=name, exact=True)
    expect(checkbox).to_have_count(1)
    expect(checkbox).not_to_be_checked()
    label = checkbox.locator("xpath=ancestor::label")
    expect(label).to_have_count(1)
    expect(label.get_by_role("checkbox")).to_have_count(1)
    expect(label).to_be_visible()
    label.click()


def wait_for_durable_change(page, previous):
    """Wait for a new working fingerprint and that exact durable revision."""
    if not re.fullmatch(r"[0-9a-f]{64}", previous):
        raise ValueError("The previous synthetic report fingerprint is invalid.")
    receipts = current_qa_detail_elements(page)
    working = report_fingerprint(receipts, "working")
    expect(working).to_have_text(re.compile(
        r"^QA working report SHA256: (?!" + previous + r"$)[0-9a-f]{64}$"), timeout=25000)
    expect(working).to_be_visible()
    current = (working.text_content() or "").split(": ")[-1]
    if not re.fullmatch(r"[0-9a-f]{64}", current) or current == previous:
        raise AssertionError("The working report did not advance to a valid new fingerprint.")
    durable = report_fingerprint(receipts, "durable")
    expect(durable).to_have_text("QA durable report SHA256: " + current, timeout=25000)
    expect(durable).to_be_visible()
    return current


def correct_replay_source_scope(page):
    """An explicit synthetic reviewer choice, never an extraction assertion."""
    review = page.locator('#report-review:not([data-stale="true"] *)')
    def open_review_alert():
        await_editor_idle(page)
        if not review.is_visible():
            open_review = page.locator('.st-key-monthly_workflow_actions').get_by_role(
                "button", name="Review and download", exact=True)
            if open_review.is_visible():
                open_review.click()
        expect(review).to_be_visible(timeout=25000)
        warning = page.locator('[data-testid="stAlert"]').filter(has_text=
            "Establish the site scope of synthetic-activity.txt before including its content.")
        expect(warning).to_have_count(1, timeout=25000)
        expect(page.get_by_role("button", name="Create Word and PDF", exact=True)).to_be_disabled()
        return warning

    def correction_controls(warning):
        correction = page.locator('[class*="st-key-monthly_source_warning_"]').filter(has=warning)
        source_id = correction.locator('.enfra-source-warning').get_attribute('data-source-id')
        correction.get_by_role("button", name="Correct site", exact=True).click()
        assert source_id and re.fullmatch(r"[0-9a-f]{64}", source_id)
        owner = page.locator('[class*="_managed_source_' + source_id + '"]')
        details = owner.locator('[data-testid="stForm"]').filter(has=
            page.locator('[data-testid="stMultiSelect"]').filter(has_text="Source sites"))
        expect(details).to_be_visible(timeout=25000)
        page.wait_for_function("() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'")
        expect(details).to_have_count(1)
        sites = details.locator('[data-testid="stMultiSelect"]').filter(has_text="Source sites")
        combo = sites.get_by_role("combobox")
        expect(combo).to_be_focused()
        return correction, details, sites, combo

    warning = open_review_alert()
    receipts = current_qa_detail_elements(page)
    working = report_fingerprint(receipts, "working")
    durable = report_fingerprint(receipts, "durable")
    expect(working).to_have_count(1, timeout=25000)
    before = (working.text_content() or "").split(": ")[-1]
    checkpoint("replay unknown source blocks generation", bool(re.fullmatch(r"[0-9a-f]{64}", before)))
    # The source text intentionally has no printed site. For this synthetic
    # journey the reviewer chooses Demo North explicitly; the original TXT
    # stays unchanged and the later 18/18 check still verifies its byte digest.
    correction, details, sites, combo = correction_controls(warning)
    # A source correction must preserve its native unsent date across the
    # exact Sources -> Review -> same Sources route, without approving it.
    date = details.get_by_test_id("stDateInput").locator("input")
    expect(date).to_have_value("")
    date.click()
    date.press_sequentially("2026/09/23")
    date.press("Tab")
    # The native mask may redraw typed separators after a widget rerender.
    typed_date = re.compile(r"^2026\D09\D23$")
    expect(date).to_have_value(typed_date)
    expect(working).to_have_text("QA working report SHA256: " + before)
    expect(durable).to_have_text("QA durable report SHA256: " + before)
    page.get_by_role("link", name="Return to review", exact=True).filter(visible=True).press("Enter")
    expect(review).to_be_visible(timeout=25000)
    warning_target = correction.get_by_role("button", name="Correct site", exact=True)
    expect(warning_target).to_be_visible()
    warning_target.click()
    expect(combo).to_be_focused(timeout=25000)
    expect(date).to_have_value(typed_date)
    expect(working).to_have_text("QA working report SHA256: " + before)
    expect(durable).to_have_text("QA durable report SHA256: " + before)
    checkpoint("unsent source date survives returning to Review", True)
    # The unsent date belongs only to this browser's form buffer. Reload
    # the same isolated fixture before the independent site-only submission;
    # do not submit the test date or assume the native mask supports clearing.
    page.reload(wait_until="domcontentloaded")
    open_qa_details(page)  # A full reload collapses the synthetic-only receipt panel.
    expect(working).to_have_text("QA working report SHA256: " + before, timeout=30000)
    expect(durable).to_have_text("QA durable report SHA256: " + before, timeout=30000)
    warning = open_review_alert()
    correction, details, sites, combo = correction_controls(warning)
    expect(details.get_by_test_id("stDateInput").locator("input")).to_have_value("")
    combo.fill("Demo North")
    expect(combo).to_have_value("Demo North")
    page.get_by_role("option", name="Demo North", exact=True).click()
    # Finish the native multiselect with one ordinary Tab. BaseWeb keeps its
    # option portal open after selection and makes the surrounding workspace
    # aria-hidden until the picker closes; a role lookup there is premature.
    page.keyboard.press("Tab")
    expect(page.get_by_role("listbox")).to_have_count(0)
    pending_input = combo.element_handle()
    # A native file-selection click does not deliver a buffered form. Keep
    # the exact input node and the unsubmitted site choice through both moves.
    files = page.locator('[data-testid="stSelectbox"]').filter(has_text="File to review").get_by_role("combobox")
    files.click()
    choices = page.get_by_role("option")
    expect(choices.first).to_be_visible()
    names = choices.all_text_contents()
    other = next(name for name in names if name.strip() != "synthetic-activity.txt")
    page.get_by_role("option", name=other, exact=True).click()
    expect(details).to_be_hidden(timeout=25000)
    assert_unchanged_receipts_after_switch(page, working, durable, before)
    files.click()
    page.get_by_role("option", name="synthetic-activity.txt", exact=True).click()
    expect(details).to_be_visible(timeout=25000)
    page.wait_for_function("() => document.querySelector('[data-testid=stApp]')?.getAttribute('data-test-script-state') === 'notRunning'")
    expect(sites.get_by_text("Demo North", exact=True)).to_be_visible()
    checkpoint("source form buffer survives file selection",
               combo.evaluate("(el, original) => el === original && el.isConnected", pending_input))
    expect(working).to_have_text("QA working report SHA256: " + before)
    expect(working).to_be_visible()
    details.get_by_role("button", name="Use these source details", exact=True).click()
    expect(warning).to_have_count(0, timeout=25000)
    expect(working).to_have_text(re.compile(r"^QA working report SHA256: (?!" + before + r"$)[0-9a-f]{64}$"),
                                 timeout=25000)
    expect(working).to_be_visible()
    after = (working.text_content() or "").split(": ")[-1]
    expect(durable).to_have_text("QA durable report SHA256: " + after, timeout=25000)
    expect(durable).to_be_visible()
    event("source_scope_correction_committed", source="synthetic-activity.txt",
          selected_site="Demo North", before=before[:12], after=after[:12])
    checkpoint("replay targeted source correction persisted", after != before)
    back = page.get_by_role("link", name="Return to review", exact=True).filter(visible=True)
    await_editor_idle(page)
    expect(back).to_have_count(1, timeout=25000)
    back.click()
    expect(review).to_have_count(1, timeout=25000)
    expect(review).to_be_focused()
    # The existing issue retains its old provenance until the reviewer picks
    # the current source. A site correction must not silently waive that gate.
    issues = open_report_editor(page, "Equipment Performance Issues",
                                page.locator(".st-key-epc_pair_monthly_issues"))
    stale_warning = page.get_by_text("A supporting source changed or is missing.", exact=True)
    stale = issues.get_by_text("A supporting source changed or is missing.", exact=True)
    expect(stale).to_have_count(1)
    # Locate the relevant native disclosure by its exact warning content.
    # A collapsed details body is absent from the accessibility tree, so its
    # checkbox cannot identify the disclosure until the user has opened it.
    evidence = issues.locator('[data-testid="stExpander"]').filter(has=stale_warning)
    summary = evidence.locator(":scope > details > summary")
    if not summary.evaluate("el => el.parentElement.open"):
        summary.click()
    # Keep a stable section boundary after the missing-link warning disappears.
    source_pages = issues.locator('.st-key-epc_edit_monthly_issues [data-testid="stMultiSelect"]'
                                  ':not([data-stale="true"] *)').filter(has_text="Supporting source pages")
    expect(source_pages).to_have_count(1)
    source_pages.get_by_role("combobox").fill("synthetic-activity.txt")
    page.get_by_role("option", name="synthetic-activity.txt · page 1", exact=True).click()
    # Observe this one selection before Tab; never reselect to conceal a lost gesture.
    selected_page = source_pages.locator('[title="synthetic-activity.txt · page 1"]'
                                        ':not([data-stale="true"] *)')
    expect(selected_page).to_have_count(1, timeout=25000)
    expect(selected_page).to_be_visible()
    page.keyboard.press("Tab")
    expect(page.get_by_role("listbox")).to_have_count(0)
    expect(selected_page).to_have_count(1, timeout=25000)
    expect(selected_page).to_be_visible()
    # Selection and stale-link removal are two separate edits. Wait for the
    # first edit to reach durable storage before using it as the baseline for
    # the second. Otherwise a delayed caption can make the later assertion
    # wait for an already superseded intermediate fingerprint.
    selected_fingerprint = wait_for_durable_change(page, after)
    # Streamlit's React-Aria input is intentionally clipped to 1 x 1 px. The
    # native label is the human pointer target; do not force-click that input.
    click_native_checkbox_label(evidence, "Remove unavailable source links")
    expect(stale).to_have_count(0, timeout=25000)
    expect(selected_page).to_have_count(1, timeout=25000)
    expect(selected_page).to_be_visible()
    fingerprint = wait_for_durable_change(page, selected_fingerprint)
    checkpoint("replay current issue evidence persisted", True, fingerprint[:12])


def complete_report(page, mode):
    checkpoint("fixture " + mode + " loaded", page.get_by_text(
        "Current fixture: " + mode, exact=False).first.is_visible())
    if "replay" in mode:
        correct_replay_source_scope(page)
    event("comparison_requested", mode=mode)
    page.get_by_role("button", name="Compare fixture facts", exact=True).click()
    expected = "source replay" if "replay" in mode else "known-value prefill"
    receipt = page.get_by_text(re.compile(
        r"^QA comparison completed: " + expected + r" · 18/18 · action [0-9a-f]{12} · at "
    )).first
    try:
        receipt.wait_for(timeout=25000)
    except BrowserTimeout as exc:
        state_diagnostics(page, "comparison-" + mode.replace(" ", "-"), exc)
        raise
    comparison_receipt = receipt.text_content() or ""
    action = re.search(r"action ([0-9a-f]{12})", comparison_receipt)
    checkpoint("fixture " + mode + " accepted comparison",
               bool(action), comparison_receipt[:180])
    event("comparison_completed", mode=mode, action=action[1])
    result = page.get_by_text(re.compile(r"\d+/\d+ independent")).first.text_content() or ""
    match = re.search(r"(\d+)/(\d+)", result)
    failed = page.get_by_text(re.compile(r"^CHECK\s*[—-]")).all_text_contents()
    failure_detail = "; ".join(value.strip() for value in failed)
    screenshot(page, mode.replace(" ", "-") + "-comparison")
    checkpoint("fixture " + mode + " content/provenance",
               bool(match and match[1] == match[2] == "18" and not failed),
               result + ("; unmet checks: " + failure_detail if failed else ""))
    request_qa_generation(page, mode.replace(" ", "-"))
    docx_button = page.get_by_role("button", name="Download isolated QA DOCX", exact=True)
    try:
        docx_button.wait_for(timeout=175000)
    except BrowserTimeout:
        # Distinguish an unaccepted click, a queued request and a failed
        # export. The old timeout only said the button was not visible; the
        # screenshot and status evidence are synthetic-only and bounded.
        statuses = page.get_by_text(re.compile(
            r"QA generation action|QA export was blocked|Generating isolated"
        )).all_text_contents()
        alerts = page.locator('[data-testid="stAlert"]').all_text_contents()
        page.get_by_role("button", name="Generate QA Word and PDF", exact=True).scroll_into_view_if_needed()
        screenshot(page, "qa-generation-not-ready")
        checkpoint(mode + " QA Word download becomes ready after accepted click", False,
                   "status=" + repr(statuses[-3:])[:165] +
                   "; alerts=" + repr(alerts[-3:])[:165])
    checkpoint(mode + " QA Word download becomes ready after accepted click", True)
    page.get_by_role("button", name="Download isolated QA PDF", exact=True).wait_for(timeout=10000)
    tag = "source-replay" if "replay" in mode else "known-prefill"
    word_raw = download(page, "Download isolated QA DOCX", tag + ".docx")
    pdf_raw = download(page, "Download isolated QA PDF", tag + ".pdf")
    checkpoint(tag + " Word package", word_raw.startswith(b"PK"))
    checkpoint(tag + " PDF signature", pdf_raw.startswith(b"%PDF-"))
    with ZipFile(ROOT / (tag + ".docx")) as zip_file:
        xml = "\n".join(zip_file.read(n).decode("utf-8", "ignore") for n in zip_file.namelist()
                        if n.endswith((".xml", ".rels", ".vml"))).casefold()
        checkpoint(tag + " no foreign client in native Word text",
                   all(s not in xml for s in ("rochester regional health", "unity hospital", "unity specialty hospital")))
        checkpoint(tag + " no proposal pricing in package text",
                   not any(s.casefold() in xml for s in ("$12,345.67", "$987.65", "$13,333.32", "$456.78", "$222.22")))
    with pymupdf.open(stream=pdf_raw, filetype="pdf") as doc:
        text = "\n".join(p.get_text() for p in doc)
        EVIDENCE["artifacts"][tag + ".pdf"]["pages"] = len(doc)
        checkpoint(tag + " multi-section PDF", len(doc) >= 10, str(len(doc)))
        checkpoint(tag + " CSV counts", "3 total, 2 completed, 1 open" in text and "66.7%" in text)
        checkpoint(tag + " proposal ID and Status", "Q-TEST-731" in text and "Pending" in text)
        checkpoint(tag + " no tested prices", not any(s in text for s in
                  ("$12,345.67", "$987.65", "$13,333.32", "$456.78", "$222.22")))
        checkpoint(tag + " no foreign client identity", not any(s in text.casefold() for s in
                  ("rochester regional health", "unity hospital", "unity specialty hospital")))
    return tag


def await_editor_idle(page):
    page.wait_for_function("""() => document.querySelector('[data-testid="stApp"]')
        ?.getAttribute('data-test-script-state') === 'notRunning'""", timeout=45000)


def open_report_editor(page, title, editor):
    """Mount the target through the native pager, or confirm the scrolling editor."""
    picker = page.locator('.st-key-monthly_page_navigation_top').get_by_role(
        "combobox", name="Report page", exact=True)
    expect(picker.or_(editor)).not_to_have_count(0, timeout=45000)
    await_editor_idle(page)
    if picker.count():
        label = re.compile(r"^\d+ of \d+ · " + re.escape(title) + r"$")
        if not label.fullmatch(picker.input_value()):
            picker.click()
            options = page.get_by_role("listbox")
            expect(options).to_be_visible(timeout=45000)
            option = options.get_by_role("option", name=label)
            # BaseWeb virtualizes the trailing options. Expose them in the
            # native list before one strict selection (never click twice).
            if option.count() == 0:
                options.evaluate("list => { list.scrollTop = 0; }")
                try:
                    expect(option).to_have_count(1, timeout=1000)
                except AssertionError:
                    options.evaluate("list => { list.scrollTop = list.scrollHeight; }")
            option.click(timeout=45000)
        expect(picker).to_have_value(label, timeout=45000)
    expect(editor).to_be_visible(timeout=45000)
    await_editor_idle(page)
    return editor


def open_activity_editor(page):
    editor = page.locator('.st-key-epc_pair_monthly_activity').get_by_role(
        "textbox", name="Activity summary", exact=True)
    return open_report_editor(page, "Monthly Activity Summary", editor)


def verify_stale_second_tab_after_reset(ctx, primary, empty_state: dict) -> None:
    """Real same-cookie browser tabs may not revive a reset QA generation.

    This only uses invented QA fixtures. It is a separate browser-recovery
    proof in the second first-attempt run, not another expensive render pass.
    """
    event("two_tab_begin", generation=empty_state["generation"])
    loaded = load_fixture(primary, "prefill",
                          previous_generation=empty_state["generation"])
    other = ctx.new_page()
    other.set_default_timeout(35000)
    try:
        address = URL + "/?workflow=monthly&monthly_qa=isolated"
        other.goto(address, wait_until="domcontentloaded", timeout=60000)
        other.get_by_text("ISOLATED SYNTHETIC TESTING", exact=False).first.wait_for(timeout=30000)
        stale_state = await_fixture_state(other, "known-value prefill", timeout=45000)
        checkpoint("second tab opens same verified QA fixture generation",
                   stale_state["generation"] == loaded["generation"] and
                   stale_state["revision"] == loaded["revision"])
        second_editor = open_activity_editor(other)
        expect(second_editor).to_have_value(
            "Three September work orders: 3 total, 2 completed, 1 open (66.7%).",
            timeout=45000)
        # Tab A resets only the shared synthetic browser's generation, while
        # Tab B still holds a fully mounted older editor in its own session.
        reset_state = reset_fixture(primary, loaded, "other-tab-still-mounted")
        event("second_tab_stale_action_attempt", old=loaded["generation"],
              new=reset_state["generation"])
        # A stale widget interaction after reset must never be committed to the
        # new namespace. If the old control was already unmounted, that is an
        # acceptable fail-closed rebind, not a reason to click again.
        try:
            if second_editor.is_visible():
                second_editor.fill(
                    "INVENTED OLD-TAB EDIT AFTER ISOLATED RESET; MUST NOT SURVIVE.",
                    timeout=10000)
                second_editor.press("Tab", timeout=10000)
        except BrowserTimeout as exc:
            # A control detached by a correct generation swap can reject the
            # old tab interaction. A subsequent fresh read is the authority.
            event("second_tab_action_control_replaced", error=type(exc).__name__)
        other.reload(wait_until="domcontentloaded", timeout=60000)
        other.get_by_text("ISOLATED SYNTHETIC TESTING", exact=False).first.wait_for(timeout=30000)
        observed_other = await_fixture_state(
            other, "empty", previous_generation=loaded["generation"], timeout=35000)
        primary.reload(wait_until="domcontentloaded", timeout=60000)
        primary.get_by_text("ISOLATED SYNTHETIC TESTING", exact=False).first.wait_for(timeout=30000)
        observed_primary = await_fixture_state(
            primary, "empty", previous_generation=loaded["generation"], timeout=35000)
        no_exports = not other.get_by_role(
            "button", name="Download isolated QA DOCX", exact=True).count()
        no_editor = not other.get_by_role(
            "textbox", name="Activity summary", exact=True).count()
        checkpoint("stale second-tab edit cannot repopulate reset namespace",
                   observed_other["generation"] == observed_primary["generation"] ==
                   reset_state["generation"] and
                   observed_other["revision"] == observed_primary["revision"] == 0
                   and no_exports and no_editor)
        event("two_tab_reset_still_empty", generation=reset_state["generation"])
    except Exception:
        try:
            screenshot(other, "second-tab-reset-not-ready")
        except Exception:
            pass
        raise
    finally:
        other.close()


def main():
    checkpoint("expected full Git commit provided", bool(re.fullmatch(r"[0-9a-f]{40}", EXPECTED)))
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--disable-dev-shm-usage", "--no-sandbox"])
        ctx = browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 900})
        ctx.add_cookies([{"name": "epc_device_id", "value": secrets.token_hex(16),
                         "url": URL, "secure": True, "sameSite": "Lax"}])
        page = ctx.new_page()
        page.set_default_timeout(35000)
        try:
            EVIDENCE["served_build"] = open_until_matching(page)
            checkpoint("public served exact tested commit", EVIDENCE["served_build"] == "Running code: " + EXPECTED)
            page.get_by_text("ISOLATED SYNTHETIC TESTING", exact=False).first.wait_for(timeout=30000)
            checkpoint("synthetic isolated interface visible", True)
            screenshot(page, "qa-entry")
            start_state = await_fixture_state(page, "empty")
            prefill_state = load_fixture(page, "prefill",
                                         previous_generation=start_state["generation"])
            complete_report(page, "known-value prefill")
            # A mounted Streamlit textbox can briefly report an empty value
            # while initial draft hydration is still applying the committed
            # fixture. The failed fd759 run built its edit from this transient
            # blank, expected SHA c0803d..., and left the server journal at the
            # original 212afb... hash. Never overwrite an unhydrated input or
            # mistake a locally visible textarea value for a durable edit.
            expected_seed = "Three September work orders: 3 total, 2 completed, 1 open (66.7%)."
            try:
                # The committed snapshot and earlier 18/18 comparison prove
                # the initial fixture. An active-work journal is not required
                # until the operator actually changes that saved snapshot.
                editor = open_activity_editor(page)
                expect(editor).to_have_value(expected_seed, timeout=60000)
            except (AssertionError, BrowserTimeout) as exc:
                state_diagnostics(page, "activity-seed-not-ready", exc)
                checkpoint("initial Activity editor hydrated", False,
                           "Expected the populated known-value editor before composing a new edit.")
            checkpoint("initial Activity editor hydrated", True)
            event("activity_seed_ready", sha256=sha(expected_seed.encode("utf-8"))[:12])
            original = editor.input_value()
            edited = original + "\nSynthetic owner edit retained through a browser refresh."
            editor.fill(edited)
            editor.press("Tab")
            # A blind 1.5-second sleep raced a real Streamlit rerun and its
            # durable journal write. Require a server-computed digest of the
            # EXACT synthetic edit before reloading. This does not weaken the
            # refresh check: it distinguishes a failed write from failed restore.
            expected_digest = sha(edited.encode("utf-8"))
            receipt = "QA durable Activity SHA256: " + expected_digest
            try:
                page.get_by_text(receipt, exact=True).wait_for(timeout=90000)
            except BrowserTimeout:
                latest = page.get_by_text(re.compile(r"QA durable Activity SHA256:")).all_text_contents()
                warnings = page.locator('[data-testid="stAlert"]').all_text_contents()
                editor.scroll_into_view_if_needed()
                screenshot(page, "activity-not-durably-saved")
                checkpoint("exact Activity edit reached durable server journal", False,
                           "expected " + expected_digest[:12] + "; observed " +
                           repr(latest[-2:])[:150] + "; notices " + repr(warnings[-3:])[:150])
            checkpoint("exact Activity edit reached durable server journal", True)
            page.reload(wait_until="domcontentloaded", timeout=60000)
            page.get_by_text("ISOLATED SYNTHETIC TESTING", exact=False).first.wait_for(timeout=30000)
            page.get_by_text("Current fixture: known-value prefill", exact=False).first.wait_for(timeout=35000)
            # The Streamlit QA caption and editor can mount before hydration
            # fills the textarea from the recovered draft. On e765 the failure
            # screenshot plainly showed the exact edited text restored AFTER
            # input_value() was sampled as empty. Await the exact value and a
            # freshly computed server-journal acknowledgment after reload.
            restored = False
            observed = ""
            editor = open_activity_editor(page)
            try:
                expect(editor).to_have_value(edited, timeout=60000)
                # A reload collapses the "QA details" disclosure; reopen it
                # before waiting for the durable receipt inside it.
                open_qa_details(page)
                page.get_by_text(receipt, exact=True).wait_for(timeout=60000)
                observed = editor.input_value()
                restored = observed == edited
            except (AssertionError, BrowserTimeout):
                observed = editor.input_value()
            if not restored:
                editor.scroll_into_view_if_needed()
                screenshot(page, "activity-lost-after-refresh")
            checkpoint("Activity editing survives refresh", restored,
                       "expected " + expected_digest[:12] + "; observed " +
                       sha(observed.encode("utf-8"))[:12] + "; saved receipts " +
                       repr(page.get_by_text(re.compile(r"QA durable Activity SHA256:")).all_text_contents())[:160])
            # Clearing is an intentional edit, not an uninitialized widget.
            # Require durable acknowledgment and a fresh-session empty editor
            # before re-entry, then verify the new wording in actual outputs.
            for step, wording in (("clear", ""), ("reentry", "Synthetic re-entered Activity after deliberate clear.")):
                editor.fill(wording)
                editor.press("Tab")
                digest = sha(wording.encode("utf-8"))
                durable = "QA durable Activity SHA256: " + digest
                page.get_by_text(durable, exact=True).wait_for(timeout=90000)
                expect(editor).to_have_value(wording)
                page.reload(wait_until="domcontentloaded", timeout=60000)
                try:
                    editor = open_activity_editor(page)
                    expect(editor).to_have_value(wording, timeout=60000)
                    # A reload collapses the "QA details" disclosure; reopen it
                    # before waiting for the durable receipt inside it.
                    open_qa_details(page)
                    page.get_by_text(durable, exact=True).wait_for(timeout=60000)
                except (BrowserTimeout, AssertionError) as exc:
                    state_diagnostics(page, "activity-" + step, exc)
                    raise
                checkpoint("Activity " + step + " survives acknowledged refresh", True)
            request_qa_generation(page, "known-prefill-reentry")
            reentered_word = download(page, "Download isolated QA DOCX", "reentry.docx")
            reentered_pdf = download(page, "Download isolated QA PDF", "reentry.pdf")
            from io import BytesIO
            from xml.etree import ElementTree
            # The live runner intentionally installs only the browser and PDF
            # analyzer. Read real Word paragraphs with the standard library.
            with ZipFile(BytesIO(reentered_word)) as package:
                document = ElementTree.fromstring(package.read("word/document.xml"))
            word_ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            word_text = "\n".join("".join(p.itertext()) for p in document.findall(".//w:p", word_ns))
            with pymupdf.open(stream=reentered_pdf, filetype="pdf") as pdf:
                pdf_text = "\n".join(p.get_text() for p in pdf)
            for label, content in (("Word", word_text), ("PDF", pdf_text)):
                checkpoint("Re-entered Activity in " + label, wording in content and
                           "Synthetic owner edit retained through a browser refresh." not in content)
            empty_state = reset_fixture(page, prefill_state, "before-replay")
            replay_state = load_fixture(page, "replay",
                                        previous_generation=empty_state["generation"])
            complete_report(page, "original-source replay")
            final_state = reset_fixture(page, replay_state, "final")
            checkpoint("isolated reset returns empty QA fixture",
                       final_state["generation"] != replay_state["generation"] and
                       final_state["revision"] == 0)
            # One extra non-rendering two-tab reset proof, after the second
            # independent first-attempt full report flow has already passed.
            if RUN_LABEL == "second":
                verify_stale_second_tab_after_reset(ctx, page, final_state)
        finally:
            try:
                screenshot(page, "end-state")
            except Exception:
                pass
            browser.close()


if __name__ == "__main__":
    try:
        main()
        EVIDENCE["result"] = "isolated live tests passed"
    except Exception as exc:
        EVIDENCE["result"] = "failed or blocked"
        EVIDENCE["error"] = type(exc).__name__ + ": " + str(exc)[:800]
        raise
    finally:
        (ROOT / "summary.json").write_text(json.dumps(EVIDENCE, indent=2) + "\n")
