"""Signed-in Purchase/Expense save controls and safe session restoration."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os

import streamlit as st

from app import workspace_saved_work as store
from app.monthly_report_library import LibraryError
from app.workspace_save_queue import SaveQueue


@dataclass
class Controls:
    scope: str
    workflow: str
    head: store.SavedHead
    queue: SaveQueue | None = None
    active: bool = False
    request_save: bool = False
    confirm_clear: bool = False
    clearing: bool = False
    fingerprint: str = ""
    blocked: bool = False
    watching: bool = False


def _fingerprint(metadata):
    # Both codecs include each source's full content hash in metadata. They
    # compute those hashes from the actual bytes before this comparison.
    raw = json.dumps(metadata, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _has_unsaved_input(workflow):
    if workflow == "purchase":
        return bool(st.session_state.get("analysis") or st.session_state.get("pasted_quote_text")
                    or st.session_state.get("po_upload_available"))
    return bool(st.session_state.get("expense_receipt_files") or st.session_state.get("expense_draft_snapshot"))


def _reset(workflow):
    if workflow == "expense":
        from app.expense_ui import _reset_expense_report
        _reset_expense_report()
        return
    from app.purchase_saved_work import _PREFIXES
    from app.reference_preview import discard_reference_scope
    from app.workflow_state import clear_active_analysis
    from uuid import uuid4
    if old_scope := st.session_state.get("po_workspace_identity"):
        discard_reference_scope(old_scope)
    st.session_state["po_workspace_identity"] = uuid4().hex
    token = str(st.session_state.get("analysis_token", ""))
    clear_active_analysis(st.session_state)
    for key in tuple(st.session_state):
        if (key in {"po_draft", "quote_input_mode", "pasted_quote_text", "uploaded_file_bytes",
                    "uploaded_file_name", "extracted_text", "extract_hash", "po_upload_available",
                    "synthetic_quote_active", "extraction_error_hash", "extraction_error_message"}
                or token and token in str(key) and str(key).startswith(_PREFIXES)):
            st.session_state.pop(key, None)
    st.session_state["uploader_nonce"] = int(st.session_state.get("uploader_nonce", 0) or 0) + 1


@st.fragment(run_every=3)
def _watch(control):
    if not control.queue:
        return
    status = control.queue.status()
    if status.error is not None:
        if isinstance(status.error, store.SaveConflict):
            st.error("Another copy changed this saved work. Your current edits remain here; review the other copy before saving again.")
        else:
            st.error("Your latest edits could not be saved. Keep this page open and try again after checking the saved copy.")
            if not control.clearing and st.button("Retry saving", key="_workspace_retry_" + control.workflow):
                control.queue = SaveQueue(control.scope, control.workflow, status.revision)
                control.fingerprint = ""
                st.rerun()
    if status.cleared:
        st.rerun()


def begin(scope: str, workflow: str) -> Controls | None:
    """Render controls only for the verified Azure SSO session, before widgets."""
    if (os.environ.get("EPC_AZURE_SSO_MEMORY", "").strip() != "1"
            or not scope or st.session_state.get("_azure_authenticated_scope") != scope
            or workflow not in {"purchase", "expense"}):
        return None
    key = "_workspace_save_control_" + workflow
    control = st.session_state.get(key)
    if control is not None and (not isinstance(control, Controls) or control.scope != scope):
        st.error("Your saved-work identity changed. Open a new session to continue.")
        st.stop()
    if control is None:
        try:
            control = Controls(scope, workflow, store.inspect_head(scope, workflow))
        except (LibraryError, OSError):
            st.error("Saved work could not be checked. Your current edits remain on this page.")
            return None
        st.session_state[key] = control
    if control.queue and control.queue.status().cleared:
        _reset(workflow)
        st.session_state.pop(key, None)
        st.rerun()

    control.blocked = bool(control.head.active and not control.active and not _has_unsaved_input(workflow))

    with st.container(key="workspace_save_bar_" + workflow):
        spacer, save_column, clear_column = st.columns([7, 1, 1], vertical_alignment="center")
        with save_column:
            if st.button("Save", key=key + "_save", disabled=control.head.active and not control.active):
                control.request_save = True
        with clear_column:
            if (control.active or control.head.active) and st.button("Clear All", key=key + "_clear",
                                                                      disabled=control.clearing):
                control.confirm_clear = True
        if control.head.active and not control.active:
            st.caption("A saved working copy is available for this account.")
            if st.button("Resume saved work", key=key + "_resume"):
                if _has_unsaved_input(workflow):
                    st.error("Your current page contains work. Keep it or clear it before resuming the saved copy.")
                else:
                    try:
                        record = store.load(scope, workflow)
                        if not record.active or record.revision != control.head.revision:
                            raise store.SaveConflict("The saved copy changed.")
                        if workflow == "purchase":
                            from app.purchase_saved_work import restore
                        else:
                            from app.expense_saved_work import restore
                        restored = restore(record.metadata, record.attachments)
                        for name, value in restored.items():
                            st.session_state[name] = value
                        control.queue = SaveQueue(scope, workflow, record.revision)
                        control.active = True
                        control.fingerprint = _fingerprint(record.metadata)
                        st.rerun()
                    except (LibraryError, OSError):
                        st.error("The saved copy could not be restored. Your current page is unchanged.")
        if control.confirm_clear and not control.clearing:
            st.caption("Clear this workflow's unfinished saved copy and current inputs. Shared report history and other workflows are kept.")
            yes, no = st.columns(2)
            if yes.button("Confirm Clear All", key=key + "_confirm"):
                try:
                    if control.queue is None:
                        control.queue = SaveQueue(scope, workflow, control.head.revision)
                    control.queue.clear()
                    control.clearing = True
                    st.rerun()
                except (LibraryError, OSError):
                    st.error("This working copy could not be cleared. Your current edits remain here.")
            if no.button("Cancel", key=key + "_cancel"):
                control.confirm_clear = False
                st.rerun()
    # Poll only while a write or clear is in flight, or an error needs showing.
    # An idle 3-second fragment reran forever and kept the page visibly busy.
    control.watching = _needs_watch(control)
    if control.watching:
        _watch(control)
    return control


def _needs_watch(control: Controls) -> bool:
    if control.queue is None:
        return False
    status = control.queue.status()
    return bool(status.pending or status.error is not None or control.clearing)


def save_on_leave(control: Controls | None, leaving: bool) -> None:
    """Leaving a form page saves it, as the Save button would.

    Never over a saved copy that was not resumed: Save is disabled then too.
    """
    if control is None or not leaving or control.clearing:
        return
    if control.head.active and not control.active:
        return
    control.request_save = True


def end(control: Controls | None) -> None:
    """Commit opt-in before showing active recovery; queue subsequent edits."""
    if control is None or control.clearing or not (control.active or control.request_save):
        return
    if control.queue is not None and control.queue.status().error is not None:
        return
    try:
        if control.workflow == "purchase":
            from app.purchase_saved_work import capture
            from app.workflow_state import preserve_po_draft
            preserve_po_draft(st.session_state)
        else:
            from app.expense_saved_work import capture
            from app.expense_ui import preserve_expense_draft_state
            preserve_expense_draft_state()
        metadata, files = capture(st.session_state)
        fingerprint = _fingerprint(metadata)
        if not control.active:
            # The first click is the opt-in boundary. Do not report an active
            # working copy or expose Clear All until the first head is published.
            # No background worker is needed to reopen immediately afterwards.
            record = store.save(control.scope, control.workflow, metadata, files,
                                expected_revision=control.head.revision)
            control.head = store.SavedHead(record.revision, True)
            control.queue = SaveQueue(control.scope, control.workflow, record.revision)
            control.fingerprint = fingerprint
            control.active = True
            control.request_save = False
            st.rerun()
        if fingerprint != control.fingerprint:
            assert control.queue is not None
            control.queue.submit(metadata, files)
            control.fingerprint = fingerprint
            if not control.watching:
                # Report a failed background write without waiting for the
                # next edit; the watcher stops polling on the next full run.
                control.watching = True
                _watch(control)
        control.request_save = False
    except store.SaveConflict:
        control.request_save = False
        st.error("Another copy changed this saved work. Your current edits are not saved; keep this page open to compare them.")
    except (LibraryError, OSError):
        control.request_save = False
        st.error("The latest work is not saved yet. Keep this page open and try Save again.")
