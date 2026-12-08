"""Opt-in timing of a Streamlit run, for diagnosing slow reruns.

On when the page URL carries ?rerun_timing=1 (this session only) or the
server sets MSAPO_RERUN_TIMING=1. Numbers and section keys only, never report
content. Written to the server log and to one hidden page element
(#msapo-rerun-timing, data-timing=JSON) that a browser session can read.
"""
import json
import logging
import os
import pickle
from contextlib import contextmanager
from functools import wraps
from html import escape
from time import perf_counter

import streamlit as st

LOGGER = logging.getLogger("msapo.rerun_timing")
_RUN_KEY = "_msapo_rerun_timing_run"


def enabled():
    if os.environ.get("MSAPO_RERUN_TIMING", "").strip() == "1":
        return True
    try:
        return str(st.query_params.get("rerun_timing", "")).strip() == "1"
    except Exception:
        return False


def _record(label, ms):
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


def session_state_size(limit=5):
    """Approximate bytes per session key, sizes and key names only."""
    sizes = {}
    for key in list(st.session_state.keys()):
        if key == _RUN_KEY:
            continue
        try:
            sizes[str(key)[:60]] = len(pickle.dumps(st.session_state[key]))
        except Exception:
            sizes[str(key)[:60]] = -1
    top = sorted(sizes.items(), key=lambda item: item[1], reverse=True)[:limit]
    return {"total_bytes": sum(v for v in sizes.values() if v > 0), "keys": len(sizes),
            "largest": [{"key": k, "bytes": v} for k, v in top]}


@contextmanager
def timed_page_run(label="total_run"):
    """Whole-run timer: collects section times and emits the hidden element."""
    if not enabled():
        yield
        return
    st.session_state[_RUN_KEY] = {"sections": {}, "other": {}}
    start = perf_counter()
    try:
        yield
    finally:
        total = (perf_counter() - start) * 1000
        run = st.session_state.pop(_RUN_KEY, {"sections": {}, "other": {}})
        LOGGER.warning("rerun_timing %s %.1f ms", label, total)
        payload = {"total_run_ms": round(total, 1), "sections_ms": run["sections"],
                   "session_state": session_state_size()}
        st.markdown('<div id="msapo-rerun-timing" hidden data-timing="'
                    + escape(json.dumps(payload, sort_keys=True), quote=True) + '"></div>',
                    unsafe_allow_html=True)
