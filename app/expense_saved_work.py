"""Versioned, explicit codec for the Expense working-copy storage boundary.

Call only after the normal expense mirror has collected delivered widget input.
This module does not publish or restore a live session by itself.
"""
from __future__ import annotations

from dataclasses import asdict, fields
from datetime import date
import hashlib
import math
from collections.abc import Mapping

from app.monthly_report_library import LibraryError
from app.receipt_analyzer import ReceiptAnalysis, ReceiptLineItem

_DENIED = ("receipt_uploader", "receipt_files", "receipt_analysis", "receipt_error",
           "analysis_jobs", "preview_", "generated_", "draft_snapshot", "active_receipt_ids",
           "clear_report", "generate_expense_package", "remove_receipt", "retry_receipt",
           "_error", "_recalled", "restored_without_uploader")
_ANALYSIS_FIELDS = {field.name for field in fields(ReceiptAnalysis)}
_STRING_FIELDS = _ANALYSIS_FIELDS - {"transaction_date", "review_notes", "line_items"}


def _field_key(key):
    return (isinstance(key, str) and key.startswith("expense_") and len(key) <= 512
            and not any(fragment in key for fragment in _DENIED))


def _encode_value(value):
    if type(value) is date:
        return {"type": "date", "value": value.isoformat()}
    if value is None or type(value) in (str, bool, int):
        return {"type": "primitive", "value": value}
    if type(value) is float and math.isfinite(value):
        return {"type": "primitive", "value": value}
    raise LibraryError("An expense field cannot be saved safely.")


def _decode_value(value):
    if not isinstance(value, dict) or set(value) != {"type", "value"}:
        raise LibraryError("A saved expense field is invalid.")
    if value["type"] == "date" and isinstance(value["value"], str):
        try:
            parsed = date.fromisoformat(value["value"])
            if parsed.isoformat() == value["value"]:
                return parsed
        except ValueError:
            pass
    if value["type"] == "primitive":
        raw = value["value"]
        if raw is None or type(raw) in (str, bool, int) or type(raw) is float and math.isfinite(raw):
            return raw
    raise LibraryError("A saved expense field is invalid.")


def _encode_analysis(analysis):
    if not isinstance(analysis, ReceiptAnalysis):
        raise LibraryError("A receipt's analysis is not ready to save.")
    raw = asdict(analysis)
    raw["transaction_date"] = analysis.transaction_date.isoformat() if analysis.transaction_date else None
    raw["line_items"] = list(raw["line_items"])
    _decode_analysis(raw)  # Validate exactly what will be restored.
    return raw


def _decode_analysis(value):
    if not isinstance(value, dict) or set(value) != _ANALYSIS_FIELDS:
        raise LibraryError("A saved receipt analysis is invalid.")
    if any(not isinstance(value[k], str) for k in _STRING_FIELDS):
        raise LibraryError("A saved receipt analysis is invalid.")
    when = value["transaction_date"]
    if when is not None:
        try:
            parsed = date.fromisoformat(when)
            if parsed.isoformat() != when:
                raise ValueError
            when = parsed
        except (TypeError, ValueError):
            raise LibraryError("A saved receipt date is invalid.") from None
    notes, lines = value["review_notes"], value["line_items"]
    if (not isinstance(notes, list) or any(not isinstance(note, str) for note in notes)
            or not isinstance(lines, list) or any(not isinstance(line, dict)
            or set(line) != {"description", "amount"}
            or any(not isinstance(v, str) for v in line.values()) for line in lines)):
        raise LibraryError("A saved receipt analysis is invalid.")
    return ReceiptAnalysis(**{**value, "transaction_date": when,
                              "line_items": tuple(ReceiptLineItem(**line) for line in lines)})


def capture(state: Mapping) -> tuple[dict, dict[str, bytes]]:
    """Capture mirrored edits, unchanged receipts, and completed analysis.

    Refuse pending or unrecorded reads: they cannot be represented as a saved
    outcome and must not silently trigger another paid analysis on reopen.
    """
    snapshot = state.get("expense_draft_snapshot", {})
    uploads = state.get("expense_receipt_files", [])
    jobs = state.get("expense_analysis_jobs", {})
    if not isinstance(snapshot, dict) or not isinstance(uploads, (list, tuple)) or not isinstance(jobs, dict):
        raise LibraryError("The expense working copy is not ready to save.")
    if any(not _field_key(key) for key in snapshot):
        raise LibraryError("An expense field is not eligible for recovery.")
    encoded = {key: _encode_value(value) for key, value in snapshot.items()}
    attachments, receipts = {}, []
    for entry in uploads:
        if not isinstance(entry, (tuple, list)) or len(entry) != 3:
            raise LibraryError("An expense original is invalid.")
        name, raw, mime = entry
        if (not isinstance(name, str) or not name or len(name) > 255 or not isinstance(mime, str)
                or len(mime) > 128 or not isinstance(raw, bytes)):
            raise LibraryError("An expense original is invalid.")
        digest = hashlib.sha256(raw).hexdigest()
        key = "receipt-" + digest
        if key in attachments:
            raise LibraryError("Duplicate receipt originals need review before saving.")
        if digest in jobs:
            raise LibraryError("Wait for receipt reading to finish before saving.")
        analysis = state.get("expense_receipt_analysis_" + digest)
        error = state.get("expense_receipt_error_" + digest)
        if analysis is None and not error:
            raise LibraryError("Receipt reading has not finished; keep this page open and retry.")
        attachments[key] = raw
        receipts.append({"id": digest, "name": name, "mime": mime,
                         "analysis": _encode_analysis(analysis) if analysis is not None else None,
                         "reading_failed": analysis is None})
    return {"kind": "expense-work-v1", "fields": encoded, "receipts": receipts}, attachments


def restore(metadata: dict, attachments: dict[str, bytes]) -> dict:
    """Validate a complete saved packet before returning any session state."""
    if (not isinstance(metadata, dict) or set(metadata) != {"kind", "fields", "receipts"}
            or metadata["kind"] != "expense-work-v1" or not isinstance(metadata["fields"], dict)
            or not isinstance(metadata["receipts"], list) or not isinstance(attachments, dict)):
        raise LibraryError("The saved expense working copy is invalid.")
    if any(not _field_key(key) for key in metadata["fields"]):
        raise LibraryError("A saved expense field is invalid.")
    snapshot = {key: _decode_value(value) for key, value in metadata["fields"].items()}
    result = {"expense_draft_snapshot": snapshot}
    uploads, expected = [], set()
    for receipt in metadata["receipts"]:
        if (not isinstance(receipt, dict) or set(receipt) != {"id", "name", "mime", "analysis", "reading_failed"}
                or not isinstance(receipt["id"], str) or len(receipt["id"]) != 64
                or not isinstance(receipt["name"], str) or not receipt["name"] or len(receipt["name"]) > 255
                or not isinstance(receipt["mime"], str) or len(receipt["mime"]) > 128
                or type(receipt["reading_failed"]) is not bool):
            raise LibraryError("A saved receipt is invalid.")
        key = "receipt-" + receipt["id"]
        raw = attachments.get(key)
        if key in expected or not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != receipt["id"]:
            raise LibraryError("A saved receipt original failed its integrity check.")
        expected.add(key)
        if receipt["reading_failed"]:
            if receipt["analysis"] is not None:
                raise LibraryError("A saved receipt reading status is invalid.")
            result["expense_receipt_error_" + receipt["id"]] = "Receipt reading was not completed. Retry if needed."
        else:
            result["expense_receipt_analysis_" + receipt["id"]] = _decode_analysis(receipt["analysis"])
        uploads.append((receipt["name"], raw, receipt["mime"]))
    if set(attachments) != expected:
        raise LibraryError("The saved receipt list does not match its originals.")
    result["expense_receipt_files"] = uploads
    return result
