"""Report setup page intake: supporting files and Copilot's answer (Evan, Dec 11).

The setup page already takes an earlier or half-finished Word report and offers
the Copilot prompt. This adds the rest of what gets a report going:

* Supporting files: subcontractor and vendor reports, chemical/water treatment
  reports, thermal services data, photos and emails. Each file is read as soon
  as it is chosen, through the same admission as the editor's Monthly source
  files (limits, type checks, duplicate handling), and stored with this report.
* Copilot's answer (optional): the prompt's response pasted back in.

Both wait in this browser session, scoped to the chosen contract, sites and
month, until the report exists. The editor then adds them to the report's
sources once (``consume``): files join Manage source files with their ordinary
review, and the pasted answer becomes source notes like "Use these notes as
evidence" makes them. Priced lines stay out of suggestions as before.
"""
from __future__ import annotations

import hashlib

import streamlit as st

PASTE_LABEL = "Paste Copilot's answer (optional)"
FILES_LABEL = "Supporting files"


def _scope(profile, period) -> str:
    identity = "\x1f".join((profile.contract, profile.key, period.key))
    return "report_setup_intake_" + hashlib.sha256(identity.encode()).hexdigest()[:16]


def _selection(upload) -> tuple:
    return tuple((u.name, u.size, getattr(u, "file_id", "")) for u in upload or ())


def _request_retry(scope):
    st.session_state[scope + "_retry_requested"] = True


def render(profile, period, prompt=None) -> None:
    """Supporting-file picker and Copilot paste field on the setup page."""
    from app import monthly_report_sources as sources
    from app.monthly_report_streamed_upload import (
        email_reading_notices, ingest_uploaded_selection, upload_failures, upload_notice,
    )
    from app.monthly_report_upload_guidance import evidence_upload_options

    scope = _scope(profile, period)
    with st.container(key="monthly_setup_intake", border=True):
        st.subheader("Supporting files")
        st.caption("Optional: vendor and water reports, thermal data, photos or emails.")
        upload = st.file_uploader(FILES_LABEL, type=sorted(s.lstrip(".") for s in sources.SUPPORTED),
                                  accept_multiple_files=True, key=scope + "_files",
                                  label_visibility="collapsed", **evidence_upload_options())
        contents = st.session_state.get(scope + "_contents", ())
        selection = _selection(upload)
        retry_requested = st.session_state.pop(scope + "_retry_requested", False)
        new_attempt = selection != st.session_state.get(scope + "_attempt")
        if (upload and selection != st.session_state.get(scope + "_read")
                and (new_attempt or retry_requested)):
            if new_attempt:
                # A new chooser must not inherit errors or receipts from an
                # earlier selection if this attempt is interrupted.
                st.session_state.pop(scope + "_messages", None)
                st.session_state.pop(scope + "_receipts", None)
                st.session_state[scope + "_attempt"] = selection
            def checkpoint(accepted):
                # Keep each completed sibling even if a later file interrupts
                # this render before the overall batch returns.
                st.session_state[scope + "_contents"] = accepted
            try:
                with st.spinner("Reading supporting files…"):
                    contents, messages, receipts = ingest_uploaded_selection(
                        profile, upload, contents, on_checkpoint=checkpoint,
                        readable=frozenset(content.source.id for content in contents))
            except RuntimeError:
                contents = st.session_state.get(scope + "_contents", contents)
                st.session_state[scope + "_read_error"] = True
            else:
                st.session_state[scope + "_contents"] = contents
                st.session_state[scope + "_messages"] = messages
                st.session_state[scope + "_receipts"] = receipts
                st.session_state[scope + "_read"] = selection
                st.session_state.pop(scope + "_read_error", None)
        elif not upload:
            st.session_state.pop(scope + "_read_error", None)
            st.session_state.pop(scope + "_attempt", None)
        if st.session_state.get(scope + "_read_error"):
            st.error("Reading was interrupted. Completed files are kept; retry the selection.")
            st.button("Retry reading files", key=scope + "_retry_read",
                      on_click=_request_retry, args=(scope,))
        receipts = st.session_state.get(scope + "_receipts", ())
        messages = st.session_state.get(scope + "_messages", ())
        for _name, result, message in receipts:
            if result not in {"accepted", "restored", "duplicate"}:
                st.error(message)
        receipt_messages = {receipt[2] for receipt in receipts}
        for message in messages:
            if (message not in receipt_messages
                    and not message.startswith(("Duplicate skipped:", "Saved source restored:", "Read again:"))):
                st.warning(upload_notice(message))
        email_notices = email_reading_notices(contents)
        for notice in email_notices:
            st.warning(notice)
        if contents:
            noun = "file" if len(contents) == 1 else "files"
            if st.session_state.get(scope + "_read_error") or upload_failures(messages, receipts) or email_notices:
                st.caption(f"{len(contents)} supporting {noun} kept; some items need attention.")
            else:
                st.caption(f"{len(contents)} supporting {noun} ready.")
        details = [message for _name, result, message in receipts
                   if result in {"restored", "duplicate"}]
        if details:
            with st.expander("Restored or duplicate files"):
                for message in details:
                    st.caption(message)
    with st.container(key="monthly_copilot_source_intake", border=True):
        st.subheader("Copilot")
        st.caption("Use Microsoft 365 Copilot with your work account. Copying sends nothing.")
        if prompt:
            from app.monthly_report_ai_ui import render_copilot_copy
            render_copilot_copy(prompt, "monthly_start")
        st.text_area(PASTE_LABEL, key=scope + "_paste", height=140,
                     help="Paste Copilot's whole answer. Its dated lines become source notes for this report.")


def consume(profile, period, prefix, contents):
    """Add the setup page's files and pasted answer to the editor's sources once.

    Returns the updated source contents. The pasted answer is also placed in the
    editor's own Copilot field so it stays visible and editable there.
    """
    from app import monthly_report_library as library
    from app.monthly_report_ai_ui import copilot_source
    from app.monthly_report_sources import MAX_REPORT_TEXT, MAX_SOURCES, SourceContent, _path

    scope = _scope(profile, period)
    if st.session_state.get(scope + "_consumed"):
        return contents
    staged = st.session_state.get(scope + "_contents", ())
    pasted = (st.session_state.get(scope + "_paste") or "").strip()
    if not staged and not pasted:
        return contents
    known = {content.source.sha256 for content in contents}
    merged = tuple(contents) + tuple(c for c in staged if c.source.sha256 not in known)
    notes = []
    if pasted:
        st.session_state.setdefault(prefix + "_copilot_paste", pasted)
        candidate, _unmatched, _priced = copilot_source(pasted, profile, period)
        text_size = sum(len(t) for c in merged for t in c.source.page_texts) + len(pasted)
        if candidate.facts and candidate.sha256 not in {c.source.sha256 for c in merged}:
            if len(merged) >= MAX_SOURCES or text_size > MAX_REPORT_TEXT:
                notes.append("Copilot's answer was not added: this report's source allowance is used. "
                             "Remove unused files, then use the Copilot field in Sources.")
            else:
                library._atomic_write(_path(profile, candidate.sha256, ".txt"), pasted.encode())
                merged = merged + (SourceContent(candidate),)
        elif not candidate.facts:
            notes.append("Copilot's answer had no dated lines to use. It is kept in the Copilot field in Sources.")
    st.session_state[scope + "_consumed"] = True
    st.session_state[prefix + "_setup_intake_notes"] = tuple(notes)
    return merged
