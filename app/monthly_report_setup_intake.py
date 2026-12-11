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


def render(profile, period, prompt=None) -> None:
    """Supporting-file picker and Copilot paste field on the setup page."""
    from app import monthly_report_sources as sources
    from app.monthly_report_streamed_upload import ingest_uploaded_selection
    from app.monthly_report_upload_guidance import evidence_upload_options

    scope = _scope(profile, period)
    with st.container(key="monthly_setup_intake", border=True):
        st.subheader("Supporting files")
        st.caption("Add anything that shows this month's work: subcontractor and vendor reports, "
                   "chemical or water treatment reports, thermal services data, photos and emails. "
                   "Each file is read as soon as you choose it and goes into the report's source files.")
        upload = st.file_uploader(FILES_LABEL, type=sorted(s.lstrip(".") for s in sources.SUPPORTED),
                                  accept_multiple_files=True, key=scope + "_files",
                                  label_visibility="collapsed", **evidence_upload_options())
        contents = st.session_state.get(scope + "_contents", ())
        if upload and _selection(upload) != st.session_state.get(scope + "_read"):
            with st.status("Reading supporting files…", expanded=False) as status:
                contents, messages, receipts = ingest_uploaded_selection(profile, upload, contents)
                status.update(label=f"Read {len(receipts)} file(s).", state="complete")
            st.session_state[scope + "_contents"] = contents
            st.session_state[scope + "_receipts"] = receipts
            st.session_state[scope + "_read"] = _selection(upload)
        for _name, result, message in st.session_state.get(scope + "_receipts", ()):
            (st.caption if result in {"accepted", "restored", "duplicate"} else st.error)(message)
        if contents:
            st.caption(f"{len(contents)} supporting file(s) ready for this report.")
    with st.container(key="monthly_copilot_source_intake", border=True):
        st.subheader("Copilot")
        st.caption("Copy the prompt into Microsoft 365 Copilot with your work account. It searches your email, "
                   "calendar, Teams and SharePoint for this month's work. No data is sent by this button.")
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
