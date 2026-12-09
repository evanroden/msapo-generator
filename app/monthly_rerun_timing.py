"""Opt-in timing of a Streamlit run, for diagnosing slow reruns.

On when the page URL carries ?rerun_timing=1 (this session only) or the
server sets MSAPO_RERUN_TIMING=1. Numbers and section keys only, never report
content, widget keys or serialized session values. Run numbers count guided
render attempts, not all Streamlit fragment runs. Resource peaks belong in
isolated runner/cgroup receipts, not in a user's page. Written to the server
log and to one hidden page element
(#msapo-rerun-timing, data-timing=JSON) that a browser session can read.
"""
import json
import logging
import os
from contextlib import contextmanager
from functools import wraps
from html import escape
from time import perf_counter

import streamlit as st

LOGGER = logging.getLogger("msapo.rerun_timing")
_RUN_KEY = "_msapo_rerun_timing_run"
_SEQUENCE_KEY = "_msapo_rerun_timing_sequence"
# Custom section keys and widget keys may carry report-specific identifiers.
# Only these stable built-in labels may cross the diagnostic boundary.
_SECTIONS = frozenset({
    "cover", "organization", "activity", "scorecards", "mbcx", "maintenance",
    "subcontractors", "water", "issues", "capital", "proposals", "training",
    "rfi", "accounts_receivable", "ar",
})


def _safe_label(label):
    if label == "total_run":
        return label
    if label.startswith("section:"):
        return label if label[8:] in _SECTIONS else "section:other"
    return "other"


def enabled():
    if os.environ.get("MSAPO_RERUN_TIMING", "").strip() == "1":
        return True
    try:
        return str(st.query_params.get("rerun_timing", "")).strip() == "1"
    except Exception:
        return False


def _record(label, ms):
    label = _safe_label(label)
    LOGGER.warning("rerun_timing %s %.1f ms", label, ms)
    try:
        run = st.session_state.get(_RUN_KEY)
        if isinstance(run, dict):
            run["sections" if label.startswith("section:") else "other"][label] = round(
                run["sections" if label.startswith("section:") else "other"].get(label, 0) + ms, 1)
    except Exception:
        pass


@contextmanager
def timed(label):
    if not enabled():
        yield
        return
    start = perf_counter()
    try:
        yield
    finally:
        _record(label, (perf_counter() - start) * 1000)


def timed_run(label):
    """Time a whole function call under a fixed label."""
    def decorate(function):
        @wraps(function)
        def wrapper(*args, **kwargs):
            with timed(label):
                return function(*args, **kwargs)
        return wrapper
    return decorate


@contextmanager
def timed_page_run(label="total_run"):
    """Whole-run timer: collects section times and emits the hidden element."""
    if not enabled():
        yield
        return
    sequence = int(st.session_state.get(_SEQUENCE_KEY, 0)) + 1
    st.session_state[_SEQUENCE_KEY] = sequence
    st.session_state[_RUN_KEY] = {"sections": {}, "other": {}}
    start = perf_counter()
    completed = False
    try:
        yield
        completed = True
    finally:
        total = (perf_counter() - start) * 1000
        run = st.session_state.pop(_RUN_KEY, {"sections": {}, "other": {}})
        LOGGER.warning("rerun_timing %s %.1f ms", _safe_label(label), total)
        # A stop/rerun or exception is not a completed render receipt.
        # Do not emit a stale success or override the original control flow.
        if completed:
            payload = {"total_run_ms": round(total, 1), "sections_ms": run["sections"],
                       "other_ms": run["other"], "run_number": sequence}
            st.markdown('<div id="msapo-rerun-timing" hidden data-timing="'
                        + escape(json.dumps(payload, sort_keys=True), quote=True) + '"></div>',
                        unsafe_allow_html=True)
