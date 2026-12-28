"""Explicit review of a bounded technical passage, never the held raw page."""
from dataclasses import replace
from hashlib import sha256
import json

import streamlit as st

from app.monthly_report_content_policy import source_has_payment_instructions
from app.monthly_report_model import ResolvedBlock
from app.monthly_report_vendor_excerpt import is_reference_incident, reviewed_excerpt_candidates


def _signature(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def render_vendor_excerpt_review(profile, period, prefix, contents, blocks, *, selected_id=None,
                                 destinations=("activity_summary",)):
    from app.monthly_report_guided import _pending_rich_text_edit, _rich_text_scope
    from app.monthly_report_inspection_review import DESTINATIONS
    from app.monthly_report_source_scope import clear_dormant_incident_references, contribution_receipt

    for content in contents:
        source = content.source
        if selected_id is not None and source.id != selected_id:
            continue
        incident = is_reference_incident(source)
        if not incident and (source.suffix != ".pdf" or source.classification != "Vendor service"
                or not any(source_has_payment_instructions(text) for text in source.page_texts)):
            continue
        # Payment-bearing vendor work belongs to Activity. A dated equipment
        # finding may instead belong with the equipment issues, never in both.
        names = tuple(name for name in destinations if incident or name == "activity_summary")
        if not names:
            continue
        scope = tuple((site.key, site.title, site.aliases) for site in profile.facilities)
        context = _signature((profile.contract, profile.key, scope, period.key,
                              source.id, source.fingerprint, _rich_text_scope(prefix)))
        state_key = prefix + "_vendor_excerpt_" + context
        cache_key = prefix + "_vendor_excerpt_cache_" + source.id
        cached = st.session_state.get(cache_key)
        if cached is not None and cached[0] != context:
            st.session_state.pop(cache_key, None)
            cached = None
        if incident:
            st.caption("Keep the incident packet as a reference. Review only the independently dated technical wording; no original page is added. "
                       "The accepted wording is tied to the original. To re-review a changed passage, remove it from its section, then review and add the verified wording again.")
        else:
            st.caption("A vendor page has payment details and remains out of the report. "
                       "You can review separately bounded technical wording from it.")
        if st.button("Find technical passages", key=state_key + "_find"):
            try:
                st.session_state[cache_key] = (context, reviewed_excerpt_candidates(source, profile, period))
            except (OSError, ValueError, RuntimeError):
                st.session_state[cache_key] = (context, ())
                st.warning("The original could not be verified. Reopen the source before reviewing its passages.")
        cached = st.session_state.get(cache_key)
        candidates = cached[1] if cached else None
        if candidates is None:
            continue
        if not candidates:
            st.caption("No separately bounded passage is ready. Check the original, its site and service month; "
                       "scans and uncertain layouts need manual review.")
            continue
        choice = 0
        if len(candidates) > 1:
            choice = st.selectbox("Technical passage", range(len(candidates)),
                format_func=lambda index: f"Page {candidates[index].page} · {candidates[index].text[:90]}",
                key=state_key + "_choice")
        excerpt = candidates[choice]
        used_in = next((name for name in DESTINATIONS
                        if name in blocks and excerpt.text in blocks[name].text), "")
        if used_in:
            st.caption(f"This wording is already in {DESTINATIONS[used_in]}.")
            continue
        sections = {name: blocks.get(name, ResolvedBlock(name, "This month")) for name in names}
        open_blocks = {name: block for name, block in sections.items()
                       if not (block.ai_written or block.ai_paragraphs)}
        if not open_blocks:
            st.caption(f"Review the source-linked paragraphs in {' and '.join(DESTINATIONS[name] for name in sections)} "
                       "before adding this passage.")
            continue
        st.caption(f"{source.filename} · page {excerpt.page}")
        st.text(excerpt.text)
        stamp = _signature((context, excerpt.span_digest, excerpt.text,
                            *(block.fingerprint for block in open_blocks.values())))
        confirmed = st.checkbox("I checked the original: this passage is client-appropriate, and its site, date, status and units are correct",
                                key=state_key + "_checked_" + stamp)

        def accept(destination, current, source=source, excerpt=excerpt, scope=scope, state_key=state_key,
                   incident=incident):
            try:
                if excerpt not in reviewed_excerpt_candidates(source, profile, period):
                    raise ValueError("The source passage changed.")
                previous = _pending_rich_text_edit(prefix, current) or current
                reference_base = (clear_dormant_incident_references(previous) if incident else previous.references)
                st.session_state[prefix + "_pending_accepted_vendor_excerpt"] = {
                    "contract": profile.contract, "profile": profile.key, "month": period.key,
                    "expected": previous.fingerprint, "scope": _rich_text_scope(prefix),
                    "site_scope": scope, "source_id": source.id, "reference": excerpt.reference,
                    "text": excerpt.text, "destination": destination,
                    "incident_review": incident,
                    "scope_receipt": contribution_receipt(excerpt.reference, profile, period,
                        destination, text=excerpt.text, source=source, prior_block=replace(previous, references=reference_base),
                        purpose="incident-excerpt-v1" if incident else ""),
                }
            except (OSError, ValueError, RuntimeError):
                st.session_state[state_key + "_error"] = True

        for name, block in open_blocks.items():
            place = "" if name == "activity_summary" else name + "_"
            st.button("Add reviewed passage to " + DESTINATIONS[name], key=state_key + "_add_" + place + stamp,
                      disabled=not confirmed, on_click=accept, args=(name, block))
        if st.session_state.pop(state_key + "_error", False):
            st.warning("The original or its passage could not be verified. Reopen the source and review it again.")
