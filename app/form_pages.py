"""One section per page in the Purchase order and Expense forms (Evan, Dec 11).

Every page's widgets still render on every run, so nothing typed on another
page is lost (Streamlit deletes the keys of widgets that do not render) and the
generation gate still reads the whole form. Only the open page is shown; the
others are hidden with CSS, so the next page is already built when Next is
pressed. A page change is applied at the end of the run, after the signed-in
working copy was asked to save, so leaving a page saves it.

Set ``EPC_FORM_PAGES=0`` for the previous single scroll. Paging is off on
GitHub's runners unless a check sets ``EPC_FORM_PAGES=1``, because the older
browser checks drive the single scroll.
"""
from __future__ import annotations

from contextlib import ExitStack
import os

import streamlit as st

ENV = "EPC_FORM_PAGES"

PAGES = {
    "purchase": (
        ("quote", "Quote"),
        ("scope", "Scope"),
        ("details", "Needed from you"),
        ("generate", "Generate and submit"),
    ),
    "expense": (
        ("receipts", "Receipts"),
        ("details", "Report details"),
        ("review", "Expenses and coding"),
        ("generate", "Generate"),
    ),
}


def available() -> bool:
    setting = os.environ.get(ENV, "").strip()
    if setting in {"0", "1"}:
        return setting == "1"
    return os.environ.get("GITHUB_ACTIONS", "").strip().lower() != "true"


def _page_key(workflow):
    return "form_page_" + workflow


def _request_key(workflow):
    return "form_page_request_" + workflow


def _scroll_key(workflow):
    return "form_page_scroll_" + workflow


def keys(workflow) -> tuple[str, ...]:
    return tuple(key for key, _ in PAGES[workflow])


def title(workflow, key) -> str:
    return dict(PAGES[workflow]).get(key, key)


def current(workflow) -> str:
    order = keys(workflow)
    page = st.session_state.get(_page_key(workflow), order[0])
    if page not in order:
        page = order[0]
    st.session_state[_page_key(workflow)] = page
    return page


def _request(workflow, target):
    st.session_state[_request_key(workflow)] = target


def _choose(workflow, widget_key):
    _request(workflow, st.session_state.get(widget_key))


def leaving(workflow) -> bool:
    """True when a page change was requested in this run."""
    target = st.session_state.get(_request_key(workflow))
    return target in keys(workflow) and target != current(workflow)


class Pages:
    """Wraps each page's part of the form in its own keyed container.

    ``stack`` is entered on the caller's presentation stack, so containers
    close in the same nesting as the sections around them.
    """

    def __init__(self, workflow: str, on: bool | None = None):
        self.workflow = workflow
        self.on = available() if on is None else on
        self.stack = ExitStack()
        self.opened: list[str] = []
        self.page = current(workflow) if self.on else ""
        self._top = None
        self._quote_status = None
        self._quote_ready = False

    def open(self, key: str) -> None:
        if not self.on:
            return
        self.stack.close()
        self.opened.append(key)
        self.stack.enter_context(st.container(key=f"form_page_{self.workflow}_{key}"))

    def close(self) -> None:
        self.stack.close()

    def requesting(self, target: str) -> bool:
        """Read a pending page change before finish() applies it."""
        return bool(self.on and target in keys(self.workflow) and target != self.page
                    and st.session_state.get(_request_key(self.workflow)) == target)

    def fill_missing(self, message: str) -> None:
        """Give pages the run never reached one line, so Next never shows a blank page."""
        if not self.on:
            return
        for key in keys(self.workflow):
            if key not in self.opened:
                self.open(key)
                st.caption(message)
        self.close()

    def _hide_closed(self) -> None:
        hidden = "".join(f".st-key-form_page_{self.workflow}_{key}{{display:none !important}}"
                         for key in keys(self.workflow) if key != self.page)
        st.markdown(f"<style>{hidden}</style>", unsafe_allow_html=True)

    def reserve_purchase_navigation(self) -> None:
        """Keep a stable top slot, but publish forward controls after Scope renders."""
        if not self.on:
            return
        self._hide_closed()
        if self.page == "quote":
            self._quote_status = st.empty()
        self._top = st.container()

    def show_quote_status(self, level: str, message: str) -> None:
        if self._quote_status is not None:
            getattr(self._quote_status, level)(message)

    def quote_ready(self) -> None:
        self._quote_ready = True

    def render_purchase_navigation(self) -> None:
        if self._top is None:
            return
        forward_ready = self.page != "quote" or self._quote_ready
        if not forward_ready:
            # A stale client can still deliver a click from an earlier ready
            # quote. Do not save a departure or open an incomplete Scope page.
            st.session_state.pop(_request_key(self.workflow), None)
        with self._top:
            self.navigation("top", forward_ready=forward_ready, hide_closed=False)
        if self.page == "quote" and self._quote_ready:
            self.show_quote_status("success", "Quote ready. Tap Next to review the scope.")

    def navigation(self, where: str, *, forward_ready: bool = True,
                   hide_closed: bool = True) -> None:
        if not self.on:
            return
        workflow, page = self.workflow, self.page
        order = keys(workflow)
        index = order.index(page)
        previous = order[index - 1] if index > 0 else None
        following = order[index + 1] if index + 1 < len(order) else None
        if where == "top" and hide_closed:
            self._hide_closed()
        select_key = f"form_page_select_{workflow}_{where}"
        chosen = st.session_state.get(_request_key(workflow))
        if chosen is None or st.session_state.get(select_key) != chosen:
            st.session_state[select_key] = page  # A choice made here stays while the page it leaves is saved.
        with st.container(key=f"form_page_navigation_{workflow}_{where}", horizontal=True,
                          vertical_alignment="center"):
            st.button("Back", key=f"form_page_back_{workflow}_{where}", disabled=previous is None,
                      on_click=_request, args=(workflow, previous),
                      help=("Save this page and open " + title(workflow, previous)) if previous else None)
            st.selectbox("Form page", order, key=select_key, label_visibility="collapsed",
                         format_func=lambda key: f"{order.index(key) + 1} of {len(order)} · {title(workflow, key)}",
                         disabled=not forward_ready, on_change=_choose, args=(workflow, select_key))
            st.button("Next", key=f"form_page_next_{workflow}_{where}",
                      disabled=following is None or not forward_ready,
                      type="primary", on_click=_request, args=(workflow, following),
                      help=("Save this page and open " + title(workflow, following)) if following else None)
        if where == "top":
            # Keep the Expense page blocks at the same native delta paths on
            # page opens and ordinary reruns. Inserting a marker only on open
            # can relabel a retained Review block as Generate before its old
            # receipt widgets are retired, even when Review's CSS is hidden.
            marker = st.empty() if workflow == "expense" else st
            if st.session_state.pop(_scroll_key(workflow), False):
                from uuid import uuid4
                marker.markdown('<span hidden data-epc-page-open="' + uuid4().hex + '"></span>',
                                unsafe_allow_html=True)


def finish(workflow: str) -> None:
    """Apply a requested page change once this run's work was saved."""
    target = st.session_state.pop(_request_key(workflow), None)
    if target not in keys(workflow) or target == st.session_state.get(_page_key(workflow)):
        return
    st.session_state[_page_key(workflow)] = target
    st.session_state[_scroll_key(workflow)] = True
    st.rerun()
