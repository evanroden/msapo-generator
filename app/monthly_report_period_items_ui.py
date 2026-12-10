"""Small item-local period actions beside the existing authoritative editor."""
from html import escape

import streamlit as st

from app.monthly_report_period_items import (
    apply_exclusions, exclusions, item_sources, pending_items, resolve_item, restore_excluded,
)


def render_period_items(block, period, sources, prefix, *, section_title, editor_anchor):
    """Return canonical wording; caller must reconcile its existing editor mirror.

    Emit ``editor_anchor`` once immediately before that block's ordinary editor.
    Do not add a second text editor or acknowledge unrelated preflight findings.
    """
    block = apply_exclusions(block, period)
    # Earlier-dated wording is never kept as history: it leaves this report on
    # its own (Restore stays under the excluded list). Only wording that needs
    # a person (future, mixed, invalid or priced dates) is shown.
    from app.monthly_report_period_roll import drop_earlier_dated_items
    # Match explicit editor exclusion: removing a generated final paragraph
    # must not turn its separator into a new trailing newline in the editor.
    cleaned = drop_earlier_dated_items(block, period, sources, keep_trailing_newline_state=True)
    if cleaned is not block:
        return cleaned
    pending = pending_items(block, period, sources)
    removed = exclusions(block, period)
    if not pending and not removed:
        return block
    st.markdown('<span id="period-items-' + escape(block.key, quote=True) + '"></span>', unsafe_allow_html=True)
    if pending:
        st.caption(section_title + " · Check these dated items for " + period.label)
        st.caption('Leave out removes it from this report only; originals stay unchanged.')
    for item in pending:
        identity = prefix + "_period_item_" + block.key + "_" + block.fingerprint + "_" + str(item.index)
        with st.container(border=True):
            st.caption(f"Report text item {item.index + 1} · " + ", ".join(item.mentions))
            st.write(item.text)
            labels = item_sources(block, item, sources)
            if labels:
                st.caption("Source: " + "; ".join(labels))
            else:
                st.caption("No exact source passage linked.")
            st.markdown("[Edit text](#" + editor_anchor + ")")
            excluded = st.button("Leave out", key=identity + "_exclude")
            if excluded:
                try:
                    return resolve_item(block, period, item.index, "exclude",
                                        expected_fingerprint=block.fingerprint, sources=sources)
                except ValueError as exc:
                    st.warning(str(exc))
    if removed:
        with st.expander("Excluded dated wording · " + str(len(removed))):
            for index, value in enumerate(removed):
                st.write(value["text"])
                if st.button("Restore this wording", key=prefix + "_period_restore_" + block.key + "_" + block.fingerprint + "_" + str(index)):
                    return restore_excluded(block, period, value["text"], expected_fingerprint=block.fingerprint)
    return block
