"""Reviewable Water update drafting in the guided Water section.

Owner decision (Evan, 2026-12-11): the tool drafts the monthly Water update
from the water PDF for human review. The draft is deterministic wording from
the retained source pages (no paid reader). It changes nothing until the
operator reviews it and chooses a use action; afterwards it is ordinary
editable monthly wording.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

import streamlit as st

from app.monthly_report_water_update import (
    WATER_UPDATE_KEY, apply_water_draft, propose_water_update, untouched_auto_fill,
)


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8")).hexdigest()


def render_water_draft(draft, blocks, prefix, field):
    """Draft offer + review for the Water update; ordinary editor follows."""
    from app.monthly_report_guided import _forget_block_widgets, _rich_text_scope

    current = blocks.get(WATER_UPDATE_KEY)
    if current is None:
        return draft, blocks
    working = replace(draft, blocks=tuple(blocks.values()))
    state_key = prefix + "_water_draft_candidate"
    with st.expander("Draft Water update from PDF (optional)",
                     expanded=bool(st.session_state.get(state_key))):
        st.caption(
            "Draft this month's Water update from the water-treatment report "
            "on file. The draft is taken from the report's own wording; "
            "review and edit it before using it. Nothing changes until you "
            "choose a use action.")
        if untouched_auto_fill(current):
            st.caption(
                "The current update was filled automatically from the water "
                "report by an earlier version. It stays editable; editing "
                "or clearing it makes it yours.")
        proposal_now = propose_water_update(working)
        if st.button("Draft update from PDF", key=prefix + "_water_draft_start",
                     disabled=proposal_now is None):
            st.session_state[state_key] = {
                "text": proposal_now.text,
                "references": proposal_now.references,
                "signature": proposal_now.signature,
                "scope": (draft.profile.contract, draft.profile.key,
                          draft.period.key, _rich_text_scope(prefix)),
                "baseline": current.fingerprint,
            }
            st.rerun()
        if proposal_now is None and not st.session_state.get(state_key):
            st.caption(
                "No draftable water-treatment wording for this month and "
                "site selection yet. Add the vendor report above, or write "
                "the update directly.")
        proposal = st.session_state.get(state_key)
        if proposal:
            scope = (draft.profile.contract, draft.profile.key, draft.period.key,
                     _rich_text_scope(prefix))
            fresh = propose_water_update(working)
            valid = (proposal["scope"] == scope
                     and proposal["baseline"] == current.fingerprint
                     and fresh is not None
                     and fresh.signature == proposal["signature"])
            st.markdown("**Review the drafted Water update**")
            st.caption(
                "Drafted from the water report on file. Check every line "
                "against the report pages below; no wording changes until "
                "you choose a use action.")
            text_key = prefix + "_water_draft_edit_" + _digest(
                str(proposal["scope"]) + proposal["signature"] + proposal["text"])
            checked_text = st.text_area(
                "Review and edit draft", value=proposal["text"],
                key=field(text_key, proposal["text"]), height=150)
            if not valid:
                st.warning(
                    "The report or its water sources changed after drafting. "
                    "Your current update is intact; draft again from the "
                    "current report.")
            approval = st.checkbox(
                "I checked this draft against the water report",
                key=prefix + "_water_draft_review_" + _digest(
                    checked_text + proposal["signature"]))
            ai_owned = bool(current.ai_written or current.ai_paragraphs)
            if ai_owned:
                st.caption(
                    "This update contains source-linked draft paragraphs. "
                    "Use their existing evidence review to edit them.")
            can_use = valid and approval and bool(checked_text.strip()) and not ai_owned
            selected = None
            c1, c2 = st.columns(2)
            with c1:
                if st.button("Use / replace update", key=prefix + "_water_draft_replace",
                             disabled=not can_use):
                    selected = "replace"
            with c2:
                if st.button("Add to update", key=prefix + "_water_draft_add",
                             disabled=not can_use):
                    selected = "add"
            if st.button("Discard draft", key=prefix + "_water_draft_discard"):
                st.session_state.pop(state_key, None)
                st.caption("Draft discarded. The Water update and source files are unchanged.")
            elif selected and can_use:
                try:
                    revised = apply_water_draft(
                        working, checked_text, tuple(proposal["references"]),
                        mode=selected)
                    blocks[WATER_UPDATE_KEY] = next(
                        b for b in revised.blocks if b.key == WATER_UPDATE_KEY)
                    draft = replace(revised, sections=tuple(
                        replace(section, included=True)
                        if any(spec.key == WATER_UPDATE_KEY for spec in section.blocks)
                        else section for section in revised.sections))
                    _forget_block_widgets(prefix, {WATER_UPDATE_KEY})
                    st.session_state.pop(state_key, None)
                    st.success(
                        "Reviewed Water update applied to this working report. "
                        "The vendor pages below are unchanged.")
                except ValueError as exc:
                    st.warning(str(exc))
    return draft, blocks
