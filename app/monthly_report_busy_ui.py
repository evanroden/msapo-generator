"""Recoverable admission feedback without accepting an unverified source."""
from functools import wraps
from time import monotonic

import streamlit as st

from app.monthly_report_render_jobs import RenderBusy


def show_busy_retry():
    from app.monthly_report_ui import preserve_report_draft_state
    preserve_report_draft_state(finalize=True)
    st.caption("Another report is being prepared. Your edits are still here. Retry shortly.")
    st.button("Retry", key="report_capacity_retry")


def recover_render_busy(function):
    @wraps(function)
    def recover(*args, **kwargs):
        try:
            from streamlit.runtime.scriptrunner import get_script_run_ctx
            from app.monthly_report_source_handoff import source_review_handoff
            context = get_script_run_ctx(suppress_warning=True)
            checkpoint = st.empty()
            with source_review_handoff(context.session_id if context else None, checkpoint.empty):
                # Includes saved-source reloads before section setup. This is
                # only a same-session handoff, never global admission/proof.
                return function(*args, **kwargs)
        except RenderBusy:
            show_busy_retry()
    return recover


AUTO_RETRY_AFTER_SECONDS = 3.0
AUTO_RETRY_LIMIT = 20


@st.fragment(run_every=1)
def auto_retry_when_free(retry_key, scope):
    """Retry a capacity-limited review on its own, a bounded number of times.

    The review keeps its choices; only the wait for a free work slot repeats.
    After the limit the manual Retry button remains.
    """
    state = st.session_state
    now = monotonic()
    scope_key = retry_key + "_wait_scope"
    if state.get(scope_key, scope) != scope:
        clear_auto_retry(retry_key)
    state[scope_key] = scope
    # The full-app retry may itself spend seconds waiting for admission. Start
    # the next idle interval when that attempt returns to this busy fragment,
    # not when the original wait began or when the retry was requested.
    if state.pop(retry_key + "_wait_pending", False):
        state[retry_key + "_wait_since"] = now
    started = state.setdefault(retry_key + "_wait_since", now)
    tries = state.get(retry_key + "_wait_tries", 0)
    if tries >= AUTO_RETRY_LIMIT:
        st.caption("Still waiting for capacity. Use Retry when you are ready.")
        return
    if now - started < AUTO_RETRY_AFTER_SECONDS * (tries + 1):
        st.caption("Waiting for capacity. This retries automatically.")
        return
    state[retry_key + "_wait_tries"] = tries + 1
    state[retry_key + "_wait_pending"] = True
    state[retry_key] = scope
    st.rerun()


def clear_auto_retry(retry_key):
    for suffix in ("_wait_since", "_wait_tries", "_wait_scope", "_wait_pending"):
        st.session_state.pop(retry_key + suffix, None)
