"""Shared display-only workspaces for the three first-party workflows.

The browser adapter changes presentation on existing keyed containers. It never
reads input values, sends geometry to Python, writes business state or remounts
editors. The selectors below deliberately target the locked Streamlit 1.61 DOM
only inside our owned container keys; browser geometry tests are the acceptance
check when that dependency changes.
"""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
from hashlib import sha256
from html import escape
from pathlib import Path
import re
from uuid import uuid4

import streamlit as st
from streamlit.runtime import Runtime

_ASSETS = Path(__file__).parent
_KEY = re.compile(r"^[a-z][a-z0-9_]{0,79}$")


def _key(value: str) -> str:
    if not isinstance(value, str) or not _KEY.fullmatch(value):
        raise ValueError("Workspace keys must be stable lowercase application identifiers")
    return value


@lru_cache(maxsize=2)
def _adapter(_runtime):
    # Register once, not once per section/fragment. No user data enters code.
    source = "\n".join((_ASSETS / name).read_text() for name in
                       ("workspace_geometry.js", "monthly_report_date_commit.js", "workspace_pending_text.js",
                        "monthly_report_source_navigation.js", "monthly_report_correction_navigation.js",
                        "workspace_navigation.js", "monthly_report_page_jump.js", "monthly_report_paged_guard.js",
                        "workspace_layout.js"))
    return st.components.v2.component("enfra_workspace_layout", js=source,
                                      css=(_ASSETS / "workspace_layout.css").read_text(),
                                      isolate_styles=False)


@contextmanager
def workspace(workflow: str, identity: str, *, navigation_key: str = "", landing: str = "",
              paged: bool = False):
    """Own the single ordered editor scroll root; yield its Streamlit container.

    ``identity`` is used only to isolate ephemeral view positions and is hashed
    before entering component data. Use the report/draft identity, not an input
    fingerprint: editing must not reset reading position.

    ``landing`` names the section a deliberate entry into this editor starts
    at. Pass it on that one render only; the browser moves there once.
    """
    workflow = _key(workflow)
    if navigation_key:
        _key(navigation_key)
    if landing:
        _key(landing)
    # Native HTML styles arrive with the editor, before either asynchronous
    # display module. A preview may mount while the layout adapter still waits;
    # its native slot and the section selector already need their final space.
    st.html('<style>' + (_ASSETS / 'workspace_initial.css').read_text() + '</style>')
    serial = None
    if workflow == "monthly" and paged:
        # A parked Streamlit root may survive a full run with data-stale=false.
        # Each prospective owner gets a monotonic render receipt; fragment
        # renders never enter this function or claim navigation ownership.
        serial = int(st.session_state.get("_epc_monthly_render_serial", 0)) + 1
        st.session_state["_epc_monthly_render_serial"] = serial
    with st.container(key="epc_workspace_" + workflow) as root:
        _adapter(Runtime.instance())(key="epc_display_" + workflow, data={
            "workflow": workflow,
            "identity": sha256(str(identity).encode()).hexdigest()[:24],
            "navigationKey": navigation_key,
            "pagedSerial": serial,
            # New only for a real top-level workspace render, never a preview
            # fragment. It lets display-only viewers distinguish a queued
            # native edit from the completed full-app rerun that accepted it.
            "fullRender": uuid4().hex,
            "landing": [uuid4().hex, landing] if landing else None,
        }, height=1, width="stretch")
        yield root


@contextmanager
def workspace_section(key: str, title: str = "", place=None):
    """Bound one editor/reference pair, including its heading and errors.

    ``place`` is this pair's container when the page created it earlier.
    """
    key = _key(key)
    with st.container(key="epc_pair_" + key) if place is None else place as section:
        st.markdown('<span class="epc-pair-marker" data-epc-pair="' + key +
                    '" data-epc-title="' + escape(title, quote=True) +
                    '" aria-hidden="true"></span>', unsafe_allow_html=True)
        yield section


def workspace_columns(key: str):
    """Return stable editor-left/reference-right containers in every layout."""
    key = _key(key)
    editor_column, reference_column = st.columns([1.12, 1], gap="large")
    with editor_column:
        editor = st.container(key="epc_edit_" + key)
    with reference_column:
        reference = st.container(key="epc_reference_" + key)
    return editor, reference
