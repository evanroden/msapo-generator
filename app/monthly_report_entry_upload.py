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
from pathlib import Path

import streamlit as st

from app import monthly_report_entry_pending as pending
from app import monthly_report_library as library
from app.monthly_report_import_ui import _stage, _DirectoryHandle
from app.monthly_report_upload_guidance import starting_upload_options
from app.monthly_report_start_import import (
    GENERAL_SITE_WORDS, _words, authoritative_cover_lines, cover_group, cover_site_names, mentioned_periods,
)
from app.monthly_report_start_ui import site_choices
from app.monthly_report_starting_errors import starting_docx_failure_notice


ENTRY_STAGE = "report_entry_stage"
ENTRY_COMMITTED = "report_entry_committed_digest"
ENTRY_EPOCH = "report_entry_upload_epoch"
ENTRY_UPLOAD_KEY = "report_entry_upload"
ENTRY_FILENAME = "report_entry_filename"
ENTRY_TOKEN = "report_entry_browser_token"
PUBLISH_FAILED = ("This browser could not keep a recovery copy of the report, so it was "
                  "not loaded. Saved reports were not changed. Retry the analysis.")
_UNRECOVERABLE = ("Your earlier starting-report upload could not be recovered; "
                  "its staged copy is unavailable. Choose the Word report again. "
                  "Saved reports were not changed.")
# The durable rejection this session recorded or recovered.
FAILED_ATTEMPT = "report_entry_failed_attempt"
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


def entry_surface_needed(last_profile, browser_token) -> bool:
    """Whether the first-use entry surface must mount this run.

    First-use intake normally stops applying once this browser has a
    remembered report, but it must never stop applying while an upload
    is unprocessed: remembering the report's preferences can land in the
    very run that delivers the picked file, and unmounting the uploader
    then discards the file before staging ever reads it — the upload
    vanishes silently. A picked-or-cleared file (ENTRY_CHANGED), a staged
    review, a durable pending record, or an undismissed rejection each
    keep the surface mounted until render_first_upload settles them.
    """
    return (not bool(last_profile)
            or bool(st.session_state.get(ENTRY_STAGE))
            or pending.pending_exists(browser_token)
            or bool(st.session_state.get(ENTRY_CHANGED))
            or bool(st.session_state.get("report_entry_failed_digest")))


# Site names made only of such words ("Hospital", "Rehab") exist in one
# account's list, but stand on the cover of any other account's report too.
_PLAIN_WORDS = GENERAL_SITE_WORDS | {
    "administration", "arts", "care", "embrace", "main", "oncology", "plaza", "rehab",
    "residency", "specialty", "valley", "north", "south", "east", "west",
}


def inferred_contracts(inspection, contracts):
    """Accounts this cover names through their sites; the page suggests only a single one.

    A site's name has to identify its account. The longest name wins, because
    one account's site "Hospital" is part of most other sites' names, and a
    name of plain words alone counts only beside its account's own name. The
    account's own name decides when the cover names no site at all.
    """
    cover = " " + _words("\n".join(authoritative_cover_lines(inspection))) + " "
    named = {}
    for contract in contracts:
        profiles = library.list_profiles(contract)
        named[contract] = {term for _, term in cover_site_names(inspection, site_choices(contract, profiles))}
        group = cover_group(inspection, contract, profiles)
        if group is not None:
            named[contract].add(_words(group.title))

    def identifies(contract, term):
        if set(term.split()) <= _PLAIN_WORDS and " " + _words(contract) + " " not in cover:
            return False
        return not any(term != longer and " " + term + " " in " " + longer + " "
                       for other, terms in named.items() if other != contract for longer in terms)

    return (tuple(contract for contract in contracts if any(identifies(contract, term) for term in named[contract]))
            or tuple(contract for contract in contracts
                     if " " in _words(contract) and " " + _words(contract) + " " in cover))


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
    digests = _owned_records(prior)
    st.session_state[ENTRY_EPOCH] = st.session_state.get(ENTRY_EPOCH, 0) + 1
    for key in (ENTRY_COMMITTED, ENTRY_FILENAME, ENTRY_RECOVERED, ENTRY_CHANGED,
                "report_entry_failed_digest", "report_entry_failed_notice",
                FAILED_ATTEMPT):
        st.session_state.pop(key, None)
    _retire_stage(prior)
    # A stage-less pending record (a persisted rejection) has no handle to
    # retire; retire this session's record through the token it rendered
    # with. Another tab's newer record and stage stay.
    _retire_records(st.session_state.get(ENTRY_TOKEN, ""), digests)


def _owned_records(stage):
    """The exact durable records this session's upload may have published:
    its stage (by digest and stage path) and its rejection (by attempt)."""
    records = []
    failed = st.session_state.get("report_entry_failed_digest")
    if failed:
        records.append((failed, None, st.session_state.get(FAILED_ATTEMPT)))
    if stage is not None:
        records.append((stage[2].sha256, stage[1], None))
    return records


def _retire_records(token, records):
    if token:
        for digest, source, attempt in records:
            pending.retire_record(token, digest, source=source, attempt=attempt)


def retire_committed_pending(digest, source):
    """Drop the durable record after its staged source was imported."""
    token = st.session_state.get(ENTRY_TOKEN, "")
    if token:
        pending.retire_committed(token, digest, source)


def _file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _record_references(token, source) -> bool:
    """Whether the durable record still points at this staged original."""
    record = pending.read_pending(token)
    if record is None or not record.get("source"):
        return False
    directory = pending.pending_directory(token)
    if directory is None:
        return False
    try:
        relative = Path(source).relative_to(directory).as_posix()
    except ValueError:
        return False
    return record["source"] == relative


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
        st.session_state[FAILED_ATTEMPT] = record.get("attempt")
        st.session_state[ENTRY_FILENAME] = record["filename"]
        return False
    path = pending.pending_source(token, record)
    try:
        if path is None or _file_digest(path) != record["digest"]:
            raise ValueError("staged original unavailable")
    except (ValueError, OSError):
        # The record's own original is missing or changed: retire exactly
        # that record and its stage; another tab's record stays.
        pending.retire_record(token, record["digest"], source=record["source"],
                              attempt=record.get("attempt"), stage=True)
        st.warning(_UNRECOVERABLE)
        return False
    copy = None
    try:
        # Another tab may still be reviewing the original stage, so this
        # session reviews its own copy and owns only that copy's directory.
        copy = pending.adopt_copy(token, record)
        if copy is None or _file_digest(copy) != record["digest"]:
            raise OSError("staged original unavailable")
        from app.monthly_report_import import inspect_docx_recovering
        inspection = inspect_docx_recovering(copy)
    except ValueError as exc:
        # The staged original is intact but the report itself is rejected
        # (for example it expands past the size limit): the named rejection
        # becomes the durable record, exactly as a live rejection would, so
        # it survives reloads instead of vanishing with the lost session.
        notice = starting_docx_failure_notice(exc)
        attempt = None
        if copy is not None:
            try:
                attempt = pending.record_rejected(token, digest=record["digest"],
                                                  filename=record["filename"], notice=notice, source=copy)
            except OSError:
                # Publication failed; keep the bytes only while the record
                # still references them, so a later session can retry the
                # recovery. If another tab superseded this attempt, the
                # record points elsewhere and the copy is orphaned: drop it.
                if not _record_references(token, copy):
                    shutil.rmtree(copy.parent, ignore_errors=True)
            else:
                shutil.rmtree(copy.parent, ignore_errors=True)
        st.session_state["report_entry_failed_digest"] = record["digest"]
        st.session_state["report_entry_failed_notice"] = notice
        st.session_state[FAILED_ATTEMPT] = attempt
        st.session_state[ENTRY_FILENAME] = record["filename"]
        st.warning(notice)
        return False
    except OSError:
        if copy is not None:
            shutil.rmtree(copy.parent, ignore_errors=True)
            pending.retire_record(token, record["digest"], source=copy)
        st.warning(_UNRECOVERABLE)
        return False
    st.session_state[ENTRY_STAGE] = (_DirectoryHandle(copy.parent), copy, inspection)
    st.session_state[ENTRY_FILENAME] = record["filename"]
    st.session_state[ENTRY_RECOVERED] = record["digest"]
    st.session_state.pop(ENTRY_COMMITTED, None)
    st.session_state.pop("report_entry_failed_digest", None)
    st.session_state.pop("report_entry_failed_notice", None)
    st.session_state.pop(FAILED_ATTEMPT, None)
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
    st.caption("Optional: add last month's or an unfinished Word report. The original stays unchanged.")
    upload = st.file_uploader("Starting report", type=["docx"],
        key=entry_upload_key(), on_change=_mark_uploader_changed,
        **starting_upload_options())
    prior = st.session_state.get(ENTRY_STAGE)
    if upload is None:
        user_cleared = bool(st.session_state.pop(ENTRY_CHANGED, False))
        if user_cleared:
            # Removing the picker's file is a deliberate selection boundary:
            # retire its unsaved review and durable record with it.
            digests = _owned_records(prior)
            _retire_stage(prior)
            _retire_records(token, digests)
            st.session_state.pop(ENTRY_COMMITTED, None)
            st.session_state.pop(ENTRY_STAGE, None)
            st.session_state.pop(ENTRY_FILENAME, None)
            st.session_state.pop(ENTRY_RECOVERED, None)
            st.session_state.pop("report_entry_failed_digest", None)
            st.session_state.pop("report_entry_failed_notice", None)
            st.session_state.pop(FAILED_ATTEMPT, None)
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
                    digests = _owned_records(dismissed)
                    _retire_stage(dismissed)
                    st.session_state.pop(ENTRY_RECOVERED, None)
                    st.session_state.pop("report_entry_failed_digest", None)
                    st.session_state.pop("report_entry_failed_notice", None)
                    st.session_state.pop(FAILED_ATTEMPT, None)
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
            st.caption(f"Source month: {source_period[0]}-{source_period[1]:02d}. Check your new report month below.")
        return None, prior, contracts
    st.session_state.pop(ENTRY_CHANGED, None)
    from app.monthly_report_streamed_upload import upload_sha256
    try:
        digest = upload_sha256(upload)
    except (OSError, ValueError):
        st.warning("The selected report could not be read. Choose the file again to retry.")
        return upload, None, ()
    if digest == st.session_state.get(ENTRY_COMMITTED):
        return upload, None, ()
    if prior is None or prior[2].sha256 != digest:
        failed = st.session_state.get("report_entry_failed_digest")
        retry = failed == digest and st.button("Retry report analysis",
            key="report_entry_retry")
        if failed != digest or retry:
            filename = getattr(upload, "name", "Uploaded Word report")
            directory, published = None, None
            before = pending.read_pending(token) if token else None
            try:
                with st.spinner("Reading the report and identifying its sites…"):
                    directory = pending.stage_directory(token)
                    if directory is not None:
                        # Publish the durable record before the heavy read:
                        # a run lost during inspection (a restart, a dropped
                        # session) then still leaves a recoverable upload
                        # instead of a silent disappearance. The inspection
                        # runs after publication; its failure replaces the
                        # staged record with the named rejection below.
                        handle, path, _ = _stage(upload, directory=directory,
                                                 inspect=False)
                        try:
                            pending.record_staged(token, digest=digest,
                                                  filename=filename, source=path)
                        except (OSError, ValueError):
                            handle.cleanup()
                            st.session_state["report_entry_failed_digest"] = digest
                            st.session_state["report_entry_failed_notice"] = PUBLISH_FAILED
                            st.session_state[FAILED_ATTEMPT] = None
                            st.session_state[ENTRY_FILENAME] = filename
                            st.rerun()
                        published = path
                        from app.monthly_report_import import inspect_docx_recovering
                        staged = (handle, path, inspect_docx_recovering(path))
                    else:
                        staged = _stage(upload)
            except (ValueError, OSError) as exc:
                notice = starting_docx_failure_notice(exc)
                diagnostic = type(exc).__name__
                cause = exc.__cause__
                if cause is not None:
                    diagnostic += f" caused by {type(cause).__name__}"
                    errno_value = getattr(cause, "errno", None)
                    if errno_value is not None:
                        diagnostic += f" errno={errno_value}"
                st.session_state["report_entry_failed_digest"] = digest
                st.session_state["report_entry_failed_notice"] = notice
                st.session_state[ENTRY_FILENAME] = filename
                attempt = None
                if token:
                    try:
                        attempt = pending.record_rejected(token, digest=digest,
                                                          filename=filename, notice=notice,
                                                          source=published, expected=before,
                                                          diagnostic=diagnostic)
                    except OSError:
                        # Publication failed; preserve the stage only while
                        # the record still references it, so another session
                        # can retry. A superseded stage is orphaned: drop it.
                        if (directory is not None and published is not None
                                and not _record_references(token, published)):
                            shutil.rmtree(directory, ignore_errors=True)
                    else:
                        if directory is not None:
                            shutil.rmtree(directory, ignore_errors=True)
                st.session_state[FAILED_ATTEMPT] = attempt
            else:
                st.session_state[ENTRY_STAGE] = staged
                st.session_state[ENTRY_FILENAME] = filename
                st.session_state.pop(ENTRY_COMMITTED, None)
                st.session_state.pop(ENTRY_RECOVERED, None)
                st.session_state.pop("report_entry_failed_digest", None)
                st.session_state.pop("report_entry_failed_notice", None)
                st.session_state.pop(FAILED_ATTEMPT, None)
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
        st.session_state.pop(FAILED_ATTEMPT, None)
        if rejected and token:
            # Choosing the retained report again replaces the durable
            # rejection too, so a fresh session recovers this review, not
            # the rejected file, and a later import can retire the record.
            filename = getattr(upload, "name", "Uploaded Word report")
            st.session_state[ENTRY_FILENAME] = filename
            try:
                pending.record_staged(token, digest=digest, filename=filename, source=prior[1])
            except (OSError, ValueError):
                pass  # A session-only stage has no durable record to point at.
    if prior is None or prior[2].sha256 != digest:
        return upload, None, ()
    contracts = inferred_contracts(prior[2], contracts)
    periods = mentioned_periods("\n".join(prior[2].title_candidates))
    source_period = (next(iter(periods)) if len(periods) == 1 else None)
    if source_period:
        st.caption(f"Source month: {source_period[0]}-{source_period[1]:02d}. Check your new report month below.")
    return upload, prior, contracts
