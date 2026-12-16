"""Explicit recovery of reviewed procedures from earlier saved reports."""

import streamlit as st

from app.monthly_report_editor import _signature
from app.monthly_report_ui_text import literal
from app import monthly_report_workflow_recovery as recovery


def _queue(key, value):
    st.session_state[key] = value


def render_recovery(draft, block, revision, has_default, root, *, request_key, scope):
    search_key = root + "_earlier_search"
    if st.button("Find reviewed procedures in earlier reports", key=root + "_find_earlier"):
        try:
            with st.spinner("Checking earlier reports for reviewed procedures…"):
                st.session_state[search_key] = recovery.find_reviewed(draft.profile.contract, block.key)
        except (ValueError, OSError) as exc:
            st.session_state.pop(search_key, None)
            st.warning("Earlier reports could not be checked. " + literal(exc))
    result = st.session_state.get(search_key)
    if result is None:
        return
    st.caption("Search includes starting reports and earlier saved versions in this contract.")
    if result.skipped or result.truncated:
        st.warning("Some earlier reports could not be checked or the search limit was reached. "
                   "The results may be incomplete; existing reports are unchanged.")
    if not result.candidates:
        st.caption("No reviewed procedure pictures were found in the reports checked. "
                   "Open an earlier report and review its procedure pictures first.")
        return
    st.caption("Choose a saved report to inspect its reviewed procedure. "
               "The pictures can be used here and saved for this contract; notes stay in their report.")
    def label(item):
        kind = "starting report" if item.kind == "import" else f"saved version {item.revision}"
        return literal(item.profile_title) + " · " + item.period + " · " + kind
    selected = st.selectbox("Earlier report", result.candidates, index=None, format_func=label,
                            placeholder="Choose an earlier report", key=root + "_earlier_choice")
    if selected is None:
        return
    try:
        _, _, assets = recovery.load_candidate(draft.profile.contract, block.key, selected)
        for number, reference in enumerate(selected.references, 1):
            st.image(assets[reference], width="stretch", caption=f"Procedure page {number} of {len(selected.references)}")
    except (ValueError, OSError) as exc:
        st.warning("This earlier procedure cannot be displayed. " + literal(exc))
        return
    receipt = {"scope": scope, "key": block.key, "fingerprint": block.fingerprint,
               "draft": draft.fingerprint, "candidate": selected, "revision": revision,
               "action": "recover"}
    identity = _signature((selected, draft.fingerprint, block.fingerprint, revision))
    st.button("Use here and replace contract default" if has_default else "Use here and save as contract default",
              key=root + "_adopt_earlier_" + identity,
              help="Replace this report's procedure pictures and save them for this contract. "
                   "Notes, contacts and earlier reports stay unchanged.",
              on_click=_queue, args=(request_key, receipt))
