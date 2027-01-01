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
SOURCES = "sources"
REVIEW = "report_review"
ENV = "EPC_MONTHLY_PAGED_EDITOR"


def _all_key(prefix):
    return prefix + "_show_all_sections"


def _page_key(prefix):
    return prefix + "_editor_page"


def _request_key(prefix):
    return prefix + "_editor_page_request"


def _rejected_key(prefix):
    return prefix + "_editor_page_rejected"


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


def work_pages(draft):
    return (SOURCES, *page_keys(draft), REVIEW)


def page_title(draft, key: str) -> str:
    if key in (SOURCES, COVER, REVIEW):
        return {SOURCES: "Sources", COVER: "Cover", REVIEW: "Review and download"}[key]
    from app.monthly_report_section_help import editor_section_title
    section = next((s for s in draft.sections if s.key == key), None)
    if section is None:
        return key.replace("_", " ").capitalize()
    return editor_section_title(section) or section.key.replace("_", " ").capitalize()


def current_page(draft, prefix: str) -> str:
    """The page this run renders. A request made in this run is not applied."""
    keys = work_pages(draft)
    page = st.session_state.get(_page_key(prefix), COVER)
    if page not in keys:
        page = COVER
    st.session_state[_page_key(prefix)] = page
    return page


def neighbours(draft, page: str) -> tuple[str | None, str | None]:
    keys = work_pages(draft)
    index = keys.index(page) if page in keys else 0
    previous = keys[index - 1] if index > 0 else None
    following = keys[index + 1] if index + 1 < len(keys) else None
    return previous, following


def _request(prefix, target):
    st.session_state[_request_key(prefix)] = target


def cancel_request(prefix):
    """Retire this navigation attempt without hiding a failed save."""
    if st.session_state.pop(_request_key(prefix), None) is None:
        return False
    st.session_state[_rejected_key(prefix)] = True
    st.rerun()  # The picker still names the chosen page. Only a new run can set it back.


def explain_rejection(prefix, saved):
    """Say once, beside the save status, why this page is still open."""
    if not st.session_state.pop(_rejected_key(prefix), False):
        return
    from uuid import uuid4
    st.html(f'<span hidden data-epc-monthly-page-rejected="{uuid4().hex}"></span>')
    st.warning("Still on this page because the latest changes could not be saved. "
               + ("They are saved now. Choose the next page again." if saved else
                  "Resolve the save problem, then choose the next page again."))


def open_correction(draft, prefix):
    """Mount the owner of a correction already validated by its subsystem.

    This selects a surface before rendering widgets, never grants approval or
    changes a target. A real correction only succeeds at its native field.
    """
    if not enabled(prefix):
        return
    for route, destination in (
        ("_source_detail_navigation_open", SOURCES),
        ("_manager_page_navigation_open", SOURCES),
        ("_page_navigation_open", "water"),
        ("_financial_correction_open", "mbcx"),
        ("_ai_correction_open", None),
        ("_photo_caption_navigation_open", None),
        ("_followup_navigation_pending", None),
    ):
        request = st.session_state.get(prefix + route)
        if not isinstance(request, dict):
            continue
        target = request.get("target")
        if request.get("source_page"):
            destination = "activity"
        if not destination:
            category = getattr(target, "category", "")
            if category in ("issue", "proposal"):
                destination = "issues" if category == "issue" else "proposals"
            else:
                block = getattr(target, "block_key", "")
                owners = [section.key for section in draft.sections if section.included
                          and any(spec.key == block for spec in section.blocks)]
                if len(owners) == 1:
                    destination = owners[0]
        if destination in work_pages(draft):
            if route == "_source_detail_navigation_open":
                from app.monthly_report_source_detail_navigation import FIELDS
                field = FIELDS.get(request.get("code"))
                if field:
                    st.session_state[prefix + "_source_review_target"] = (
                        target.source_id, field, request["nonce"])
            st.session_state[_page_key(prefix)] = destination
            return


def _choose(prefix, widget_key):
    _request(prefix, st.session_state.get(widget_key))


def render_workflow_actions(slot, prefix):
    """Two stable native destinations alongside the section picker."""
    with slot.container(key="monthly_workflow_actions", horizontal=True):
        st.button("Sources", key=prefix + "_editor_sources", on_click=_request,
                  args=(prefix, SOURCES), width="stretch")
        st.button("Review and download", key=prefix + "_editor_review", on_click=_request,
                  args=(prefix, REVIEW), width="stretch")


def _picker_label(draft, key, keys):
    title = page_title(draft, key)
    return title if key in (SOURCES, REVIEW) else f"{keys.index(key) + 1} of {len(keys)} · {title}"


def render_page_surface(draft, page):
    """Identify the painted surface for the client-side native picker guard."""
    from html import escape

    label = _picker_label(draft, page, page_keys(draft))
    root = '.st-key-epc_workspace_monthly[data-epc-monthly-page-pending]'
    nav = '[data-testid="stLayoutWrapper"]:has(> .st-key-monthly_page_navigation_top)'
    body = root + ' > ' + nav + ' ~ *'
    st.html('<span hidden data-epc-monthly-surface="' + escape(page, quote=True) + '"'
            ' data-epc-monthly-label="' + escape(label, quote=True) + '"></span>'
            '<style>' + body + ', ' + body + ' * {pointer-events:none!important}</style>')


def render_navigation(draft, prefix: str, page: str, *, where: str) -> None:
    """Back, a page list and Next. Clicks only record a request (see finish)."""
    keys = work_pages(draft)
    previous, following = neighbours(draft, page)
    select_key = prefix + "_editor_page_select_" + where
    chosen = st.session_state.get(_request_key(prefix))
    if chosen is None or st.session_state.get(select_key) != chosen:
        st.session_state[select_key] = page  # A choice made here stays while the page it leaves is saved.
    with st.container(key="monthly_page_navigation_" + where, horizontal=True, width="content",
                      vertical_alignment="center"):
        st.button("Back", key=prefix + "_editor_page_back_" + where, disabled=previous is None,
                  on_click=_request, args=(prefix, previous),
                  help=("Save this page and open " + page_title(draft, previous)) if previous else None)
        st.selectbox("Report page", keys, key=select_key, label_visibility="collapsed", width=210,
                     format_func=lambda key: _picker_label(draft, key, keys[1:-1]),
                     on_change=_choose, args=(prefix, select_key))
        st.button("Next", key=prefix + "_editor_page_next_" + where, disabled=following is None,
                  on_click=_request, args=(prefix, following),
                  help=("Save this page and open " + page_title(draft, following)) if following else None)
    if where == "top":
        # The optional scroll nonce must not move the native delta paths of
        # the section picker, controls or entire workspace after the pager.
        # A preview fragment can interrupt the replacement run and otherwise
        # leave two copies of the same section at the old and new positions.
        scroll_marker = st.empty()
        if st.session_state.pop(prefix + "_editor_page_scroll_top", False):
            from uuid import uuid4
            scroll_marker.markdown('<span hidden data-epc-page-open="' + uuid4().hex + '"></span>',
                                   unsafe_allow_html=True)
        # Targets for "#report-section-<key>" links (monthly_report_page_jump.js).
        with st.container(key="monthly_page_jumps"):
            for key in keys:
                st.button(page_title(draft, key), key="monthly_page_jump_" + key,
                          on_click=_request, args=(prefix, key))


def page_places(draft, page: str, *, parked: bool = False) -> dict:
    """Give every page its own place, so opening one clears the last one at once.

    The browser keeps what a run has not overwritten yet. In one shared place
    the old section's fields and preview stood under the new heading until the
    run ended (#1529). ``parked`` keeps the Sources forms mounted but hidden.
    """
    if parked:
        st.html('<style>[data-testid="stLayoutWrapper"]:has(> '
                '.st-key-monthly_paged_source_workspace){display:none}</style>')
    else:
        st.empty()  # Keep every place below at the same delta path.
    places = {}
    for key in (SOURCES, *page_keys(draft)):
        if key == page or parked and key == SOURCES:
            places[key] = st.container(key="monthly_paged_source_workspace" if key == SOURCES
                                       else "epc_pair_monthly_" + key)
        else:
            places[key] = st.empty()
    return places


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
    with slot.container(key="monthly_page_navigation_setup", horizontal=True, width="content",
                        vertical_alignment="center"):
        st.button("Back", key="monthly_setup_back", disabled=True)
        st.markdown("**Report setup**")
        return st.button("Next", key="monthly_setup_next", disabled=not ready,
                         help=help or "Choose the contract, sites and month, and enter your name.")


def render_layout_choice(prefix: str) -> None:
    if not available():
        return
    st.checkbox("Show every section on one page", key=_all_key(prefix),
                help="Turn off to edit one section at a time; each page saves when you leave it.")


def prepare_next(draft, assets, prefix: str, page: str) -> None:
    """Warm both neighbour pages' previews; only the open page is visible.

    Pre-loading beforehand (owner, #1529) means Back and Next land on a
    ready preview instead of a loading period. Preparation stays bounded:
    one background job at a time behind the visible page.
    """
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
    if page == SOURCES:
        neighbours = [(COVER, 'Cover')]
    else:
        if page not in order:
            return
        index = order.index(page)
        neighbours = []
        for neighbour_index in (index + 1, index - 1):
            if 0 <= neighbour_index < len(order):
                key = order[neighbour_index]
                title = 'Cover' if key == COVER else next(
                    s.title for s in draft.sections if s.key == key)
                neighbours.append((key, title))
    for following, title in neighbours:
        try:
            fingerprint = section_preview_fingerprint(draft, following)
        except Exception:
            continue
        preview._register_preview_request(state, following, fingerprint, draft, assets, title)
        if page == SOURCES:
            # There is no mounted preview heartbeat on Sources. Full editor
            # reruns already commit its inputs, so don't leave a revised cover
            # waiting for a debounce event that may never arrive.
            state['ready_after'][following] = 0
    refresh_preparation(state)
    preview._advance_preview_queue(state)


def finish(draft, prefix: str) -> None:
    """Apply a requested page change after this page's edits were saved."""
    target = st.session_state.pop(_request_key(prefix), None)
    if target is None or target == st.session_state.get(_page_key(prefix)):
        return
    if target in work_pages(draft):
        st.session_state[_page_key(prefix)] = target
        st.session_state[prefix + "_editor_page_scroll_top"] = True
    st.rerun()  # Also for a page that is gone by now: the picker names this one again.
