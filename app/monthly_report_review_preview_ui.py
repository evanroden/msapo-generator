"""On-demand, full-report Review preview from the authoritative current draft.

Existing editor section previews are viewport-driven. This bounded Review
action builds from the canonical report in one pass, without visiting them.
The resulting PDF is temporary, watermarked, ticketed and never a final
download or an approval receipt.
"""
from __future__ import annotations

from uuid import uuid4

import streamlit as st

from app import monthly_report_library as library
from app.monthly_report_model import display_sections
from app.monthly_report_preview import preview_report
from app.monthly_report_render_jobs import RenderBusy
from app.monthly_report_preview_store import STORE, PreviewTicket
from app.monthly_report_source_view_runtime import preview_fingerprint


def _discard_preview(owner, current):
    """Release one ticket without touching saved originals or other visitors."""
    if isinstance(current, dict) and isinstance(current.get("ticket"), PreviewTicket):
        try:
            STORE.discard(owner, current["ticket"])
        except (ValueError, OSError):
            # The isolated-QA namespace may be retired during another reset.
            # A missed cache discard can only expire; no draft is affected.
            pass


def discard_review_preview(prefix):
    """Retire this report's held ticket before its session keys disappear."""
    owner_key = prefix + "_review_preview_owner"
    state_key = prefix + "_review_draft_preview"
    owner = st.session_state.get(owner_key)
    if isinstance(owner, str) and owner:
        _discard_preview(owner, st.session_state.get(state_key))
    st.session_state.pop(state_key, None)
    st.session_state.pop(owner_key, None)


def _available(owner, ticket):
    try:
        return STORE.available(owner, ticket)
    except (ValueError, OSError):
        return False


def _visibility_changed(prefix, widget_key, identity):
    """A browser view receipt never edits the draft or starts a conversion."""
    from app.monthly_report_review_activation import valid_activation
    value = st.session_state.get(widget_key)
    if valid_activation(value, identity):
        st.session_state[prefix + "_review_preview_activation"] = identity


def _move_review_page(key, amount, total):
    """Move before the number input is instantiated on the next rerun."""
    st.session_state[key] = max(1, min(total, int(st.session_state.get(key) or 1) + amount))


def _show_ticket(slot, owner, current, draft, prefix, *, stale):
    """Paint the last good ticket before potentially expensive replacement work."""
    ticket = current["ticket"]
    from app.monthly_report_source_scope import verify_incident_originals
    from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
    incident_scope = current.get("incident_source_scope")
    capital_scope = current.get("capital_source_scope")
    def sources_current():
        try:
            if incident_scope is not None:
                verify_incident_originals(incident_scope)
            if capital_scope is not None:
                verify_capital_sources(capital_scope)
        except (ValueError, OSError) as exc:
            _discard_preview(owner, current)
            st.session_state.pop(prefix + "_review_draft_preview", None)
            slot.warning(str(exc))
            return False
        return True

    if not sources_current():
        return False
    with slot.container():
        if stale:
            st.caption("Showing older preview — latest changes not shown. "
                       "This is not the current draft; refresh is pending or needs retry.")
        page_key = prefix + "_review_preview_page_" + ticket.key
        st.session_state.setdefault(page_key, 1)
        before, choose, after = st.columns([1, 2, 1], vertical_alignment="bottom")
        with before:
            st.button("Previous pages", key=page_key + "_previous",
                      disabled=(st.session_state.get(page_key) or 1) <= 1,
                      on_click=_move_review_page, args=(page_key, -4, ticket.pages))
        with choose:
            page = st.number_input(
                "Draft preview page", min_value=1, max_value=ticket.pages,
                value=None, step=1, key=page_key,
                help="Choose a page to find it in the overview or open it larger.",
            )
        with after:
            st.button("Next pages", key=page_key + "_next",
                      disabled=page is None or page >= ticket.pages,
                      on_click=_move_review_page, args=(page_key, 4, ticket.pages))
        if page is None:
            st.caption("Enter a page number to browse the report preview.")
            return True
        first = ((int(page) - 1) // 4) * 4
        stop = min(first + 4, ticket.pages)
        try:
            # Four small thumbnails form an overview, but each store request
            # stays within the shared two-page decode and cache limits.
            visible = []
            for start in range(first, stop, 2):
                pair = STORE.pages(owner, ticket, tuple(range(start, min(start + 2, stop))), dpi=96)
                if not pair:
                    raise ValueError("The preview page expired.")
                visible.extend(pair)
            if len(visible) != stop - first:
                raise ValueError("The preview page expired.")
        except (ValueError, OSError):
            _discard_preview(owner, current)
            st.session_state.pop(prefix + "_review_draft_preview", None)
            st.warning("This draft page could not be displayed. Recreate the preview to retry.")
            return False
        # A source can disappear while the store is decoding cached PDF pages.
        # Do not hand those bytes to the browser without rechecking the original.
        if not sources_current():
            return False
        st.caption(f"Pages {first + 1}–{stop} of {ticket.pages} · select a page above to inspect it")
        with st.container(key=prefix + "_review_gallery_" + ticket.key):
            # Streamlit normally stacks every column at phone widths. Keep the
            # overview to two columns there, so it remains an overview.
            st.markdown("""<style>
                @media (max-width: 640px) {
                    div[class*="_review_gallery"] [data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
                    div[class*="_review_gallery"] [data-testid="stColumn"] {
                        min-width: calc(50% - 0.5rem) !important;
                        width: calc(50% - 0.5rem) !important;
                        flex: 1 1 calc(50% - 0.5rem) !important;
                    }
                }
            </style>""", unsafe_allow_html=True)
            columns = st.columns(4)
            for column, (index, raster) in zip(columns, visible):
                with column.container(border=True):
                    st.image(raster, width="stretch")
                    selected = " · selected" if index + 1 == page else ""
                    if stale:
                        st.caption(f"Older draft page {index + 1} of {ticket.pages}{selected} · latest changes not shown")
                    else:
                        st.caption(f"Draft page {index + 1} of {ticket.pages}{selected}")
        if st.checkbox("Open selected page larger", key=page_key + "_large"):
            selected_raster = next(raster for index, raster in visible if index + 1 == page)
            st.image(selected_raster, width=640)
            st.caption(("Older draft" if stale else "Draft") +
                       f" page {page} of {ticket.pages}" +
                       (" · latest changes not shown" if stale else ""))
        if stale:
            st.caption(f"Older draft · page {page} of {ticket.pages} · "
                       f"{current.get('period', draft.period.label)} · latest changes not shown")
        else:
            st.caption(f"Current draft · page {page} of {ticket.pages} · {draft.period.label} · "
                       "full report, no omitted pages")
    return True


def _render_review_preview(draft, assets, prefix, *, auto_activate=True):
    """Populate Review directly when visible, from the complete canonical draft.

    The browser reports only that this revision's Review is in view. The server
    assembles from the already accepted/saved draft, never mounted widgets.
    One automatic attempt per revision prevents busy/error rerun loops; the
    native button is an explicit recovery path.
    """
    from app.monthly_report_review_activation import render_activation
    owner = st.session_state.setdefault(prefix + "_review_preview_owner", uuid4().hex)
    state_key = prefix + "_review_draft_preview"
    attempted_key = prefix + "_review_preview_attempted"
    current = st.session_state.get(state_key)
    sections = display_sections(draft)
    profile = (draft.profile.contract, draft.profile.key, draft.period.key)

    try:
        identity = preview_fingerprint(draft)
    except (ValueError, OSError) as exc:
        _discard_preview(owner, current)
        st.session_state.pop(state_key, None)
        st.warning("The draft source or design changed. Check its source review before creating a preview: " + str(exc))
        return

    # Earlier pages can remain inspectable for the same site/month only, with
    # an explicit outdated label. A cross-report move retires them immediately.
    if current and (not isinstance(current, dict) or current.get("profile") != profile
                    or not isinstance(current.get("ticket"), PreviewTicket)):
        _discard_preview(owner, current)
        st.session_state.pop(state_key, None)
        current = None
    elif current and not _available(owner, current["ticket"]):
        st.session_state.pop(state_key, None)
        current = None
        st.caption("The temporary draft preview expired. Recreate it to see the current report.")

    stale = bool(current and current.get("fingerprint") != identity)
    if stale and (current.get("incident_source_scope") is not None or current.get("capital_source_scope") is not None):
        _discard_preview(owner, current)
        st.session_state.pop(state_key, None)
        current = None
        stale = False
    st.markdown("**Draft report preview**")
    st.caption("Preview the entire current report, including sections you have not opened. "
               "This is a watermarked draft, not the finished Word or PDF.")
    if stale:
        st.caption("The report changed. An older preview is retained but is not current.")
    if not sections:
        _discard_preview(owner, current)
        st.session_state.pop(state_key, None)
        st.caption("No report sections are included. Choose a section before previewing.")
        return

    from app.monthly_report_section_help import editor_section_title
    with st.expander(f"Included sections ({len(sections)})", expanded=False):
        for section in sections:
            title = editor_section_title(section) or section.key.replace("_", " ").capitalize()
            st.write(f"{section.number}. {title}")

    widget_key = prefix + "_review_visibility"
    attempted = st.session_state.get(attempted_key) == identity
    if auto_activate:
        render_activation(
            key=widget_key, identity=identity, attempted=attempted or bool(current and not stale),
            on_change=lambda: _visibility_changed(prefix, widget_key, identity),
        )
    # A delayed click/request from a previous revision cannot build another
    # report on this key. The fallback remains useful without browser JS.
    pressed = st.button("Preview current draft", key=prefix + "_review_preview_build_" + identity)
    slot = st.empty()
    if current and not _show_ticket(slot, owner, current, draft, prefix, stale=stale):
        current = None
        stale = False

    activated = auto_activate and st.session_state.get(prefix + "_review_preview_activation") == identity
    if not (pressed or (activated and not attempted)) or (current and not stale):
        return

    # Record before work starts; a failed/busy conversion must not rerun
    # automatically on every harmless Streamlit rerender.
    st.session_state[attempted_key] = identity
    loader = lambda ref: (
        assets.get(ref) or library.read_asset(draft.profile.contract, draft.profile.key, ref))
    try:
        with st.spinner("Preparing the current draft preview…"):
            # Ticket PDFs never leave the store: only rasterized pages reach
            # this UI. Downloadable draft PDFs keep the flattened path.
            preview = preview_report(draft, loader, ticket_only=True)
            if preview.fingerprint != identity:
                raise ValueError("The report changed while its draft preview was being prepared. Retry with the current version.")
            ticket = STORE.put(owner, preview)
    except (ValueError, OSError, RenderBusy) as exc:
        st.warning(str(exc))
        st.caption("The report is unchanged. Correct the named issue or retry the draft preview.")
        return
    except Exception:
        st.warning("The draft preview could not finish. Your edits are unchanged; retry when ready.")
        return

    fresh = {"fingerprint": identity, "profile": profile, "period": draft.period.label,
             "ticket": ticket}
    from app.monthly_report_source_scope import has_incident_excerpt
    if has_incident_excerpt(draft):
        fresh["incident_source_scope"] = draft
    from app.monthly_report_capital_replacement import has_bound_replacement
    if has_bound_replacement(draft):
        fresh["capital_source_scope"] = draft
    st.session_state[state_key] = fresh
    if current:
        _discard_preview(owner, current)
    _show_ticket(slot, owner, fresh, draft, prefix, stale=False)


def render_review_preview(draft, assets, prefix, *, auto_activate=True):
    """Keep visibility, preview paging and recovery inside a view-only fragment.

    The parent has already accepted and saved its native editors. Review can
    assemble only this immutable draft revision, without replaying those editors.
    Carry the disposable testing namespace into independent fragment callbacks.
    """
    from app.monthly_report_testing import scope, capture_namespace
    if scope() is not None:
        captured = capture_namespace()

        def scoped_review(draft, assets, prefix, **kwargs):
            with captured():
                return _render_review_preview(draft, assets, prefix, **kwargs)

        renderer = scoped_review
    else:
        renderer = _render_review_preview
    kwargs = {} if auto_activate else {"auto_activate": False}
    return st.fragment(renderer)(draft, assets, prefix, **kwargs)
