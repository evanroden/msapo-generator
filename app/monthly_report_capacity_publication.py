"""Durable outcome receipts for a Starting Report's capacity publication.

The report save happens before the reusable-capacity write. A pending attempt
is included in that save; a separate immutable, source-bound receipt records
the later outcome without replaying or overwriting the import transaction.
"""
from __future__ import annotations

from hashlib import sha256
from itertools import islice
import re

from app import monthly_report_library as library


_ATTEMPT = re.compile(r"[0-9a-f]{32}\Z")
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_STATES = frozenset({"updated", "unchanged", "failed", "unmatched"})


def _review(value, folder, profile, period):
    digest = value.get("import_review", "")
    if not isinstance(digest, str) or not _SHA.fullmatch(digest):
        return None, None
    if "import_source_view" in value:
        review = value.get("import_source_view_review")
    else:
        review = library._read(folder / "imports" / (digest + ".json"))
    if (not isinstance(review, dict) or review.get("schema") != 1
            or review.get("sha256") != digest):
        raise library.LibraryError("The saved Starting Report review does not match its original.")
    if review.get("period") != period.key:
        return None, None
    if "import_source_view" in value and "capacity_feed_attempt" in review:
        library._saved_source_view(value, folder, profile.contract, profile.key,
                                   period, digest, None, head=True, discover=True)
    return digest, review


def _receipt_path(folder, digest, attempt, receipt_digest):
    return folder / "imports" / (digest + "." + attempt + "." + receipt_digest + ".capacity-feed.json")


def _matching_receipts(folder, digest, attempt):
    pattern = digest + "." + attempt + ".*.capacity-feed.json"
    return tuple(islice((folder / "imports").glob(pattern), 2))


def record_capacity_feed_outcome(profile, period, digest, revision, attempt, *, state, notice=""):
    """Write one result only if the exact saved review is still current."""
    if (not isinstance(digest, str) or not _SHA.fullmatch(digest)
            or not isinstance(attempt, str) or not _ATTEMPT.fullmatch(attempt)
            or type(revision) is not int or revision < 1 or state not in _STATES
            or not isinstance(notice, str) or len(notice) > 4000
            or (state in {"failed", "unmatched"}) != bool(notice)):
        raise ValueError("The capacity publication outcome is invalid.")
    folder = library._profile_path(profile.contract, profile.key)
    with library._locked(folder):
        manifest = library._read(folder / "manifest.json")
        library._expected(manifest, revision)
        saved_digest, review = _review(manifest, folder, profile, period)
        if (saved_digest != digest or review is None
                or review.get("capacity_feed_attempt") != attempt):
            raise library.RevisionConflict(
                "The Starting Report review changed before the capacity outcome was recorded.")
        from app.monthly_report_import import MAX_DOCX_BYTES
        from app.monthly_report_source_view_runtime import _file_digest
        original = folder / "imports" / (digest + ".docx")
        if _file_digest(original, MAX_DOCX_BYTES) != digest:
            raise library.LibraryError("The saved Starting Report original changed before the capacity outcome was recorded.")
        receipt = {
            "schema": 1, "contract": profile.contract, "profile_key": profile.key,
            "period": period.key, "source_sha256": digest, "attempt": attempt,
            "state": state, "notice": notice,
        }
        raw = library._json(receipt)
        target = _receipt_path(folder, digest, attempt, sha256(raw).hexdigest())
        matches = _matching_receipts(folder, digest, attempt)
        if matches and matches != (target,):
            raise library.LibraryError("This capacity publication attempt already has another outcome.")
        library._immutable_receipt(target, raw)


def saved_capacity_feed_outcome(profile, period):
    """Read the current import's result, or an explicit pending state after interruption."""
    folder = library._profile_path(profile.contract, profile.key)
    manifest_path = folder / "manifest.json"
    if not manifest_path.exists():
        return None
    with library._locked(folder):
        manifest = library._read(manifest_path)
        digest, review = _review(manifest, folder, profile, period)
        if review is None or "capacity_feed_attempt" not in review:
            return None
        attempt = review["capacity_feed_attempt"]
        if not isinstance(attempt, str) or not _ATTEMPT.fullmatch(attempt):
            raise library.LibraryError("The saved capacity publication attempt is invalid.")
        matches = _matching_receipts(folder, digest, attempt)
        if not matches:
            return {"state": "pending", "notice": ""}
        if len(matches) != 1:
            raise library.LibraryError("The saved capacity publication outcome is ambiguous.")
        path = matches[0]
        if path.is_symlink():
            raise library.LibraryError("The saved capacity publication outcome is not a regular receipt.")
        receipt, raw = library._read_with_bytes(path)
        if path != _receipt_path(folder, digest, attempt, sha256(raw).hexdigest()):
            raise library.LibraryError("The saved capacity publication outcome changed.")
        expected = {
            "schema": 1, "contract": profile.contract, "profile_key": profile.key,
            "period": period.key, "source_sha256": digest, "attempt": attempt,
            "state": receipt.get("state"), "notice": receipt.get("notice"),
        }
        if (receipt != expected or receipt["state"] not in _STATES
                or not isinstance(receipt["notice"], str) or len(receipt["notice"]) > 4000
                or (receipt["state"] in {"failed", "unmatched"}) != bool(receipt["notice"])):
            raise library.LibraryError("The saved capacity publication outcome is invalid.")
        return {"state": receipt["state"], "notice": receipt["notice"]}


def render_saved_capacity_feed_audit(profile, period):
    """Make a prior incomplete outcome available in the capacity editor."""
    import streamlit as st
    from app.monthly_report_render_jobs import RenderBusy

    try:
        outcome = saved_capacity_feed_outcome(profile, period)
    except (ValueError, OSError, RenderBusy):
        st.caption("The saved Starting report capacity record could not be read. Reusable capacity is unchanged.")
        return
    if outcome is None or outcome["state"] not in {"pending", "failed", "unmatched"}:
        return
    with st.expander("Starting report capacity record"):
        st.caption("This records the result at import time; later capacity corrections are separate.")
        if outcome["state"] == "pending":
            st.warning("The saved import does not confirm its reusable-capacity result. Check the shared capacity values.")
        else:
            st.warning(outcome["notice"])
