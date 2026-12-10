"""Opt-in signed-in controls for the existing Monthly recovery journal."""
import os

import streamlit as st


def render(scope: str, prefix: str, *, available: bool) -> bool:
    """Return True only after the user confirms clearing this working report.

    The ordinary render already journals the delivered draft. Clicking Save
    causes that same render; this component never claims a completed write.
    """
    if (not available or os.environ.get("EPC_AZURE_SSO_MEMORY", "").strip() != "1"
            or not scope or st.session_state.get("_azure_authenticated_scope") != scope):
        return False
    with st.container(key=prefix + "_corner_working_copy"):
        _, save, clear = st.columns([7, 1, 1], vertical_alignment="center")
        with save:
            st.button("Save", key=prefix + "_corner_save")
        active = bool(st.session_state.get(prefix + "_active_sequence", 0)
                      or st.session_state.get(prefix + "_pending_browser_save"))
        with clear:
            if active and st.button("Clear All", key=prefix + "_corner_clear"):
                st.session_state[prefix + "_corner_confirm"] = True
        if st.session_state.get(prefix + "_corner_confirm"):
            st.caption("Clear this account's unfinished work for this report and month. Shared report versions, original files and standing information are kept.")
            yes, no = st.columns(2)
            if yes.button("Confirm Clear All", key=prefix + "_corner_confirm_yes"):
                return True
            if no.button("Cancel", key=prefix + "_corner_confirm_no"):
                st.session_state.pop(prefix + "_corner_confirm", None)
                st.rerun()
    return False
