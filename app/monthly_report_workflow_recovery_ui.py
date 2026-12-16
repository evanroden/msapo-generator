"""Explicit recovery of reviewed procedures from earlier saved reports."""

import streamlit as st

from app.monthly_report_editor import _signature
from app.monthly_report_ui_text import literal
from app import monthly_report_workflow_recovery as recovery


def _queue(key, value):
    st.session_state[key] = value


def render_recovery(draft, block, revision, has_default, root):
    search_key = root + "_earlier_search"
    request_key = root + "_earlier_request"
    notice_key = root + "_earlier_notice"
    notice = st.session_state.pop(notice_key, "")
    if notice:
        st.success(notice)
    request = st.session_state.pop(request_key, None)
    if request:
        try:
            if (request["draft"] != draft.fingerprint or request["block"] != block.fingerprint
                    or request["contract"] != draft.profile.contract):
                raise ValueError("This report changed. Review the earlier procedure again.")
            recovery.save_candidate(draft.profile.contract, block.key, request["candidate"],
                                    actor=draft.prepared_by, expected_revision=request["revision"])
            st.session_state[notice_key] = (
                "Contract default saved from the earlier report. Use the default above to add it to this report.")
            st.rerun()
        except (ValueError, OSError) as exc:
            st.warning(literal(exc))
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
               "Only the pictures are saved as a contract default; notes stay in their report.")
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
    receipt = {"draft": draft.fingerprint, "block": block.fingerprint,
               "contract": draft.profile.contract, "candidate": selected, "revision": revision}
    identity = _signature((selected, draft.fingerprint, block.fingerprint, revision))
    st.button("Replace default with this procedure" if has_default else "Save this procedure as the default",
              key=root + "_adopt_earlier_" + identity, on_click=_queue, args=(request_key, receipt))
