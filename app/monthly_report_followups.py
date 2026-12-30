"""Explicit carry-forward decisions; a new reporting month never resolves work."""

from collections import Counter
from dataclasses import dataclass, replace
import hashlib
import json
import re
from uuid import uuid4

from app.monthly_report_model import ReportFollowUp, STOCK_TEXTS, followup_record
from app.monthly_report_sources import source_reference
from app.monthly_report_content_policy import table_price_columns, proposal_price_columns

PROPOSAL_STATUSES = ("pending", "approved", "declined", "on_hold", "not_confirmed")
ISSUE_STATUSES = ("ongoing", "updated", "resolved")
MAX_INCLUDED_FOLLOWUPS = 200
FOLLOWUP_PAGE_SIZE = 25
_DECISIONS = {"pending": "pending", "approved": "approved", "declined": "declined",
              "rejected": "declined", "on hold": "on_hold", "not confirmed": "not_confirmed",
              "awaiting approval": "pending", "awaiting decision": "pending",
              "pending approval": "pending"}
_STATUS_FIELD = re.compile(r"^\s*(?:(?:proposal|approval)\s+)?(?:status|decision)\s*:\s*(.*?)\s*$", re.I)
_LIST_ITEM = re.compile(r"^(\s*)(?:[-*•]|\d+[.)])\s+(.*)$")
_NO_EQUIPMENT_ISSUES = frozenset({
    "no equipment issues", "no current equipment issues", "no equipment issues this month",
    "no equipment performance issues", "no current equipment performance issues",
    "no equipment performance issues this month",
    "zero equipment issues", "0 equipment issues", "zero equipment performance issues",
    "0 equipment performance issues",
})


def _followup_text_items(text):
    """Keep wrapped paragraphs and indented bullet details with their item."""
    result, lines = [], []
    bullet_indent = None

    def finish():
        if lines:
            result.append("\n".join(lines))
            lines.clear()

    for line in text.splitlines():
        if not line.strip():
            finish()
            bullet_indent = None
            continue
        match = _LIST_ITEM.match(line)
        indent = len(match[1].expandtabs()) if match else None
        if match and (not lines or bullet_indent is None or indent <= bullet_indent):
            finish()
            bullet_indent = indent
            lines.append(match[2].strip())
        else:
            lines.append(line.strip())
    finish()
    return result


def _no_equipment_issues(text):
    # Match only a complete declaration, never a prefix or an embedded phrase.
    return " ".join(text.casefold().split()).removesuffix(".") in _NO_EQUIPMENT_ISSUES


def _proposal_details(text):
    """Read explicit decision fields only; ambiguous alternatives stay intact."""
    parts = re.split(r";\s*|\n", text)
    decisions, keep = [], []
    for part in parts:
        match = _STATUS_FIELD.fullmatch(part)
        decision = _DECISIONS.get(" ".join(match[1].casefold().split())) if match else None
        if decision:
            decisions.append(decision)
        else:
            keep.append(part)
    if len(set(decisions)) != 1 or not any(p.strip() for p in keep):
        return text, "not_confirmed"
    return "; ".join(p for p in keep if p.strip()), decisions[0]


def proposal_decision_titles(columns):
    """Identify explicit decisions and the importers' duplicate display names."""
    originals = tuple(str(column).strip() for column in columns)
    titles = []
    for position, original in enumerate(originals):
        title = original
        duplicate = re.fullmatch(r"(.+) \(([0-9]+)\)", title)
        if duplicate and duplicate[1] in originals[:position]:
            occurrence = 2
            while f"{duplicate[1]} ({occurrence})" in originals[:position]:
                occurrence += 1
            # Word uses physical positions; CSV/XLSX uses the first unused
            # duplicate name. Both compare the original, case-sensitive title.
            if duplicate[2] in {str(position + 1), str(occurrence)}:
                title = duplicate[1]
        title = " ".join(title.casefold().split())
        titles.append(title if re.fullmatch(
            r"(?:(?:proposal|approval) )?(?:status|decision)", title) else "")
    return tuple(titles)


def _proposal_table_details(columns, row, prices):
    """Read table decisions before formatting; cell prose is not a new field.

    Blank, unknown or conflicting decision columns require review. The source
    row's nonfinancial cells stay literal, including semicolons and newlines.
    """
    fields = [(n, f"{columns[n]}: {value}") for n, value in enumerate(row)
              if n not in prices and value.strip()]
    original = "; ".join(text for _, text in fields)
    indexes = [n for n, title in enumerate(proposal_decision_titles(columns))
               if title and n not in prices]
    decisions = tuple(_DECISIONS.get(" ".join(row[n].casefold().split()))
                      if n < len(row) else None for n in indexes)
    remaining = "; ".join(text for n, text in fields if n not in indexes)
    if decisions and all(decisions) and len(set(decisions)) == 1 and remaining:
        return original, remaining, decisions[0]
    return original, original, "not_confirmed"


def _proposal_identity(text):
    """The stable source identity of a proposal row, if it carries one.

    A Proposal ID survives a scope or status change, so it pairs a changed
    source row with the saved item it replaces; wording alone cannot. The
    identifier column is headed "Proposal ID" in a native source table and
    "Project Number" in the selected report design; both spellings name the
    same proposal number.
    """
    for part in re.split(r";\s*|\n", text or ""):
        label, _, value = part.partition(":")
        if label.strip().casefold() in {"proposal id", "project number"} and value.strip():
            return value.strip()
    return ""


def _refresh_proposal_text(saved_text, source_text):
    """Refresh a saved proposal's source wording, keeping the reviewer's own parts.

    Source fields are authoritative: a changed scope comes from the current
    source row. Parts the source never supplied — a reviewer's note appended
    to the saved text — are kept after the refreshed wording. A manual edit
    to a field the source itself supplies is superseded; the item waits for
    fresh review, so the reviewer can re-apply it.
    """
    def parts(text):
        return [part for part in re.split(r";\s*|\n", text or "") if part.strip()]

    def label(part):
        head, _, _ = part.partition(":")
        return head.strip().casefold()

    source_labels = {label(part) for part in parts(source_text)}
    kept = [part for part in parts(saved_text) if label(part) not in source_labels]
    return "; ".join(parts(source_text) + kept)


def normalize_proposal(item):
    # A typed decision is already independent of the author's free text. Only
    # legacy issue-style statuses need migration from embedded decision fields.
    if item.category != "proposal" or item.status in PROPOSAL_STATUSES:
        return item
    text, status = _proposal_details(item.text)
    if (text, status) == (item.text, item.status):
        return item
    return replace(item, text=text, status=status, reviewed_fingerprint="")


def _status_label(status):
    return status.replace("_", " ").capitalize()


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def unique_followup_keys(draft):
    """Repair colliding saved identities without dropping either occurrence.

    Existing unique keys stay unchanged. A repaired occurrence gets a stable
    key when the working report is next saved; the historical snapshot stays
    immutable and any proposal confirmation is renewed for its actual key.
    """
    reserved = {item.key for item in draft.follow_ups}
    seen, result = set(), []
    for position, item in enumerate(draft.follow_ups):
        if item.key in seen:
            salt = 0
            key = "follow-" + _digest(("saved-collision", item.key, position, followup_record(item), salt))[:20]
            while key in reserved:
                salt += 1
                key = "follow-" + _digest(("saved-collision", item.key, position, followup_record(item), salt))[:20]
            reserved.add(key)
            item = replace(item, key=key, reviewed_fingerprint="")
        seen.add(item.key)
        result.append(item)
    return replace(draft, follow_ups=tuple(result)) if tuple(result) != draft.follow_ups else draft


def followup_limit_message(draft):
    count = len(output_followups(draft))
    if count > MAX_INCLUDED_FOLLOWUPS:
        return (f"This report includes {count} issues and carried proposals; the output limit is "
                f"{MAX_INCLUDED_FOLLOWUPS}. Review the numbered pages and explicitly leave out "
                "items that do not belong in this report. Every item and its history is retained; "
                "generation stays blocked until the included list is within the limit.")
    return ""


def output_followups(draft):
    from app.monthly_report_model import included_sections
    sections = {section.key for section in included_sections(draft.sections)}
    return tuple(item for item in draft.follow_ups if item.included
                 and not item.carryover_candidate
                 and ("issues" if item.category == "issue" else "proposals") in sections)


PROPOSAL_CARRYOVER_BLOCK_REFERENCE = "proposal-carryover-candidate"
_PENDING_COUNT_PREFIX = "proposal-carryover-pending:"


def pending_proposal_picture_count(block):
    """Prior pictures awaiting choice, stored ahead of current pictures."""
    if PROPOSAL_CARRYOVER_BLOCK_REFERENCE not in block.references:
        return 0
    for ref in block.references:
        if ref.startswith(_PENDING_COUNT_PREFIX):
            try:
                return max(0, min(int(ref[len(_PENDING_COUNT_PREFIX):]),
                                  len(block.asset_hashes)))
            except ValueError:
                break
    return len(block.asset_hashes)


def asset_provenance_for_hashes(provenance, hashes):
    """Hash-to-context entries for ``hashes``, merged by asset hash.

    Provenance holds one entry per distinct picture bytes, not one per
    occurrence, so it must never be sliced or padded positionally:
    duplicate pending pictures would otherwise append a bare "" entry
    (or drop a current picture's context) and break dict() conversion.
    """
    keep = set(hashes)
    contexts = {}
    for asset, references in provenance:
        if asset in keep:
            contexts[asset] = tuple(dict.fromkeys((
                *contexts.get(asset, ()), *references)))
    return tuple(contexts.items())


def retained_asset_provenance(block, hashes, instances):
    """Provenance for retained pictures, rebuilt from their occurrences.

    Equal bytes can occur as both a pending prior picture and a current
    one with different source references; filtering the hash-level union
    would leave the current picture inheriting the pending one's source
    requirements (and break occurrence validity). When occurrence records
    align with the retained hashes, rebuild from them; legacy blocks
    without records keep the hash-filtered map.
    """
    if (len(instances) == len(hashes)
            and all(item.asset == asset
                    for item, asset in zip(instances, hashes))):
        contexts = {}
        for item in instances:
            contexts[item.asset] = tuple(sorted(set((
                *contexts.get(item.asset, ()), *item.references))))
        return tuple(contexts.items())
    return asset_provenance_for_hashes(block.asset_provenance, hashes)


def _without_pending(block):
    count = pending_proposal_picture_count(block)
    if not count:
        return block
    def tail(values):
        return values[count:] if len(values) >= count else ()
    # Clear the pending marker on the filtered copy: generation filters
    # more than once (docx assembly, then native layout), and a retained
    # marker/count would make the next pass strip current pictures too.
    return replace(
        block, asset_hashes=tail(block.asset_hashes),
        asset_captions=tail(block.asset_captions),
        asset_instances=tail(block.asset_instances),
        asset_provenance=retained_asset_provenance(
            block, tail(block.asset_hashes), tail(block.asset_instances)),
        references=tuple(
            ref for ref in block.references
            if ref != PROPOSAL_CARRYOVER_BLOCK_REFERENCE
            and not ref.startswith(_PENDING_COUNT_PREFIX)))


def merge_pending_proposal_pictures(block, edited):
    """Merge a current-month edit back beside pending prior pictures.

    The editor edits a copy holding only current pictures; pending prior
    pictures stay ahead of them, counted in a reference, until the
    explicit carry-over choice (or clearing) resolves them.
    """
    count = pending_proposal_picture_count(block)
    def head(values):
        return values[:count] if len(values) >= count else values
    def padded_head(values):
        # Missing captions are supported; pad the pending prefix so a
        # current caption cannot shift onto a pending picture.
        kept = head(values)
        return kept + ("",) * (count - len(kept))
    has_current = bool(
        edited.text.strip() or edited.org_nodes or edited.asset_hashes
        or any(cell is not None and str(cell).strip()
               for row in edited.rows for cell in row)
        or any(cell is not None and str(cell).strip()
               for table in edited.extra_tables
               for row in table.rows for cell in row))
    references = tuple(ref for ref in edited.references
                       if ref != PROPOSAL_CARRYOVER_BLOCK_REFERENCE
                       and not ref.startswith(_PENDING_COUNT_PREFIX))
    merged_hashes = head(block.asset_hashes) + edited.asset_hashes
    merged_instances = head(block.asset_instances) + edited.asset_instances
    return replace(
        edited,
        source=edited.source if has_current else "Omit",
        asset_hashes=merged_hashes,
        asset_captions=padded_head(block.asset_captions) + edited.asset_captions,
        asset_instances=merged_instances,
        # Provenance merges by asset hash (see asset_provenance_for_hashes);
        # only captions, which are positional, get the padded pending head.
        # With occurrence records, rebuild from them so equal bytes keep
        # each occurrence's own source references.
        asset_provenance=retained_asset_provenance(
            replace(block, asset_provenance=asset_provenance_for_hashes(
                (*asset_provenance_for_hashes(
                    block.asset_provenance, head(block.asset_hashes)),
                 *edited.asset_provenance), merged_hashes)),
            merged_hashes, merged_instances),
        client_asset_reviews=block.client_asset_reviews + edited.client_asset_reviews,
        client_asset_deferrals=block.client_asset_deferrals + edited.client_asset_deferrals,
        references=tuple(dict.fromkeys((
            *references, PROPOSAL_CARRYOVER_BLOCK_REFERENCE,
            f"{_PENDING_COUNT_PREFIX}{count}"))))


def without_pending_proposal_pictures(draft):
    """Render/check copy with prior proposal pictures still awaiting choice.

    The pictures stay on the saved block beside any current-month entry;
    they are not current content until carry-over is explicitly chosen.
    Current-month pictures added beside them remain.
    """
    if not any(pending_proposal_picture_count(block)
               for block in draft.blocks):
        return draft
    return replace(draft, blocks=tuple(
        _without_pending(block) for block in draft.blocks))


def proposal_carryover_candidates(draft):
    """Prior proposals waiting for a person's explicit carry-over choice."""
    return tuple(item for item in draft.follow_ups
                 if item.category == "proposal" and item.carryover_candidate
                 and not item.included)


def proposal_carryover_available(draft):
    if proposal_carryover_candidates(draft):
        return True
    proposal_blocks = {"proposals"} | {
        spec.key for section in draft.sections
        if section.key == "proposals" for spec in section.blocks}
    return any(block.key in proposal_blocks
               and PROPOSAL_CARRYOVER_BLOCK_REFERENCE in block.references
               for block in draft.blocks)


def carry_over_proposals(draft):
    """Apply the editor's explicit previous-report carry-over choice.

    Deliberate leave-outs have no candidate marker and stay left out. Carried
    proposals still need this month's decision confirmation.
    """
    follow_ups = tuple(
        replace(item, included=True, carryover_candidate=False,
                reviewed_fingerprint="")
        if item.category == "proposal" and item.carryover_candidate
        and not item.included else item
        for item in draft.follow_ups)
    blocks = tuple(
        replace(block, source="This month",
                references=tuple(
                    ref for ref in block.references
                    if ref != PROPOSAL_CARRYOVER_BLOCK_REFERENCE
                    and not ref.startswith(_PENDING_COUNT_PREFIX)))
        if PROPOSAL_CARRYOVER_BLOCK_REFERENCE in block.references else block
        for block in draft.blocks)
    if follow_ups == draft.follow_ups and blocks == draft.blocks:
        return draft
    return replace(draft, follow_ups=follow_ups, blocks=blocks)


def _followup_choice_identity(draft, prefix, item):
    # The same row/report/editor identity that binds native issue receipts.
    from app.monthly_report_issues import _issue_identity
    return _issue_identity(draft, prefix, item)


def _record_followup_choice(key, identity, before):
    import streamlit as st
    st.session_state[key + "_choice"] = {
        "identity": identity, "before": before, "value": st.session_state.get(key),
    }


def _followup_choice(draft, prefix, item, key, label, value, field):
    """A destructive choice belongs to this exact row and report incarnation."""
    import streamlit as st
    identity = _followup_choice_identity(draft, prefix, item)
    receipt = st.session_state.get(key + "_choice")
    captured = (isinstance(receipt, dict) and receipt.get("result") == identity
                and type(receipt.get("value")) is bool)
    if isinstance(receipt, dict) and not captured and receipt.get("identity") != identity:
        st.warning("The item changed before this choice reached it. Review the current row and repeat the choice if it still applies.")
    # Keep the completing control in this paint. Its warning can disappear
    # immediately without replacing the native target during the click.
    displayed = receipt["value"] if captured else value
    st.session_state[key] = displayed
    st.checkbox(label, key=field(key, displayed), on_change=_record_followup_choice,
                args=(key, identity, displayed))
    return displayed


def _pending_followup_key(prefix, item):
    return prefix + "_pending_followup_" + item.category + "_" + item.key


def _render_followup_recovery(key, pending):
    import streamlit as st
    earlier = pending["after"]
    with st.expander("Earlier item edit (not applied)", key=key):
        st.caption(pending.get("context", "Earlier report editor") +
                   ". Review these entered details against the current item before copying them.")
        labels = pending.get("source_labels", {})
        fields = [("Description", earlier.text), ("Status", _status_label(earlier.status)),
                  ("Update", earlier.update), ("Evidence", earlier.evidence_note)]
        fields += [("Supporting source", labels.get(ref, "Earlier source link: " + ref))
                   for ref in earlier.references]
        st.code("\n\n".join(label + ": " + value for label, value in fields if value),
                language=None, wrap_lines=True)


def _acknowledge_followup_record(key, pending):
    import streamlit as st
    for receipt_key, receipt in pending.get("receipts", {}).items():
        if st.session_state.get(receipt_key) == receipt:
            st.session_state.pop(receipt_key, None)
    st.session_state.pop(key, None)


def acknowledge_followup_controls(draft, prefix):
    """Retire only the exact edits now present in the authoritative draft.

    The full workspace calls this after assigning its canonical draft. A row
    renderer's return, preview refresh or unrelated save is not that receipt.
    """
    import streamlit as st
    for item in draft.follow_ups:
        key = _pending_followup_key(prefix, item)
        pending = st.session_state.get(key)
        if (isinstance(pending, dict) and not pending.get("conflicted")
                and pending.get("result") == _followup_choice_identity(draft, prefix, item)):
            _acknowledge_followup_record(key, pending)
    return draft


def _followup_missing_links(draft, prefix, item, options):
    import streamlit as st
    missing = tuple(ref for ref in item.references if ref not in options)
    if missing:
        return missing
    pending = st.session_state.get(_pending_followup_key(prefix, item))
    if (isinstance(pending, dict) and not pending.get("conflicted")
            and pending.get("result") == _followup_choice_identity(draft, prefix, item)):
        return pending.get("unlinked", ())
    return ()


def _visible_followup_keys(items, prefix, label):
    import streamlit as st
    if len(items) <= FOLLOWUP_PAGE_SIZE:
        return {item.key for item in items}
    pages = (len(items) + FOLLOWUP_PAGE_SIZE - 1) // FOLLOWUP_PAGE_SIZE
    key = prefix + "_page"
    if type(st.session_state.get(key)) is not int or not 1 <= st.session_state[key] <= pages:
        st.session_state[key] = 1
    page = st.selectbox(label, range(1, pages + 1), key=key)
    start = (page - 1) * FOLLOWUP_PAGE_SIZE
    st.caption(f"Showing {start + 1}–{min(start + FOLLOWUP_PAGE_SIZE, len(items))} of {len(items)}")
    return {item.key for item in items[start:start + FOLLOWUP_PAGE_SIZE]}



def _render_rejected_followup_receipt(key, record):
    """Keep a delivered value readable after its original row/source changes."""
    import streamlit as st
    with st.expander("Earlier proposal input (not applied)", key=key):
        st.caption("The proposal, report or sources changed before this input could be applied. "
                   "Copy it only after reviewing the current item.")
        value = record["value"]
        if isinstance(value, list):
            labels = record.get("source_labels", {})
            detail = "\n".join(labels.get(ref, ref) for ref in value) or "(selection cleared)"
        else:
            detail = str(value)
        st.code(record["field"] + ": " + detail, language=None, wrap_lines=True)


def _followup_baselines(p, item, options):
    """Each control's receipt key and the row value its callback must name."""
    missing = tuple(ref for ref in item.references if ref not in options)
    return {
        p + "_text_change": item.text,
        p + "_status_change": item.status,
        p + "_update_change": item.update,
        p + "_note_change": item.evidence_note,
        p + "_sources_" + _digest(list(options)) + "_change":
            [ref for ref in item.references if ref in options],
        p + "_excluded_choice": not item.included,
        p + "_remove_missing_" + _digest(missing) + "_choice": False,
    }


def _retire_rejected_followup_receipts(draft, prefix, item, options, protected=None,
                                       receipt_keys=None, original=None):
    """Retire off-page receipts that no longer match their exact input baseline.

    A rejected delivered value remains copyable, but never becomes a later
    authorization if a previous row identity or source selection returns.
    While a pending edit is reapplied, a control that had not re-registered
    still names the ``original`` row; that exact baseline stays acceptable.
    """
    import streamlit as st
    protected = protected or {}
    p = prefix + "_follow_" + item.key + "_compact"
    identity = _followup_choice_identity(draft, prefix, item)
    expected = _followup_baselines(p, item, options)
    baselines = [(identity, expected)]
    if original is not None:
        baselines.append((_followup_choice_identity(draft, prefix, original),
                          _followup_baselines(p, original, options)))
    for key in (tuple(st.session_state) if receipt_keys is None else receipt_keys):
        if not key.startswith(p + "_") or not key.endswith(("_change", "_choice")):
            continue
        receipt = st.session_state.get(key)
        if not isinstance(receipt, dict) or protected.get(key) == receipt:
            continue
        suffix = "_change" if key.endswith("_change") else "_choice"
        control = key.removesuffix(suffix)
        delivered = receipt.get("value") == st.session_state.get(control)
        if suffix == "_change":
            registration = st.session_state.get(control + "_delivery", {})
            delivered = (delivered and isinstance(receipt.get("token"), str)
                         and receipt["token"] == registration.get("token"))
        if delivered and any(key in fields and receipt.get("identity") == accepted
                             and receipt.get("before") == fields[key]
                             for accepted, fields in baselines):
            continue
        # An acknowledged input needs no additional recovery copy.
        if delivered and receipt.get("result") != identity:
            recovery_key = (prefix + "_rejected_" + item.category + "_receipt_" +
                            _digest((key, receipt.get("identity"), receipt.get("value"))))
            st.session_state.setdefault(recovery_key, {
                "field": control.removeprefix(p + "_").split("_", 1)[0].capitalize(),
                "value": receipt["value"],
                "source_labels": receipt.get("source_labels", {}),
            })
        st.session_state.pop(key, None)



def _recover_missing_proposal_receipts(prefix, items):
    """Retire a delivered callback whose proposal vanished before first capture.

    Unlike a pending row record, this receipt has no saved after item yet.
    Keep its entered value copyable, never apply it when the old row returns.
    """
    import streamlit as st
    active = {prefix + "_follow_" + item.key
              for item in items if item.category == "proposal"}
    for key in tuple(st.session_state):
        if (not key.startswith(prefix + "_follow_")
                or "_compact_" not in key
                or not key.endswith(("_change", "_choice"))
                or key.rsplit("_compact_", 1)[0] in active):
            continue
        receipt = st.session_state.get(key)
        if not isinstance(receipt, dict):
            continue
        suffix = "_change" if key.endswith("_change") else "_choice"
        control = key.removesuffix(suffix)
        delivered = receipt.get("value") == st.session_state.get(control)
        if suffix == "_change":
            registration = st.session_state.get(control + "_delivery", {})
            delivered = (delivered and isinstance(receipt.get("token"), str)
                         and receipt["token"] == registration.get("token"))
        if delivered:
            recovery_key = (prefix + "_rejected_proposal_receipt_" +
                            _digest((key, receipt.get("identity"), receipt.get("value"))))
            field = control.rsplit("_compact_", 1)[-1].split("_", 1)[0].capitalize()
            st.session_state.setdefault(recovery_key, {
                "field": field,
                "value": receipt["value"],
                "source_labels": receipt.get("source_labels", {}),
            })
        # Also retire the old registration so a later remount cannot authorize
        # this callback if the same row/source identity becomes current again.
        st.session_state.pop(key, None)
        st.session_state.pop(control + "_delivery", None)


def _capture_followup_controls(draft, prefix, category, options):
    """Capture delivered fields before an explicit page choice retires them.

    Each callback names its original value. Stale mirrors and changed source
    option sets cannot overwrite canonical fields; untouched rows stay intact.
    Issue cards use their own receipts in ``_capture_issue_controls``.
    """
    import streamlit as st
    result = []
    # A replaced/removed row cannot make its interrupted edit disappear.
    current_keys = {_pending_followup_key(prefix, item) for item in draft.follow_ups
                    if item.category == category}
    pending_prefix = prefix + "_pending_followup_" + category + "_"
    for key in sorted(k for k in st.session_state if k.startswith(pending_prefix)):
        if key in current_keys or "_recovery_" in key:
            continue
        pending = st.session_state[key]
        if isinstance(pending, dict) and isinstance(pending.get("after"), ReportFollowUp):
            pending = {**pending, "conflicted": True}
            st.session_state[key] = pending
            for receipt_key, receipt in pending.get("receipts", {}).items():
                if st.session_state.get(receipt_key) == receipt:
                    st.session_state.pop(receipt_key, None)
            _render_followup_recovery(key + "_missing_row", pending)
    # Pending records already preserve the full row. Retire their receipts
    # first, then recover only callbacks that arrived before a pending record.
    if category == "proposal":
        _recover_missing_proposal_receipts(prefix, draft.follow_ups)
    receipt_index = {}
    recovery_index = {}
    for candidate in tuple(st.session_state):
        if (candidate.startswith(prefix + "_follow_")
                and "_compact_" in candidate
                and candidate.endswith(("_change", "_choice"))):
            control = candidate.rsplit("_compact_", 1)[0] + "_compact"
            receipt_index.setdefault(control, []).append(candidate)
        if candidate.startswith(pending_prefix) and "_recovery_" in candidate:
            parent = candidate.rsplit("_recovery_", 1)[0]
            recovery_index.setdefault(parent, []).append(candidate)
    for item in draft.follow_ups:
        if item.category != category:
            result.append(item)
            continue
        pending_key = _pending_followup_key(prefix, item)
        for recovery_key in sorted(recovery_index.get(pending_key, ())):
            _render_followup_recovery(recovery_key, st.session_state[recovery_key])
        pending = st.session_state.get(pending_key)
        current_identity = _followup_choice_identity(draft, prefix, item)
        baseline = item
        receipts, unlinked, reapplied = {}, (), False
        if isinstance(pending, dict):
            if not pending.get("conflicted") and pending.get("result") == current_identity:
                _acknowledge_followup_record(pending_key, pending)
            elif not pending.get("conflicted") and pending.get("identity") == current_identity:
                # The renderer finished but its enclosing report did not.
                # Reapply only this exact row in this exact report/source scope.
                item = pending["after"]
                receipts = dict(pending.get("receipts", {}))
                unlinked = pending.get("unlinked", ())
                reapplied = True
            else:
                pending = {**pending, "conflicted": True}
                st.session_state[pending_key] = pending
                st.warning("An interrupted item edit belongs to an earlier row, report or source revision. "
                           "The current item is kept; the entered details below remain available to copy.")
                _render_followup_recovery(pending_key + "_current_conflict", pending)
        p = prefix + "_follow_" + item.key + "_compact"
        _retire_rejected_followup_receipts(
            draft, prefix, item, options, receipts, receipt_index.get(p, ()),
            original=baseline if reapplied else None)
        changes = {}
        identity = _followup_choice_identity(draft, prefix, item)
        original_identity = _followup_choice_identity(draft, prefix, baseline)
        original_fields = _followup_baselines(p, baseline, options)

        def names_row(receipt_key, receipt, current):
            # If interruption preceded this control's registration, its live
            # callback still names the original row. Accept that exact
            # baseline too, as issue capture does, never a changed row.
            return (receipt.get("identity") == identity and receipt.get("before") == current
                    or (reapplied and receipt_key in original_fields
                        and receipt.get("identity") == original_identity
                        and receipt.get("before") == original_fields[receipt_key]))

        for attr, suffix in (("text", "text"), ("status", "status"),
                             ("update", "update"), ("evidence_note", "note")):
            key, current = p + "_" + suffix, getattr(item, attr)
            receipt = st.session_state.get(key + "_change")
            if (isinstance(receipt, dict) and names_row(key + "_change", receipt, current)
                    and isinstance(receipt.get("value"), str)
                    and receipt["value"] == st.session_state.get(key)):
                changes[attr] = receipt["value"]
                receipts[key + "_change"] = receipt
        key = p + "_sources_" + _digest(list(options))
        receipt = st.session_state.get(key + "_change")
        selected = [ref for ref in item.references if ref in options]
        if (isinstance(receipt, dict) and names_row(key + "_change", receipt, selected)
                and isinstance(receipt.get("value"), list)
                and receipt["value"] == st.session_state.get(key)
                and all(ref in options for ref in receipt["value"])):
            changes["references"] = (*receipt["value"], *(ref for ref in item.references if ref not in options))
            receipts[key + "_change"] = receipt
        missing = tuple(ref for ref in item.references if ref not in options)
        for key, before, choice in ((p + "_excluded", not item.included, "exclude"),
                                    (p + "_remove_missing_" + _digest(missing), False, "unlink")):
            receipt = st.session_state.get(key + "_choice")
            if (isinstance(receipt, dict) and names_row(key + "_choice", receipt, before)
                    and type(receipt.get("value")) is bool
                    and receipt["value"] == st.session_state.get(key)):
                if choice == "exclude":
                    changes["included"] = not receipt["value"]
                elif receipt["value"]:
                    changes["references"] = tuple(ref for ref in changes.get("references", item.references)
                                                   if ref in options)
                    unlinked = missing
                receipts[key + "_choice"] = receipt
        revised = replace(item, **changes)
        if revised.included != item.included:
            # A manual include/leave-out choice is final for this item; it
            # is no longer merely waiting for the carry-over button.
            revised = replace(revised, carryover_candidate=False)
        if revised != item:
            revised = replace(revised, reviewed_fingerprint="")
        if receipts:
            after_identity = _followup_choice_identity(draft, prefix, revised)
            receipts = {key: {**receipt, "result": after_identity}
                        for key, receipt in receipts.items()}
            for receipt_key, receipt in receipts.items():
                st.session_state[receipt_key] = receipt
            if isinstance(pending, dict) and pending.get("conflicted"):
                # A later deliberate edit is not permission to discard the
                # earlier conflict. Keep each distinct version reachable.
                st.session_state[pending_key + "_recovery_" + pending["result"]] = pending
            st.session_state[pending_key] = {
                "identity": _followup_choice_identity(draft, prefix, baseline),
                "result": after_identity, "after": revised,
                "receipts": receipts, "unlinked": unlinked,
                "context": draft.profile.title + " · " + draft.period.label,
                "source_labels": {ref: options[ref] for ref in revised.references if ref in options},
            }
        result.append(revised)
    rejected = sorted(k for k in st.session_state
                      if k.startswith(prefix + "_rejected_" + category + "_receipt_"))
    if rejected:
        st.warning("A proposal item changed before an earlier input could be applied. "
                   "The current proposal was kept; review the recovered input below.")
    for key in rejected:
        _render_rejected_followup_receipt(key, st.session_state[key])
    return replace(draft, follow_ups=tuple(result))


def seed_followups(draft):
    from app.monthly_report_issues import canonical_issues
    from app.monthly_report_page_reference import page_identity

    def source_pages(references):
        # Supporting pages, not period/Starting Report/workflow bookkeeping.
        # Keep stale or missing page evidence so its existing review gate applies.
        return tuple(dict.fromkeys(ref for ref in references if page_identity(ref) is not None))

    draft = canonical_issues(draft)
    # An explicitly left-out proposal is a durable source-identity tombstone:
    # never recreate it on repeat import or a later month. Keep the authored
    # status and evidence available for deliberate re-inclusion in the editor.
    result = [
        replace(
            normalize_proposal(item),
            carried_from=item.carried_from or draft.period.key,
            # Rollover never re-includes a deliberate omission. An unsupported
            # resolution must remain visible, with its evidence gate intact.
            included=(item.included if item.category != "issue" or item.status != "resolved" else True),
            carryover_candidate=(item.carryover_candidate
                                 and item.category == "proposal" and not item.included),
            reviewed_fingerprint="", update_period=_carried_update_period(item, draft.period)
        )
        for item in draft.follow_ups
        if (item.category == "issue" and item.text.strip()
            and (item.status != "resolved" or problems(item, draft)))
        or (item.category != "issue" and (item.included or item.category == "proposal"))
    ]
    keys = {item.key for item in result}
    represented = Counter((item.category, item.text.strip(), item.status) for item in result)
    occurrences, candidates = {}, []
    specs = {b.key: b for s in draft.sections for b in s.blocks}
    proposal_blocks = {"proposals"} | {
        spec.key for section in draft.sections
        if section.key == "proposals" for spec in section.blocks}
    for block in draft.blocks:
        if (block.key != "equipment_issues" and block.key not in proposal_blocks) \
                or block.source == "Omit":
            continue
        if block.key == "equipment_issues" and (block.ai_written or block.ai_paragraphs):
            # Unreviewed source-linked issues must retain their existing gate;
            # they cannot become plain, implicitly approved carry-forward text.
            continue
        category = "issue" if block.key == "equipment_issues" else "proposal"
        references = source_pages(block.references) if category == "proposal" else ()
        # A bound covered-asset appendix (#1709) survives canonical_issues
        # in the block; its schedule rows and provenance notes are binding
        # evidence, not equipment issues, so seeding must skip them too.
        bound_tables, bound_notes = set(), ()
        if category == "issue":
            from app.monthly_report_capital_replacement import bound_appendix_evidence
            try:
                bound_tables, _, bound_notes = bound_appendix_evidence(block)
            except ValueError:
                bound_tables, bound_notes = set(), ()  # Binding check reports it.
        texts = [text for text in _followup_text_items(block.text)
                 if text not in STOCK_TEXTS.values() and text not in bound_notes
                 and not (category == "issue" and _no_equipment_issues(text))]
        entries = [(text, *_proposal_details(text), references) if category == "proposal"
                   else (text, text, "ongoing", ()) for text in texts]
        tables = (
            [(tuple(c.title for c in specs[block.key].columns), block.rows, references)]
            if block.key in specs and block.rows
            else []
        )
        # A precise table origin must not borrow another table's block-wide source.
        tables += [(t.columns, t.rows, source_pages((t.reference,)) if t.reference else references)
                   for index, t in enumerate(block.extra_tables) if index not in bound_tables]
        for columns, rows, table_references in tables:
            width = max((len(row) for row in rows), default=len(columns))
            columns = (*columns, *(f"Detail {n+1}" for n in range(len(columns), width)))
            prices = (proposal_price_columns(columns, rows) if category == "proposal"
                      else table_price_columns(columns, rows))
            for row in rows:
                if category == "proposal":
                    entries.append((*_proposal_table_details(columns, row, prices), table_references))
                else:
                    text = "; ".join(f"{columns[n]}: {value}" for n, value in enumerate(row)
                                     if n not in prices and value.strip())
                    entries.append((text, text, "ongoing", ()))
        for original_text, text, status, references in entries:
            identity = (category, original_text)
            occurrences[identity] = occurrences.get(identity, 0) + 1
            occurrence = occurrences[identity]
            key = "follow-" + _digest(identity if occurrence == 1 else (*identity, "occurrence", occurrence))[:20]
            if text:
                candidates.append((key, category, text, status,
                                   _proposal_details(original_text)[0] if category == "proposal" else text,
                                   references))
    # A source row whose key is already saved represents itself first. Only
    # the remaining rows may be represented by an equal saved text whose key
    # was repaired, so one saved occurrence never stands for two source rows.
    saved = {item.key: (item.category, item.text.strip(), item.status) for item in result}
    for key, category, text, _, _, _ in candidates:
        if key in saved:
            # The saved row's own wording, which an edit may have changed.
            represented[saved[key]] -= 1
    # Reserve literal matches before legacy normalized aliases, and prefer
    # equal decisions within each spelling. A manual decision remains saved;
    # status is only a tie-breaker, never a reason to overwrite that decision.
    # Every spelling consumes the same occurrence counter, so a saved row
    # cannot stand for two physical rows. Exact source keys above win first.
    saved_statuses = {}
    for category, wording, status in represented:
        saved_statuses.setdefault((category, wording), []).append(status)
    matched = set()
    for legacy, same_status in ((False, True), (False, False), (True, True), (True, False)):
        for key, category, text, status, legacy_text, _ in candidates:
            if (key in keys or key in matched
                    or ((legacy or same_status) and category != "proposal")):
                continue
            wording = (legacy_text if legacy else text).strip()
            identity = (category, wording, status)
            if not same_status:
                identity = next(((category, wording, saved_status)
                                 for saved_status in saved_statuses.get((category, wording), ())
                                 if represented[(category, wording, saved_status)] > 0), identity)
            if represented[identity] > 0:
                represented[identity] -= 1
                matched.add(key)
    # A changed source row keeps its Proposal ID, so it pairs with the saved
    # item it replaces instead of minting a second item for one proposal.
    # The saved item's source wording is refreshed to the new row while parts
    # the source never supplied (a reviewer's own note) are kept; the manual
    # decision and evidence stay, and the item waits for fresh review.
    # Pairing is by occurrence among same-ID rows so twins stay distinct,
    # and a changed row supersedes the saved item's own stale wording: when
    # both wordings are present, the stale row's key match must not consume
    # the representation the changed row needs to pair.
    saved_by_proposal = {}
    for position, item in enumerate(result):
        if item.category != "proposal":
            continue
        identity = _proposal_identity(item.text)
        if identity:
            saved_by_proposal.setdefault(identity, []).append(position)
    if saved_by_proposal:
        key_matched = {position for position, item in enumerate(result)
                       if item.key in {key for key, *_ in candidates}}
        identity_occurrences = {}
        identity_paired = set()
        for key, category, text, status, _, references in candidates:
            if category != "proposal":
                continue
            identity = _proposal_identity(text)
            if not identity:
                continue
            occurrence = identity_occurrences.get(identity, 0)
            identity_occurrences[identity] = occurrence + 1
            if key in keys or key in matched:
                continue
            positions = saved_by_proposal.get(identity, ())
            if not positions:
                continue
            position = positions[min(occurrence, len(positions) - 1)]
            if position in identity_paired:
                continue
            saved_item = result[position]
            saved_identity = (saved_item.category, saved_item.text.strip(), saved_item.status)
            if represented[saved_identity] <= 0 and position not in key_matched:
                continue
            if represented[saved_identity] > 0:
                represented[saved_identity] -= 1
            matched.add(key)
            identity_paired.add(position)
            result[position] = replace(
                saved_item,
                text=_refresh_proposal_text(saved_item.text, text),
                references=references,
            )
    for key, category, text, status, _, references in candidates:
        if key in keys or key in matched:
            continue
        keys.add(key)
        result.append(ReportFollowUp(key, category, text, draft.period.key, status=status,
                                    references=references))
    return tuple(result)


def confirmation(item, period):
    values = followup_record(item)
    values.pop("reviewed_fingerprint")
    return _digest((values, period.key))


def needs_issue_period_confirmation(item, period):
    """An unedited update or status carried from an earlier month.

    A direct edit to the update stamps it with the report month, so only
    carried wording waits for a current-period confirmation.
    """
    return (item.category == "issue" and item.included
            and (item.status == "updated" or bool(item.update.strip()))
            and item.update_period not in ("", period.key)
            and item.reviewed_fingerprint != confirmation(item, period))


def _carried_update_period(item, period):
    """Keep the last known month; never manufacture a new proposal date."""
    if item.category == "proposal":
        return (period.key if item.reviewed_fingerprint == confirmation(item, period)
                else item.update_period)
    if item.category != "issue" or not (item.status == "updated" or item.update.strip()):
        return ""
    if item.update_period == period.key or item.reviewed_fingerprint == confirmation(item, period):
        return period.key
    return item.update_period or period.key


@dataclass(frozen=True)
class FollowupProblem:
    reason: str
    message: str


def problem_details(item, draft):
    messages = []
    if item.category not in ("issue", "proposal") or item.status not in (
        PROPOSAL_STATUSES if item.category == "proposal" else ISSUE_STATUSES
    ):
        messages.append(FollowupProblem("status", "Choose a valid item type and current status."))
    if not item.text.strip() and (item.category != "issue" or item.included):
        messages.append(FollowupProblem("description", "Enter a description for this item."))
    if item.status in ("updated", "resolved") and not (
        item.evidence_note.strip() or item.references
    ):
        messages.append(FollowupProblem("evidence",
            "Add evidence for the update or resolution: a source page or an entered explanation."
        ))
    valid = {
        source_reference(s, n)
        for s in draft.sources
        for n in range(1, len(s.page_texts) + 1)
    }
    if (item.included or item.status in ("updated", "resolved")) and any(ref not in valid for ref in item.references):
        messages.append(FollowupProblem("sources",
            "A follow-up source changed or is missing. Review its current page again."
        ))
    if item.category == "proposal" and item.reviewed_fingerprint != confirmation(item, draft.period):
        messages.append(FollowupProblem("decision",
            "Confirm this proposal's decision and whether it belongs in this report."
        ))
    if needs_issue_period_confirmation(item, draft.period):
        messages.append(FollowupProblem("period",
            f"Confirm this update is current for {draft.period.label}, or correct the update and status."
        ))
    return tuple(messages)


def problems(item, draft):
    """Compatibility API: messages are unchanged; callers can opt into metadata."""
    return tuple(problem.message for problem in problem_details(item, draft))


def report_text(item):
    item = normalize_proposal(item)
    return f"{_status_label(item.status)} — {item.text}" + (
        "\n" + item.update if item.update.strip() else ""
    )


def render_followups(draft, prefix, field, *, category=None, defer_issue_actions=False, defer_commit=False):
    """Edit carried items in their section, retaining every other category."""
    draft = unique_followup_keys(draft)
    if category is not None:
        if category not in ("issue", "proposal"):
            raise ValueError("Choose equipment issues or proposals to review.")
        if category == "issue":
            from app.monthly_report_issues import render_issue_cards
            return render_issue_cards(draft, prefix, field, defer_actions=defer_issue_actions)
        result = _render_section_followups(draft, prefix, field, category)
        return result if defer_commit else acknowledge_followup_controls(result, prefix)
    from app.monthly_report_issues import apply_issue_action, render_issue_cards
    draft = _render_all_followups(render_issue_cards(draft, prefix, field, defer_actions=True),
                                  prefix, field)
    draft = draft if defer_issue_actions else apply_issue_action(draft, prefix)
    return draft if defer_commit else acknowledge_followup_controls(draft, prefix)


def _render_section_followups(draft, prefix, field, category, *, initially_editing=False):
    import streamlit as st
    from app.monthly_report_issues import _issue_control

    if not any(item.category == category for item in draft.follow_ups):
        # Even with no remaining row, interrupted edits must stay recoverable.
        return _capture_followup_controls(draft, prefix, category, {})
    proposal = category == "proposal"
    if proposal:
        # Migration is report-wide, not conditional on which page is visible.
        draft = replace(draft, follow_ups=tuple(normalize_proposal(item)
                        for item in draft.follow_ups))
    # Carry-over candidates are not current proposals yet. Their cards stay
    # hidden until the section's explicit carry-over choice promotes them.
    display = [item for item in draft.follow_ups
               if item.category == category and not item.carryover_candidate]
    options = {
        source_reference(s, n): f"{s.filename} · {'item' if s.suffix == '.docx' else 'page'} {n}"
        for s in draft.sources
        for n in range(1, len(s.page_texts) + 1)
    }
    draft = _capture_followup_controls(draft, prefix, category, options)
    if not display:
        return draft
    st.markdown("**Carried proposals**" if proposal else "**Open and recently resolved issues**")
    st.caption("Confirm the current decision, or open the proposal to update it." if proposal
               else "Open an item when its details or status changed.")
    from app.monthly_report_followup_navigation import consume_after_capture, field_markup
    consume_after_capture(draft, prefix, category)
    cycle = uuid4().hex
    message = followup_limit_message(draft)
    if message:
        st.error(message)
    visible = _visible_followup_keys(
        [item for item in draft.follow_ups
         if item.category == category and not item.carryover_candidate],
        prefix + "_carried_" + category, "Proposal page")
    items = []
    for original in draft.follow_ups:
        if original.category != category or original.key not in visible:
            items.append(original)
            continue
        item = normalize_proposal(original)
        p = prefix + "_follow_" + item.key + "_compact"
        edit_key = field(p + "_editing", initially_editing)
        confirmed = replace(item, reviewed_fingerprint=confirmation(item, draft.period))
        needs_correction = problems(confirmed, draft)
        request = st.session_state.get(prefix + "_followup_navigation_open", {})
        target = request.get("target")
        if needs_correction or (getattr(target, "item_key", None) == item.key):
            st.session_state[edit_key] = True
        with st.container():
            st.write(item.text)
            state = _status_label(item.status)
            visibility = "Included" if item.included else "Left out of this report"
            st.caption(f"{state} · {visibility} · Carried from {item.carried_from}")
            if item.update.strip():
                st.text(item.update)
            actions = st.columns(3 if not proposal and item.status != "resolved" else 2)
            keep_label = "Confirm unchanged" if proposal else "Still open" if item.status == "ongoing" else "Still correct"
            with actions[0]:
                if st.button(keep_label, key=p + "_keep", disabled=bool(needs_correction)):
                    item = confirmed
                    st.session_state[edit_key] = False
            with actions[1]:
                if st.button("Update proposal" if proposal else "Update issue", key=p + "_edit"):
                    st.session_state[edit_key] = True
            if len(actions) == 3:
                with actions[2]:
                    if st.button("Mark resolved", key=p + "_resolve"):
                        item = replace(item, status="resolved", reviewed_fingerprint="")
                        st.session_state[p + "_status"] = "resolved"
                        st.session_state[edit_key] = True
            if st.session_state[edit_key]:
                identity = _followup_choice_identity(draft, prefix, item)
                st.markdown(field_markup(prefix, item, "description", p + "_text"), unsafe_allow_html=True)
                st.markdown(field_markup(prefix, item, "status", p + "_status", "radio"), unsafe_allow_html=True)
                st.markdown(field_markup(prefix, item, "decision", p + "_status", "radio"), unsafe_allow_html=True)
                st.markdown(field_markup(prefix, item, "evidence", p + "_note"), unsafe_allow_html=True)
                text = _issue_control(st.text_area,
                    "Proposal scope" if proposal else "Issue description",
                    p + "_text", item.text, field, identity=identity, cycle=cycle, height=90, max_chars=4000,
                )
                status = _issue_control(st.radio,
                    "Proposal decision" if proposal else "Current status",
                    p + "_status", item.status, field,
                    identity=identity, cycle=cycle,
                    options=PROPOSAL_STATUSES if proposal else ISSUE_STATUSES,
                    format_func=_status_label, horizontal=True,
                )
                update = _issue_control(st.text_area,
                    "What changed this month?", p + "_update", item.update, field,
                    identity=identity, cycle=cycle, height=90, max_chars=4000,
                )
                evidence = _issue_control(st.text_area,
                    "Evidence or explanation for the status", p + "_note", item.evidence_note, field,
                    identity=identity, cycle=cycle, height=90, max_chars=4000,
                )
                selected = _issue_control(st.multiselect,
                    "Supporting source pages (optional)", p + "_sources_" + _digest(list(options)),
                    [ref for ref in item.references if ref in options], field,
                    identity=identity, cycle=cycle, options=list(options), format_func=options.get,
                ) if options else []
                missing = _followup_missing_links(draft, prefix, item, options)
                if missing:
                    notice = st.empty()
                    st.markdown(field_markup(prefix, item, "sources", p + "_remove_missing_" + _digest(missing), "checkbox"), unsafe_allow_html=True)
                    if _followup_choice(draft, prefix, item, p + "_remove_missing_" + _digest(missing),
                                        "Remove unavailable source links", False, field):
                        missing = ()
                    else:
                        notice.warning("Some saved source links are unavailable. Replace them with current evidence, or explicitly remove them.")
                excluded = not item.included
                if proposal or status == "resolved":
                    excluded = _followup_choice(draft, prefix, item, p + "_excluded",
                        "Leave this proposal out of the report" if proposal else "Leave this resolved item out of the report",
                        excluded, field,
                    )
                elif excluded:
                    st.warning("An open issue must be included in the report.")
                    if st.button("Include this issue again", key=p + "_include"):
                        excluded = False
                        st.session_state[p + "_excluded"] = False
                revised = replace(
                    item, text=text, status=status, update=update, evidence_note=evidence,
                    references=(*selected, *missing), included=not excluded,
                    carryover_candidate=(item.carryover_candidate
                                         if excluded == (not item.included) else False),
                )
                signature = confirmation(revised, draft.period)
                revised = replace(revised, reviewed_fingerprint=signature if item.reviewed_fingerprint == signature else "")
                confirmed = replace(revised, reviewed_fingerprint=signature)
                errors = problems(confirmed, draft)
                for message in errors:
                    st.warning(message)
                if st.button("Confirm update", key=p + "_confirm", disabled=bool(errors)):
                    revised = confirmed
                    st.session_state[edit_key] = False
                item = revised
            if item.reviewed_fingerprint == confirmation(item, draft.period):
                st.caption(f"Confirmed for {draft.period.label}.")
            elif not st.session_state[edit_key]:
                st.caption(f"Confirm this item for {draft.period.label}.")
            items.append(item)
    return replace(draft, follow_ups=tuple(items))


def _render_all_followups(draft, prefix, field):
    """Detailed entry uses the same bounded, receipt-aware proposal editor."""
    return _render_section_followups(draft, prefix, field, "proposal", initially_editing=True)
