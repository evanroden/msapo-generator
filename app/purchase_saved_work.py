"""Versioned codec for a reviewed Purchase working copy; no live I/O."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, fields
import hashlib
import math

from app.monthly_report_library import LibraryError
from app.quote_analyzer import AIAssumption, QuoteAnalysis
from app.workflow_state import PASTE_MODE, UPLOAD_MODE

_FIELDS = {f.name for f in fields(QuoteAnalysis)}
_LIST_FIELDS = {"inclusions", "exclusions", "ai_assumptions"}
_REQUIRED_STRINGS = {"vendor_name", "project_description", "scope_of_work", "tax_status"}
_PREFIXES = ("contract_", "site_", "gsite_", "gsitetxt_", "cat_", "manualcost_",
             "gcat_", "gcost_", "asset_", "inc_", "exc_", "scope_", "desc_", "total_",
             "sub_", "tax_", "vendor_", "contact_", "cemail_", "instructions_",
             "requester_", "job_number_", "request_type_", "original_po_", "purchase_route_",
             "show_optional_", "quote_ref_")


def _analysis(value):
    if not isinstance(value, dict) or set(value) != _FIELDS:
        raise LibraryError("The saved quote analysis is invalid.")
    if any(not isinstance(value[k], str) for k in _REQUIRED_STRINGS):
        raise LibraryError("The saved quote analysis is invalid.")
    if any(value[k] is not None and not isinstance(value[k], str) for k in _FIELDS - _LIST_FIELDS):
        raise LibraryError("The saved quote analysis is invalid.")
    if any(not isinstance(value[k], list) or any(not isinstance(x, str) for x in value[k])
           for k in ("inclusions", "exclusions")):
        raise LibraryError("The saved quote analysis is invalid.")
    assumptions = value["ai_assumptions"]
    if (not isinstance(assumptions, list) or any(not isinstance(x, dict)
            or set(x) != {"text", "section"} or any(not isinstance(v, str) for v in x.values())
            for x in assumptions)):
        raise LibraryError("The saved quote analysis is invalid.")
    return QuoteAnalysis(**{**value, "ai_assumptions": [AIAssumption(**x) for x in assumptions]})


def _values(value, token):
    if not isinstance(value, dict):
        raise LibraryError("The purchase working fields are invalid.")
    for key, item in value.items():
        if (not isinstance(key, str) or len(key) > 512 or not (
                key in ("quote_input_mode", "pasted_quote_text")
                or token in key and key.startswith(_PREFIXES))):
            raise LibraryError("A purchase field is not eligible for recovery.")
        if not (item is None or type(item) in (str, bool, int)
                or type(item) is float and math.isfinite(item)):
            raise LibraryError("A purchase field cannot be saved safely.")
    return dict(value)


def _capture_input(state):
    """Retain an unanalysed quote without scheduling a reader on reopen."""
    draft = state.get("po_draft")
    if not isinstance(draft, dict) or draft.get("token") != "":
        raise LibraryError("The current quote inputs are not ready to save.")
    values = draft.get("values")
    if not isinstance(values, dict) or set(values) - {"quote_input_mode", "pasted_quote_text"}:
        raise LibraryError("The current quote inputs are not ready to save.")
    mode = values.get("quote_input_mode", UPLOAD_MODE)
    pasted = values.get("pasted_quote_text", "")
    if mode not in {UPLOAD_MODE, PASTE_MODE} or not isinstance(pasted, str):
        raise LibraryError("The current quote inputs are invalid.")
    values = {"quote_input_mode": mode, "pasted_quote_text": pasted}
    file_info, attachments = None, {}
    if state.get("po_upload_available"):
        raw, name = state.get("uploaded_file_bytes"), state.get("uploaded_file_name")
        if not isinstance(raw, bytes) or not isinstance(name, str) or not name or len(name) > 255:
            raise LibraryError("The quote original cannot be saved safely.")
        digest = hashlib.sha256(raw).hexdigest()
        extracted = state.get("extracted_text", "")
        if not isinstance(extracted, str):
            raise LibraryError("The quote input is invalid.")
        if state.get("extract_hash") != digest:
            extracted = ""  # It is not established as belonging to these bytes.
        file_info = {"name": name, "hash": digest, "extracted_text": extracted}
        attachments["quote-original"] = raw
    return {"kind": "purchase-input-v1", "values": values, "file": file_info}, attachments


def _restore_input(metadata, attachments):
    if set(metadata) != {"kind", "values", "file"} or not isinstance(metadata["values"], dict):
        raise LibraryError("The saved quote input is invalid.")
    values = metadata["values"]
    if (set(values) != {"quote_input_mode", "pasted_quote_text"}
            or values["quote_input_mode"] not in {UPLOAD_MODE, PASTE_MODE}
            or not isinstance(values["pasted_quote_text"], str)):
        raise LibraryError("The saved quote input is invalid.")
    result = {"po_draft": {"token": "", "values": dict(values)}}
    info = metadata["file"]
    if info is None:
        if attachments:
            raise LibraryError("The saved quote originals do not match.")
    else:
        if (not isinstance(info, dict) or set(info) != {"name", "hash", "extracted_text"}
                or not isinstance(info["name"], str) or not info["name"] or len(info["name"]) > 255
                or not isinstance(info["extracted_text"], str) or set(attachments) != {"quote-original"}
                or not isinstance(attachments["quote-original"], bytes)):
            raise LibraryError("The saved quote original is invalid.")
        raw = attachments["quote-original"]
        digest = hashlib.sha256(raw).hexdigest()
        if digest != info["hash"]:
            raise LibraryError("The saved quote original failed its integrity check.")
        result.update({"uploaded_file_bytes": raw, "uploaded_file_name": info["name"],
                       "extracted_text": info["extracted_text"], "po_upload_available": True})
        if info["extracted_text"]:
            result["extract_hash"] = digest
        else:
            result["extraction_error_hash"] = digest
            result["extraction_error_message"] = ""
    # The UI offers its ordinary retry instead of automatically calling a
    # reader for a source whose earlier analysis had not completed.
    text = (values["pasted_quote_text"].strip() if values["quote_input_mode"] == PASTE_MODE
            else info["extracted_text"].strip() if info else "")
    if text:
        result["analysis_error_signature"] = hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()
        result["analysis_error_code"] = "Q-SAVED"
    return result


def capture(state: Mapping) -> tuple[dict, dict[str, bytes]]:
    """Capture an analyzed quote and the operator's mirrored corrections."""
    quote = state.get("quote_text")
    source = state.get("quote_source")
    analysis = state.get("analysis")
    if analysis is None:
        return _capture_input(state)
    if not isinstance(quote, str) or not quote or source not in {"upload", "paste", "synthetic"}:
        raise LibraryError("The active quote is not ready to save.")
    digest = hashlib.sha256(quote.encode("utf-8", "ignore")).hexdigest()
    token = digest[:12]
    if (not isinstance(analysis, QuoteAnalysis) or state.get("analysis_token") != token
            or state.get("last_sig") != digest):
        raise LibraryError("The quote analysis is not ready to save.")
    draft = state.get("po_draft")
    if not isinstance(draft, dict) or draft.get("token") != token:
        raise LibraryError("The purchase edits are not ready to save.")
    values = _values(draft.get("values"), token)
    mode = values.get("quote_input_mode")
    if source == "paste" and (mode != PASTE_MODE or str(values.get("pasted_quote_text") or "").strip() != quote):
        raise LibraryError("The pasted quote does not match the active analysis.")
    if source == "upload" and (mode != UPLOAD_MODE or not state.get("po_upload_available")):
        raise LibraryError("The selected quote file is no longer active.")
    if source == "synthetic" and not state.get("synthetic_quote_active"):
        raise LibraryError("The sample quote is no longer active.")
    routing = state.get("routing_" + token, {})
    if not isinstance(routing, dict) or set(routing) - {"contract", "site"} or any(
            not isinstance(x, str) for x in routing.values()):
        raise LibraryError("The purchase routing is invalid.")
    raw = state.get("uploaded_file_bytes")
    filename = state.get("uploaded_file_name")
    extract = state.get("extracted_text", "")
    active_file = bool(state.get("po_upload_available")) or source == "synthetic"
    attachments = {}
    file_info = None
    if active_file:
        if (not isinstance(raw, bytes) or not isinstance(filename, str) or not filename
                or len(filename) > 255 or not isinstance(extract, str)
                or state.get("extract_hash") != hashlib.sha256(raw).hexdigest()):
            raise LibraryError("The quote original cannot be saved safely.")
        if source in {"upload", "synthetic"} and extract.strip() != quote:
            raise LibraryError("The quote original and active analysis do not match.")
        attachments["quote-original"] = raw
        file_info = {"name": filename, "extracted_text": extract, "hash": hashlib.sha256(raw).hexdigest(),
                     "available": bool(state.get("po_upload_available"))}
    raw_analysis = asdict(analysis)
    _analysis(raw_analysis)
    return {"kind": "purchase-work-v1", "quote": quote, "source": source, "token": token,
            "analysis": raw_analysis, "values": values, "routing": routing, "file": file_info}, attachments


def restore(metadata: dict, attachments: dict[str, bytes]) -> dict:
    """Validate everything before returning any state for a new session."""
    if not isinstance(attachments, dict):
        raise LibraryError("The saved quote originals are invalid.")
    if isinstance(metadata, dict) and metadata.get("kind") == "purchase-input-v1":
        return _restore_input(metadata, attachments)
    keys = {"kind", "quote", "source", "token", "analysis", "values", "routing", "file"}
    if not isinstance(metadata, dict) or set(metadata) != keys or metadata["kind"] != "purchase-work-v1":
        raise LibraryError("The saved purchase working copy is invalid.")
    quote, source, token = metadata["quote"], metadata["source"], metadata["token"]
    if not isinstance(quote, str) or not quote or source not in {"upload", "paste", "synthetic"}:
        raise LibraryError("The saved quote is invalid.")
    digest = hashlib.sha256(quote.encode("utf-8", "ignore")).hexdigest()
    if token != digest[:12]:
        raise LibraryError("The saved quote no longer matches its analysis.")
    values = _values(metadata["values"], token)
    routing = metadata["routing"]
    if (not isinstance(routing, dict) or set(routing) - {"contract", "site"}
            or any(not isinstance(x, str) for x in routing.values())):
        raise LibraryError("The saved purchase routing is invalid.")
    if source == "paste" and (values.get("quote_input_mode") != PASTE_MODE
            or str(values.get("pasted_quote_text") or "").strip() != quote):
        raise LibraryError("The saved pasted quote does not match its analysis.")
    if source == "upload" and values.get("quote_input_mode") != UPLOAD_MODE:
        raise LibraryError("The saved quote selection is invalid.")
    result = {"analysis": _analysis(metadata["analysis"]), "analysis_token": token,
              "last_sig": digest, "quote_text": quote, "quote_source": source,
              "synthetic_quote_active": source == "synthetic",
              "po_draft": {"token": token, "values": values}, "routing_" + token: dict(routing)}
    file_info = metadata["file"]
    if file_info is None:
        if attachments or source in {"upload", "synthetic"}:
            raise LibraryError("The saved quote original is missing.")
        return result
    if (not isinstance(file_info, dict) or set(file_info) != {"name", "extracted_text", "hash", "available"}
            or not isinstance(file_info["name"], str) or not file_info["name"] or len(file_info["name"]) > 255
            or not isinstance(file_info["extracted_text"], str) or type(file_info["available"]) is not bool
            or set(attachments) != {"quote-original"} or not isinstance(attachments["quote-original"], bytes)):
        raise LibraryError("The saved quote original is invalid.")
    raw = attachments["quote-original"]
    if hashlib.sha256(raw).hexdigest() != file_info["hash"]:
        raise LibraryError("The saved quote original failed its integrity check.")
    if source in {"upload", "synthetic"} and file_info["extracted_text"].strip() != quote:
        raise LibraryError("The saved quote original does not match its analysis.")
    if source == "upload" and not file_info["available"]:
        raise LibraryError("The saved quote file is not active.")
    result.update({"uploaded_file_bytes": raw, "uploaded_file_name": file_info["name"],
                   "extract_hash": file_info["hash"], "extracted_text": file_info["extracted_text"],
                   "po_upload_available": file_info["available"]})
    return result
