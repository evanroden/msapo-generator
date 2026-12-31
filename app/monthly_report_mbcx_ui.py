"""The commissioning (MBCx) section: its report pages, and only an evidence-linked update.

The owner removed the free-text status box (25 Nov 2026). A plain note saved
earlier has no editor here; normalize_mbcx leaves it out of the report while
keeping its text in the draft. The standing ENFRA Connect wording carried
into each month (owner decision, 31 Dec 2026) prints and has its own box.
"""

from dataclasses import replace
import hashlib

import streamlit as st


def _include_update(status, prefix, scope):
    if status.source == "Omit" and (status.text.strip() or status.ai_paragraphs):
        identity = hashlib.sha256(repr((scope, status.references)).encode()).hexdigest()[:20]
        if st.button("Include this update", key=prefix + "_mbcx_include_" + identity + "_" + status.fingerprint):
            # The linked editor and inclusion copy must refresh only after the
            # caller has committed the complete canonical draft and recovery.
            st.session_state[prefix + "_period_editor_refresh"] = True
            return replace(status, source="This month", reviewed_fingerprint="", client_reviewed_fingerprint="")
    return status


def render_mbcx(status, pages, prefix, field, edit_pages):
    """Return edited blocks; the caller supplies its shared page editor.

    The caller provides this section's file workflow before the page editor.
    """
    from app.monthly_report_guided import _rich_text_scope
    scope = _rich_text_scope(prefix)
    if status.source == "Omit" and status.ai_paragraphs:
        st.info("This saved update is currently left out.")
    from app.monthly_report_standing_status import STANDING_REF
    if not status.ai_paragraphs and status.source != "Omit" and STANDING_REF in status.references:
        # Bound to this report incarnation: a replaced report must not get
        # the old box's wording back (the scope rotates on replacement).
        key = prefix + "_mbcx_status_text_" + scope
        text = st.text_area("MBCx status wording", value=status.text, key=field(key, status.text),
                            height=160, help="Printed at the start of the MBCx section.")
        if text != status.text:
            status = replace(status, text=text, reviewed_fingerprint="", client_reviewed_fingerprint="")
    if status.ai_paragraphs:
        status = _include_update(status, prefix, scope)
        # The shared source editor owns the linked paragraphs and their review.
        # Editing a second text copy here would leave those paragraphs unchanged
        # and bring their old wording back when the shared editor next runs.
        if status.source != "Omit":
            st.caption("Edit under wording and sources.")
        # The source-linked editor above is authoritative when included.
        # Excluded legacy wording remains visible before the user chooses to
        # include it, without creating another competing text editor.
        if status.source == "Omit":
            st.text(status.text)
    # The single report uploader is already rendered above. A status-only
    # MBCx report is valid and requires no second page count or upload prompt.
    if pages.text.strip() or pages.ai_paragraphs:
        # A rare legacy conflict between included and omitted notes is left
        # untouched by normalization instead of silently reviving excluded text.
        if pages.source == "Omit":
            st.info("Retained page notes are left out of this report.")
            if pages.ai_paragraphs:
                st.caption("Reference only. Edit the separate update to change the report.")
                st.text(pages.text)
            else:
                st.caption("Editing these notes does not include them.")
        elif pages.ai_paragraphs:
            st.caption("Edit these notes under Wording and sources.")
    return status, edit_pages(pages)
