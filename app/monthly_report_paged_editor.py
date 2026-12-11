"""One report section per page in the Monthly editor (Evan, Dec 2026).

Only the current page's editors render, so each rerun does a fraction of the
work of the full scroll. A page change is requested by a native button, but
applied only after the current page's delivered edits have reached the draft
and the ordinary recovery save has run, so leaving a page saves it. The next
page's preview is prepared in the background while the current one is open.

Set ``EPC_MONTHLY_PAGED_EDITOR=0`` (tests and the older browser checks do) or
tick "Show every section on one page" for the previous single scroll.
"""
from __future__ import annotations

import os

import streamlit as st

COVER = "cover"
ENV = "EPC_MONTHLY_PAGED_EDITOR"


def _all_key(prefix):
    return prefix + "_show_all_sections"


def _page_key(prefix):
    return prefix + "_editor_page"


def _request_key(prefix):
    return prefix + "_editor_page_request"


def available() -> bool:
    setting = os.environ.get(ENV, "").strip()
    if setting in {"0", "1"}:
        return setting == "1"
    # GitHub's runners set GITHUB_ACTIONS for every step. The older browser
    # checks there drive the single-scroll editor, so paging stays off in CI
    # unless a check opts in with EPC_MONTHLY_PAGED_EDITOR=1.
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() != "true"


def enabled(prefix: str) -> bool:
    return available() and not st.session_state.get(_all_key(prefix), False)


def page_keys(draft) -> tuple[str, ...]:
    return (COVER,) + tuple(section.key for section in draft.sections)


def page_title(draft, key: str) -> str:
    if key == COVER:
        return "Cover"
    from app.monthly_report_section_help import editor_section_title
    section = next((s for s in draft.sections if s.key == key), None)
    if section is None:
        return key.replace("_", " ").capitalize()
    return editor_section_title(section) or section.key.replace("_", " ").capitalize()


def current_page(draft, prefix: str) -> str:
    """The page this run renders. A request made in this run is not applied."""
    keys = page_keys(draft)
    page = st.session_state.get(_page_key(prefix), COVER)
    if page not in keys:
        page = COVER
    st.session_state[_page_key(prefix)] = page
    return page


def neighbours(draft, page: str) -> tuple[str | None, str | None]:
    keys = page_keys(draft)
    index = keys.index(page) if page in keys else 0
    previous = keys[index - 1] if index > 0 else None
    following = keys[index + 1] if index + 1 < len(keys) else None
    return previous, following


def _request(prefix, target):
    st.session_state[_request_key(prefix)] = target


def _choose(prefix, widget_key):
    _request(prefix, st.session_state.get(widget_key))


def render_navigation(draft, prefix: str, page: str, *, where: str) -> None:
    """Back, a page list and Next. Clicks only record a request (see finish)."""
    keys = page_keys(draft)
    previous, following = neighbours(draft, page)
    select_key = prefix + "_editor_page_select_" + where
    st.session_state[select_key] = page
    with st.container(key="monthly_page_navigation_" + where, horizontal=True,
                      vertical_alignment="center"):
        st.button("Back", key=prefix + "_editor_page_back_" + where, disabled=previous is None,
                  on_click=_request, args=(prefix, previous),
                  help=("Save this page and open " + page_title(draft, previous)) if previous else None)
        st.selectbox("Report page", keys, key=select_key, label_visibility="collapsed",
                     format_func=lambda key: f"{keys.index(key) + 1} of {len(keys)} · {page_title(draft, key)}",
                     on_change=_choose, args=(prefix, select_key))
        st.button("Next", key=prefix + "_editor_page_next_" + where, disabled=following is None,
                  type="primary", on_click=_request, args=(prefix, following),
                  help=("Save this page and open " + page_title(draft, following)) if following else None)
    if where == "top" and st.session_state.pop(prefix + "_editor_page_scroll_top", False):
        from uuid import uuid4
        st.markdown('<span hidden data-epc-page-open="' + uuid4().hex + '"></span>',
                    unsafe_allow_html=True)
    if where == "top":
        # Targets for "#report-section-<key>" links (monthly_report_page_jump.js).
        with st.container(key="monthly_page_jumps"):
            for key in keys:
                if key != COVER:
                    st.button(page_title(draft, key), key="monthly_page_jump_" + key,
                              on_click=_request, args=(prefix, key))


def setup_navigation_slot():
    """A fixed top slot for the setup page's Back/Next, filled later in the run.

    Before a report exists its setup (contract, sites, month, your name) is the
    editor's first page, so the same Back and Next bar shows from the start.
    None when paging is off: the setup keeps its Start this report button.
    """
    return st.empty() if available() else None


def render_setup_navigation(slot, *, ready: bool, help: str | None = None) -> bool:
    """Fill the setup slot; True when Next was pressed. Safe with a None slot."""
    if slot is None:
        return False
    with slot.container(key="monthly_page_navigation_setup", horizontal=True,
                        vertical_alignment="center"):
        st.button("Back", key="monthly_setup_back", disabled=True)
        st.markdown("**Report setup**")
        return st.button("Next", key="monthly_setup_next", type="primary", disabled=not ready,
                         help=help or "Choose the contract, sites and month, and enter your name.")


def render_layout_choice(prefix: str) -> None:
    if not available():
        return
    st.checkbox("Show every section on one page", key=_all_key(prefix),
                help="Turn off to edit one section at a time; each page saves when you leave it.")


def prepare_next(draft, assets, prefix: str, page: str) -> None:
    """Warm the following page's preview; only the open page counts as visible."""
    from app import monthly_report_section_preview_ui as preview
    from app.monthly_report_preview_preparation import refresh_preparation
    from app.monthly_report_section_preview_ui import section_preview_fingerprint
    state = preview._ordered_preview_state(prefix)
    identity = (draft.profile.contract, draft.profile.key,
                tuple(f.key for f in draft.profile.facilities),
                draft.period.key, draft.profile.template)
    preview._reset_report_preview_identity(state, identity)
    included = tuple(section.key for section in draft.sections if section.included)
    preview._sync_preview_order(state, (COVER,) + included)
    for key in list(state["visible"]):
        if key != page and state["visible"].get(key):
            # An unmounted page has no viewport left to report hiding itself.
            state["visible"][key] = False
            state["queue"].pop(key, None)
    order = (COVER,) + included
    if page not in order:
        return
    index = order.index(page)
    if index + 1 >= len(order):
        return
    following = order[index + 1]
    section = next(s for s in draft.sections if s.key == following)
    try:
        fingerprint = section_preview_fingerprint(draft, following)
    except Exception:
        return
    preview._register_preview_request(state, following, fingerprint, draft, assets, section.title)
    refresh_preparation(state)
    preview._advance_preview_queue(state)


def finish(draft, prefix: str) -> None:
    """Apply a requested page change after this page's edits were saved."""
    target = st.session_state.pop(_request_key(prefix), None)
    if target is None or target not in page_keys(draft):
        return
    if target == st.session_state.get(_page_key(prefix)):
        return
    st.session_state[_page_key(prefix)] = target
    st.session_state[prefix + "_editor_page_scroll_top"] = True
    st.rerun()
