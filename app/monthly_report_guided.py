"""A small monthly workspace around the versioned report model."""

from dataclasses import asdict, replace
from contextlib import nullcontext
from functools import partial
import re
from uuid import uuid4

import streamlit as st
from app.monthly_report_picture_uploader import picture_uploader

from app import monthly_report_library as library
from app import monthly_report_active_work as active_work
from app.config import operator_today
from app.memory import (record_report_period, record_report_preferences, record_report_preparer,
                        remembered_report_period, remembered_report_preferences, remembered_report_preparer)
from app.monthly_report_busy_ui import recover_render_busy
from app.monthly_report_checks import preflight
from app.monthly_report_docx import estimate_bytes, estimated_output_ranges, generate_report, normalize_report_image
from app.monthly_report_editor import _grid, _key, _signature, _typed_table
from app.monthly_report_model import (ReportDraft, ResolvedBlock,
                                     layout_blocks, profile_sections, picture_replacement_references)
from app.monthly_report_setup import MONTHLY_BLOCKS, WorkOrderRolloverError, merge_blocks, month_selector, start_report_month, suggested_period
from app.monthly_report_section_help import editor_section_guidance, editor_section_heading_help

# UI location is separate from next-month clearing: issues and renewal plans carry forward.
MONTHLY_EDIT_KEYS = MONTHLY_BLOCKS | {"equipment_issues", "utility_analysis", "capital_renewal", "end_of_life", "proposals", "rfi_matrix", "mbcx_status"}

STEPS = ("1 · Report", "2 · This month’s work", "3 · Site information", "4 · Review & download")


def _retain_approved_pictures(draft, assets, before):
    """After a successful save, organization pictures approved since before serve the entire contract.

    Every site and later report starts with them (#1637, owner, 29 Dec 2026).
    before is the version this save builds on, None for a first save.
    """
    from app.monthly_report_org_chart_defaults import publish_reviewed_picture
    from app.monthly_report_workflow_standards import publish_reviewed_workflows
    problems = []
    for publish in (publish_reviewed_workflows, partial(publish_reviewed_picture, key="org_chart"),
                    partial(publish_reviewed_picture, key="contact_matrix")):
        try:
            publish(draft, assets, before=before)
        except (ValueError, OSError) as exc:
            problems.append(str(exc))
    if problems:
        st.warning("The report was saved, but not all of its organization pictures could be saved for the contract's "
                   "other reports. You can publish each one in its own editor. " + " ".join(dict.fromkeys(problems)))


def _undecided_pictures(state):
    """The optional organization pictures this site's saved content says nothing about."""
    from app.monthly_report_workflow_standards import WORKFLOW_KEYS
    return tuple(key for key in (*WORKFLOW_KEYS, "contact_matrix") if state.block(key) is None)


def _same_recoverable_draft(left, right):
    """Output equality alone does not mean a private upload intent was saved."""
    return (left.fingerprint == right.fingerprint
            and left.cover_recovery_request == right.cover_recovery_request
            and left.water_draft_review == right.water_draft_review)


def _monthly_specs(section):
    # Capacity is standing data but belongs beside utility results in the UI.
    # This routing must not change rollover or standing-review semantics.
    return tuple(b for b in section.blocks if b.key in MONTHLY_EDIT_KEYS or section.key == "scorecards")


def _standing_specs(section):
    monthly = {b.key for b in _monthly_specs(section)}
    return tuple(b for b in section.blocks if b.key not in monthly)


def _rich_text_scope(prefix):
    """Bind callbacks to this report incarnation, including isolated resets.

    The epoch is stable across Streamlit sessions for one storage
    incarnation (live, or one QA generation): a replacement session must
    receive the browser's delivered widget input under the same editor
    identity. A per-session epoch orphaned that input at the framework
    layer, silently discarding edits typed across a session replacement
    (#1240 cycle 3). Entry adopts the journal's recorded epoch verbatim
    (the empty identity for journals predating recorded epochs); the
    derivation below is only a fallback for a session that reaches an
    editor before entry adoption. Deliberate incarnation changes still
    retire the identity: import/setup rotates the epoch, a QA reset
    changes the generation below, and every receipt binds its edit to the
    exact block fingerprint it was made against, so input delivered
    across an incarnation change parks for an explicit choice instead of
    applying.
    """
    epoch = st.session_state.setdefault(
        prefix + "_rich_text_epoch",
        _signature(("rich-text-epoch", st.session_state.get("_monthly_qa_generation", ""))))
    # The durable journal receives its first generation *after* widgets render,
    # and a successful export can rotate that journal while keeping this editor.
    # Its save generation is therefore not an editor incarnation.
    # A deliberate whole-copy replacement rotates the widget incarnation
    # below (see _use_newer): two tabs sharing the journal epoch would
    # otherwise recreate editors under the discarded draft's native keys,
    # letting a delayed event from the old browser tree stamp stale
    # wording with the adopted baseline. Merge adoptions keep the
    # incarnation so parked receipts stay bound to their editors.
    return _signature((prefix, epoch, st.session_state.get("_monthly_qa_generation", ""),
                       st.session_state.get(prefix + "_widget_incarnation", "")))


def _rotate_rich_text_epoch(prefix):
    """Retire the OLD PDF owner before an import/restart changes its scope."""
    if prefix + "_rich_text_epoch" in st.session_state:
        from app.monthly_report_output_ui import discard_current_session_pdf_preview
        discard_current_session_pdf_preview(prefix, _rich_text_scope(prefix))
    st.session_state[prefix + "_rich_text_epoch"] = uuid4().hex


def _retire_rich_text_preview(prefix):
    """Retire the previous session's PDF owner without rotating identity.

    A replacement session re-enters the same report incarnation; only the
    finished-PDF preview bound to the previous session's draft is stale.
    The editor identity stays stable so delivered widget input reaches
    this session (see _rich_text_scope).
    """
    if prefix + "_rich_text_epoch" in st.session_state:
        from app.monthly_report_output_ui import discard_current_session_pdf_preview
        discard_current_session_pdf_preview(prefix, _rich_text_scope(prefix))


def _edited_rich_text(block, text, *, incident_clear_undo=False):
    from app.monthly_report_source_scope import clear_dormant_incident_references, text_edit_references
    refs = text_edit_references(block, text)
    if text.strip() and not block.text.strip() and not incident_clear_undo:
        # Clear keeps the old incident receipts dormant for exact Undo only.
        # New independently authored text is not a use of that old source.
        refs = clear_dormant_incident_references(block)
    return replace(block, source="This month", text=text, references=refs,
                   reviewed_fingerprint="", client_reviewed_fingerprint="")


def _rich_text_editor_key(prefix, block):
    # Callback arguments alone cannot identify a delayed browser value: the
    # framework applies incoming widget state BEFORE invoking its currently
    # registered callback. Give a reset/import a distinct native widget ID.
    # Ordinary edits, journal writes, preview reruns and geometry keep this key.
    # Source-reference changes are ordinary mutations of this same editor.
    # They must not retire its delivered input or its recoverable receipt.
    return (prefix + "_edit_" + block.key + "_text_" +
            _signature(_rich_text_scope(prefix)))


def _mark_explicit_rich_text_edit(marker, widget_key, block, scope, *, preserve_clear_undo=False,
                                  incident_clear_undo=False):
    """Capture the exact submission and the version the operator edited.

    A string alone cannot distinguish an interrupted edit from a stale edit
    after an import or reset. Replay is allowed only against this baseline.
    """
    text = st.session_state.get(widget_key)
    if (block.key == "activity_summary"
            and st.session_state.get("_monthly_report_storage_mode") == "isolated"):
        # Only the explicitly synthetic route emits these bounded metadata
        # receipts. A failed live regression must show what the callback saw,
        # not merely that the final draft unexpectedly became empty.
        from hashlib import sha256
        events = list(st.session_state.get("monthly_qa_activity_callbacks", ()))
        events.append({"widget": _signature(widget_key), "scope": scope,
                       "baseline": block.fingerprint,
                       "before": sha256(block.text.encode()).hexdigest(),
                       "after": sha256(text.encode()).hexdigest() if isinstance(text, str) else "missing"})
        st.session_state["monthly_qa_activity_callbacks"] = tuple(events[-8:])
    if not isinstance(text, str):
        # A removed/uninitialized widget is not an intentional empty edit.
        return
    undo = st.session_state.get(marker + "_clear_undo")
    if not preserve_clear_undo and isinstance(undo, dict) and undo.get("scope") == scope:
        # The same empty fingerprint can recur after deliberate later edits.
        # Equality must not resurrect an earlier destructive-action receipt.
        st.session_state.pop(marker + "_clear_undo", None)
    previous = st.session_state.get(marker)
    receipt = {
        "text": text, "baseline": block.fingerprint,
        "result": _edited_rich_text(block, text, incident_clear_undo=incident_clear_undo).fingerprint, "scope": scope,
    }
    if incident_clear_undo:
        receipt["incident_clear_undo"] = True
    if (isinstance(previous, dict) and previous.get("scope") == scope
            and previous.get("result") == block.fingerprint
            and isinstance(previous.get("baseline"), str)):
        # The shown edit can receive another native action before the full
        # render commits it. Retain only its exact uncommitted parent, never
        # permission to replace an unrelated newer canonical revision.
        receipt["previous_baseline"] = previous["baseline"]
    elif (isinstance(previous, dict) and previous.get("scope") == scope
            and block.fingerprint in (previous.get("baseline"),
                                      previous.get("previous_baseline"))
            and isinstance(previous.get("result"), str)):
        # The draft commit runs before this editor re-registers its callback
        # args, so a rerun interrupted between them delivers this edit
        # against the pre-edit block while canonical already holds this
        # session's previous edit. That previous result is this session's
        # own product of the exact lineage still carried here, so the new
        # edit is sequential, not conflicting. Any other canonical revision
        # still fails the match and parks for an explicit choice.
        receipt["previous_baseline"] = previous["result"]
    st.session_state[marker] = receipt


def _rich_text_receipt_matches(receipt, block):
    return block.fingerprint in (receipt.get("baseline"), receipt.get("previous_baseline"))


def _clear_rich_text_for_this_report(marker, widget_key, block, scope, prefix):
    """Explicit report-only empty edit; obey the same revision/epoch receipt guard.

    The native multiline widget can require an explicit apply gesture after
    editing. This separate action gives the operator a deliberate one-click
    clear without touching original evidence or saved shared report history.
    """
    if _rich_text_scope(prefix) != scope:
        return  # A stale tab cannot clear a different imported/reset report.
    prior_text = st.session_state.get(widget_key, block.text)
    if isinstance(prior_text, str) and prior_text:
        st.session_state[marker + "_clear_undo"] = {
            "text": prior_text, "scope": scope, "token": uuid4().hex,
            "cleared": _edited_rich_text(block, "").fingerprint,
        }
    st.session_state[widget_key] = ""
    _mark_explicit_rich_text_edit(marker, widget_key, block, scope, preserve_clear_undo=True)
    if isinstance(prior_text, str) and prior_text:
        st.session_state[marker]["clear_previous"] = prior_text


def _undo_rich_text_clear(marker, widget_key, block, scope, prefix, token):
    undo = st.session_state.get(marker + "_clear_undo")
    if (not isinstance(undo, dict) or undo.get("token") != token
            or undo.get("scope") != scope or _rich_text_scope(prefix) != scope
            or undo.get("cleared") != block.fingerprint
            or st.session_state.get(widget_key) != block.text):
        return
    st.session_state[widget_key] = undo["text"]
    _mark_explicit_rich_text_edit(marker, widget_key, block, scope, incident_clear_undo=True)
    st.session_state.pop(marker + "_clear_undo", None)


def _pending_rich_text_edit(prefix, block):
    """A delivered callback is newer input before the final draft assignment."""
    key = _rich_text_editor_key(prefix, block)
    receipt = st.session_state.get(key + "_explicitly_edited")
    if (isinstance(receipt, dict)
            and receipt.get("scope") == _rich_text_scope(prefix)
            and _rich_text_receipt_matches(receipt, block)
            and isinstance(receipt.get("text"), str)
            and receipt["text"] != block.text
            and receipt["text"] == st.session_state.get(key)):
        return _edited_rich_text(block, receipt["text"], incident_clear_undo=receipt.get("incident_clear_undo") is True)
    return None


def _capture_pending_rich_text_edits(prefix, blocks):
    """Apply exact delivered edits before a source or sibling structure changes.

    The receipt still belongs to its exact original block/report incarnation.
    Unmatched receipts remain available for explicit recovery in their editor.
    """
    captured = blocks
    for key, block in blocks.items():
        if block.ai_paragraphs:
            continue
        pending = _pending_rich_text_edit(prefix, block)
        if pending is not None:
            if captured is blocks:
                captured = dict(blocks)
            captured[key] = pending
    return captured


def _advance_rich_text_receipt(prefix, before, after):
    """A known source merge may acknowledge only the input it actually used."""
    if before is None or before == after:
        return
    widget_key = _rich_text_editor_key(prefix, before)
    marker = widget_key + "_explicitly_edited"
    receipt = st.session_state.get(marker)
    if (isinstance(receipt, dict) and receipt.get("scope") == _rich_text_scope(prefix)
            and receipt.get("result") == before.fingerprint
            and receipt.get("text") == st.session_state.get(widget_key)):
        # The exact acknowledged result may already contain an earlier source
        # contribution from this render. Carry that receipt through another
        # known merge while its original delivered widget input is unchanged.
        # A different report/block result or newer input cannot be consumed.
        st.session_state[marker] = {**receipt, "result": after.fingerprint}


def _recover_rich_text_edit(marker, widget_key, block, scope):
    recovered = st.session_state.get(marker + "_recovery")
    if isinstance(recovered, dict) and recovered.get("scope") == scope:
        if recovered.get("text") == "" and recovered.get("clear_previous"):
            # Applying a refused Clear is a new, explicit operation against
            # the current wording. Its Undo must restore what this choice
            # removes, not the older wording from the refused operation.
            current_text = st.session_state.get(widget_key, block.text)
            if isinstance(current_text, str) and current_text:
                st.session_state[marker + "_clear_undo"] = {
                    "text": current_text, "scope": scope, "token": uuid4().hex,
                    "cleared": _edited_rich_text(block, "").fingerprint,
                }
        st.session_state[widget_key] = recovered["text"]
        _mark_explicit_rich_text_edit(marker, widget_key, block, scope,
                                     preserve_clear_undo=recovered.get("text") == "" and bool(recovered.get("clear_previous")))
        st.session_state.pop(marker + "_recovery", None)


def _dismiss_rich_text_recovery(key):
    st.session_state.pop(key, None)


def _render_rich_text_recovery(marker, widget_key, block, scope):
    recovery_key = marker + "_recovery"
    recovered = st.session_state.get(recovery_key)
    if not isinstance(recovered, dict):
        return
    if recovered.get("scope") != scope:
        st.session_state.pop(recovery_key, None)
        return
    # A stale full-render or import can leave a genuine interrupted draft
    # edit. Put the conflict beside its actual editor, never inside a collapsed
    # disclosure where a busy operator would miss a refused replacement.
    # Both values are read-only until an explicit revision-bound choice.
    with st.container(border=True):
        st.warning("Your earlier edit was interrupted by a newer version of this section. "
                   "Both versions are available here; nothing has been overwritten.")
        st.markdown("**Current wording (kept in this report)**")
        if block.text:
            st.code(block.text, language=None, wrap_lines=True)
        else:
            st.caption("The current section is empty.")
        st.markdown("**Interrupted wording (not applied)**")
        if recovered["text"]:
            st.code(recovered["text"], language=None, wrap_lines=True)
        else:
            st.caption("Your interrupted edit cleared this section.")
            if recovered.get("clear_previous"):
                st.markdown("**Wording retained from before Clear**")
                st.code(recovered["clear_previous"], language=None, wrap_lines=True)
        st.button("Apply interrupted edit", key=marker + "_apply_recovery",
                  on_click=_recover_rich_text_edit,
                  args=(marker, widget_key, block, scope))
        st.button("Keep current wording", key=marker + "_dismiss_recovery",
                  on_click=_dismiss_rich_text_recovery, args=(recovery_key,))


def _forget_block_widgets(prefix, keys):
    starts = tuple(prefix + "_edit_" + key + "_" for key in keys)
    text_starts = tuple(prefix + "_edit_" + key + "_text_" for key in keys)
    def replaced(key):
        # Native text reconciliation already refreshes canonical wording while
        # retaining mismatched delivered input. Deleting it here loses both.
        return key.startswith(starts) and not key.startswith(text_starts)
    for key in list(st.session_state):
        if replaced(key):
            del st.session_state[key]
    st.session_state["report_draft_mirror"] = {
        key: value for key, value in st.session_state.get("report_draft_mirror", {}).items()
        if not replaced(key)
    }


def _apply_prepared(draft, blocks, additions, incoming_specs, prefix):
    """Apply one reviewed batch atomically; leave the draft intact on conflict."""
    from app.monthly_report_setup import merge_report_block
    specs = {b.key: b for s in draft.sections for b in s.blocks}
    proposed = dict(blocks)
    try:
        for key, block in additions.items():
            incoming = incoming_specs.get(key, specs.get(key))
            if block.rows and blocks.get(key) and blocks[key].rows and specs.get(key) != incoming:
                raise ValueError("The existing table has different columns. Match the uploaded table headings to the current section and try again; nothing was replaced.")
            proposed[key] = merge_report_block(blocks.get(key), block, specs.get(key), incoming, profile=draft.profile)
    except ValueError as exc:
        st.error(str(exc))
        st.caption("Nothing was added. Your current draft is retained; correct the source and try again.")
        return draft, blocks
    changed = {key for key in additions if proposed.get(key) != blocks.get(key)}
    for key in changed:
        _advance_rich_text_receipt(prefix, blocks.get(key), proposed[key])
    _forget_block_widgets(prefix, changed)
    sections = tuple(replace(s, included=s.included or any(b.key in additions for b in s.blocks),
                             blocks=tuple(incoming_specs.get(b.key, b) if b.key in additions else b for b in s.blocks))
                     for s in draft.sections)
    return replace(draft, sections=sections), proposed


def review_destination(draft, block_key):
    follow_up = next((item for item in draft.follow_ups if item.key == block_key), None)
    if follow_up:
        block_key = "proposals" if follow_up.category == "proposal" else "equipment_issues"
    if block_key in {"cover", *(b.key for b in layout_blocks())}:
        return STEPS[0], None
    if block_key == "issues":
        block_key = "equipment_issues"
    section = next((s for s in draft.sections if any(b.key == block_key for b in s.blocks)), None)
    if section:
        if not section.included:
            return STEPS[0], None
        monthly = any(b.key == block_key for b in _monthly_specs(section))
        return STEPS[1] if monthly else STEPS[2], section.key
    return None, None


def review_message(check, draft):
    """Tell a manager what to do and where, without exposing model field IDs."""
    from app.monthly_report_sections import readable_label
    key = check.block_key
    source = next((source for source in draft.sources if source.id == key), None)
    if source is not None and check.code in {"source_facility", "source_period", "source_date_unknown"}:
        target = "site" if check.code == "source_facility" else "date"
        label = "Correct site" if target == "site" else "Correct date"
        return check.message + f" [{label}](#source-details-{source.id}--{target})."
    follow_up = next((item for item in draft.follow_ups if item.key == key), None)
    if follow_up:
        category = "proposals" if follow_up.category == "proposal" else "equipment issues"
        return check.message.replace(key, category) + f" Check this item in {category.capitalize()} above."
    label = readable_label(key) if key else "this report"
    section = next((s.title for s in draft.sections if any(b.key == key for b in s.blocks)), "")
    location = section or "the report fields above"
    if key and not section:
        location = label
    if key in {"issues", "proposals"} and draft.follow_ups:
        location = "Equipment Performance Issues" if key == "issues" else "Pending & Declined Proposals"
    if check.code == "required":
        return f"Add {label.lower()} in {location}."
    if check.code == "ai_date":
        return (check.message + f" Open Help write this summary in {location} above "
                "to read the cited page again. Accept the corrected facts with Use these facts "
                "before updating and reviewing the paragraph.")
    if check.code in {"review", "ai_evidence", "ai_number"}:
        return f"Check the wording and linked evidence for {label.lower()} above, then confirm its review." + (" Correct any unsupported numbers." if check.code == "ai_number" else "")
    if check.code == "client_pages":
        from app.monthly_report_asset_review import deferred_picture_names
        block = next((b for b in draft.blocks if b.key == key), None)
        if block is not None and deferred_picture_names(block, draft.sources):
            return check.message + " The Correction controls are in the picture review in Review and download below."
        return f"Review the new or changed pictures in {label} above and confirm they are relevant and have no prices. Unchanged reviewed pictures stay ready."
    if check.code == "library_save":
        return f"The shared replacement for {label.lower()} needs confirmation before it can be saved. Keep the existing saved content to continue."
    message = check.message
    if check.code == "carried_period":
        return f"{location} — {label}: {message} [Edit this section](#report-section-{review_destination(draft, key)[1] or 'cover'})."
    if key:
        message = message.replace(key, label).replace(key.replace("_", " "), label.lower())
    if check.code in {"placeholder", "pricing", "period"} and key:
        message += " Correct it in " + ("the cover details" if key == "cover" else location) + " above."
    return message


def generation_block_reason(*, conflict, checks, warnings_ok):
    """Explain the existing export gate without weakening it."""
    if conflict:
        return "Another version was saved. Compare the saved changes above and accept the current revision before generating."
    blocking = sum(bool(check.blocking) for check in checks)
    warnings = sum(not check.blocking for check in checks)
    if blocking:
        noun = "item" if blocking == 1 else "items"
        if warnings and not warnings_ok:
            warning_noun = "warning" if warnings == 1 else "warnings"
            return (f"Resolve the {blocking} required {noun} and acknowledge the "
                    f"{warnings} {warning_noun} listed above to enable Create Word and PDF.")
        return f"Resolve the {blocking} required {noun} listed above to enable Create Word and PDF."
    if not warnings_ok:
        return "Read the specific warnings above, then check ‘I checked these specific warnings’ to enable Create Word and PDF."
    return ""



def generation_block_actions(draft, *, conflict, checks, warnings_ok):
    """Actionable, section-linked explanations for each existing export gate."""
    actions = []
    if conflict:
        actions.append((
            "Compare the newer saved version and choose Continue with my draft.",
            "#monthly-conflict-review", "Compare saved changes",
        ))
    for check in checks:
        if not check.blocking and warnings_ok:
            continue
        key = check.block_key
        section = next((section for section in draft.sections
                        if section.key == key or any(block.key == key for block in section.blocks)), None)
        source = next((source for source in draft.sources if source.id == key), None)
        if check.code == "client_pages":
            from app.monthly_report_asset_review import deferred_picture_names
            block = next((b for b in draft.blocks if b.key == key), None)
            if block is not None and deferred_picture_names(block, draft.sources):
                message = review_message(check, draft)
            else:
                message = "Review the new or changed pictures and confirm that they are relevant and contain no prices."
            target, label = "#report-review", "Review pictures"
        elif source is not None and check.code in {"source_facility", "source_period", "source_date_unknown"}:
            message = review_message(check, draft)
            detail = "site" if check.code == "source_facility" else "date"
            target, label = f"#source-details-{source.id}--{detail}", "Correct source details"
        elif section is not None:
            message = review_message(check, draft)
            target, label = "#report-section-" + section.key, "Edit this section"
        elif key in {"cover", "cover_photo"}:
            message = review_message(check, draft)
            target, label = "#report-review" if key == "cover_photo" else "#report-prepared-by", "Review cover"
        else:
            message = review_message(check, draft)
            target, label = "#report-review", "Review the report"
        if not check.blocking:
            message = "Read and acknowledge this warning: " + message
        actions.append((message, target, label))
    if not warnings_ok:
        actions.append((
            "Check ‘I checked these specific warnings’ after reviewing the warnings above.",
            "#report-review", "Review warnings",
        ))
    return tuple(dict.fromkeys(actions))


def render_generation_block_actions(draft, *, conflict, checks, warnings_ok, compact=False):
    """Keep the reasons and correction links in the action's own viewport."""
    actions = generation_block_actions(
        draft, conflict=conflict, checks=checks, warnings_ok=warnings_ok)
    if not actions:
        return
    if compact:
        # The warnings above already contain the full text and their native
        # correction controls. Keep fallback routes without repeating each
        # warning below the acknowledgment or mounting another scroll box.
        links = tuple(dict.fromkeys((target, label) for _, target, label in actions
                                    if target != "#report-review"))
        if links:
            st.caption(" · ".join(f"[{label}]({target})" for target, label in links))
        return
    # Long preflight lists scroll independently so the Generate action remains
    # alongside them at narrow widths; every reason is still available.
    # Streamlit 1.61 rejects height=None; "content" is its default height.
    with st.container(height=180 if len(actions) > 3 else "content", border=False):
        for message, target, label in actions:
            st.caption(f"Before generating: {message} [{label}]({target})")


def monthly_entries_by_section(draft):
    """Count substantive monthly inputs, not corporate furniture or blank grids.

    This is an advisory signal, not a content-approval or completion check.
    Contract defaults and old library text do not establish work this month.
    """
    from app.monthly_report_model import included_sections
    blocks = {block.key: block for block in draft.blocks}
    present = []
    for section in included_sections(draft.sections):
        for spec in section.blocks:
            if spec.key not in MONTHLY_EDIT_KEYS:
                continue
            block = blocks.get(spec.key)
            if block is None or block.source in ("Omit", "Library", "Stock text"):
                continue
            if (block.text.strip() or block.rows or block.asset_hashes
                    or block.org_nodes or any(table.rows for table in block.extra_tables)):
                present.append(section.key)
                break
    return tuple(present)


def _standing_signature(blocks, included):
    keys = included | {b.key for b in layout_blocks()}
    return _signature(sorted((b.key, b.fingerprint) for b in blocks
                             if b.key not in MONTHLY_EDIT_KEYS and b.key in keys))


def _initial_draft(state, period, prepared, *, assets=None):
    blocks = []
    for spec in (*[b for s in profile_sections(state.profile) for b in s.blocks], *layout_blocks()):
        saved = state.block(spec.key)
        if saved:
            blocks.append(saved)
        else:
            # A missing input is not evidence of a transition, outage, or lack
            # of activity. Stock paragraphs remain explicit editor choices;
            # never inject them as facts into a new client-facing report.
            # Fresh capacity must remain available for entry/first-fill. Saved
            # omissions above remain pinned, whether empty or populated.
            source = "This month" if spec.required or spec.key == "thermal_capacity" else "Omit"
            blocks.append(ResolvedBlock(spec.key, source))
    draft = ReportDraft(state.profile, period, prepared, profile_sections(state.profile), tuple(blocks))
    if assets is not None:
        from app.monthly_report_org_chart_defaults import apply_defaults as apply_chart_defaults
        for key in ("org_chart", "contact_matrix"):
            draft = apply_chart_defaults(draft, assets, initial_profile_state=state, key=key,
                                         undecided=_undecided_pictures(state))
        draft = _contract_pictures(draft, assets, state)
    return draft


def _contract_pictures(draft, assets, state):
    """Offer a new report the pictures its contract's accepted starting report brought, still to review."""
    try:
        from app.monthly_report_reference_visuals import apply_candidates
        return apply_candidates(draft, assets, initial_profile_state=state)
    except (library.LibraryError, OSError) as exc:
        st.warning("Saved reference artwork could not be included. Its original is unchanged; "
                   "review or add the pictures in this report. " + str(exc))
        return draft


def _follow_contract_pictures(draft, assets):
    """Last month's unchanged copies of the contract's organization pictures take their current version."""
    from app.monthly_report_org_chart_defaults import follow_contract as follow_picture
    from app.monthly_report_workflow_standards import follow_contract as follow_workflows
    pictures = {}
    try:
        followed = follow_workflows(draft, pictures)
        for key in ("org_chart", "contact_matrix"):
            followed = follow_picture(followed, pictures, key=key)
        assets.update(pictures)
        return followed
    except (ValueError, OSError) as exc:
        st.warning("The contract's current organization pictures could not be read. "
                   "This report keeps last month's pictures. " + str(exc))
        return draft


def _retained_content(block):
    """True when a block holds anything a report could print."""
    def filled(rows):
        return any(str(cell).strip() for row in rows for cell in row if cell is not None)
    return any((block.text.strip(), filled(block.rows), block.asset_hashes,
                any(filled(table.rows) for table in block.extra_tables), block.org_nodes, block.ai_paragraphs))


def _include_left_out_key(prefix, key):
    return prefix + "_edit_" + key + "_include_left_out"


def included_left_out(prefix, key):
    """True only in the run where this block's explicit Include was chosen."""
    return st.session_state.get(_include_left_out_key(prefix, key)) is True


def _include_left_out(spec, block, prefix):
    """Offer a left-out block back to this report exactly as it stands.

    Editing text or rows already includes a block again; attached pages and
    photo grids may have nothing to edit. Source-linked wording and Water
    pages keep their own include controls.
    """
    if (block.source != "Omit" or block.ai_paragraphs or spec.key == "water_reports"
            or not _retained_content(block)):
        return block
    st.caption("Left out of this report. Its content is kept.")
    if spec.key == "mbcx_report" and block.text.strip():
        st.caption("Including these pages also includes the retained page notes below; edit or clear them first if needed.")
    if st.button("Include in this report", key=_include_left_out_key(prefix, spec.key)):
        return replace(block, source="This month", reviewed_fingerprint="", client_reviewed_fingerprint="")
    return block


def complete_guided_sections(draft):
    """Keep every standard section, including intentionally blank sections.

    Existing order, titles, imported schemas and content remain authoritative.
    Older partial designs gain the missing sections and standard block slots;
    this guided working copy never requires content just to retain a heading.
    A section the user left out keeps its content left out, so making it
    present never republishes it: its blocks become Omit (content kept, a
    pending library replacement cancelled) and its carried issues or
    proposals are left out of this report; an explicit edit or include
    restores them. Left out means excluded by the profile, or off although
    normally on; an appendix that is merely off by default (RFI) is not a
    user's choice. A profile-excluded section missing from an older draft
    counts too, through its standard blocks; a confirmed proposal stays
    confirmed as left out, and legacy issue prose becomes left-out issues.
    """
    from app.monthly_report_followups import confirmation
    from app.monthly_report_model import default_sections, optional_sections
    # RFI is on by default since the owner's decision (11 Dec 2026), but older
    # drafts had it off by default; turning it off was never a choice there.
    chosen = set(draft.profile.excluded_sections) | {
        section.key for section in (*default_sections(), *optional_sections())
        if section.included and section.key != "rfi"}
    present = {section.key: section for section in draft.sections}
    standard_specs = {section.key: section for order in ((), draft.profile.section_order)
                      for section in profile_sections(replace(draft.profile, excluded_sections=(), section_order=order))}
    sections_out = {section.key for section in draft.sections if not section.included and section.key in chosen}
    sections_out |= {key for key in draft.profile.excluded_sections if key not in present and key in standard_specs}
    # Explicit whole-section choices retain every block and follow-up so
    # checking the section again restores it without destructive conversion.
    sections_out -= set(draft.omitted_sections)
    # Both the slots a legacy section still lists and the standard slots
    # restored below: a retained block in either stays left out.
    left_out = {block.key for key in sections_out for section in (present.get(key), standard_specs.get(key))
                if section is not None for block in section.blocks}

    def leave_out(item):
        left = replace(item, included=False)
        confirmed = item.reviewed_fingerprint and item.reviewed_fingerprint == confirmation(item, draft.period)
        return replace(left, reviewed_fingerprint=confirmation(left, draft.period)) if confirmed else left

    if "issues" in sections_out:
        # Legacy issue prose becomes issue items first, so each is left out
        # and can be included again, rather than hidden in an omitted block.
        from app.monthly_report_issues import canonical_issues
        try:
            draft = canonical_issues(draft)
        except ValueError:
            pass
    draft = replace(draft, blocks=tuple(
        replace(block, source="Omit", pending_library_save=False)
        if block.key in left_out and block.source != "Omit" and _retained_content(block) else block
        for block in draft.blocks), follow_ups=tuple(
        leave_out(item)
        if item.included and ("issues" if item.category == "issue" else "proposals") in sections_out else item
        for item in draft.follow_ups))
    native_order = (draft.profile.section_order if draft.profile.template.startswith(
        ("enfra_native:", "enfra_master:")) else ())
    optional_keys = {"rfi", *(section.key for section in optional_sections())}
    allowed = {section.key for section in default_sections() if section.key not in optional_keys}
    allowed.update(key for key in native_order if key in optional_keys)
    if not native_order:
        allowed.add("rfi")
        allowed.update(section.key for section in draft.sections if section.key in optional_keys)
    # The design owns optional sections and their position. Missing core
    # sections still remain available, including deliberately blank sections.
    order = tuple(dict.fromkeys((*native_order, *(section.key for section in draft.sections),
                                 *(section.key for section in default_sections()))))
    order = tuple(key for key in order if key in allowed)
    full_profile = replace(draft.profile, section_order=order, section_block_order=(), excluded_sections=())
    standard = {section.key: section for section in profile_sections(full_profile)}
    existing = {section.key: section for section in draft.sections}
    sections = []
    for key in order:
        section = existing.get(key, standard[key])
        present = {block.key for block in section.blocks}
        additions = tuple(block for block in standard[key].blocks if block.key not in present)
        existing_blocks = section.blocks
        if key == "water" and "water_reports" in present:
            update = next((block for block in additions if block.key == "water_monthly_update"), None)
            if update is not None:
                # Upgrade an older page-only schema without rearranging any
                # preexisting custom blocks or a deliberately placed update.
                before_pages = next(i for i, block in enumerate(existing_blocks) if block.key == "water_reports")
                existing_blocks = (*existing_blocks[:before_pages], update, *existing_blocks[before_pages:])
                additions = tuple(block for block in additions if block is not update)
        sections.append(replace(section, included=key not in draft.omitted_sections,
                                blocks=tuple(replace(block, required=False) for block in (*existing_blocks, *additions))))
    # A newly chosen master can remove an optional section entirely. Keep
    # the remembered content in the draft, but retire report-only omission
    # keys for sections that no longer exist; otherwise the library correctly
    # rejects the next save/reopen as an invalid section choice.
    retained = {section.key for section in sections}
    omitted = tuple(key for key in draft.omitted_sections if key in retained)
    return replace(draft, sections=tuple(sections), omitted_sections=omitted)


def _review_carried_update(block, period, prefix):
    from app.monthly_report_setup import carried_period, confirm_current_period
    # Observe omitted/empty/accepted states too: returning to equal picture
    # content must not revive a confirmation from an earlier incarnation.
    marker = prefix + "_current_period_observation_" + block.key
    identity = (_rich_text_scope(prefix), period.key, block.fingerprint)
    observed = st.session_state.get(marker)
    if not isinstance(observed, dict) or observed.get("identity") != identity:
        observed = {"identity": identity, "token": uuid4().hex}
        st.session_state[marker] = observed
    previous = carried_period(block, period)
    if previous is None:
        return block
    st.info(f"This update was carried from {previous.label}. Check its wording and any charts for {period.label} before including it.")
    # Equal content in a replacement editor is not the same acknowledgement.
    # Include the scope in the native widget identity, not only its callback.
    key = prefix + "_current_period_" + block.key + "_" + observed["token"]
    from app.monthly_report_correction_ui import native_warning_marker
    st.markdown(native_warning_marker(prefix, "carried_period", block.key,
                                      block.fingerprint, key), unsafe_allow_html=True)
    if st.button(f"This update is correct for {period.label}", key=key):
        confirmed = confirm_current_period(block, period)
        st.session_state[marker] = {
            "identity": (*identity[:-1], confirmed.fingerprint), "token": uuid4().hex,
        }
        return confirmed
    return block


def _period_editor_transition(prefix, block, period):
    """Replay only an exact item decision if its full draft commit was interrupted."""
    key = prefix + "_period_transition_" + block.key
    pending = st.session_state.get(key)
    if not isinstance(pending, dict):
        return block
    if pending.get("scope") != (_rich_text_scope(prefix), period.key):
        st.session_state.pop(key, None)
        return block
    result = pending["result"]
    if result.fingerprint == block.fingerprint:
        st.session_state.pop(key, None)
        return block
    if block.fingerprint in pending.get("baselines", ()):
        st.session_state[prefix + "_period_editor_refresh"] = True
        return result
    st.session_state.pop(key, None)
    st.info("This dated item changed before its earlier choice finished. Review the current wording again.")
    return block


def _record_period_editor_transition(prefix, canonical_before, before, after, period, editor_key):
    if before == after:
        return after
    st.session_state[prefix + "_period_transition_" + before.key] = {
        "scope": (_rich_text_scope(prefix), period.key),
        "baselines": (canonical_before.fingerprint, before.fingerprint), "result": after,
    }
    # The item operation includes the current manual edit. Its former text
    # callback must not restore the pre-decision value if this editor key returns.
    st.session_state.pop(editor_key + "_explicitly_edited", None)
    st.session_state[prefix + "_period_editor_refresh"] = True
    return after


def _refresh_period_editors_after_commit(prefix):
    # Business actions may change visible wording; refresh only after the whole
    # canonical draft and its recovery attempt completed, never mid-editor.
    period_refresh = st.session_state.pop(prefix + "_period_editor_refresh", False)
    grid_refresh = st.session_state.pop(prefix + "_work_order_grid_refresh", False)
    source_refresh = st.session_state.pop(prefix + "_source_manager_refresh", False)
    if period_refresh or grid_refresh or source_refresh:
        st.rerun()


def _has_request_rows(block):
    from app.monthly_report_table_entry_ui import has_rows
    return has_rows(block)


def _edit_content(spec, block, state, prefix, assets, field, draft=None, *, edit_text=True,
                  manage_saved_pictures=True, inline_photo_intake=False, page_actions_open=True,
                  text_label=None, text_height=140):
    block = _include_left_out(spec, block, prefix)
    from app.monthly_report_correction_ui import render_inline_block_repairs
    block = render_inline_block_repairs(spec, block, prefix)
    if draft is not None:
        from app.monthly_report_period_roll import restore_cleared, roll_placeholder
        if (note := roll_placeholder(block, draft.period)):
            st.caption(note)  # the editor below is the Add action
        if restore_cleared(block, draft.period) is not None and st.button(
                "Bring back last month's text", key=prefix + "_restore_cleared_" + spec.key):
            return restore_cleared(block, draft.period)
        from app.monthly_report_non_narrative_recovery import edit_active_cell
        block, cell_editor_active = edit_active_cell(draft, block, prefix, field)
        if cell_editor_active:
            # One authoritative correction editor: the ordinary grid stays
            # unmounted until this exact cell is applied or cancelled.
            return block
    if draft is not None and spec.type == "image_grid":
        # The existing photo slider rejects saved values outside its 1–6
        # options before Review can display a correction. Keep the exact
        # block and its photos intact until the explicit fix above is chosen.
        if type(block.photos_per_page) is not int or not 1 <= block.photos_per_page <= 6:
            st.caption("This photo grid has an invalid saved page density. "
                       "Choose the correction above before editing its captions.")
            return block
        from app.monthly_report_visual_ui import edit_photos
        return edit_photos(draft, block, prefix, assets, field, show_preview=False)
    key = prefix + "_edit_" + spec.key
    edit_tables = True
    request_notice = None
    from app.monthly_report_table_entry_ui import EMPTY_TABLES, empty_text_seed, entry_open, has_values
    optional_table = spec.key in EMPTY_TABLES
    from app.monthly_report_row_cards_ui import CARD_TABLES
    row_cards = spec.key in CARD_TABLES and (spec.type in ("table", "work_order_grid") or block.extra_tables)
    if optional_table and row_cards:
        # Add request opens one request's named fields; that editor is never
        # report content until a field holds something.
        request_notice = st.empty()
    elif optional_table and (spec.type in ("table", "work_order_grid") or block.extra_tables):
        # A fresh report shows an honest empty state. Add opens the
        # existing native grid; an empty editor slot is never report content.
        # Reset/import/source replacement receives different native IDs while
        # ordinary row edits keep the same mounted editor and input seed.
        from app.monthly_report_widget_identity import widget_references
        key += "_" + _signature((_rich_text_scope(prefix), widget_references(block),
                                 tuple(table.reference for table in block.extra_tables)))
        request_notice = st.empty()
        edit_tables = entry_open(block, key)
    # Source-linked text has its own evidence-aware editor above. Do not echo a
    # competing read-only copy below that editor or add a second text control.
    if spec.type not in ("rich_text", "stock_text") and block.text.strip() and not block.ai_paragraphs:
        retained_mbcx = spec.key == "mbcx_report"
        notes_label = ("Retained page notes (left out)" if block.source == "Omit"
                       else "Page notes included in this report") if retained_mbcx else "Notes included in this section"
        notes_scope = (block.references, _rich_text_scope(prefix)) if retained_mbcx else block.references
        notes = st.text_area(notes_label, key=field(key + "_notes_" + _signature(notes_scope), block.text),
                             height=120, **({"value": block.text} if retained_mbcx else {}))
        if notes != block.text:
            source = "Omit" if retained_mbcx and block.source == "Omit" else "This month"
            block = replace(block, source=source, text=notes, reviewed_fingerprint="", client_reviewed_fingerprint="")
    if row_cards:
        from app.monthly_report_table_column_recovery import (
            fixed_width_defect, edit_missing_positions, missing_positions)
        if fixed_width_defect(spec, block) > 0:
            st.warning("This row table has more values than saved column headings. "
                       "The original rows are unchanged. Confirm the positional "
                       "column correction in Review before editing a row.")
            return block
        if block.extra_tables:
            tables = tuple(edit_missing_positions(table, block, number, prefix, field)
                           for number, table in enumerate(block.extra_tables))
            if tables != block.extra_tables:
                block = replace(block, extra_tables=tables, source="This month",
                                reviewed_fingerprint="", client_reviewed_fingerprint="")
            if any(missing_positions(table) for table in tables):
                st.warning("An imported table has more values than headings. "
                           "Enter and confirm its missing positional headings above; "
                           "row-card editing remains closed to protect those values.")
                return block
        from app.monthly_report_row_cards_ui import edit_row_cards
        quiet = not (block.text.strip() or block.asset_hashes or block.org_nodes or block.ai_paragraphs)
        block = edit_row_cards(spec, block, prefix, field, notice=request_notice,
                               empty=EMPTY_TABLES[spec.key][0] if optional_table and quiet else None)
    if block.extra_tables and edit_tables and not row_cards:
        from app.monthly_report_editor import _cell_text
        tables = []
        rows_edited = False
        for n, table in enumerate(block.extra_tables):
            from app.monthly_report_source_scope import is_inspection_table
            if is_inspection_table(block, table):
                # Issue cards already show readings included in their section.
                if spec.key != "equipment_issues":
                    from app.monthly_report_inspection_review_ui import show_included_table
                    show_included_table(table)
                tables.append(table)
                continue
            from app.monthly_report_table_column_recovery import edit_missing_positions
            table = edit_missing_positions(table, block, n, prefix, field)
            if not table.columns:
                # A headerless imported table has no native grid schema yet.
                # Keep every positional source cell until headings are explicitly
                # confirmed; never round-trip an empty dataframe into its rows.
                tables.append(table)
                continue
            from app.monthly_report_table_review_ui import review_table_headings
            table = review_table_headings(table, key + f"_imported_{n}", field)
            if spec.key == "work_orders" or len(block.extra_tables) > 1:
                from app.monthly_report_source_table_labels import table_task_label
                st.text(table_task_label(table, spec.key, position=n,
                                         total=len(block.extra_tables)))
            display_columns = table.columns
            grid_identity = table.columns
            if len(set(display_columns)) != len(display_columns):
                display_columns = tuple(f"{index + 1}. {title}" for index, title in enumerate(display_columns))
                # Retire old collapsed seeds without renaming canonical headings.
                grid_identity = ("physical-columns-v1", table.columns)
            seed = [dict(zip(display_columns, r)) for r in table.rows] or [dict.fromkeys(display_columns)]
            if optional_table:
                seed = empty_text_seed(seed)
            grid_key = key + f"_imported_{n}_" + _signature(grid_identity)
            if spec.key == "work_orders":
                from app.monthly_report_work_order_rows_ui import edit_imported_work_order_table
                report_scope = ((draft.profile.contract, draft.profile.key, draft.period.key)
                                if draft is not None else ())
                scope = (_rich_text_scope(prefix), report_scope, block.references,
                         tuple(item.reference for item in block.extra_tables))
                tables.append(edit_imported_work_order_table(table, key + f"_imported_{n}", scope, prefix))
                continue
            rows = _grid(grid_key, seed, num_rows="dynamic", hide_index=True)
            rows_edited = rows_edited or rows != seed
            # Opening a blank imported frame must retain its original
            # structure/reference without pretending its editor slot is data.
            edited_rows = tuple(tuple(_cell_text(r.get(c)) for c in display_columns) for r in rows
                                if any(v is not None and (str(v).strip() if optional_table else v != "") for v in r.values()))
            tables.append(table if optional_table and (rows == seed or not edited_rows and not has_values(table.rows))
                          else replace(table, rows=edited_rows))
        if optional_table and tuple(tables) != block.extra_tables:
            block = replace(block, source="This month", extra_tables=tuple(tables),
                            reviewed_fingerprint="", client_reviewed_fingerprint="")
        elif not optional_table and rows_edited and block.source == "Omit" and spec.key != "mbcx_report":
            # As with its notes, an explicit row edit includes a left-out
            # imported table again; merely showing it changes nothing.
            block = replace(block, source="This month", extra_tables=tuple(tables),
                            reviewed_fingerprint="", client_reviewed_fingerprint="")
        else:
            block = replace(block, extra_tables=tuple(tables))
    if spec.type in ("rich_text", "stock_text") and block.ai_paragraphs:
        # The authoritative source-linked text editor is rendered earlier.
        pass
    elif spec.type in ("rich_text", "stock_text") and edit_text:
        canonical_before = block
        if draft is not None and not block.ai_written:
            block = _period_editor_transition(prefix, block, draft.period)
        editor_key = _rich_text_editor_key(prefix, block)
        changed_marker = editor_key + "_explicitly_edited"
        scope = _rich_text_scope(prefix)
        displayed = st.session_state.get(editor_key, block.text)
        seeded_key = changed_marker + "_seeded_text"
        seeded_before = st.session_state.get(seeded_key)
        receipt = st.session_state.get(changed_marker)
        valid = (isinstance(receipt, dict) and isinstance(receipt.get("text"), str)
                 and receipt.get("scope") == scope)
        consumed_text = None
        if valid and receipt.get("result") == block.fingerprint:
            # Acknowledge the exact resulting block, not merely equal wording.
            # Its delivered text stays explained even when a later merge
            # moved canonical wording past it.
            consumed_text = receipt["text"]
            st.session_state.pop(changed_marker, None)
            receipt = None
            valid = False
        submitted = (valid and _rich_text_receipt_matches(receipt, block)
                     and receipt["text"] == displayed)
        if valid and not submitted:
            # Do not overwrite newer content or lose the interrupted operator
            # input. Recovery is report-scoped and requires an explicit choice.
            st.session_state[changed_marker + "_recovery"] = receipt
        if displayed != block.text and not submitted:
            # Only an unacknowledged exact on_change receipt permits changing
            # canonical text. Divergent wording that nothing explains is
            # delivered operator input whose callback context was lost (a
            # replacement session, an interrupted rerun): park it for the
            # same explicit choice instead of silently resetting it away
            # (#1240 cycle 3). Wording is explained when a consumed receipt
            # already accounted for it, when it is exactly what this editor
            # last seeded (canonical wording moved programmatically, e.g.
            # totals appended or a merge applied, and the widget lags), or
            # when it is already parked; input retired by a deliberate
            # report restart also resets without parking. A blank parks
            # only when this session had seeded non-empty wording (a
            # delivered clear whose callback was lost); a blank first mount
            # is a hydration artifact, not input.
            parked = st.session_state.get(changed_marker + "_recovery")
            explained = displayed == consumed_text or displayed == seeded_before or (
                isinstance(parked, dict) and parked.get("text") == displayed)
            # A blank first mount was classified as a hydration artifact
            # and redrawn; that classification survives the redraw so the
            # still-blank widget is not re-read as a delivered clear. The
            # marker is consumed below once the widget shows canonical
            # wording, so a later genuine lost-callback clear still parks.
            hydration_blank = (displayed == "" and st.session_state.get(
                changed_marker + "_hydration_blank") == block.fingerprint)
            if (not explained and not hydration_blank
                    and (displayed != "" or (isinstance(seeded_before, str) and seeded_before != ""))
                    and not st.session_state.get(prefix + "_discard_input_suppress")):
                st.session_state[changed_marker + "_recovery"] = {
                    "text": displayed, "baseline": block.fingerprint,
                    "result": _edited_rich_text(block, displayed).fingerprint,
                    "scope": scope,
                }
            st.session_state[editor_key] = block.text
        if submitted:
            # Bind every control below to the wording actually being shown.
            # Registering against the pre-edit block makes the next Clear or
            # textarea callback look stale even after this edit is committed.
            # Keep an exact receipt until the authoritative draft agrees, and
            # collapse any delivered parent chain to this canonical baseline.
            # A chain that was actually used keeps its delivered-against
            # fingerprint as lineage, so a further edit delivered with the
            # same stale args after another interrupted render still chains
            # onto this session's own product instead of parking.
            lineage = receipt.get("previous_baseline")
            delivered_against = receipt.get("baseline")
            receipt = {**receipt, "baseline": block.fingerprint}
            if lineage is not None and delivered_against != block.fingerprint:
                receipt["previous_baseline"] = delivered_against
            else:
                receipt.pop("previous_baseline", None)
            st.session_state[changed_marker] = receipt
            block = _edited_rich_text(block, receipt["text"],
                                     incident_clear_undo=receipt.get("incident_clear_undo") is True)
        else:
            # A mismatched/old receipt never authorizes a later overwrite.
            st.session_state.pop(changed_marker, None)
        # The widget now shows block.text (seeded, reset, or just edited):
        # remember it so a later programmatic change to canonical wording
        # reads as the widget lagging, not as lost operator input.
        st.session_state[seeded_key] = block.text
        if displayed == block.text:
            # Canonical wording reached the widget: any first-mount
            # hydration classification is spent.
            st.session_state.pop(changed_marker + "_hydration_blank", None)
        editor_anchor = "report-editor-" + spec.key
        if draft is not None:
            from html import escape
            from app.monthly_report_correction_ui import (
                text_warning_marker, required_text_focus_markup)
            st.markdown('<span id="' + escape(editor_anchor, quote=True) + '"></span>' +
                        text_warning_marker(draft, block, prefix, editor_key) +
                        required_text_focus_markup(draft, block, prefix),
                        unsafe_allow_html=True)
        from app.monthly_report_native_loading import reserve_text_area
        reserve_text_area(editor_key, text_height)
        # Register the editor for draft mirroring WITHOUT pre-seeding its
        # value. A replacement session's first render must let the framework
        # apply the browser's delivered widget state at instantiation,
        # where the guard below can park it; pre-seeding canonical text
        # would clobber that delivered input before it is ever seen.
        registered = set(st.session_state.get("report_widget_keys", ()))
        if editor_key not in registered:
            registered.add(editor_key)
            st.session_state["report_widget_keys"] = tuple(sorted(registered))
        st.text_area(
            text_label or spec.key.replace("_", " ").capitalize(),
            # The native protocol default must agree with the actual draft.
            # A new browser mount initially reads this field; relying solely
            # on a one-shot set_value leaves an empty value it can echo on a
            # later unrelated button/fragment request. In pinned 1.61.1 a keyed
            # text area's ID excludes value (only max_chars is whitelisted),
            # so changing this default does not remount or reset current input.
            value=block.text,
            key=editor_key, height=text_height,
            on_change=_mark_explicit_rich_text_edit,
            args=(changed_marker, editor_key, block, scope))
        applied = st.session_state.get(editor_key)
        if isinstance(applied, str) and applied != block.text:
            # Instantiation applied delivered input this render had not
            # seen (a replacement session's first frame). Park it and
            # redraw so the explicit choice renders beside the editor; the
            # redraw's reconciliation resets the widget to canonical
            # wording with the parked text preserved for that choice. A
            # blank parks only when this session had seeded non-empty
            # wording (a delivered clear); a blank first mount is a
            # hydration artifact: redraw to re-seed canonical wording
            # without parking it as an edit.
            if ((applied != "" or (isinstance(seeded_before, str) and seeded_before != ""))
                    and not st.session_state.get(prefix + "_discard_input_suppress")):
                st.session_state[changed_marker + "_recovery"] = {
                    "text": applied, "baseline": block.fingerprint,
                    "result": _edited_rich_text(block, applied).fingerprint,
                    "scope": scope,
                }
            elif applied == "":
                # Hydration artifact: remember the classification across
                # the redraw so the blank is not re-read as a clear.
                st.session_state[changed_marker + "_hydration_blank"] = block.fingerprint
            st.rerun()
        if spec.key == "activity_summary":
            st.button(
                "Clear Activity for this report",
                # A reused native button ID can retain an obsolete widget
                # action after multiple edit/clear/re-entry reruns. Bind the
                # control to the exact current block as well as report epoch,
                # just as shared fixture actions bind their original SHA.
                key=prefix + "_clear_activity_report_" + _signature((scope, block.fingerprint)),
                disabled=(not block.text and not displayed),
                help="Clears only this working report's Activity wording, not source files, older report versions or standing information.",
                on_click=_clear_rich_text_for_this_report,
                args=(changed_marker, editor_key, block, scope, prefix),
            )
            undo = st.session_state.get(changed_marker + "_clear_undo")
            if (isinstance(undo, dict) and undo.get("scope") == scope
                    and undo.get("cleared") == block.fingerprint):
                st.button("Undo Clear Activity", key=changed_marker + "_undo_clear_" + undo["token"],
                          help="Restores the wording removed by this Clear in this report only. Later edits are kept.",
                          on_click=_undo_rich_text_clear,
                          args=(changed_marker, editor_key, block, scope, prefix, undo["token"]))
        _render_rich_text_recovery(changed_marker, editor_key, block, scope)
        if draft is not None and not block.ai_written:
            from app.monthly_report_period_items_ui import render_period_items
            section_title = next((section.title for section in draft.sections
                                  if any(item.key == spec.key for item in section.blocks)),
                                 spec.key.replace("_", " ").capitalize())
            resolved = render_period_items(block, draft.period, draft.sources, prefix,
                section_title=section_title, editor_anchor=editor_anchor)
            block = _record_period_editor_transition(prefix, canonical_before, block, resolved, draft.period, editor_key)
    elif edit_tables and not row_cards and spec.type in ("table", "work_order_grid") and (block.rows or not block.extra_tables):
        from app.monthly_report_table_column_recovery import fixed_width_defect
        if fixed_width_defect(spec, block) > 0:
            # The native grid can only display named columns; editing it now
            # would irreversibly omit the trailing source cells. Review owns
            # a positional schema repair and this canonical block is retained.
            st.warning("Some saved rows have more cells than column headings. "
                       "Use the exact column repair in Review; original cells stay unchanged.")
            return block
        seed, config = _typed_table(spec, block.rows)
        if optional_table:
            seed = empty_text_seed(seed, spec)
        rows = _grid(key + "_table_" + _signature(asdict(spec)), seed, num_rows="dynamic", hide_index=True, column_config=config)
        from app.monthly_report_editor import _cell_text
        columns = [c.title for c in spec.columns] or ["Facility", "Item", "Status"]
        edited_rows = tuple(tuple(_cell_text(row.get(c)) for c in columns) for row in rows
                            if any(v is not None and (str(v).strip() if optional_table else v != "") for v in row.values()))
        if (rows != seed and edited_rows != block.rows
                and (not optional_table or edited_rows or has_values(block.rows))):
            block = replace(block, source="This month", rows=edited_rows, reviewed_fingerprint="", client_reviewed_fingerprint="")
    if (request_notice is not None and not edit_tables and not _has_request_rows(block)
            and not (block.text.strip() or block.asset_hashes or block.org_nodes or block.ai_paragraphs)):
        # A deliberately opened draft slot replaces the empty-state sentence;
        # its blank cells are still not report content.
        request_notice.caption(EMPTY_TABLES[spec.key][0])
    if block.asset_hashes and manage_saved_pictures:
        from app.monthly_report_saved_pictures_ui import edit_saved_pictures
        block = edit_saved_pictures(block, key, lambda ref: assets.get(ref) or library.read_asset(state.profile.contract, state.profile.key, ref), show_preview=False)
    if spec.type in ("rich_text", "stock_text", "table", "work_order_grid"):
        if spec.key in ("training_summary", "equipment_issues"):
            with nullcontext() if inline_photo_intake else st.expander("Add a supporting photo (optional)"):
                photo = picture_uploader("Photo to add to this section", key=key + "_add_photo")
                if photo and st.button("Add this photo", key=key + "_add_photo_save"):
                    from pathlib import Path
                    try:
                        normalized = normalize_report_image(photo.getvalue(), Path(photo.name).suffix,
                                                            contract=state.profile.contract, key=state.profile.key)
                        reference = library.asset_reference(normalized.data, normalized.extension)
                        assets[reference] = normalized.data
                        from app.monthly_report_asset_instances import append_human_asset
                        block = append_human_asset(block, reference)
                    except (ValueError, OSError):
                        st.error("This photo could not be read. Choose another image; the existing section is retained.")
        return block
    # Source-managed pages have one normal edit path. Keep this specialized
    # replacement input mounted, but reveal it only with their Report pages
    # task; its original bytes and revision-bound Undo remain available.
    actions_key = key + "_page_replacement_actions"
    st.markdown('<style>.st-key-' + actions_key + '{display:' +
                ("block" if page_actions_open else "none") + ';}</style>', unsafe_allow_html=True)
    with st.container(key=actions_key):
        from app.monthly_report_sections import readable_label
        from app.monthly_report_workflow_uploads import WORKFLOW_KEYS, replace_uploaded_workflow
        if spec.key in WORKFLOW_KEYS:
            uploads = st.file_uploader('Upload workflow screenshots or PDFs',
                                       type=['png', 'jpg', 'jpeg', 'heic', 'heif', 'webp', 'pdf'],
                                       accept_multiple_files=True, max_upload_size=20, key=key + '_image')
            if uploads:
                st.caption('Use the asset manager’s artwork. Files and PDF pages keep their upload order.')
            if uploads and st.button('Use these workflow pages in this report', key=key + '_replace'):
                try:
                    block = replace_uploaded_workflow(block, uploads, assets, profile=state.profile)
                except (OSError, ValueError) as exc:
                    st.error(str(exc))
                else:
                    st.success('Workflow pages updated. Review them before building the report.')
            return block
        if spec.type == "pdf_pages":
            replacing_pages = bool(block.asset_hashes)
            with st.expander("Replace this section’s attached pages" if replacing_pages else "Add report pages"):
                if replacing_pages:
                    st.caption(f"Replaces {len(block.asset_hashes)} attached {'page' if len(block.asset_hashes) == 1 else 'pages'} in {readable_label(spec.key)} with one image. Other sections and saved originals stay unchanged.")
                upload = picture_uploader(("Replacement image for " if replacing_pages else "Image page for ") + readable_label(spec.key), key=key + "_image")
        else:
            upload = picture_uploader("Upload a new " + readable_label(spec.key).lower(), key=key + "_image")
        adding_page = spec.type == "pdf_pages" and not block.asset_hashes
        if upload and st.button("Add page to this report" if adding_page else "Use this replacement in this report", key=key + "_replace"):
            from pathlib import Path
            image = normalize_report_image(upload.getvalue(), Path(upload.name).suffix,
                                           contract=state.profile.contract, key=state.profile.key,
                                           line_art=spec.key in ("org_chart", "contact_matrix", "business_hours_workflow", "after_hours_workflow"),
                                           preserve_transparency=spec.key in ("brand_logo", "client_logo"))
            reference = library.asset_reference(image.data, image.extension)
            assets[reference] = image.data
            previous = block
            from app.monthly_report_asset_instances import new_asset_instance, with_asset_instances
            block = with_asset_instances(replace(block, source="Replace once", asset_hashes=(reference,), asset_captions=(),
                                                 references=picture_replacement_references(block), client_asset_reviews=(), client_asset_deferrals=(),
                                                 reviewed_fingerprint="", client_reviewed_fingerprint=""),
                                         (new_asset_instance(reference),))
            if spec.key in ("brand_logo", "client_logo"):
                block = replace(block, reviewed_fingerprint="", client_reviewed_fingerprint="",
                                asset_provenance=((reference, ()),), client_asset_reviews=(), client_asset_deferrals=())
            if spec.type == "pdf_pages":
                st.session_state[key + "_replacement_undo"] = (block.fingerprint, previous)
            st.image(image.data, width="stretch", caption="Added page in this report" if adding_page else "Updated image in this report")
        undo = st.session_state.get(key + "_replacement_undo") if spec.type == "pdf_pages" else None
        if undo:
            unchanged = block.fingerprint == undo[0]
            if st.button("Undo attached-page replacement" if undo[1].asset_hashes else "Undo added page", key=key + "_undo_replacement_" + undo[0],
                         disabled=not unchanged,
                         help="Restores this section’s previous pages. Unavailable after another edit changes this section."):
                block = undo[1]
                st.session_state.pop(key + "_replacement_undo", None)
    return block


def activity_from_sources(sources, existing):
    """Append reviewed action fields only. Recommendations are not completed work."""
    from app.monthly_report_sources import action_evidence, source_reference
    text, references = [], []
    for source in sources:
        if source.classification not in ("Vendor service", "Water treatment"):
            continue
        accepted, _ = action_evidence(source)
        for line, pages in accepted:
            refs = tuple(source_reference(source, n) for n in pages)
            action = ": ".join(v for v in (source.vendor, line) if v)
            rendered = "- " + action.strip()
            if rendered in existing.text.splitlines() and all(r in existing.references for r in refs):
                continue
            text.append(rendered)
            references.extend(refs)

    return merge_blocks(existing, ResolvedBlock("activity_summary", "This month", text="\n".join(text), references=tuple(references)))


def client_table_draft(draft):
    """Edit a price-free copy; saved history and non-table wording stay intact."""
    from app.monthly_report_content_policy import price_free_table
    blocks = {b.key: b for b in draft.blocks}
    sections, removed = [], []
    for section in draft.sections:
        specs = []
        for spec in section.blocks:
            if spec.key in blocks:
                spec, blocks[spec.key], labels = price_free_table(spec, blocks[spec.key])
                removed.extend(labels)
            specs.append(spec)
        sections.append(replace(section, blocks=tuple(specs)))
    return replace(draft, sections=tuple(sections), blocks=tuple(blocks.values())), tuple(dict.fromkeys(removed))


def _render_section_editor_body(draft, section, blocks, specs, state, prefix, assets, field,
                                *, capture_baselines, prepared):
    from app.monthly_rerun_timing import timed
    with timed("section:" + section.key):
        return _render_section_editor_body_timed(
            draft, section, blocks, specs, state, prefix, assets, field,
            capture_baselines=capture_baselines, prepared=prepared)


def _render_section_editor_body_timed(draft, section, blocks, specs, state, prefix, assets, field,
                                      *, capture_baselines, prepared):
    """Render one included section's guidance, editor and preview columns."""
    from app.monthly_report_section_preview_ui import render_section_preview
    from app.workspace_layout import workspace_columns
    guidance = editor_section_guidance(section.key)
    if guidance:
        st.caption(guidance)
    editor_column, preview_column = workspace_columns("monthly_" + section.key)
    with editor_column:
        draft, blocks = _render_ordered_section(draft, section, blocks, specs, state, prefix, assets, field,
                                               capture_baselines=capture_baselines)
    with preview_column:
        if section.key in {"organization", "subcontractors", "training"} and not prepared.strip():
            st.caption("Saved team and contact pages are kept. "
                       "[Enter Prepared by](#report-prepared-by) above to view them.")
        else:
            render_section_preview(replace(draft, blocks=tuple(blocks.values())), section.key, assets, prefix, deferred=True)
    return draft, blocks


def _apply_pending_activity_intake(draft, blocks, prefix, capture_baselines):
    """Apply one delivered source acceptance to the exact revision it reviewed."""
    for suffix, description in (("_pending_accepted_workorders", "work-order totals"),
                                ("_pending_accepted_vendor_excerpt", "technical passage")):
        request = st.session_state.pop(prefix + suffix, None)
        if not request:
            continue
        key = request.get("destination", "activity_summary")
        current = blocks.get(key, ResolvedBlock(key, "This month"))
        matches = (request["contract"] == draft.profile.contract
                   and request["profile"] == draft.profile.key
                   and request["month"] == draft.period.key
                   and request.get("scope") == _rich_text_scope(prefix)
                   and ("site_scope" not in request or request["site_scope"] ==
                        tuple((site.key, site.title, site.aliases) for site in draft.profile.facilities))
                   and any(source.id == request["source_id"]
                           and request["reference"].split(":")[-1] == source.fingerprint
                           for source in draft.sources))
        before_capture = capture_baselines.get(key, current)
        captured_expected = (request["expected"] == before_capture.fingerprint
                             and current != before_capture
                             and _pending_rich_text_edit(prefix, before_capture) == current)
        if (matches and (request["expected"] == current.fingerprint or captured_expected)
                and not _pending_rich_text_edit(prefix, current)):
            if request["text"] not in current.text:
                from app.monthly_report_source_scope import clear_dormant_incident_references
                # Any explicit source acceptance can restart an empty block.
                # The helper preserves unrelated and still-active references.
                refs = clear_dormant_incident_references(current)
                updated = replace(current, source="This month",
                    text="\n\n".join(filter(None, (current.text, request["text"]))),
                    references=tuple(dict.fromkeys((*refs, request["reference"],
                                                    *([request["scope_receipt"]] if request.get("scope_receipt") else [])))),
                    reviewed_fingerprint="", client_reviewed_fingerprint="")
                blocks[key] = updated
                _advance_rich_text_receipt(prefix, current, updated)
                _forget_block_widgets(prefix, {key})
        else:
            st.warning(f"The report changed after you reviewed the {description}. "
                       "Your edits are unchanged. Review the file and select Add again.")


def _render_ordered_section(draft, section, blocks, specs, state, prefix, assets, field,
                            *, capture_baselines=None):
    """Edit one report section without splitting standing and monthly content."""
    capture_baselines = blocks if capture_baselines is None else capture_baselines
    blocks = _capture_pending_rich_text_edits(prefix, blocks)
    # Reserve the writing position before source tools. Populate it after
    # source callbacks have been reconciled so one native editor sees the
    # current result without changing the established mutation order.
    writing = st.container(key=prefix + "_activity_writing") if section.key == "activity" else None
    if section.key in {"organization", "subcontractors", "training"} and not draft.prepared_by.strip():
        st.info("[Enter Prepared by](#report-prepared-by) to view or edit saved contact and team information.")
        return draft, blocks
    if section.key == "activity":
        _apply_pending_activity_intake(draft, blocks, prefix, capture_baselines)
    from app.monthly_report_sections import readable_label
    draft = replace(draft, blocks=tuple(blocks.values()))
    if section.key == "capital":
        # Inspection Date/Source always display, even in a design whose
        # capital table predates those columns.
        from app.monthly_report_model import with_capital_date_source
        old_spec = next((b for b in section.blocks if b.key == "capital_renewal"), None)
        old_titles = tuple(c.title for c in old_spec.columns) if old_spec else ()
        draft = replace(draft, sections=with_capital_date_source(draft.sections))
        section = next((item for item in draft.sections if item.key == "capital"), section)
        specs.update({b.key: b for b in section.blocks})
        # Heading normalization may reorder Date/Source; existing cells that
        # followed the old headings move with them. Approved-master rows are
        # already canonical (Date before Source), so they never move.
        capital_block = blocks.get("capital_renewal")
        new_spec = specs.get("capital_renewal")
        capital_remapped = False
        if capital_block is not None and new_spec is not None and capital_block.rows:
            new_titles = tuple(c.title for c in new_spec.columns)
            canonical_rows = (capital_block.source == "Library" and any(
                ref.startswith("capital-master:")
                for ref in capital_block.references))
            # Remap by old headings whenever normalization moves them,
            # even when it also adds a missing Date/Source column (a
            # four-column Source design gains Date ahead of Source, so
            # appending a blank would put the Source value under Date)
            # and even when neither metadata column existed (an imported
            # Priority/Facility/Recommendation table would otherwise swap
            # facility and priority). Blank added cells still migrate
            # legacy detail values in the widening path below.
            if (not canonical_rows and old_titles != new_titles
                    and len(set(old_titles)) == len(old_titles)
                    and set(old_titles) <= set(new_titles)
                    and any(old_titles.index(t) != new_titles.index(t)
                            for t in old_titles)):
                rows = tuple(
                    tuple(row[old_titles.index(title)] if title in old_titles
                          else "" for title in new_titles)
                    if len(row) == len(old_titles) else row
                    for row in capital_block.rows)
                if rows != capital_block.rows:
                    capital_remapped = True
                    blocks["capital_renewal"] = replace(capital_block, rows=rows)
                    draft = replace(draft, blocks=tuple(blocks.values()))
        # Widen existing rows with the schema so imported native tables stay
        # aligned (and approvable) instead of gaining a heading alone.
        capital_spec = specs.get("capital_renewal")
        capital_block = blocks.get("capital_renewal")
        if capital_spec is not None and capital_block is not None and capital_block.rows:
            width = len(capital_spec.columns)
            if capital_remapped or any(len(row) < width for row in capital_block.rows):
                # Legacy approved rows keep Date/Source in the details table;
                # migrate those values into the new main cells instead of
                # padding blanks that approval would read as deletions.
                from app.monthly_report_model import CAPITAL_DATE_TITLES, CAPITAL_SOURCE_TITLES
                titles = [column.title for column in capital_spec.columns]
                detail_values = {}
                for table in capital_block.extra_tables:
                    for detail in table.rows:
                        if len(detail) != 4:
                            continue
                        facility, capital_id, field, value = detail
                        normalized = " ".join(field.casefold().split())
                        kind = ("Date" if normalized in CAPITAL_DATE_TITLES else
                                "Source" if normalized in CAPITAL_SOURCE_TITLES else "")
                        if kind:
                            detail_values.setdefault((facility, capital_id), {}).setdefault(kind, value)
                # Match legacy details by capital-item identity, never by
                # facility queue order: reordered same-facility rows must
                # keep their own Date/Source. Identity comes from the
                # pinned approved master the details reference; a row that
                # cannot be verified gets blanks rather than another
                # item's inspection details.
                occurrences = []
                refs = [ref for ref in (*capital_block.references,
                        *(table.reference for table in capital_block.extra_tables))
                        if ref.startswith("capital-master:")]
                if refs:
                    try:
                        from app.monthly_report_capital_master import (
                            load_capital_master, select_capital)
                        revision = int(refs[0].rsplit(":r", 1)[1])
                        master = load_capital_master(draft.profile.contract, revision)
                        occurrences = list(select_capital(
                            draft.profile, master, draft.period).occurrences)
                    except (ValueError, IndexError):
                        occurrences = []
                matched = [None] * len(capital_block.rows)
                unused = list(occurrences)
                for position, row in enumerate(capital_block.rows):
                    exact = next((occ for occ in unused
                                  if (occ.site_title, occ.item.priority,
                                      occ.item.recommendation) == tuple(row[:3])),
                                 None)
                    if exact is not None:
                        matched[position] = exact
                        unused.remove(exact)
                if (len(capital_block.rows) == len(occurrences)
                        and tuple(row[0] for row in capital_block.rows)
                        == tuple(occ.site_title for occ in occurrences)):
                    pending = [i for i, occ in enumerate(matched) if occ is None]
                    if len(pending) == 1 and len(unused) == 1:
                        matched[pending[0]] = unused[0]
                widened = []
                for position, row in enumerate(capital_block.rows):
                    if len(row) >= width and not capital_remapped:
                        widened.append(row)
                        continue
                    occ = matched[position]
                    values = {}
                    if occ is not None:
                        values = detail_values.get((row[0], occ.item.key), {})
                        if not values:
                            by_key = [v for (facility, capital_id), v
                                      in detail_values.items()
                                      if capital_id == occ.item.key]
                            values = by_key[0] if len(by_key) == 1 else {}
                    cells = list(row) + [""] * (width - len(row))
                    for kind in ("Date", "Source"):
                        if kind not in titles:
                            continue
                        index = titles.index(kind)
                        # Newly added columns (index beyond the old row, or
                        # blank after this render's remap) migrate their
                        # legacy detail value; existing cells never change.
                        if index >= len(row) or (capital_remapped
                                                 and not cells[index]):
                            cells[index] = values.get(kind, cells[index])
                    widened.append(tuple(cells))
                blocks["capital_renewal"] = replace(capital_block, rows=tuple(widened))
                draft = replace(draft, blocks=tuple(blocks.values()))
    profile, period = draft.profile, draft.period
    destination = {"activity": "activity_summary", "capital": "capital_renewal", "proposals": "proposals"}.get(section.key)
    if destination and section.key != "activity":
        from app.monthly_report_upload_ui import render_structured_uploads
        from app.monthly_report_structured_uploads import COLUMNS as STANDARD_COLUMNS
        native_spec = next((b for s in draft.sections for b in s.blocks if b.key == destination), None)
        selected_columns = tuple(c.title for c in native_spec.columns) if native_spec and native_spec.columns else ()
        custom_columns = selected_columns if selected_columns and selected_columns != STANDARD_COLUMNS[destination] else None
        sources, additions, incoming_specs = render_structured_uploads(
            profile, period, prefix, field, destination, blocks=blocks, assets=assets,
            table_columns=custom_columns)
        draft = replace(draft, sources=_keep_missing_sources(prefix, sources))
        if additions:
            # Structured readers return the updated destination block; their
            # attachment assets alone are incremental. Never append the prior
            # text/table a second time when applying a later upload.
            for key, block in additions.items():
                previous = blocks.get(key)
                blocks[key] = merge_blocks(blocks.get(key), block) if key == "improvements" else block
                _advance_rich_text_receipt(prefix, previous, blocks[key])
            _forget_block_widgets(prefix, additions)
    local_destination = {"water": "water_reports", "mbcx": "mbcx_report", "scorecards": "utility_analysis"}.get(section.key)
    if local_destination:
        from app.monthly_report_upload_ui import render_section_uploads
        sources, additions, incoming_specs = render_section_uploads(
            profile, period, prefix, field, local_destination, blocks=blocks, assets=assets, sections=draft.sections)
        financial_batch = incoming_specs.get("financial_batch")
        if financial_batch is not None:
            from app.monthly_report_mbcx_financial_pages import apply_financial_batch
            consumed_key = prefix + "_financial_page_batches"
            consumed = tuple(st.session_state.get(consumed_key, ()))
            try:
                proposed_draft, proposed_blocks = apply_financial_batch(
                    draft, blocks, sources, financial_batch, editor_scope=_rich_text_scope(prefix), consumed=consumed,
                    retained_sources=tuple(st.session_state.get(prefix + "_unavailable_sources", ())))
            except ValueError as exc:
                st.warning(str(exc))
            else:
                evidence_key = incoming_specs["financial_evidence_key"]
                contents = st.session_state.get(evidence_key, ())
                source_index = {source.id: source for source in proposed_draft.sources}
                proposed_contents = tuple(replace(content, source=source_index.get(content.source.id, content.source)) for content in contents)
                _advance_rich_text_receipt(prefix, blocks.get("mbcx_report"), proposed_blocks["mbcx_report"])
                # Do not clear existing picture/caption widget packets: an
                # unblurred human edit delivered with this action still owns
                # its established reconciliation path and must not disappear.
                draft, blocks = proposed_draft, proposed_blocks
                st.session_state[evidence_key] = proposed_contents
                st.session_state[consumed_key] = (*consumed, financial_batch.token)
                forms = st.session_state.get("_monthly_source_detail_forms")
                if isinstance(forms, dict) and financial_batch.source_id in forms:
                    forms[financial_batch.source_id] = financial_batch.revised_content.source
        else:
            draft = replace(draft, sources=_keep_missing_sources(prefix, sources))
        if additions:
            draft, blocks = _apply_prepared(draft, blocks, additions, incoming_specs, prefix)
            from app.monthly_report_upload_ui import acknowledge_autoincluded_pages
            # Consume a page-review receipt only after its exact approved
            # images have been merged into this draft. No editor rerun here.
            acknowledge_autoincluded_pages(prefix, blocks, local_destination)
    if section.key == "activity":
        from app.monthly_report_source_manager_ui import render_guided_source_manager
        # Vendor originals use this existing page-by-page manager. A second
        # section-upload panel would expose competing controls for the same
        # source and caption. The manager keeps the Activity destination and
        # its atomic, repeat-safe preparation path.
        from app.monthly_report_paged_editor import enabled
        if not enabled(prefix):
            draft, blocks = render_guided_source_manager(
                draft, blocks, prefix, field, _apply_prepared, _keep_missing_sources, assets=assets)
        from app.monthly_report_ai_ui import render_drafting
        # One shared evidence workspace: rendering this once avoids duplicated
        # source/job widget identities when every report section is visible.
        draft, blocks = render_drafting(draft, blocks, prefix, field,
            allowed_keys={spec.key for spec in section.blocks}, editor_container=writing)
    if section.key != "activity":
        from app.monthly_report_ai_ui import edit_linked_paragraphs
        blocks = edit_linked_paragraphs(draft, blocks, prefix, field, {spec.key for spec in section.blocks})
    specs.update({b.key: b for current in draft.sections for b in current.blocks})
    handled = set()
    if section.key == "issues":
        from app.monthly_report_issues import render_issue_cards
        def edit_issue_pages(current):
            current_blocks = {block.key: block for block in current.blocks}
            for block_key, label in (("equipment_issues", "Section photos"),
                                     ("equipment_issues_evidence", "Attached section evidence pages")):
                if block_key not in specs:
                    continue
                block = current_blocks.get(block_key, ResolvedBlock(block_key, "This month"))
                st.markdown("**" + label + "**")
                if block_key == "equipment_issues":
                    st.caption("These photos belong to the section. Supporting source links above belong to the named issue.")
                block = _review_carried_update(block, period, prefix)
                current_blocks[block_key] = _edit_content(specs[block_key], block, state,
                    prefix, assets, field, current, edit_text=False, inline_photo_intake=True)
            return replace(current, blocks=tuple(current_blocks.values()))
        draft = render_issue_cards(replace(draft, blocks=tuple(blocks.values())), prefix, field,
                                   defer_actions=True, evidence_pages=edit_issue_pages)
        blocks = {block.key: block for block in draft.blocks}
        handled.update(("equipment_issues", "equipment_issues_evidence"))
    elif section.key == "proposals":
        from app.monthly_report_followups import render_followups
        draft = replace(draft, blocks=tuple(blocks.values()))
        draft = render_followups(draft, prefix, field, category="proposal", defer_commit=True)
    if section.key == "training":
        from app.monthly_report_training_ui import render_training
        blocks = render_training(draft, blocks, prefix, field)
        from app.monthly_report_training_review_ui import render_training_import
        draft, blocks = render_training_import(draft, blocks, prefix)
        handled.add("training_summary")
    if section.key == "accounts_receivable":
        from app.monthly_report_receivable_ui import render_receivable_intake
        draft, blocks = render_receivable_intake(
            replace(draft, blocks=tuple(blocks.values())), blocks, prefix)
        ar_block = blocks.get("accounts_receivable")
        if ar_block and any(ref.startswith("receivable:v1:")
                            for ref in ar_block.references):
            # One reviewed source owns its derivative. Legacy/manual AR rows
            # keep their existing native table editor when no such receipt exists.
            handled.add("accounts_receivable")
    if section.key == "organization":
        from app.monthly_report_organization_ui import render_organization
        blocks = render_organization(draft, blocks, specs, prefix, assets, field,
            lambda spec, block: _edit_content(spec, block, state, prefix, assets, field, draft), show_preview=False)
        handled.update(spec.key for spec in _standing_specs(section))
    if section.key == "mbcx":
        from app.monthly_report_mbcx_ui import render_mbcx
        status = blocks.get("mbcx_status", ResolvedBlock("mbcx_status", "This month"))
        pages = blocks.get("mbcx_report", ResolvedBlock("mbcx_report", "This month"))
        blocks["mbcx_status"], blocks["mbcx_report"] = render_mbcx(
            status, pages, prefix, field,
            # Owner review F14: the monthly MBCx report upload is the one way
            # to add pages here, so the extra image-page control stays hidden.
            lambda block: _edit_content(specs["mbcx_report"], block, state, prefix, assets, field, draft,
                                        page_actions_open=False))
        blocks["mbcx_status"] = _review_carried_update(blocks["mbcx_status"], period, prefix)
        handled.update(("mbcx_status", "mbcx_report"))
    if section.key == "water":
        from app.monthly_report_water_draft_ui import render_water_draft
        draft, blocks = render_water_draft(
            replace(draft, blocks=tuple(blocks.values())), blocks, prefix, field)
    for original_spec in section.blocks:
        if original_spec.key in handled:
            continue
        spec = specs[original_spec.key]
        block = blocks.get(spec.key, ResolvedBlock(spec.key, "This month"))
        if spec.key == "vendor_reports" and not block.asset_hashes:
            # Keep genuine legacy content accessible; an empty compatibility
            # slot does not need its own explanatory monthly report caption.
            continue
        from app.monthly_report_page_controls import source_managed_pages
        page_managed = (spec.key == "water_reports" and source_managed_pages(
            block, st.session_state.get(prefix + "_evidence", ())))
        if not page_managed and spec.key not in {"proposals", "rfi_matrix", "utility_analysis", "activity_summary"}:
            st.markdown("**" + readable_label(spec.key) + "**")
        if spec.key == "thermal_capacity":
            from app.monthly_report_capacity_ui import render_capacity, render_capacity_scope
            from app.monthly_report_capacity_inclusion import capacity_inclusion, inclusion_control
            inclusion_prefix = prefix + "_" + _signature((draft.profile.contract,
                draft.profile.key, draft.period.key, _rich_text_scope(prefix)))
            included = inclusion_control(block, inclusion_prefix, field)
            if not included and block.source == "Omit":
                st.caption("Thermal capacity is left out; its values are kept.")
                blocks[spec.key] = block
                continue
            if included:
                block = capacity_inclusion(block, True)
            capacity_scope = st.container(key=prefix + "_capacity_scope")
            # Capture the delivered report-table edit before any source action
            # can refresh an unedited shared copy. Manual overrides stay local.
            with st.container(key=prefix + "_capacity_report_table"):
                block = _edit_content(spec, block, state, prefix, assets, field, draft)
            # Capture a table edit delivered with Exclude before retiring its
            # controls; exclusion must not discard the last entered value.
            if not included:
                blocks[spec.key] = capacity_inclusion(block, False)
                st.session_state[prefix + "_period_editor_refresh"] = True
                continue
            before = block
            draft, block = render_capacity(draft, block, prefix, field, show_scope=False)
            if block != before:
                _forget_block_widgets(prefix, {spec.key})
                st.session_state[prefix + "_period_editor_refresh"] = True
            with capacity_scope:
                render_capacity_scope(draft.profile, block)
                from app.monthly_report_capacity_publication import render_saved_capacity_feed_audit
                render_saved_capacity_feed_audit(draft.profile, draft.period)
            blocks[spec.key] = block
            continue
        if spec.key in ("contact_matrix", "subcontractor_matrix"):
            from app.monthly_report_visual_ui import edit_contacts
            block = _include_left_out(spec, block, prefix)
            block = edit_contacts(draft, spec, block, prefix, assets, field, show_preview=False)
            if spec.key == "subcontractor_matrix":
                from app.monthly_report_subcontractor_roster_ui import render_subcontractor_roster
                block = render_subcontractor_roster(draft, spec, block, prefix, field)
        else:
            with writing if writing is not None and spec.key == "activity_summary" else nullcontext():
                from app.monthly_report_asset_review import pending_asset_indexes
                page_prefix = prefix + "_evidence_section_water_reports"
                selected_page_source = st.session_state.get(page_prefix + "_selected", "")
                pages_open = (not page_managed or bool(pending_asset_indexes(block))
                    or bool(st.session_state.get(page_prefix + "_" + selected_page_source + "_edit_page_reviews")))
                block = _edit_content(spec, block, state, prefix, assets, field, draft,
                                      manage_saved_pictures=not page_managed,
                                      page_actions_open=pages_open)
        if spec.key == "capital_renewal":
            from app.monthly_report_capital_ui import render_capital_master
            block = render_capital_master(draft, block, prefix)
        if spec.key in MONTHLY_EDIT_KEYS:
            block = _review_carried_update(block, period, prefix)
        if spec.key == "proposals":
            from app.monthly_report_structured_uploads import (
                changed_proposal_rows, clear_proposal_row_review,
                prune_proposal_row_reviews,
            )
            block = prune_proposal_row_reviews(block)
            for position, (identity, row) in enumerate(changed_proposal_rows(block)):
                st.warning(
                    f"Proposal {identity} changed in a re-uploaded file. "
                    "Confirm its decision and whether it belongs in this report.")
                if st.button(f"Confirm proposal {identity} decision",
                             key=f"{prefix}_proposal_review_{identity}_{position}"):
                    block = clear_proposal_row_review(block, identity, row)
        blocks[spec.key] = block
    if section.key == "capital":
        from app.monthly_report_capital_replacement_ui import render_replacement_review
        draft, blocks = render_replacement_review(draft, blocks, prefix)
    from app.monthly_report_clear_section import CLEARABLE, render_clear_buttons
    if section.key in CLEARABLE:
        before, original = blocks, draft
        draft, blocks = render_clear_buttons(draft, blocks, section.key, prefix, _rich_text_scope(prefix))
        changed = {key for key in CLEARABLE[section.key] if before.get(key) != blocks.get(key)}
        for key in changed:
            _advance_rich_text_receipt(prefix, before[key], blocks[key])
        if changed or draft != original:
            _forget_block_widgets(prefix, changed)
            st.session_state[prefix + "_period_editor_refresh"] = True
    return draft, blocks


def _keep_missing_sources(prefix, sources):
    from app.monthly_report_source_recovery import retain_unavailable
    identifiers = {source.id for source in sources}
    missing = tuple(source for source in st.session_state.get(prefix + "_unavailable_sources", ())
                    if source.id not in identifiers)
    st.session_state[prefix + "_unavailable_sources"] = missing
    return retain_unavailable(sources, missing)


def _render_report_details_action(candidate, existing, period, browser_token):
    """An explicit scoped profile save beside the identity fields it changes."""
    if existing is None:
        return
    contract, selected = existing.contract, existing.key
    prefix = "report_guided_" + _signature((contract, selected, period.key))
    from app.monthly_report_preparer_ui import pending_preparer
    working = st.session_state.get(prefix + "_draft")
    actor = pending_preparer(prefix, canonical=working.prepared_by if working else None)
    if actor is None:
        actor = remembered_report_preparer(browser_token, contract, selected)
    state = library.load_profile(contract, selected)
    if state.profile != existing:
        st.warning("These saved report details changed while you were editing. Reload the current details before saving; your report text has not been changed.")
        return
    baseline_key = prefix + "_identity_details_base"
    baseline = st.session_state.setdefault(baseline_key, state.revision)
    if candidate == existing:
        st.session_state[baseline_key] = state.revision
        return
    st.caption("Saves this report group's name, site aliases and regional scope for future reports for these sites. Completed report versions keep their original details.")
    if not actor.strip():
        st.caption("[Enter Prepared by](#report-prepared-by) to save these report details.")
    if baseline != state.revision:
        st.warning("The saved report details changed while your changes were pending. Compare both versions before continuing. Nothing has been overwritten.")
        def aliases(profile):
            return "; ".join(site.title + ": " + (", ".join(site.aliases) or "None") for site in profile.facilities)
        st.table([
            {"Detail": "Group name", "Current saved": existing.title, "Your change": candidate.title},
            {"Detail": "Report scope", "Current saved": existing.scope_type.replace("_", " "),
             "Your change": candidate.scope_type.replace("_", " ")},
            {"Detail": "Site aliases", "Current saved": aliases(existing), "Your change": aliases(candidate)},
        ])
        st.caption("Continuing keeps your proposed details against this newer version. Save report details applies them afterward.")
        if st.button("Continue with these report details", disabled=not actor.strip(),
                     key=prefix + f"_details_accept_{state.revision}"):
            st.session_state[baseline_key] = state.revision
            from app.monthly_report_ui import preserve_report_draft_state
            preserve_report_draft_state(finalize=True)
            st.rerun()
        return
    if st.button("Save report details", disabled=not actor.strip(),
                 key=prefix + f"_rename_save_{state.revision}"):
        try:
            library.save_profile(candidate, expected_revision=state.revision, actor=actor, confirmed=True)
            if prefix + "_draft" in st.session_state:
                from app.monthly_report_start import refresh_profile_identity
                st.session_state[prefix + "_draft"] = refresh_profile_identity(
                    st.session_state[prefix + "_draft"], candidate)
            # This action precedes the native preparer editor. Keep a same-event
            # name edit before the immediate rerun tears that widget down.
            from app.monthly_report_ui import preserve_report_draft_state
            preserve_report_draft_state(finalize=True)
            st.rerun()
        except (ValueError, OSError) as exc:
            st.error("Report details could not be saved: " + str(exc))


def _current_source_detail(source, contents):
    """Use this report's delivered source changes before drawing its form.

    Page actions commit evidence before requesting a full rerun; the report
    snapshot may still be one render behind. An ambiguous or different
    original is never substituted, and the form keeps its revision guard.
    """
    matches = tuple(content.source for content in contents if content.source.id == source.id)
    if (len(matches) == 1 and matches[0].sha256 == source.sha256
            and matches[0].suffix == source.suffix):
        return matches[0]
    return source


def _monthly_step_markup(draft, prefix, *, checks=None):
    """Presentation only, derived from the generation gate's own checks.

    The step states must never contradict the review panel in the same
    render: Sources completes when every source review receipt is resolved
    and no source-owned blocking check remains (whether or not the source
    workspace is still open), and Sections completes when no blocking
    check of any kind remains. Deriving both from the same preflight the
    Create gate uses keeps the navigation and the gate in agreement on
    the interaction that resolves the last required item.
    """
    from app.monthly_report_source_manager_ui import _statuses, _pending_source_selection
    from app.monthly_report_step_spine import monthly_step_spine, monthly_step_states

    statuses = _statuses(draft, {block.key: block for block in draft.blocks}, prefix)
    package = st.session_state.get(prefix + "_package")
    generated = bool(package and package.fingerprint == draft.fingerprint and package.docx)
    # A size estimate is only used for Review's planning ranges. Preflight
    # does not impose a report-size limit. Do not load/hash library artwork
    # again for the navigation label, including on the first paint.
    if checks is None:
        checks = preflight(draft)
    blocking = [check for check in checks if check.blocking and check.code != "empty"]
    source_codes = {"source_facility", "source_period", "source_date_unknown",
                    "client_pages", "unavailable_source"}
    # A quiet source (retained reference, plain included text) is not
    # "resolved" in the manager's approval sense, but it presents no
    # actionable task and the gate does not block on it; only a status
    # carrying a reason is a required source item.
    sources_ready = generated or (
        not _pending_source_selection(prefix)
        and all(item.resolved or not item.reason for item in statuses)
        and not any(check.code in source_codes for check in blocking)
    )
    sections_ready = generated or (sources_ready and not blocking)
    return monthly_step_spine(monthly_step_states(
        report_ready=True, sources_ready=sources_ready,
        sections_ready=sections_ready, generated=generated,
    ), section_count=len(draft.sections))


def _finish_review_section(prefix):
    """Retire replaced review elements when this section's render completes.

    Streamlit 1.61.1 retains a former render's stale children inside a
    container until the whole report finishes, so during generation the
    previous estimate/Create block could show beside its replacement.
    Only direct stale children of this one keyed section are hidden, and
    only after the last current section element arrives (mirrors the
    contact/row-card rule). Remove this compatibility rule when a pinned
    Streamlit upgrade retires replaced children before later native
    actions become available.
    """
    if getattr(st, "__version__", None) != "1.61.1":
        return
    import re
    selector = ".st-key-" + re.sub(r"[^a-zA-Z0-9_-]", "-", (prefix + "_review_section").strip())
    child = ' > [data-testid="stElementContainer"]'
    marker = "[data-enfra-review-finished]"
    current = child + '[data-stale="false"] ' + marker
    st.html('<span hidden data-enfra-review-finished="true"></span><style>'
            + selector + ":has(" + current + ")" + child
            + '[data-stale="true"]{display:none;}'
            + selector + child + ":has(" + marker + "){display:none;}"
            + "</style>")


@recover_render_busy
def render_guided_workflow(browser_token, browser_timezone, field, move):
    from app.monthly_rerun_timing import timed_page_run
    from app import monthly_report_staged_private_ui as private_build
    from app.monthly_report_directory import preloaded_directory_reads
    private_build.begin(st)
    try:
        # Pre-load shared directory data once for this render so page
        # changes do not re-read it for every control (owner, #1529).
        with preloaded_directory_reads(), timed_page_run("total_run"):
            return _render_guided_workflow(browser_token, browser_timezone, field, move)
    finally:
        private_build.finish(st)


def _render_guided_workflow(browser_token, browser_timezone, field, move):
    from app.monthly_report_step_spine import monthly_step_spine, monthly_step_states
    # Stable first-screen slot: later updates never move the native editors.
    step_spine = st.empty()
    step_spine.markdown(monthly_step_spine(monthly_step_states()), unsafe_allow_html=True)
    from app import monthly_report_paged_editor as setup_pages
    setup_nav = setup_pages.setup_navigation_slot()
    st.session_state["_monthly_source_detail_anchors"] = set()
    st.session_state["_monthly_source_detail_forms"] = {}
    st.session_state["_monthly_source_details_managed"] = True
    last_contract, last_profile = remembered_report_preferences(browser_token)
    # The reporting month is remembered the same way as the site profile, so
    # a reload recovers the same month's browser draft instead of the
    # fixture/default month and its older journal copy.
    _last_period = remembered_report_period(browser_token)
    if _last_period:
        try:
            _last_year, _last_month = (int(part) for part in _last_period.split("-", 1))
        except ValueError:
            _last_year = _last_month = 0
        if _last_month in range(1, 13) and _last_year:
            st.session_state.setdefault("report_month_number", _last_month)
            st.session_state.setdefault("report_year", _last_year)
    # First-use intake belongs ahead of the account and site forms. Returning
    # editors retain their optional replace-report control inside the editor.
    from app.monthly_report_entry_upload import entry_surface_needed, render_first_upload
    from app.monthly_report_directory_ui import contract_choices
    # A durable pending first-use review mounts the entry surface even when
    # this browser already has a remembered report, so a lost session
    # re-offers the review instead of discarding the upload silently; an
    # unprocessed pick keeps it mounted for the same reason (see
    # entry_surface_needed).
    entry_active = entry_surface_needed(last_profile, browser_token)
    entry_upload = entry_stage = None
    inferred_accounts = ()
    # One keyed slot on every run, filled only while the entry upload applies.
    # It can stop applying between runs with no click (this browser's report
    # preferences are remembered shortly after a report starts). Without a
    # fixed slot everything below would move up, and Streamlit would briefly
    # show the old and new copies of the editor together.
    with st.container(key="monthly_entry_upload_slot"):
        if entry_active:
            entry_upload, entry_stage, inferred_accounts = render_first_upload(field, contract_choices(), browser_token)
            if len(inferred_accounts) == 1 and not last_contract:
                contract_key = field("report_contract", "")
                if not st.session_state.get(contract_key) and not st.session_state.get("report_change_contract"):
                    st.session_state[contract_key] = inferred_accounts[0]
            elif len(inferred_accounts) == 1 and last_contract and last_contract != inferred_accounts[0]:
                st.warning("The uploaded cover suggests a different contract. Use Change contract if this report belongs to that account; site identity must still be reviewed.")
    recovery_available = active_work.enabled(browser_token)
    with st.expander("Help"):
        st.write("1. Choose sites and month.\n2. Update the sections below; sections without a new update can stay blank.\n3. Review source pages that need attention, then create and download Word/PDF.")
        st.caption("Selecting several sites combines them in one report. For separate reports, select each site individually.")
        st.write("Saved site details carry forward. Monthly files and progress photos start fresh. Browser drafts and shared report versions are separate.")
        st.caption("MBCx means monitoring-based commissioning: reviewing equipment performance for operating issues and improvements. ENFRA Connect refers to the monitoring platform. Upload the monthly MBCx report; include only verified findings and savings.")
        st.caption("Training covers hospital/client staff. ENFRA employees, asset managers and vendor personnel are outside its scope. Record only confirmed completed training in the monthly list. Enter hours only when known.")
        st.caption("Draft recovery keeps edits after they reach the app. Text still being typed may not be recoverable. Check the save status before leaving. Saving or creating files adds a shared version. Prepared by is report attribution, not a sign-in.")
    from app.monthly_report_admin_ui import render_administration_links
    render_administration_links()
    from app.monthly_report_start_ui import choose_contract, select_sites, starting_choice, identity_summary
    st.markdown('<span id="report-contract-selector"></span>', unsafe_allow_html=True)
    # A returning paged report keeps native setup fields available without
    # spending the first screen on its month, site and contract forms. A
    # first-use report still presents those fields directly.
    returning_identity = bool(setup_nav is not None and last_profile and not entry_active)
    identity_surface = (st.expander("Report and month", expanded=False,
                                    key="monthly_paged_report_identity")
                        if returning_identity else st.container(key="monthly_report_identity"))
    with identity_surface:
        contract = choose_contract(last_contract, field)
        if contract:
            period = month_selector(field, "report", suggested_period(operator_today(browser_timezone)))
    if not contract:
        setup_pages.render_setup_navigation(setup_nav, ready=False, help="Choose the contract and month.")
        return
    profiles = library.list_profiles(contract)
    completed_setup = st.session_state.pop("report_setup_done", None)
    from app.monthly_report_capacity_ui import render_pending_feed_notice
    render_pending_feed_notice()
    from app.monthly_report_section_ui import render_cover_left_behind_notice
    render_cover_left_behind_notice()
    remembered = last_profile if last_contract == contract else ""
    returning = any(p.key == remembered for p in profiles) and not completed_setup
    suggested_sites = ()
    if entry_stage:
        from app.monthly_report_start_ui import site_choices
        from app.monthly_report_start_import import source_sites
        suggested_sites = tuple(s.key for s in source_sites(
            entry_stage[2], site_choices(contract, profiles)))
    # Previous reports for this contract suggest the site set even without an
    # entry upload, and a starting report that lands after site selection
    # re-suggests from its own detected sites (recorded by section setup).
    # Suggestions only: the operator corrects before saving, and the
    # remembered profile still wins as the seed inside select_sites.
    # The previous report only completes a set the operator has started:
    # its sites are suggested only when one of them is already checked, so
    # a newest saved report for other sites never silently joins a new
    # selection (which would stop the selection matching its own saved
    # profile and hide the editor).
    from app.monthly_report_start_ui import derive_suggested_sites, site_choices
    stored_sites = tuple(st.session_state.get("monthly_suggested_sites_" + _signature(contract), ()) or ())
    stored_digest = st.session_state.get("monthly_suggested_sites_digest_" + _signature(contract), "") or ""
    seed = next((p for p in profiles if p.key == (completed_setup or remembered)), None)
    source_digest = entry_stage[2].sha256 if entry_stage else stored_digest
    source_suffix = "_source_" + source_digest[:16] if source_digest and not seed else ""
    site_prefix = "report_sites_" + _key(contract)
    selected_sites = tuple(
        f.key for f in site_choices(contract, profiles)
        if st.session_state.get(site_prefix + "_" + f.key + source_suffix))
    suggested_sites = derive_suggested_sites(
        previous_profile=library.latest_saved_profile(contract),
        entry_sites=suggested_sites, stored_sites=stored_sites,
        selected_sites=selected_sites)
    # On new reports, show suggested sites without requiring a disclosure click.
    # A suggestion is still editable; display does not confirm source identity.
    initial_sites_open = st.session_state.setdefault(
        "report_sites_initially_open_" + _signature(contract),
        not returning)
    # Always use the same container/label. Remembering this report after its
    # first acknowledged edit must not move existing native editors.
    with identity_surface if returning_identity else nullcontext():
        st.markdown('<span id="report-profile-details"></span>', unsafe_allow_html=True)
        site_box = (st.container(key="report_sites_box_" + _signature(contract)) if returning_identity
                    else st.expander("Change report sites", expanded=initial_sites_open,
                                     key="report_sites_box_" + _signature(contract)))
    with site_box:
        candidate, existing = select_sites(contract, profiles, remembered, field, completed_setup,
            render_details_action=lambda candidate, existing: _render_report_details_action(
                candidate, existing, period, browser_token),
            suggested_sites=suggested_sites,
            source_digest=entry_stage[2].sha256 if entry_stage else stored_digest)
    # Caption wrapping must not change the space above the next site press.
    # Keep one native keyed container after the chooser, before either early
    # return, with all identity text in normal document flow (no nested scroll).
    identity_slot = st.container(key="monthly_report_identity_sites")
    identity_text = identity_summary(existing or candidate) if candidate else "Select report sites."
    identity_slot.caption(f"{period.label} · {identity_text}" if returning_identity else identity_text)
    if not candidate:
        setup_pages.render_setup_navigation(setup_nav, ready=False, help="Select the report sites.")
        return
    from app.monthly_report_ai_ui import render_copilot_copy
    from app.monthly_report_prompts import copilot_prompt
    active_profile = existing or candidate
    start_prompt = copilot_prompt(active_profile, period, tags=active_profile.asset_tags,
                                  contract_facilities=site_choices(contract, profiles))
    if setup_nav is None or (existing and not setup_pages.enabled(
            "report_guided_" + _signature((contract, existing.key, period.key)))):
        with st.container(key="monthly_copilot_source_intake"):
            st.caption("Copy the prompt into Microsoft 365 Copilot with your work account. No data is sent by this button.")
            render_copilot_copy(start_prompt, "monthly_start")
    if not existing:
        # On the setup page the prompt sits beside the field for Copilot's
        # answer (monthly_report_setup_intake), below the file uploads.
        from app.memory import remembered_device_report_preparer
        starting_choice(candidate, profiles, period, remembered_device_report_preparer(browser_token), field,
                        entry_upload=entry_upload, entry_stage=entry_stage,
                        entry_active=entry_active, setup_nav=setup_nav,
                        copilot_prompt=start_prompt if setup_nav is not None else None)
        return
    if setup_nav is not None:
        setup_nav.empty()
    selected = existing.key
    state = library.load_profile(contract, selected)
    profile = state.profile
    prefix = "report_guided_" + _signature((contract, selected, period.key))
    # This full pass will redraw source controls from the latest retained
    # evidence. An interrupted prior pass's redraw request is satisfied by
    # this one; source changes discovered below can request a fresh redraw
    # after the usual commit. Never consume a different kind of refresh here.
    st.session_state.pop(prefix + "_source_manager_refresh", None)
    assets = st.session_state.setdefault(prefix + "_assets", {})
    snapshot = library.load_snapshot(contract, selected, period)
    from app.monthly_report_start import refresh_profile_identity, rollover_prior_draft
    from app.monthly_report_read_wait import read_with_capacity_wait
    draft_key = prefix + "_draft"
    resume = st.session_state.get("report_resume_import") == (contract, selected, period.key)
    # Keep these native delta slots even when the expensive selection proof is
    # unnecessary. Removing them on warm reruns shifts every editor below and
    # can make the first keystroke disappear despite an unchanged widget key.
    read_status = st.empty()
    read_checkpoint = st.empty()

    def read_checked_start():
        # Cold entries and deliberate publication use the SAME bounded
        # capacity wait. Never queue a mutable save, only a fresh read-only
        # original/source-view proof; cancellation cannot publish stale work.
        try:
            return read_with_capacity_wait(
                lambda: rollover_prior_draft(contract, selected, period, browser_token),
                read_checkpoint.empty,
                lambda: read_status.info("Waiting for report capacity… Your edits are kept."),
            )
        finally:
            read_status.empty()

    if draft_key not in st.session_state or resume or completed_setup == selected:
        # Fresh entry/resume rechecks the original and candidate snapshots.
        # Do NOT cache the source proof: each independent reader invocation
        # retains its own before/after immutable-source verification.
        imported, prior, prior_draft, prior_assets = read_checked_start()
        # A warm editor needs only this label, not another imported DOCX
        # digest or a retained multi-megabyte previous-month draft.
        st.session_state[prefix + "_prior_display_period"] = (
            prior_draft.period.label if prior_draft else "")
    else:
        imported = prior = prior_draft = None
        prior_assets = {}
    if completed_setup == selected:
        # The editor replaces the setup review but keeps its scroll offset.
        # Start this deliberate entry at monthly work, once.
        st.session_state[prefix + "_land_on_editor"] = True
        record_report_preferences(browser_token, contract, selected)
        record_report_period(browser_token, contract, selected, period.key)
        if imported:
            record_report_preparer(browser_token, contract, selected, imported.prepared_by)
    # Keep this status slot on every render. Removing a one-shot root element
    # after recovery shifts the workspace's delta path and replaces its native
    # editors on the first edit, even when their widget keys and text agree.
    recovery_notice = st.empty()
    if recovery_available:
        # Before the copy is read, and again while it stays open: the 30-day
        # clean-up (#1642) must never clear a copy that is in use.
        from app import monthly_report_draft_expiry as draft_expiry
        draft_expiry.note_use(st.session_state, prefix, browser_token, contract, selected, period)
    if draft_key not in st.session_state or resume:
        if resume or completed_setup == selected:
            # A deliberate import/setup replaces the draft incarnation:
            # retire the old viewer and rotate the epoch so input delivered
            # against the previous draft cannot apply to the imported one.
            _rotate_rich_text_epoch(prefix)
        else:
            # A replacement session re-enters the same incarnation and
            # adopts the journal. Keep the editor identity stable so the
            # browser's delivered widget input reaches this session and
            # parks for an explicit choice instead of being orphaned by
            # the adoption rerun (#1240 cycle 3).
            _retire_rich_text_preview(prefix)
        st.session_state.pop(prefix + "_pending_browser_save", None)
        active = None
        active_generation = ""
        if recovery_available:
            try:
                active = active_work.load(browser_token, contract, selected, period)
                active_generation = (active.generation if active else
                                     active_work.current_generation(browser_token, contract, selected, period))
            except (library.LibraryError, OSError):
                st.warning("Unfinished browser work could not be restored. Your saved reports are unchanged.")
            draft_expiry.maybe_sweep_in_background()
            if active is None and not (resume or completed_setup == selected):
                from app.monthly_report_draft_expiry_ui import cleared_copy_settled
                if not cleared_copy_settled(browser_token, contract, selected, period, prefix):
                    return
        active_sequence = active.revision if active else 0
        if not (resume or completed_setup == selected):
            # Adopt the journal incarnation's editor identity (recorded on
            # its saves and on its discard tombstone) so this session's
            # editors keep the widget identities the browser delivered
            # input under. Adopt it verbatim, including the empty identity
            # of a journal predating recorded epochs: every session
            # addressing that journal adopts the same identity, so widget
            # identities stay stable without minting a per-session one.
            # Only a session with no identity yet adopts: a warm session
            # re-entering after a deliberate restart already carries the
            # fresh identity that restart retired the old widgets into,
            # and adoption must not resurrect the retired one.
            # The epoch read stays inside the recovery error boundary: an
            # unreadable journal already warned above, and re-reading it
            # here must not abort the workflow — the saved report stays
            # usable with an unknown (empty) journal identity.
            try:
                journal_epoch = (active.editor_epoch if active else
                                 active_work.current_editor_epoch(browser_token, contract, selected, period)
                                 if recovery_available else "")
            except (library.LibraryError, OSError):
                journal_epoch = ""
            if prefix + "_rich_text_epoch" not in st.session_state:
                st.session_state[prefix + "_rich_text_epoch"] = journal_epoch
        _rich_text_scope(prefix)
        current_head_revision = snapshot.revision if snapshot else 0
        if active and active.base_snapshot_revision != current_head_revision and not (resume or completed_setup == selected):
            if snapshot and _same_recoverable_draft(snapshot.draft, active.draft):
                # Already published as a completed version; no stale recovery.
                active_generation = active_work.discard(browser_token, contract, selected, period,
                    expected_revision=active.revision, expected_generation=active_generation,
                    editor_epoch=active.editor_epoch)
                active = None
                active_sequence = 0
            else:
                from app.monthly_report_active_conflict_ui import render_older_draft_conflict
                chosen = render_older_draft_conflict(active, snapshot, browser_token, prefix)
                if chosen is None:
                    return
                # The explicit choice was durably kept. Re-enter through the
                # normal loader so the resolved gate does not remain above the
                # reopened editor or offer the same action a second time.
                st.rerun()
        from app.monthly_report_reference_visuals import layout_only
        prepared = remembered_report_preparer(browser_token, contract, selected)
        using_import = False
        preserve_saved_defaults = False
        recovered_work = False
        pending_import = imported and imported.period == period and (not snapshot or snapshot.revision == library.imported_snapshot_revision(contract, selected))
        if active and not (resume or completed_setup == selected):
            draft = active.draft
            recovered_work = True
            preserve_saved_defaults = True
            assets.update(active.assets)
        elif imported and (resume or pending_import):
            draft = imported
            using_import = True
            st.session_state.pop("report_resume_import", None)
        elif snapshot:
            draft = snapshot.draft
            preserve_saved_defaults = True
        elif imported and imported.period == period:
            draft = imported
            using_import = True
        elif prior_draft:
            from app.monthly_report_designs import pin
            pinned_profile = pin(profile, latest_master=True)
            try:
                draft = start_report_month(prior_draft, period, profile=pinned_profile)
            except WorkOrderRolloverError as exc:
                st.error(f"The previous work-order grid needs review before starting this month: {exc} Your saved reports are unchanged.")
                return
            assets.update(prior_assets)
            draft = _follow_contract_pictures(draft, assets)
            # A start that took only a layout holds no choices until someone saves it.
            preserve_saved_defaults = not (prior_draft == imported and layout_only(imported))
        else:
            draft = _initial_draft(state, period, prepared, assets=assets)
        # A shared report's author is not the identity of a new visitor.
        # Only a setup/import just completed in this session can seed that name.
        current_actor = (draft.prepared_by if recovered_work else
                         prepared or (draft.prepared_by if completed_setup == selected or resume else ""))
        draft = complete_guided_sections(replace(draft, prepared_by=current_actor))
        from app.monthly_report_designs import pin
        draft = replace(draft, profile=pin(draft.profile,
            latest_master=not bool(snapshot) and not recovered_work,
            preserve_legacy=bool(snapshot) or recovered_work))
        # Capacity adoption is standing-content resolution, not a saved
        # default: an included capacity block with no values of its own
        # shows the contract's reusable rows on every seeding path
        # (reopen, rollover, site-set change), while pinned copies,
        # manual values and explicit omissions stay exactly as saved.
        from app.monthly_report_capacity import resolve_capacity
        draft = resolve_capacity(draft)
        if not preserve_saved_defaults:
            only_layout = bool(imported) and layout_only(imported)
            if only_layout:
                draft = _contract_pictures(draft, assets, replace(state, profile=draft.profile))
            # What a site's own starting report left out stays left out.
            undecided = _undecided_pictures(state) if only_layout or not using_import else ()
            from app.monthly_report_workflow_standards import apply_defaults as apply_workflow_defaults
            draft = apply_workflow_defaults(draft, assets, undecided=undecided)
            from app.monthly_report_capital_master import apply_capital_defaults
            draft = apply_capital_defaults(draft)
            from app.monthly_report_org_chart_defaults import apply_defaults as apply_chart_defaults
            for key in ("org_chart", "contact_matrix"):
                draft = apply_chart_defaults(draft, assets, key=key, undecided=undecided)
        st.session_state[draft_key] = draft
        # Shared report copies are independent of each browser's recovery
        # journal. Keep the exact ancestor for field-level shared-save CAS.
        from app.monthly_report_conflict_merge import MergeBase
        st.session_state[prefix + "_shared_base"] = MergeBase(snapshot.draft if snapshot else draft)
        st.session_state[prefix + "_shared_base_revision"] = snapshot.revision if snapshot else 0
        # A saved empty standing block is an intentional report choice, not a
        # first-use gap. Preserve it on reopen and next-month rollover alike.
        st.session_state[prefix + "_directory_defaults_attempted"] = preserve_saved_defaults
        st.session_state[prefix + "_revision"] = (active.base_snapshot_revision if recovered_work else
            library.imported_snapshot_revision(contract, selected) if using_import else snapshot.revision if snapshot else 0)
        st.session_state[prefix + "_active_sequence"] = active_sequence
        st.session_state[prefix + "_active_generation"] = active_generation
        st.session_state[prefix + "_active_updated_at"] = active.updated_at if active else ""
        if recovered_work:
            recovery_notice.success(st.session_state.pop(prefix + "_recovery_choice_notice",
                "Recovered your unfinished changes from this browser. Completed report history is unchanged."))
    from app import monthly_report_recovery_save as recovery_save
    recovery_scope = (contract, selected, period.key, st.session_state[prefix + "_rich_text_epoch"],
                      st.session_state.get("_monthly_qa_generation", ""))
    recovery_ack_error = None
    recovery_acknowledged = None
    recovery_ack_wrote = False
    if recovery_available:
        try:
            recovery_acknowledged, recovery_ack_wrote = recovery_save.acknowledge_result(
                st.session_state, prefix, recovery_scope, browser_token)
        except (library.LibraryError, OSError) as exc:
            # Keep rendering delivered edits; the ordinary save-status branch
            # below reports this exact failure without adopting a newer head.
            recovery_ack_error = exc

    def discard_unfinished_report():
        # The same scoped discard and generation fence back both entry points.
        from app.monthly_report_output_ui import discard_current_session_pdf_preview
        discard_current_session_pdf_preview(prefix, _rich_text_scope(prefix))
        restart_epoch = uuid4().hex
        if recovery_available:
            active_work.discard(browser_token, contract, selected, period,
                expected_revision=st.session_state.get(prefix + "_active_sequence", 0),
                expected_generation=st.session_state.get(prefix + "_active_generation", ""),
                editor_epoch=restart_epoch)
        from app.monthly_report_review_preview_ui import discard_review_preview
        discard_review_preview(prefix)
        for key in list(st.session_state):
            if key.startswith(prefix):
                del st.session_state[key]
        st.session_state["report_draft_mirror"] = {
            key: val for key, val in st.session_state.get("report_draft_mirror", {}).items()
            if not key.startswith(prefix)
        }
        # This restart deliberately retires the browser's delivered
        # editor input along with the draft: the next render resets
        # divergent widget wording without parking it as an
        # interrupted edit. The fresh epoch (also recorded on the
        # discard tombstone) retires the old widget identities, so
        # a stale native event from the discarded tree cannot reach
        # the recreated report's controls.
        st.session_state[prefix + "_rich_text_epoch"] = restart_epoch
        st.session_state[prefix + "_discard_input_suppress"] = True
        st.rerun()

    from app.monthly_report_corner_save import render as render_corner_save
    if render_corner_save(browser_token, prefix, available=recovery_available):
        try:
            discard_unfinished_report()
        except (library.LibraryError, OSError):
            st.error("Unfinished work could not be discarded. Your current edits remain on this page.")
    from app.monthly_report_setup import normalize_mbcx
    draft, removed_prices = client_table_draft(complete_guided_sections(normalize_mbcx(refresh_profile_identity(st.session_state[draft_key], profile))))
    from app.monthly_report_water_update import auto_water_update
    draft = auto_water_update(draft)
    if setup_pages.enabled(prefix):
        setup_pages.render_workflow_actions(step_spine, prefix)
    else:
        step_spine.markdown(_monthly_step_markup(draft, prefix), unsafe_allow_html=True)
    price_notice = st.empty()
    if removed_prices:
        price_notice.info("Price columns were left out of this working report: " + ", ".join(removed_prices) + ". The saved original remains available. Check the remaining wording and images for prices before download.")
    # The native preparer renderer owns the unique in-page anchor and
    # correction marker immediately before the actual native input.
    from app.monthly_report_preparer_ui import render_preparer
    prepared = render_preparer(prefix, draft.prepared_by, field, draft=draft)
    draft = replace(draft, prepared_by=prepared)
    if prepared.strip() and not st.session_state.get(prefix + "_directory_defaults_attempted"):
        from app.monthly_report_directory import apply_defaults
        draft = apply_defaults(draft)
        st.session_state[prefix + "_directory_defaults_attempted"] = True
    from app.monthly_report_directory import refresh_directory_contacts
    refreshed = refresh_directory_contacts(draft)
    if refreshed != draft:
        from app.monthly_report_directory_ui import _resume_contacts
        # Discard only this editor's obsolete widget delta before the next draw.
        _resume_contacts(refreshed, prefix)
    from app.monthly_report_directory_ui import render_selected_directory
    # Shared contact maintenance belongs to the administration surface, not
    # a competing report editor above Organizational Chart. Keep the same
    # explicit shared-save scope, contact widget identity and return value.
    from app.monthly_report_contact_apply_undo import (
        DirectoryApplyUndo, capture_directory_apply, undo_directory_apply,
        retire_inactive_directory_undo_receipts, pending_contact_editor_input,
    )
    from app.monthly_report_directory_ui import _resume_contacts
    undo_key = prefix + "_directory_apply_undo"
    # Each selected report/month has a different prefix. Retire old actions
    # before mounting this workspace, including when returning to a prior one.
    retire_inactive_directory_undo_receipts(st.session_state, undo_key)
    with st.sidebar:
        updated_contacts = render_selected_directory(contract, profile.facilities, prepared, prefix, draft=draft)
        # This is a report-only Undo. The shared directory revision remains
        # immutable; changes to the applied directory-owned rows refuse Undo.
        receipt = st.session_state.get(undo_key)
        if isinstance(receipt, DirectoryApplyUndo) and (
                receipt.profile.contract != draft.profile.contract
                or receipt.profile.key != draft.profile.key
                or receipt.period != draft.period):
            # A report/month switch retires the old action permanently. It
            # must not resurrect when the user later returns to that report.
            st.session_state.pop(undo_key, None)
            receipt = None
        if (isinstance(receipt, DirectoryApplyUndo)
                and receipt.profile.contract == draft.profile.contract
                and receipt.profile.key == draft.profile.key
                and receipt.period == draft.period):
            st.caption("Undo affects this report only; saved shared contacts are unchanged.")
            if st.button("Undo last directory Apply in this report", key=prefix + "_undo_directory_apply"):
                # Native callbacks have arrived, but the contact editor and
                # pending notes reconcile only later in this full render.
                # Refuse this Undo before _resume_contacts can discard them.
                contact_block = next((b for b in draft.blocks
                                      if b.key == "contact_matrix"), None)
                pending_input = (pending_contact_editor_input(st.session_state, prefix)
                                 or (contact_block is not None
                                     and _pending_rich_text_edit(prefix, contact_block) is not None))
                try:
                    restored = undo_directory_apply(draft, receipt,
                                                    pending_contact_input=pending_input)
                except ValueError as exc:
                    st.session_state.pop(undo_key, None)
                    st.warning(str(exc) + " No changes were undone.")
                else:
                    st.session_state.pop(undo_key, None)
                    _resume_contacts(restored, prefix)
    if updated_contacts is not None:
        from app.monthly_report_directory import apply_contacts
        previous_contacts = draft
        draft = apply_contacts(draft, updated_contacts, keep_report_rows=True)
        try:
            st.session_state[undo_key] = capture_directory_apply(
                previous_contacts, draft, len(updated_contacts.rows))
        except ValueError as exc:
            # Shared directory save has already succeeded. Keep the saved
            # report update, but never advertise an unprovable Undo.
            st.session_state.pop(undo_key, None)
            st.session_state[prefix + "_directory_undo_unavailable"] = str(exc)
        _resume_contacts(draft, prefix)
    directory_notice = st.empty()
    if st.session_state.pop(prefix + "_directory_undo_unavailable", ""):
        directory_notice.warning("This directory Apply cannot safely be undone automatically. "
                   "The report contacts remain available for manual editing.")
    from app.monthly_report_save_status import SaveStatus
    save_status = SaveStatus(prefix, recovery_available=recovery_available)
    from app.monthly_report_asset_review import refresh_asset_source_context
    from app.monthly_report_section_preview_ui import render_section_preview
    blocks = {b.key: refresh_asset_source_context(b, draft.sources) for b in draft.blocks}
    capture_baselines = blocks
    captured = _capture_pending_rich_text_edits(prefix, blocks)
    if captured is not blocks:
        blocks = captured
        # A setup/source control can request a subsequent frame before the
        # final recovery save. That frame must start with the delivered text.
        draft = replace(draft, blocks=tuple(blocks.values()))
        st.session_state[draft_key] = draft
    specs = {b.key: b for s in draft.sections for b in s.blocks} | {b.key: b for b in layout_blocks()}
    from app.monthly_report_source_recovery import restore_sources, used_missing_sources, safe_source_name
    if prefix + "_evidence" not in st.session_state and draft.sources:
        contents, failed = restore_sources(profile, draft.sources)
        st.session_state[prefix + "_evidence"] = contents
        st.session_state[prefix + "_unavailable_sources"] = failed
        # The original upload widgets are intentionally not restored by a new
        # Streamlit session. Retain a canonical date/site correction path for
        # every saved source, even if the upload was already processed.
        st.session_state[prefix + "_source_details_on_resume"] = True
    # Establish exact metadata before page-specific rendering. Moving Sources
    # in or out of the viewport must not change the report fingerprint.
    if setup_pages.enabled(prefix):
        from app.monthly_report_source_details import establish_from_body
        normalized = tuple(establish_from_body(source, draft.profile, draft.period)
                           for source in draft.sources)
        if normalized != draft.sources:
            draft = replace(draft, sources=normalized)
        contents = st.session_state.get(prefix + "_evidence", ())
        normalized_contents = tuple(
            replace(content, source=establish_from_body(content.source, draft.profile, draft.period))
            for content in contents)
        if normalized_contents != contents:
            st.session_state[prefix + "_evidence"] = normalized_contents
    from app import monthly_report_setup_intake as setup_intake
    _with_setup = setup_intake.consume(profile, period, prefix, st.session_state.get(prefix + "_evidence", ()))
    if _with_setup is not st.session_state.get(prefix + "_evidence", ()):
        st.session_state[prefix + "_evidence"] = _with_setup
    with st.container(key="monthly_setup_intake_notices"):
        for _note in st.session_state.pop(prefix + "_setup_intake_notes", ()):
            st.info(_note)
    available_ids = {content.source.id for content in st.session_state.get(prefix + "_evidence", ())}
    missing = tuple(source for source in st.session_state.get(prefix + "_unavailable_sources", ())
                    if source.id not in available_ids)
    st.session_state[prefix + "_unavailable_sources"] = missing
    with st.container(key="monthly_unavailable_source_notices"):
        if missing:
            names = ", ".join(safe_source_name(source) for source in missing)
            st.warning(f"Could not read saved file: {names}. Other sections remain editable. "
                       "Re-upload a good copy or remove linked content before downloading.")
            if st.button("Retry reading saved files", key=prefix + "_retry_missing_source"):
                st.session_state.pop(prefix + "_evidence", None)
                st.session_state.pop(prefix + "_unavailable_sources", None)
                st.rerun()
            unused = tuple(source for source in missing if source not in used_missing_sources(draft, missing))
            if unused:
                selected_missing = st.selectbox("Unused file to remove from this working report",
                    unused, format_func=safe_source_name, key=prefix + "_unused_source")
                if st.button("Remove this unused file", key=prefix + "_remove_unused_source"):
                    draft = replace(draft, sources=tuple(source for source in draft.sources
                                                         if source.id != selected_missing.id))
                    st.session_state[prefix + "_unavailable_sources"] = tuple(
                        source for source in missing if source.id != selected_missing.id)
                    st.session_state[draft_key] = draft
                    st.rerun()
    from app.workspace_layout import workspace, workspace_section, workspace_columns
    landing_section = "monthly_cover"
    landing = landing_section if st.session_state.pop(prefix + "_land_on_editor", False) else ""
    from app.monthly_report_page_navigation import consume_navigation
    consume_navigation(st.session_state, prefix, replace(draft, blocks=tuple(blocks.values())),
        st.session_state.get(prefix + "_evidence", ()), _rich_text_scope(prefix))
    st.session_state.pop(prefix + "_page_navigation_origin", None)
    from app.monthly_report_manager_page_navigation import consume_navigation as consume_manager_page
    consume_manager_page(st.session_state, prefix, replace(draft, blocks=tuple(blocks.values())),
        st.session_state.get(prefix + "_evidence", ()), _rich_text_scope(prefix))
    from app.monthly_report_ai_correction_ui import consume_navigation as consume_ai_correction
    consume_ai_correction(prefix,replace(draft,blocks=tuple(blocks.values())),_rich_text_scope(prefix))
    from app.monthly_report_financial_correction_ui import consume_navigation as consume_financial_correction
    consume_financial_correction(prefix,replace(draft,blocks=tuple(blocks.values())),_rich_text_scope(prefix))
    from app.monthly_report_source_detail_navigation import consume_navigation as consume_source_detail
    consume_source_detail(prefix,replace(draft,blocks=tuple(blocks.values())),_rich_text_scope(prefix))
    from app.monthly_report_correction_ui import consume_photo_caption
    consume_photo_caption(prefix,replace(draft,blocks=tuple(blocks.values())),_rich_text_scope(prefix))
    # One section per page unless the person chose the single scroll (or the
    # environment turned paging off). See monthly_report_paged_editor.
    from app import monthly_report_paged_editor as paged_editor
    paged = paged_editor.enabled(prefix)
    if paged and landing:
        st.session_state[prefix + "_editor_page"] = paged_editor.COVER
    paged_editor.open_correction(draft, prefix)
    page = paged_editor.current_page(draft, prefix) if paged else None
    from app.monthly_report_section_preview_ui import set_paged_preview_page
    set_paged_preview_page(prefix, page, enabled=paged)
    show_review = not paged or page == paged_editor.REVIEW
    with workspace("monthly", prefix, navigation_key="monthly_report_navigation" if not paged else "",
                   landing="" if paged else landing, paged=paged):
        st.markdown('<span id="monthly-step-sections" class="po-step-anchor" aria-hidden="true"></span>',
                    unsafe_allow_html=True)
        if paged:
            paged_editor.render_navigation(draft, prefix, page, where="top")
            paged_editor.render_page_surface(draft, page)
        else:
            with st.container(key="monthly_report_navigation"):
                st.markdown('<span class="epc-section-navigation">'
                            '<button type="button" class="epc-section-back" disabled>Back</button>'
                            '<span class="epc-navigation-attention" role="status" aria-live="polite" hidden></span>'
                            '<span class="epc-section-progress" role="status" aria-live="polite">Cover</span>'
                            '<button type="button" class="epc-section-next" disabled>Next</button></span>', unsafe_allow_html=True)
        paged_editor.render_layout_choice(prefix)
        from app.monthly_report_section_inclusion import render_section_summary
        from app.monthly_report_model import included_sections
        # The Include checkboxes' delivered values are already in session
        # state, so the summary and headings can carry post-toggle
        # inclusion in this same pass. The summary renders here, before
        # the section bodies: filling its slot only after the deferred
        # apply would stream the expander in after the bodies, shifting
        # every section down mid-pass — a correction target focused in
        # that window (and its date popover, positioned from the
        # pre-shift rect) ends up covered by the shifted layout.
        # Predicted inclusion equals applied inclusion by construction:
        # both read the same delivered checkbox values.
        predicted_included = {
            section.key: bool(st.session_state.get(
                prefix + "_section_included_" + section.key, section.included))
            for section in draft.sections}
        from app.monthly_report_model import display_sections
        predicted = replace(draft, sections=tuple(
            replace(section, included=predicted_included[section.key])
            for section in draft.sections))
        predicted_numbered = {section.key: section for section in display_sections(predicted)}
        render_section_summary(predicted, prefix)
        section_choices = {}
        sources_active = paged and page == paged_editor.SOURCES
        retain_source_correction = (paged and page == paged_editor.REVIEW
                                    and st.session_state.get(prefix + "_source_resident_forms"))
        # Park the source buffer for the Sources/Review correction round trip.
        # Do not put the source widget tree in unrelated section editors.
        if sources_active or retain_source_correction:
            if not sources_active:
                st.html('<style>[data-testid="stLayoutWrapper"]:has(> '
                        '.st-key-monthly_paged_source_workspace){display:none}</style>')
            else:
                st.empty()  # Keep the parked workspace at the same delta path.
            # Navigating to Review must not remount an already opened native
            # source form. Draft inputs still belong to its browser form; this
            # neither saves them nor mounts untouched sources off the Sources page.
            with st.container(key="monthly_paged_source_workspace"):
                st.subheader("Sources")
                with st.expander("Copilot prompt (optional)"):
                    st.caption("Copy into Microsoft 365 Copilot with your work account. This sends nothing.")
                    render_copilot_copy(start_prompt, "monthly_start")
                if sources_active:
                    _apply_pending_activity_intake(draft, blocks, prefix, capture_baselines)
                from app.monthly_report_source_manager_ui import render_guided_source_manager
                draft, blocks = render_guided_source_manager(
                    draft, blocks, prefix, field, _apply_prepared, _keep_missing_sources,
                    assets=assets, parked=not sources_active)
        if paged and page != paged_editor.COVER:
            with st.sidebar.expander("Report design and artwork"):
                from app.monthly_report_designs_ui import render_design_status, render_apply_master_design
                render_design_status(draft)
                render_apply_master_design(replace(draft, blocks=tuple(blocks.values())), prefix)
        if not paged or page == paged_editor.COVER:
            with workspace_section("monthly_cover", "Cover"):
                editor_column, preview_column = workspace_columns("monthly_cover")
                with editor_column:
                    # A staged source owns the cover choice until it is committed
                    # or canceled. Showing the current-report uploader alongside
                    # its selected-source preview gave two competing photo tasks
                    # and an untruthful empty-cover message.
                    from app.monthly_report_section_ui import render_section_setup
                    source_pending = render_section_setup(contract, period, prepared, field, state=state,
                                         working_draft=replace(draft, blocks=tuple(blocks.values())),
                                         working_assets=tuple(assets.items()), working_revision=st.session_state[prefix + "_revision"],
                                         entry_upload=entry_upload, entry_stage=entry_stage,
                                         entry_active=entry_active)
                    if source_pending:
                        from app.monthly_report_staged_private_ui import active_on_this_render
                        if active_on_this_render(st):
                            return  # No ordinary editor or browser autosave while building privately.
                    if not source_pending:
                        from app.monthly_report_cover_ui import render_cover_photograph
                        blocks = render_cover_photograph(
                            blocks, prefix, assets,
                            lambda ref: assets[ref] if ref in assets else library.read_asset(contract, selected, ref),
                            scope=_rich_text_scope(prefix),
                            report=replace(draft, blocks=tuple(blocks.values())),
                            revision=st.session_state[prefix + "_revision"],
                        )
                        draft = replace(draft, cover_recovery_request=st.session_state.pop(
                            prefix + "_cover_recovery_request_update", draft.cover_recovery_request))
                    with st.sidebar.expander("Report design and artwork"):
                        from app.monthly_report_designs_ui import render_design_status, render_apply_master_design
                        render_design_status(draft)
                        render_apply_master_design(replace(draft, blocks=tuple(blocks.values())), prefix)
                        if not source_pending and "brand_logo" in blocks:
                            from app.monthly_report_branding_ui import offer_logo
                            blocks["brand_logo"] = offer_logo(
                                blocks["brand_logo"], draft.profile.contract, prefix + "_company_logo", assets,
                                scope=_rich_text_scope(prefix),
                            )
                with preview_column:
                    with st.container(key="monthly_cover_preview_sticky"):
                        from app.monthly_report_section_ui import render_pending_cover_selection
                        proposed_draft, proposed_assets = render_pending_cover_selection(
                            replace(draft, blocks=tuple(blocks.values())), assets, contract, period, state)
                        render_section_preview(proposed_draft, "cover", proposed_assets, prefix, deferred=True)
        from app.monthly_report_section_help import editor_section_title
        # Editors still render under the pre-toggle inclusion first:
        # native fields delivered with a checkbox click must reach their
        # normal collectors before the deferred apply below. Only a section
        # whose choice changed gets a body slot, refilled after the apply;
        # unchanged sections keep their exact element paths.
        changed_bodies = {}
        passage = st.session_state.get(prefix + "_pending_accepted_vendor_excerpt") or {}
        if not paged and passage.get("destination", "activity_summary") != "activity_summary":
            # On a single page, Activity's editor applies what was accepted
            # for it. A passage for another section cannot wait for that:
            # Activity may be left out, or come after the section.
            _apply_pending_activity_intake(draft, blocks, prefix, capture_baselines)
        for section in draft.sections:
            if paged and section.key != page:
                continue
            title = editor_section_title(section) or section.key.replace("_", " ").capitalize()
            with workspace_section("monthly_" + section.key, title):
                st.divider()
                # A unique blank included section title is an editable field,
                # never an invitation to normalize any existing literal heading.
                from app.monthly_report_correction_ui import section_title_problems
                if (section.included and (not section.title.strip() or section_title_problems(section))
                        and sum(s.key == section.key for s in draft.sections) == 1):
                    from app.monthly_report_correction_ui import edit_missing_section_title
                    before = section
                    section = edit_missing_section_title(section, prefix, field)
                    if section != before:
                        draft = replace(draft, sections=tuple(
                            section if item is before else item for item in draft.sections))
                numbered = predicted_numbered.get(section.key)
                heading = f"{numbered.number}. {title}" if numbered else title
                st.subheader(heading, anchor="report-section-" + section.key,
                             help=editor_section_heading_help(section.key))
                from app.monthly_report_section_inclusion import render_section_inclusion
                section_choices[section.key] = render_section_inclusion(
                    draft, section, prefix, field)
                body = st.empty() if predicted_included[section.key] != section.included else None
                if body is not None:
                    changed_bodies[section.key] = body
                if not section.included:
                    if body is None:
                        st.caption("Not included in this report. Its content is kept; check the box above to restore it.")
                    else:
                        with body.container():
                            st.caption("Not included in this report. Its content is kept; check the box above to restore it.")
                    continue
                if body is None:
                    draft, blocks = _render_section_editor_body(
                        draft, section, blocks, specs, state, prefix, assets, field,
                        capture_baselines=capture_baselines, prepared=prepared)
                else:
                    with body.container():
                        draft, blocks = _render_section_editor_body(
                            draft, section, blocks, specs, state, prefix, assets, field,
                            capture_baselines=capture_baselines, prepared=prepared)
    changed_section_choices = {key: included for key, included in section_choices.items()
                               if next(s for s in draft.sections if s.key == key).included != included}
    if changed_section_choices:
        from app.monthly_report_section_inclusion import set_section_included
        draft = replace(draft, blocks=tuple(blocks.values()))
        for key, included in changed_section_choices.items():
            draft = set_section_included(draft, key, included)
        st.session_state[draft_key] = draft
        if changed_section_choices.get("activity") is False:
            # Activity's editor mounts the shared source manager, which the
            # fallback below mounts again once Activity is left out. A keyed
            # widget cannot be instantiated twice in one pass, so this one
            # transition still redraws through a rerun.
            st.rerun()
        # Refill only the changed sections' bodies under the applied
        # inclusion: a newly excluded editor disappears (its same-event
        # edits were already collected above), a newly included editor
        # mounts now for the first time this pass.
        for key, included in changed_section_choices.items():
            body = changed_bodies.get(key)
            if body is None:
                continue
            section = next(s for s in draft.sections if s.key == key)
            body.empty()
            with body.container():
                if not included:
                    st.caption("Not included in this report. Its content is kept; check the box above to restore it.")
                else:
                    draft, blocks = _render_section_editor_body(
                        draft, section, blocks, specs, state, prefix, assets, field,
                        capture_baselines=capture_baselines, prepared=prepared)
                    st.session_state[draft_key] = draft
        # A toggle may change legacy numbering and preview availability.
        # Reconcile stored requests against the post-toggle draft before
        # preview fragments consume them.
        from app.monthly_report_section_preview_ui import reconcile_preview_requests
        reconcile_preview_requests(replace(draft, blocks=tuple(blocks.values())), assets, prefix)
    # This manager is report-wide, not part of Activity output. If Activity is
    # explicitly unchecked its editor does not render, so mount the one shared
    # source manager here instead of making all source corrections inaccessible.
    # Evaluated after the deferred apply so a just-restored Activity mounts
    # the manager inside its editor only, never twice in one pass.
    # Paged reports mount the shared source manager only on Sources.
    # The older single-scroll layout retains its Activity or fallback owner.
    if not paged and not any(section.key == "activity" and section.included
                           for section in draft.sections):
        from app.monthly_report_source_manager_ui import render_guided_source_manager
        draft, blocks = render_guided_source_manager(
            draft, blocks, prefix, field, _apply_prepared, _keep_missing_sources, assets=assets)
    blocks = {key: refresh_asset_source_context(block, draft.sources) for key, block in blocks.items()}
    draft = complete_guided_sections(replace(draft, blocks=tuple(blocks.values())))
    footer = blocks.get("footer_text")
    if footer:
        draft = replace(draft, address_line=footer.text if footer.source != "Omit" else "")
    from app.monthly_report_issues import apply_issue_action, acknowledge_issue_controls
    draft = apply_issue_action(draft, prefix)
    st.session_state[draft_key] = draft
    # Every editor has rendered for this pass: a deliberate restart's
    # input suppression ends here, so later delivered input parks again.
    st.session_state.pop(prefix + "_discard_input_suppress", None)
    # The editor's current working draft, for tools that export what the
    # operator is looking at (QA generation) rather than a fixed identity.
    st.session_state["monthly_current_draft_key"] = draft_key
    from app.monthly_report_followups import acknowledge_followup_controls
    acknowledge_followup_controls(draft, prefix)
    acknowledge_issue_controls(draft, prefix)
    current_revision = snapshot.revision if snapshot else 0
    conflict = current_revision != st.session_state[prefix + "_revision"]
    if not conflict and st.session_state.get(prefix + "_shared_base_revision") != current_revision:
        # The same browser just published a shared version. On the next run,
        # advance its ancestor to that exact saved report, not to an edited UI.
        from app.monthly_report_conflict_merge import MergeBase
        st.session_state[prefix + "_shared_base"] = MergeBase(snapshot.draft if snapshot else draft)
        st.session_state[prefix + "_shared_base_revision"] = current_revision
    def inherited_metadata_for_save():
        # A deliberate publication, unlike a keystroke, must recheck the
        # starting original and read the latest prior-month carryover. Never
        # substitute a warm session label for verified source or saved issues.
        _, latest_prior, _, _ = read_checked_start()
        ancestor = snapshot or latest_prior
        return ((ancestor.open_issues, ancestor.pending_proposals, ancestor.draft)
                if ancestor else ((), (), None))
    def retain_work_after_shared_save(saved):
        continued = replace(saved.draft, water_draft_review=draft.water_draft_review)
        st.session_state[draft_key] = continued
        if recovery_available and continued.water_draft_review is not None:
            try:
                recovery_save.rebase_water_review(st.session_state, prefix, recovery_scope, browser_token,
                                                  saved.draft, continued.water_draft_review, assets)
            except (library.LibraryError, OSError):
                st.warning("The shared version was saved. The private Water draft is still on this page but its browser copy could not be updated.")

    if conflict:
        from app.monthly_report_shared_conflict_ui import combines_automatically, render_shared_merge_choice
        if combines_automatically(draft, snapshot, prefix, profile):
            # Nothing to decide: combine before any warning is drawn.
            render_shared_merge_choice(draft, snapshot, prefix, assets, profile)
    if conflict:
        st.markdown('<span id="monthly-conflict-review"></span>', unsafe_allow_html=True)
        st.warning("Another version was saved. Your working draft is preserved. "
                   "Compare the newer report and resolve competing fields before continuing.")
        with st.expander("Compare saved content"):
            from app.monthly_report_compare_ui import render_conflict_comparison
            render_conflict_comparison(draft, snapshot,
                working_asset_loader=lambda ref: assets.get(ref) or library.read_asset(contract, selected, ref),
                saved_asset_loader=lambda ref: library.read_asset(contract, selected, ref))
        from app.monthly_report_shared_conflict_ui import render_shared_merge_choice
        render_shared_merge_choice(draft, snapshot, prefix, assets, profile)
    from app.monthly_report_water_update import invalidate_water_approval
    draft = invalidate_water_approval(draft, "guided-monthly")
    merge_notice = st.session_state.pop(prefix + "_shared_merge_notice", None)
    if merge_notice:
        st.info(merge_notice)
    st.markdown('<span id="shared-report-history"></span>', unsafe_allow_html=True)
    history = st.expander("Shared report history", expanded=False,
                          key=prefix + "_history_open", on_change="rerun")
    with history:
        st.caption("Saving here adds a shared version; browser recovery is separate.")
        from app.monthly_report_history_ui import render_snapshot_history
        if history.open:
            render_snapshot_history(draft, prefix, assets, snapshot)
        if st.button("Save shared version", key=prefix + "_save", disabled=conflict or not prepared.strip()):
            try:
                open_issues, pending_proposals, before = inherited_metadata_for_save()
                saved = library.save_snapshot(draft, expected_revision=current_revision, assets=tuple(assets.items()), entered_editor=prepared,
                                              open_issues=open_issues,
                                              pending_proposals=pending_proposals)
            except (ValueError, OSError) as exc:
                st.error("Shared version could not be saved: " + str(exc))
                st.caption("Your draft remains on this page. Check its recovery status before leaving, then retry saving.")
            else:
                st.session_state[prefix + "_revision"] = saved.revision
                retain_work_after_shared_save(saved)
                _retain_approved_pictures(saved.draft, assets, before)
                if recovery_available and draft.water_draft_review is None:
                    try:
                        st.session_state[prefix + "_active_generation"] = active_work.discard(
                            browser_token, contract, selected, period,
                            expected_revision=st.session_state.get(prefix + "_active_sequence", 0),
                            expected_generation=st.session_state.get(prefix + "_active_generation", ""),
                            editor_epoch=active_work._editor_epoch(
                                st.session_state.get(prefix + "_rich_text_epoch", "")))
                        st.session_state[prefix + "_active_sequence"] = 0
                    except (library.LibraryError, OSError):
                        st.warning("The report version was saved, but its older browser copy still needs review.")
                record_report_preferences(browser_token, contract, selected)
                record_report_period(browser_token, contract, selected, period.key)
                record_report_preparer(browser_token, contract, selected, prepared)
                st.success("Report version saved in the shared history.")
                st.rerun()
    with st.expander("Report actions"):
        if snapshot:
            st.caption(f"Opened shared version {snapshot.revision} · {period.label}. Current edits use the save status above.")
        elif st.session_state.get(prefix + "_prior_display_period"):
            st.caption(f"Starting report: saved {st.session_state[prefix + '_prior_display_period']} for these sites. Monthly updates start fresh; site information carries forward.")
        st.markdown("**Start over on this browser**")
        st.caption(f"Discard this browser's unfinished changes for {profile.title} · {period.label}. "
                   "Sites: " + "; ".join(site.title for site in profile.facilities) + ". "
                   "Completed report versions, original files, standing site information and other browsers stay unchanged.")
        forget = st.checkbox("Discard my unfinished changes for this report", key=prefix + "_discard_work_confirm")
        if st.button("Start this report over", key=prefix + "_discard_work", disabled=not forget):
            try:
                from app.monthly_report_output_ui import discard_current_session_pdf_preview
                discard_current_session_pdf_preview(prefix, _rich_text_scope(prefix))
                restart_epoch = uuid4().hex
                if recovery_available:
                    active_work.discard(browser_token, contract, selected, period,
                        expected_revision=st.session_state.get(prefix + "_active_sequence", 0),
                        expected_generation=st.session_state.get(prefix + "_active_generation", ""),
                        editor_epoch=restart_epoch)
                from app.monthly_report_review_preview_ui import discard_review_preview
                discard_review_preview(prefix)
                for key in list(st.session_state):
                    if key.startswith(prefix):
                        del st.session_state[key]
                st.session_state["report_draft_mirror"] = {
                    key: val for key, val in st.session_state.get("report_draft_mirror", {}).items()
                    if not key.startswith(prefix)
                }
                # This restart deliberately retires the browser's delivered
                # editor input along with the draft: the next render resets
                # divergent widget wording without parking it as an
                # interrupted edit. The fresh epoch (also recorded on the
                # discard tombstone) retires the old widget identities, so
                # a stale native event from the discarded tree cannot reach
                # the recreated report's controls.
                st.session_state[prefix + "_rich_text_epoch"] = restart_epoch
                st.session_state[prefix + "_discard_input_suppress"] = True
                st.rerun()
            except (library.LibraryError, OSError):
                st.error("Unfinished work could not be discarded. Your current edits remain on this page.")
    from app.monthly_report_output_ui import take_retries
    output_retries = take_retries(prefix)
    package = st.session_state.get(prefix + "_package")
    if package and package.fingerprint != draft.fingerprint:
        from app.monthly_report_output_ui import discard_current_session_pdf_preview
        discard_current_session_pdf_preview(prefix, _rich_text_scope(prefix))
        st.session_state.pop(prefix + "_package", None)
        package = None
    checks = checked_draft = None
    with st.container(key=prefix + ("_review_section" if show_review else "_recovery_section")):
        if show_review:
            st.subheader("Review and download", anchor="report-review")
        from app.monthly_report_picture_batch_ui import review_picture_batch
        if show_review and prepared.strip():
            from app.monthly_report_asset_review import pending_asset_indexes
            before_review = tuple((block.key, block.asset_hashes, pending_asset_indexes(block))
                                  for block in draft.blocks)
            draft = review_picture_batch(draft, assets, prefix, field, incarnation=_rich_text_scope(prefix))
            after_review = tuple((block.key, block.asset_hashes, pending_asset_indexes(block))
                                 for block in draft.blocks)
            if after_review != before_review:
                # Ordered section controls were rendered before these image
                # decisions. Refresh them only after the complete draft and
                # its recovery attempt below, never before delivered edits.
                st.session_state[prefix + "_period_editor_refresh"] = True
        st.session_state[draft_key] = draft
        recovery_failed = False
        if (recovery_available and snapshot and _same_recoverable_draft(snapshot.draft, draft)
                and not st.session_state.get(prefix + "_active_sequence", 0)
                and recovery_ack_error is None):
            # The complete current version already exists in immutable history;
            # no new browser journal is necessary after Generate/Save.
            # Existing journals must still record reversions to that version.
            save_status.shared_saved(snapshot.revision)
        elif recovery_available:
            try:
                if recovery_ack_error is not None:
                    raise recovery_ack_error
                previous_sequence = st.session_state.get(prefix + "_active_sequence", 0)
                recovered = recovery_save.save(st.session_state, prefix, recovery_scope,
                                               browser_token, draft, assets)
                st.session_state[prefix + "_active_updated_at"] = recovered.updated_at
                # "Saved" may only name a revision this session committed:
                # a fresh commit now, this session's interrupted save
                # acknowledged at render start, or the revision this
                # session committed earlier. A no-op save over a copy this
                # session merely adopted is recovery, not a save (#1240) —
                # and an acknowledged replay that wrote nothing (the
                # unchanged-content no-op) is not a commit either.
                committed = (recovered.revision != previous_sequence
                             or recovery_ack_wrote)
                if committed:
                    st.session_state[prefix + "_own_save_revision"] = recovered.revision
                if committed or st.session_state.get(prefix + "_own_save_revision") == recovered.revision:
                    save_status.browser_saved(recovered.updated_at)
                else:
                    save_status.recovered(recovered.updated_at)
                if recovered.revision != previous_sequence or recovery_ack_wrote:
                    record_report_preferences(browser_token, contract, selected)
                    record_report_period(browser_token, contract, selected, period.key)
                    if prepared.strip():
                        record_report_preparer(browser_token, contract, selected, prepared)
            except active_work.ActiveWorkConflict:
                recovery_failed = True
                save_status.failed("another copy has newer changes")
                st.error("Another tab or a new working copy has newer changes. "
                         "These edits are still on this page but were not kept for recovery.")
                from app.monthly_report_active_conflict_ui import render_browser_conflict
                render_browser_conflict(draft, browser_token, prefix, assets,
                                        st.session_state[prefix + "_revision"])
            except (library.LibraryError, OSError):
                recovery_failed = True
                save_status.failed("recovery could not keep these edits")
                st.error("Automatic recovery could not keep these edits. "
                                  "Your current text remains on this page, but is not saved for a refresh. "
                                  "Retry the browser save, or save a shared report version before leaving.")
                # Native button activation starts one full render, whose
                # persistence attempt above retries the current draft once.
                st.button("Retry browser save", key=prefix + "_retry_browser_save")
        else:
            if snapshot and _same_recoverable_draft(snapshot.draft, draft):
                # A completed/saved version is still saved, even when cookies
                # prevent separately retaining unfinished browser changes.
                save_status.shared_saved(snapshot.revision)
                st.caption("Automatic recovery for new edits is unavailable in this browser.")
            else:
                st.warning("Automatic recovery is unavailable in this browser. Save a report version before leaving.")
        if paged:
            # This page's edits are in the draft and the recovery save has
            # run: don't unmount a page whose edits could not be saved. A
            # failed request is retired, so a later successful retry cannot
            # unexpectedly navigate away while the user is still editing.
            if recovery_failed:
                if paged_editor.cancel_request(prefix):
                    st.warning("Still on this page because the latest changes could not be saved. "
                               "Resolve the save problem, then choose the next page again.")
            else:
                paged_editor.finish(draft, prefix)
            paged_editor.prepare_next(draft, assets, prefix, page)
        if show_review:
            if package and package.fingerprint != draft.fingerprint:
                from app.monthly_report_output_ui import discard_current_session_pdf_preview
                discard_current_session_pdf_preview(prefix, _rich_text_scope(prefix))
                st.session_state.pop(prefix + "_package", None)
                package = None
            from app.monthly_report_model import included_sections
            monthly_entry_sections = monthly_entries_by_section(draft)
            # Lack of a new update is not an error or a completion score. Only
            # monthly-editable sections belong in this quiet optional disclosure.
            included = included_sections(draft.sections)
            without_new_monthly = [
                section for section in included
                if section.key not in monthly_entry_sections
                and any(spec.key in MONTHLY_EDIT_KEYS for spec in section.blocks)
            ]
            if without_new_monthly:
                with st.expander("Sections without new updates (optional)", expanded=False):
                    st.caption("Blank or unchanged sections are allowed; saved standing details remain.")
                    st.markdown(" · ".join(
                        f"[{editor_section_title(section)}](#report-section-{section.key})"
                        for section in without_new_monthly))
            # The original size heuristic remains a preflight input, not an output-size forecast.
            loader = lambda ref: assets[ref] if ref in assets else library.read_asset(contract, selected, ref)
            estimated = estimate_bytes(draft, loader)
            checks = [check for check in preflight(draft, estimated) if check.code != "empty"]
            from app.monthly_report_checks import ReportCheck
            dependent = used_missing_sources(draft, st.session_state.get(prefix + "_unavailable_sources", ()))
            if dependent:
                missing_names = ", ".join(safe_source_name(source) for source in dependent)
                from app.monthly_report_correction_targets import source_target
                checks.append(ReportCheck("unavailable_source",
                    f"Cannot safely generate while {missing_names} is missing. "
                    "Replace the source or remove the content linked to it first.", True,
                    targets=tuple(source_target(draft, source) for source in dependent)))
            checked_draft = draft
            # Planning ranges are deliberately separate from the preflight safety
            # input estimate and from the exact bytes reported after generation.
            # This is read-only: no additional DOCX assembly or PDF conversion.
            if package is None:
                from app.monthly_report_size_forecast import forecast_output_sizes, format_size_range
                from app.config import PDF_BACKEND
                sizes_forecast = forecast_output_sizes(
                    estimated, sources_ready=not bool(dependent), pdf_backend=PDF_BACKEND)
                st.caption(
                    "Before creation · Word estimate: " + format_size_range(sizes_forecast.word)
                    + " · PDF estimate: " + format_size_range(sizes_forecast.pdf)
                    + ". Wide planning ranges; actual sizes appear after creation.")
                if sizes_forecast.reason or sizes_forecast.pdf_reason:
                    st.caption(sizes_forecast.reason or sizes_forecast.pdf_reason)
            # Read-only preflight receipt; no draft or workflow changes.
            st.markdown('<span class="epc-review-attention-source" data-count="' +
                        str(len(checks)) + '" aria-hidden="true"></span>', unsafe_allow_html=True)
            if checks:
                count = len(checks)
                st.markdown(f"**{count} {'item needs' if count == 1 else 'items need'} attention**")
                st.caption("Review the items that need attention below.")
            # Several distinct preflight messages may describe the same underlying
            # table cell or schema. Show each message but mount each native editor
            # once per exact code/block owner to avoid duplicate Streamlit keys.
            rendered_cell_owners = set()
            rendered_heading_owners = set()
            for check in checks:
                source = next((source for source in draft.sources if source.id == check.block_key), None)
                if source is not None and check.code in {"source_facility", "source_period", "source_date_unknown"}:
                    from html import escape
                    from hashlib import sha256
                    from app.monthly_report_source_detail_navigation import render_link as render_source_detail_link
                    with st.container(key="monthly_source_warning_" + source.id + "_" + check.code):
                        st.markdown('<span class="enfra-source-warning" data-source-id="' +
                            escape(source.id, quote=True) + '" data-report-identity="' +
                            sha256(prefix.encode()).hexdigest()[:24] + '"></span>', unsafe_allow_html=True)
                        (st.error if check.blocking else st.warning)(check.message)
                        render_source_detail_link(check,draft,prefix)
                else:
                    (st.error if check.blocking else st.warning)(review_message(check, draft))
                    from app.monthly_report_correction_ui import render_picture_links, render_photo_caption_links
                    render_picture_links(check, draft, prefix)
                    render_photo_caption_links(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_text_warning_links
                    render_text_warning_links(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_source_page_links
                    render_source_page_links(check, draft, prefix)
                    from app.monthly_report_followup_navigation import render_links
                    render_links(check, draft, prefix)
                    from app.monthly_report_financial_correction_ui import render_links as render_financial_links
                    render_financial_links(check,draft,prefix)
                    from app.monthly_report_ai_correction_ui import render_links as render_ai_links
                    render_ai_links(check,draft,prefix)
                    from app.monthly_report_correction_ui import (
                        render_native_warning_links, render_source_recovery_links)
                    render_native_warning_links(check, draft, prefix)
                    render_source_recovery_links(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_imported_table_warning_links
                    render_imported_table_warning_links(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_followup_identity_recovery
                    render_followup_identity_recovery(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_structure_and_followup_recovery
                    render_structure_and_followup_recovery(check, draft, prefix)
                    from app.monthly_report_non_narrative_recovery import render_links as render_cell_links
                    cell_owner = (check.code, check.block_key)
                    if not check.targets and cell_owner not in rendered_cell_owners:
                        render_cell_links(check, draft, prefix)
                        rendered_cell_owners.add(cell_owner)
                    from app.monthly_report_correction_ui import render_receivable_recovery
                    render_receivable_recovery(check, draft, prefix)
                    from app.monthly_report_correction_ui import (
                        render_identity_warning_recovery, render_footer_warning_links)
                    render_identity_warning_recovery(check, draft, prefix)
                    render_footer_warning_links(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_unmounted_library_recovery
                    render_unmounted_library_recovery(check, draft, prefix)
                    from app.monthly_report_table_column_recovery import (
                        edit_fixed_column_schema, edit_unsafe_primary_heading)
                    edit_fixed_column_schema(check, draft, prefix, field)
                    if cell_owner not in rendered_heading_owners:
                        edit_unsafe_primary_heading(check, draft, prefix, field)
                        rendered_heading_owners.add(cell_owner)
                    from app.monthly_report_org_warning import render_chart_links, render_chart_text_safety
                    render_chart_links(check, draft, prefix)
                    render_chart_text_safety(check, draft, prefix)
                    from app.monthly_report_org_warning import render_required_chart_link
                    render_required_chart_link(check, draft, prefix)
                    from app.monthly_report_correction_ui import render_required_text_recovery
                    render_required_text_recovery(check, draft, prefix)
            from app.monthly_report_correction_ui import render_footer_repair_editor
            render_footer_repair_editor(draft, checks, prefix, field)
            from app.monthly_report_org_warning import finish_chart_notice
            finish_chart_notice(prefix)
            from app.monthly_report_non_narrative_recovery import finish_notice as finish_cell_notice
            finish_cell_notice(prefix)
            recovery_notice = st.session_state.pop(prefix + "_warning_recovery_notice", None)
            if recovery_notice:
                st.warning(recovery_notice)
            notice = st.session_state.pop(prefix + "_page_navigation_notice", None)
            if notice:
                st.warning(notice)
            warnings_ok = not any(not c.blocking for c in checks)
            if not warnings_ok:
                warnings_ok = st.checkbox("I checked these specific warnings", key=prefix + "_warnings_" + draft.fingerprint)
            blocked_reason = generation_block_reason(conflict=conflict, checks=checks, warnings_ok=warnings_ok)
            # Re-confirm only a completely empty monthly input set. This is a
            # soft editorial guard, never a way around mandatory preflight gates.
            empty_confirmation_key = prefix + "_empty_generation_confirmation"
            if st.session_state.get(empty_confirmation_key) not in (None, draft.fingerprint):
                st.session_state.pop(empty_confirmation_key, None)
            # File type matters: original source bytes do not predict renderer output
            # precisely, so expose conservative ranges without another conversion.
            from app.monthly_report_storage import readable_bytes
            (word_min, word_max), (pdf_min, pdf_max) = estimated_output_ranges(estimated)
            with st.expander("Page layout details (advanced)", expanded=False):
                st.caption(f"Word estimate: about {readable_bytes(word_min)}–{readable_bytes(word_max)}")
                st.caption(f"PDF estimate: about {readable_bytes(pdf_min)}–{readable_bytes(pdf_max)}")
                st.caption("Method: tracked text/image bytes with Word (0.1–7×) and PDF (0.05–6×) "
                       "margins for packaging and conversion; actual sizes appear after creation.")
            st.caption("Creating files also attempts to save a shared version.")
            if blocked_reason:
                st.caption(blocked_reason)
                render_generation_block_actions(
                    draft, conflict=conflict, checks=checks, warnings_ok=warnings_ok, compact=paged)
            pressed = st.button("Create Word and PDF", key=prefix + "_generate",
                                type="secondary" if blocked_reason else "primary", disabled=bool(blocked_reason))
            if pressed and not monthly_entry_sections:
                st.session_state[empty_confirmation_key] = draft.fingerprint
            generate_anyway = False
            if not blocked_reason and not monthly_entry_sections and (
                    st.session_state.get(empty_confirmation_key) == draft.fingerprint):
                st.warning("No new monthly updates were entered. "
                           "This report may contain saved details and dividers only. "
                           "Review it before sharing.")
                st.caption("Before generating: Review the empty draft preview, then confirm this creation.")
                generate_anyway = st.button("Create anyway", key=prefix + "_empty_generate_anyway")
            if (pressed and bool(monthly_entry_sections)) or generate_anyway:
                st.session_state.pop(empty_confirmation_key, None)
                try:
                    with st.spinner("Preparing the Word and PDF downloads…"):
                        # Never share completed conversion bytes between visitors or
                        # report incarnations. Include unsaved image bytes in the
                        # scope even when their reference labels have not changed.
                        from hashlib import sha256
                        asset_versions = tuple(sorted((ref, sha256(raw).digest())
                                                      for ref, raw in assets.items()))
                        from app import monthly_report_final_conversion_cache as final_cache
                        report_identity = (draft.profile.contract, draft.profile.key, draft.period.key)
                        with final_cache.owner_scope(browser_token, report_identity, asset_versions):
                            package = generate_report(
                                draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
                except ValueError as exc:
                    st.error(str(exc))
                    st.caption("Your edits and saved versions are unchanged. Retry generation when the service is ready.")
                    return
                from app.monthly_report_output_ui import replace_current_session_pdf_package
                replace_current_session_pdf_package(prefix, _rich_text_scope(prefix), package)
                from app.monthly_report_output_ui import record_shared_save
                record_shared_save(prefix, package)
                try:
                    open_issues, pending_proposals, before = inherited_metadata_for_save()
                    from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
                    verify_capital_sources(draft)
                    saved = library.save_snapshot(draft, expected_revision=current_revision, assets=tuple(assets.items()), entered_editor=prepared,
                                                  open_issues=open_issues,
                                                  pending_proposals=pending_proposals)
                    st.session_state[prefix + "_revision"] = saved.revision
                    retain_work_after_shared_save(saved)
                    _retain_approved_pictures(saved.draft, assets, before)
                    if recovery_available and draft.water_draft_review is None:
                        try:
                            st.session_state[prefix + "_active_generation"] = active_work.discard(
                                browser_token, contract, selected, period,
                                expected_revision=st.session_state.get(prefix + "_active_sequence", 0),
                                expected_generation=st.session_state.get(prefix + "_active_generation", ""),
                                editor_epoch=active_work._editor_epoch(
                                    st.session_state.get(prefix + "_rich_text_epoch", "")))
                            st.session_state[prefix + "_active_sequence"] = 0
                        except (library.LibraryError, OSError):
                            st.warning("Your finished report was saved, but a browser working copy could not be cleared.")
                    record_report_preferences(browser_token, contract, selected)
                    record_report_period(browser_token, contract, selected, period.key)
                    record_report_preparer(browser_token, contract, selected, prepared)
                    record_shared_save(prefix, package, saved=saved)
                    save_status.shared_saved(saved.revision)
                except (ValueError, OSError) as exc:
                    record_shared_save(prefix, package, error=str(exc))
            from app.monthly_report_output_ui import retire_unverifiable_incident_package
            if retire_unverifiable_incident_package(prefix, _rich_text_scope(prefix), draft, package):
                package = None
            from app.monthly_report_output_ui import retire_unverifiable_capital_package
            if retire_unverifiable_capital_package(prefix, _rich_text_scope(prefix), draft, package):
                package = None
            if package is None:
                from app.monthly_report_output_ui import outdated_output_status
                outdated_output_status(prefix, _rich_text_scope(prefix), draft)
            if package:
                from app.monthly_report_output_ui import render_output_status, record_shared_save, package_identity, queue_retry, matches_retry
                needs_shared_save = render_output_status(package, draft, snapshot, prefix)
                retry_identity = package_identity(package)
                retry_scope = _rich_text_scope(prefix)
                retry_revision = st.session_state[prefix + "_revision"]
                retry_key = _signature((retry_identity, retry_scope, retry_revision))
                if needs_shared_save:
                    if conflict:
                        st.caption("Compare the newer shared version above and continue with your draft before retrying this save.")
                    st.button("Retry saving this version", key=prefix + "_retry_package_save_" + retry_key,
                              disabled=conflict or not prepared.strip(), on_click=queue_retry,
                              args=(prefix, "save", retry_identity, retry_scope, retry_revision))
                    if matches_retry(output_retries["save"], package, retry_scope, retry_revision) and not conflict and prepared.strip():
                        try:
                            open_issues, pending_proposals, before = inherited_metadata_for_save()
                            from app.monthly_report_capital_replacement import verify_originals as verify_capital_sources
                            verify_capital_sources(draft)
                            saved = library.save_snapshot(draft, expected_revision=current_revision, assets=tuple(assets.items()), entered_editor=prepared,
                                open_issues=open_issues,
                                pending_proposals=pending_proposals)
                            st.session_state[prefix + "_revision"] = saved.revision
                            retain_work_after_shared_save(saved)
                            _retain_approved_pictures(saved.draft, assets, before)
                            record_shared_save(prefix, package, saved=saved)
                        except (ValueError, OSError) as exc:
                            record_shared_save(prefix, package, error=str(exc))
                        st.rerun()
                if package.pdf is None and package.pdf_error:
                    st.button("Retry PDF", key=prefix + "_retry_pdf_" + retry_key, on_click=queue_retry,
                              args=(prefix, "pdf", retry_identity, retry_scope, retry_revision))
                    if matches_retry(output_retries["pdf"], package, retry_scope, retry_revision):
                        from app.monthly_report_docx import retry_report_pdf
                        try:
                            with st.spinner("Retrying PDF conversion…"):
                                package = retry_report_pdf(draft, package)
                            from app.monthly_report_output_ui import replace_current_session_pdf_package
                            replace_current_session_pdf_package(prefix, _rich_text_scope(prefix), package)
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
                from app.monthly_report_storage import readable_bytes
                sizes = "Actual Word (DOCX): " + readable_bytes(len(package.docx))
                if package.pdf:
                    sizes += " · Actual PDF: " + readable_bytes(len(package.pdf))
                st.caption(sizes)
                st.download_button("Download DOCX", package.docx, file_name=package.docx_name,
                                   key=prefix + "_docx", on_click="ignore")
                if package.pdf:
                    st.download_button("Download PDF", package.pdf, file_name=package.pdf_name,
                                       mime="application/pdf", key=prefix + "_pdf", on_click="ignore")
                    from app.monthly_report_output_ui import render_current_session_pdf_preview
                    from app.monthly_report_source_scope import invalid_incident_excerpt
                    render_current_session_pdf_preview(package, draft, prefix,
                        session_scope=_rich_text_scope(prefix),
                        verify_current=lambda: not invalid_incident_excerpt(draft, candidates=False))
                if package.pdf_error:
                    st.warning(package.pdf_error)
            # Keep creation and download controls ahead of the asynchronously
            # populated preview. A late gallery must not move a control between
            # pointer down and pointer up. All editors and recovery saves have
            # already reached this authoritative draft before previewing it.
            from app.monthly_report_review_preview_ui import render_review_preview
            render_review_preview(draft, assets, prefix, auto_activate=not paged)
            _finish_review_section(prefix)

    from app.monthly_report_followup_navigation import NOTICE as FOLLOWUP_NOTICE
    pending_followup = st.session_state.pop(prefix + "_followup_navigation_pending", None)
    open_followup = st.session_state.pop(prefix + "_followup_navigation_open", None)
    if pending_followup is not None or open_followup is not None:
        st.session_state[prefix + "_followup_navigation_notice"] = FOLLOWUP_NOTICE
    followup_notice = st.session_state.pop(prefix + "_followup_navigation_notice", None)
    if followup_notice:
        st.warning(followup_notice)
    from app.monthly_report_page_navigation import finish_navigation
    finish_navigation(st.session_state, prefix, draft,
        st.session_state.get(prefix + "_evidence", ()), _rich_text_scope(prefix))
    if st.session_state.pop(prefix + "_page_navigation_open", None) is not None:
        from app.monthly_report_page_navigation import NOTICE
        st.session_state[prefix + "_page_navigation_notice"] = NOTICE
    notice = st.session_state.pop(prefix + "_page_navigation_notice", None)
    if notice:
        st.warning(notice)
    from app.monthly_report_manager_page_navigation import finish_navigation as finish_manager_page, NOTICE as MANAGER_NOTICE
    finish_manager_page(st.session_state, prefix, draft,
        st.session_state.get(prefix + "_evidence", ()), _rich_text_scope(prefix))
    if st.session_state.pop(prefix + "_manager_page_navigation_open", None) is not None:
        st.session_state[prefix + "_manager_page_navigation_notice"] = MANAGER_NOTICE
    manager_notice = st.session_state.pop(prefix + "_manager_page_navigation_notice", None)
    if manager_notice:
        st.warning(manager_notice)
    from app.monthly_report_ai_correction_ui import finish_navigation as finish_ai_correction, NOTICE as AI_NOTICE
    finish_ai_correction(prefix,draft,_rich_text_scope(prefix))
    if st.session_state.pop(prefix + "_ai_correction_open",None) is not None:
        st.session_state[prefix + "_ai_correction_notice"] = AI_NOTICE
    ai_notice = st.session_state.pop(prefix + "_ai_correction_notice",None)
    if ai_notice:
        st.warning(ai_notice)
    from app.monthly_report_financial_correction_ui import finish_navigation as finish_financial_correction, NOTICE as FINANCIAL_NOTICE
    finish_financial_correction(prefix,draft,_rich_text_scope(prefix))
    if st.session_state.pop(prefix + "_financial_correction_open",None) is not None:
        st.session_state[prefix + "_financial_correction_notice"] = FINANCIAL_NOTICE
    financial_notice = st.session_state.pop(prefix + "_financial_correction_notice",None)
    if financial_notice:
        st.warning(financial_notice)
    from app.monthly_report_source_detail_navigation import finish_navigation as finish_source_detail, NOTICE as SOURCE_DETAIL_NOTICE
    finish_source_detail(prefix,draft,_rich_text_scope(prefix))
    if st.session_state.pop(prefix+'_source_detail_navigation_open',None) is not None:
        st.session_state[prefix+'_source_detail_navigation_notice']=SOURCE_DETAIL_NOTICE
    source_detail_notice=st.session_state.pop(prefix+'_source_detail_navigation_notice',None)
    if source_detail_notice:st.warning(source_detail_notice)
    from app.monthly_report_correction_ui import finish_photo_caption
    finish_photo_caption(prefix)
    final_draft = st.session_state[draft_key]
    # Reuse only within this completed run and only for the exact draft Review
    # checked. A successful save or generation may have replaced that draft.
    if not paged:
        step_spine.markdown(_monthly_step_markup(
            final_draft, prefix, checks=checks if final_draft is checked_draft else None),
            unsafe_allow_html=True)
    _refresh_period_editors_after_commit(prefix)
