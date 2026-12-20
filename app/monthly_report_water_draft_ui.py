"""Reviewable Water update drafting in the guided Water section.

Owner decision (Evan, 2026-12-11): the tool drafts the monthly Water update
from the water PDF for human review. The draft is deterministic wording from
the retained source pages (no paid reader). It changes nothing until the
operator reviews it and chooses a use action; afterwards it is ordinary
editable monthly wording.
"""
from __future__ import annotations

from dataclasses import replace
import streamlit as st

from app.monthly_report_model import ResolvedBlock
from app.monthly_report_water_update import (
    WATER_UPDATE_KEY, apply_water_draft, draft_review_for, matching_water_citation_repairs,
    propose_water_update, retire_matching_water_citation,
    review_binding, review_is_current, review_scope, revoke_water_review, untouched_auto_fill,
    withdrawn_water_refs,
)


def _record_approval_event(widget_key, event_key, binding):
    # Only a real widget change can mint or revoke approval. Merely reading a
    # previously checked widget (including one restored after evidence changes)
    # does not count as an explicit review.
    st.session_state[event_key] = (binding, st.session_state.get(widget_key) is True)


def _retire_citation_only(draft, blocks, prefix, incarnation):
    working = replace(draft, blocks=tuple(blocks.values()))
    repairs = matching_water_citation_repairs(working)
    if not repairs:
        return None
    with st.expander("Review withdrawn Water citations", expanded=True):
        st.caption("The current wording matches the water report. Keep each citation unless you recognize it "
                   "as belonging only to earlier wording. A citation owned by this Water wording is "
                   "replaced with matching current source citations; other confirmed citations are removed. "
                   "The wording and vendor pages do not change.")
        for reference, binding in repairs:
            source, number, _ = reference.split(":")
            st.caption(f"Withdrawn source {source}, page {number}")
            action = "replacement" if reference in blocks[WATER_UPDATE_KEY].water_prose_references else "removal"
            if st.button(f"Confirm {action} of source {source[:8]}, page {number} citation",
                         key=f"{prefix}_water_retire_{incarnation}_{binding}"):
                revised = retire_matching_water_citation(working, reference, binding)
                for block in revised.blocks:
                    if block.key == WATER_UPDATE_KEY:
                        blocks[WATER_UPDATE_KEY] = block
                        break
                st.success("Removed the confirmed citation. Wording and vendor pages are unchanged.")
                return revised, blocks
    return None


def render_water_draft(draft, blocks, prefix, field):
    """Edit report-owned proposal metadata; only Use changes the printable block."""
    from app.monthly_report_guided import _forget_block_widgets, _rich_text_scope

    current = blocks.get(WATER_UPDATE_KEY)
    if current is None:
        # Eligible evidence alone offers the draft; a report whose update
        # block has not materialized yet still gets the review editor. The
        # synthesized empty block prints nothing until an explicit Use.
        current = ResolvedBlock(WATER_UPDATE_KEY, "This month")
        blocks[WATER_UPDATE_KEY] = current
    working = replace(draft, blocks=tuple(blocks.values()))
    scope = review_scope(working, "guided-monthly")
    proposal = propose_water_update(working)
    if proposal is None:
        corrected = _retire_citation_only(draft, blocks, prefix, _rich_text_scope(prefix))
        if corrected is not None:
            return corrected
    candidate = working.water_draft_review
    if candidate is None:
        candidate = draft_review_for(proposal, current, scope) if proposal else None
    # A scope change (strategy/project/month/sites) keeps the candidate
    # wording but invalidates its approval below; only the explicit
    # refresh replaces the kept text with a current-evidence draft.
    if candidate is None:
        return replace(draft, water_draft_review=None), blocks
    if candidate.dismissed and proposal is None:
        return draft, blocks

    valid = review_is_current(candidate, proposal, current, scope)
    if not valid and candidate.approved:
        candidate = revoke_water_review(candidate)
    if candidate.dismissed and proposal and candidate.evidence != proposal.signature:
        candidate = draft_review_for(proposal, current, scope)
        valid = True

    refreshed = False
    with st.expander("Review drafted Water update", expanded=not candidate.dismissed):
        if untouched_auto_fill(current):
            st.caption("The current update was filled automatically by an earlier version. It stays editable.")
        if candidate.dismissed or not valid:
            if not candidate.dismissed:
                st.warning("The report or its Water sources changed. Your draft is kept, but you must review current evidence before using it.")
            if st.button("Show draft from current sources", key=prefix + "_water_draft_refresh",
                         disabled=proposal is None):
                candidate = replace(draft_review_for(proposal, current, scope), epoch=candidate.epoch + 1)
                valid = True
                refreshed = True
        if candidate.dismissed:
            return replace(draft, water_draft_review=candidate), blocks

        # The key changes when the editor or source proposal changes, not on
        # each keystroke. A reopened session starts from the durable text.
        text_key = prefix + "_water_draft_edit_" + _rich_text_scope(prefix) + candidate.evidence + candidate.baseline
        widget_key = field(text_key, candidate.text)
        if refreshed:
            # The explicit refresh discards the previous staged wording even
            # when identical evidence gives the editor the same widget key.
            st.session_state[widget_key] = candidate.text
        checked_text = st.text_area("Review and edit draft", value=candidate.text, max_chars=16000,
                                    key=widget_key, height=150)
        if checked_text != candidate.text:
            candidate = replace(revoke_water_review(candidate), text=checked_text)
        binding = review_binding(candidate)
        key = prefix + "_water_draft_review_" + _rich_text_scope(prefix) + binding
        event_key = prefix + "_water_draft_approval_event"
        event = st.session_state.pop(event_key, None)
        if valid and event == (binding, True):
            candidate = replace(candidate, approved=binding)
        elif valid and event == (binding, False):
            candidate = revoke_water_review(candidate)
        st.checkbox("I checked this draft against the water report",
                    value=valid and candidate.approved == binding,
                    key=key, disabled=not valid,
                    on_change=_record_approval_event, args=(key, event_key, binding))
        ai_owned = bool(current.ai_written or current.ai_paragraphs)
        if ai_owned:
            st.caption("This update contains source-linked draft paragraphs. Use their existing evidence review to edit them.")
        can_use = valid and candidate.approved == binding and bool(checked_text.strip()) and not ai_owned
        st.caption("Nothing is added to the report until you use this wording.")
        selected = None
        retire = []
        alternatives = withdrawn_water_refs(working, current) if valid else ()
        if alternatives:
            st.caption("Old citations stay unless you confirm they belong only to the wording being replaced. Vendor pages are never removed here.")
            for index, ref in enumerate(alternatives, 1):
                source, number, _ = ref.split(":")
                if st.checkbox(f"Remove old prose citation {index}: withdrawn source {source[:8]}, page {number}",
                               key=f"{key}_retire_{ref}", disabled=not can_use):
                    retire.append(ref)
        c1, c2 = st.columns(2)
        with c1:
            if st.button("Use / replace update", key=prefix + "_water_draft_replace", disabled=not can_use):
                selected = "replace"
        with c2:
            if st.button("Add to update", key=prefix + "_water_draft_add", disabled=not can_use):
                selected = "add"
        if st.button("Dismiss draft", key=prefix + "_water_draft_discard"):
            candidate = replace(revoke_water_review(candidate), dismissed=True)
        elif selected and can_use:
            try:
                revised = apply_water_draft(working, checked_text, proposal.references, mode=selected,
                                           retire_unowned=tuple(retire) if selected == "replace" else ())
            except ValueError as error:
                st.warning(str(error))
                return replace(draft, water_draft_review=candidate), blocks
            blocks[WATER_UPDATE_KEY] = next(b for b in revised.blocks if b.key == WATER_UPDATE_KEY)
            draft = replace(revised, sections=tuple(
                replace(section, included=True)
                if any(spec.key == WATER_UPDATE_KEY for spec in section.blocks)
                else section for section in revised.sections))
            _forget_block_widgets(prefix, {WATER_UPDATE_KEY})
            candidate = replace(revoke_water_review(candidate),
                                baseline=blocks[WATER_UPDATE_KEY].fingerprint, dismissed=True)
            st.success("Reviewed Water update applied. The vendor pages are unchanged.")
    return replace(draft, water_draft_review=candidate), blocks
