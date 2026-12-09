"""One first-use starting-report upload before contract and site choices.

The original stays in an isolated temporary import until the existing native
starting-report review explicitly commits it. Cover names are *suggestions*,
not authority to waive site or period review.

Staging is bounded to its own script run: the alternate picker ends its
staging run with a rerun, and this picker does the same, so a large upload
never shares a run with the full editor render that follows it. The staged
original (or the named rejection) is also recorded durably for this browser,
so a session lost mid-review re-offers the review instead of discarding the
upload silently.
"""
import hashlib
import shutil

import streamlit as st

from app import monthly_report_entry_pending as pending
from app import monthly_report_library as library
from app.monthly_report_import_ui import _stage, _DirectoryHandle
from app.monthly_report_upload_guidance import starting_upload_options
from app.monthly_report_start_import import source_sites, mentioned_periods
from app.monthly_report_start_ui import site_choices
from app.monthly_report_starting_errors import starting_docx_failure_notice


ENTRY_STAGE = "report_entry_stage"
ENTRY_COMMITTED = "report_entry_committed_digest"
ENTRY_EPOCH = "report_entry_upload_epoch"
ENTRY_UPLOAD_KEY = "report_entry_upload"
ENTRY_FILENAME = "report_entry_filename"
ENTRY_TOKEN = "report_entry_browser_token"
ENTRY_RECOVERED = "report_entry_recovered_digest"
ENTRY_CHANGED = "report_entry_uploader_user_changed"


def _mark_uploader_changed():
    # Streamlit fires this only for a user's choose/clear action. A run that
    # merely loses the widget's bytes (reconnect resync, superseded runner)
    # does not, and must not cancel a pending review.
    st.session_state[ENTRY_CHANGED] = True


def entry_upload_key():
    """The first-use picker's key; removal rotates it, since Streamlit cannot
    assign an empty value to a file uploader."""
    epoch = st.session_state.get(ENTRY_EPOCH, 0)
    return ENTRY_UPLOAD_KEY + (f"_v{epoch}" if epoch else "")


def inferred_contracts(inspection, contracts):
    """Only unique known cover-site membership may suggest an account."""
    matches = []
    for contract in contracts:
        options = site_choices(contract, library.list_profiles(contract))
        if source_sites(inspection, options):
            matches.append(contract)
    return tuple(matches)


def _retire_stage(stage):
    if stage is None:
        return
    # Other per-site review keys can still reference the same temporary path.
    # Retire those pointers before deleting its immutable staged bytes.
    for key in tuple(st.session_state):
        if key.startswith("report_setup_") and key.endswith("_stage") and st.session_state[key] is stage:
            st.session_state.pop(key, None)
    if stage[0] is not None:
        stage[0].cleanup()


def remove_entry_upload():
    """Retire the first-use upload: its stage, every review pointing at that
    stage, its temporary bytes and the picker itself. Saved reports are never
    touched."""
    prior = st.session_state.pop(ENTRY_STAGE, None)
    digests = _owned_digests(prior)
    st.session_state[ENTRY_EPOCH] = st.session_state.get(ENTRY_EPOCH, 0) + 1
    for key in (ENTRY_COMMITTED, ENTRY_FILENAME, ENTRY_RECOVERED, ENTRY_CHANGED,
                "report_entry_failed_digest", "report_entry_failed_notice"):
        st.session_state.pop(key, None)
    _retire_stage(prior)
    # A stage-less pending record (a persisted rejection) has no handle to
    # retire; retire this session's record through the token it rendered
    # with. Another tab's newer record and stage stay.
    _retire_records(st.session_state.get(ENTRY_TOKEN, ""), digests)


def _owned_digests(stage):
    """The digests this session's upload may have recorded durably."""
    digests = {st.session_state.get("report_entry_failed_digest")}
    if stage is not None:
        digests.add(stage[2].sha256)
    return digests - {None}


def _retire_records(token, digests):
    if token:
        for digest in digests:
            pending.retire_record(token, digest)


def retire_committed_pending(digest):
    """Drop the durable record after its staged source was imported."""
    token = st.session_state.get(ENTRY_TOKEN, "")
    if token:
        pending.retire_committed(token, digest)


def _file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _restore_pending(token):
    """Re-offer a durable pending review/rejection this session has not seen.

    Returns True when a staged review was restored into session state. A
    record whose staged original is missing or changed is cleared and named,
    never silently dropped.
    """
    record = pending.read_pending(token)
    if record is None:
        return False
    if record["notice"]:
        st.session_state["report_entry_failed_digest"] = record["digest"]
        st.session_state["report_entry_failed_notice"] = record["notice"]
        st.session_state[ENTRY_FILENAME] = record["filename"]
        return False
    path = pending.pending_source(token, record)
    directory = pending.pending_directory(token)
    try:
        if path is None or _file_digest(path) != record["digest"]:
            raise ValueError("staged original unavailable")
        from app.monthly_report_import import inspect_docx
        inspection = inspect_docx(path)
    except (ValueError, OSError):
        pending.retire_record(token, record["digest"], stage=True)
        st.warning("Your earlier starting-report upload could not be recovered; "
                   "its staged copy is unavailable. Choose the Word report again. "
                   "Saved reports were not changed.")
        return False
    # The handle owns only this stage's directory (legacy records staged
    # directly in the token directory keep that directory as their owner).
    owner = path.parent if path.parent != directory else directory
    st.session_state[ENTRY_STAGE] = (_DirectoryHandle(owner), path, inspection)
    st.session_state[ENTRY_FILENAME] = record["filename"]
    st.session_state[ENTRY_RECOVERED] = record["digest"]
    st.session_state.pop(ENTRY_COMMITTED, None)
    st.session_state.pop("report_entry_failed_digest", None)
    st.session_state.pop("report_entry_failed_notice", None)
    return True


def render_first_upload(field, contracts, browser_token=""):
    """Return (widget file, staged original, uniquely inferred contract).

    A fresh user can upload first. A valid upload is parsed on selection, not
    after an additional Analyze button. A rejected replacement never imports
    the prior staged source, and an unchanged upload is not parsed twice.
    """
    if browser_token:
        st.session_state[ENTRY_TOKEN] = browser_token
    token = browser_token or st.session_state.get(ENTRY_TOKEN, "")
    st.subheader("Start with a report")
    st.caption("Upload last month's Word report or a partly finished report for this month. The source stays unchanged.")
    upload = st.file_uploader("Starting report", type=["docx"],
        key=entry_upload_key(), on_change=_mark_uploader_changed,
        **starting_upload_options())
    prior = st.session_state.get(ENTRY_STAGE)
    if upload is None:
        user_cleared = bool(st.session_state.pop(ENTRY_CHANGED, False))
        if user_cleared:
            # Removing the picker's file is a deliberate selection boundary:
            # retire its unsaved review and durable record with it.
            digests = _owned_digests(prior)
            _retire_stage(prior)
            _retire_records(token, digests)
            st.session_state.pop(ENTRY_COMMITTED, None)
            st.session_state.pop(ENTRY_STAGE, None)
            st.session_state.pop(ENTRY_FILENAME, None)
            st.session_state.pop(ENTRY_RECOVERED, None)
            st.session_state.pop("report_entry_failed_digest", None)
            st.session_state.pop("report_entry_failed_notice", None)
            return None, None, ()
        if prior is None and token:
            _restore_pending(token)
            prior = st.session_state.get(ENTRY_STAGE)
        failed = st.session_state.get("report_entry_failed_digest")
        if prior is not None and failed and failed != prior[2].sha256:
            # A rejected replacement outranks the earlier stage. Losing the
            # widget bytes is not a choice to go back to the earlier report,
            # so it is not offered for import until the user picks a file.
            prior = None
        if prior is None:
            if st.session_state.get("report_entry_failed_digest"):
                # A persisted rejection is surfaced, not silenced, even
                # though its bytes cannot be retried without the file.
                st.warning(st.session_state["report_entry_failed_notice"])
                st.caption("Choose the Word report again to retry its analysis.")
                if st.button("Dismiss this rejection", key="report_entry_dismiss_rejection"):
                    # This session's earlier stage goes with the rejection,
                    # never re-offered with deleted bytes; another tab's
                    # newer record and stage stay.
                    dismissed = st.session_state.pop(ENTRY_STAGE, None)
                    digests = _owned_digests(dismissed)
                    _retire_stage(dismissed)
                    st.session_state.pop(ENTRY_RECOVERED, None)
                    st.session_state.pop("report_entry_failed_digest", None)
                    st.session_state.pop("report_entry_failed_notice", None)
                    st.session_state.pop(ENTRY_FILENAME, None)
                    _retire_records(token, digests)
                    st.rerun()
                return None, None, ()
            return None, None, ()
        if st.session_state.get(ENTRY_RECOVERED) == prior[2].sha256:
            st.caption("Recovered your unfinished starting-report review from this browser. "
                       "Nothing was saved yet; finish the review below or remove the file.")
        contracts = inferred_contracts(prior[2], contracts)
        periods = mentioned_periods("\n".join(prior[2].title_candidates))
        source_period = (next(iter(periods)) if len(periods) == 1 else None)
        if source_period:
            st.caption(f"Detected source month: {source_period[0]}-{source_period[1]:02d}. Choose the month you are preparing below.")
        st.caption("File read. Detected sites and sections will be checked against the selected report before import.")
        return None, prior, contracts
    st.session_state.pop(ENTRY_CHANGED, None)
    digest = hashlib.sha256(upload.getvalue()).hexdigest()
    if digest == st.session_state.get(ENTRY_COMMITTED):
        return upload, None, ()
    if prior is None or prior[2].sha256 != digest:
        failed = st.session_state.get("report_entry_failed_digest")
        retry = failed == digest and st.button("Retry report analysis",
            key="report_entry_retry")
        if failed != digest or retry:
            filename = getattr(upload, "name", "Uploaded Word report")
            try:
                directory = None
                with st.spinner("Reading the report and identifying its sites…"):
                    directory = pending.stage_directory(token)
                    staged = (_stage(upload, directory=directory) if directory is not None
                              else _stage(upload))
            except (ValueError, OSError) as exc:
                if directory is not None:
                    shutil.rmtree(directory, ignore_errors=True)
                notice = starting_docx_failure_notice(exc)
                st.session_state["report_entry_failed_digest"] = digest
                st.session_state["report_entry_failed_notice"] = notice
                st.session_state[ENTRY_FILENAME] = filename
                if token:
                    pending.record_rejected(token, digest=digest,
                                            filename=filename, notice=notice)
            else:
                st.session_state[ENTRY_STAGE] = staged
                st.session_state[ENTRY_FILENAME] = filename
                st.session_state.pop(ENTRY_COMMITTED, None)
                st.session_state.pop(ENTRY_RECOVERED, None)
                st.session_state.pop("report_entry_failed_digest", None)
                st.session_state.pop("report_entry_failed_notice", None)
                if token:
                    pending.record_staged(token, digest=digest, filename=filename,
                                          source=staged[1])
                _retire_stage(prior)
                prior = staged
            # The staging outcome is committed; end this run here so the
            # review (or the named rejection) renders in a fresh run that
            # does not also carry the staging work, exactly like the
            # alternate picker's staging run.
            st.rerun()
        if st.session_state.get("report_entry_failed_digest") == digest:
            st.warning(st.session_state["report_entry_failed_notice"])
            if failed != digest:
                st.button("Retry report analysis", key="report_entry_retry")
            return upload, None, ()
    else:
        rejected = st.session_state.pop("report_entry_failed_digest", None)
        st.session_state.pop("report_entry_failed_notice", None)
        if rejected and token:
            # Choosing the retained report again replaces the durable
            # rejection too, so a fresh session recovers this review, not
            # the rejected file, and a later import can retire the record.
            filename = getattr(upload, "name", "Uploaded Word report")
            st.session_state[ENTRY_FILENAME] = filename
            try:
                pending.record_staged(token, digest=digest, filename=filename, source=prior[1])
            except ValueError:
                pass  # A session-only stage has no durable record to point at.
    if prior is None or prior[2].sha256 != digest:
        return upload, None, ()
    contracts = inferred_contracts(prior[2], contracts)
    periods = mentioned_periods("\n".join(prior[2].title_candidates))
    source_period = (next(iter(periods)) if len(periods) == 1 else None)
    if source_period:
        st.caption(f"Detected source month: {source_period[0]}-{source_period[1]:02d}. Choose the month you are preparing below.")
    st.caption("File read. Detected sites and sections will be checked against the selected report before import.")
    return upload, prior, contracts
