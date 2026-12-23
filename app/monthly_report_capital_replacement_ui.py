"""Review exact asset replacement evidence alongside the Capital editor."""
from dataclasses import replace
from hashlib import sha256

import streamlit as st

from app.monthly_report_capital_replacement import apply, carried_unverified, propose


def render_replacement_review(draft, blocks, prefix):
    draft = replace(draft, blocks=tuple(blocks.values()))
    if carried_unverified(draft):
        st.warning("Some replacement timings have not been checked against reviewed replacement evidence for this report.")
    cache_key = prefix + "_capital_replacement_candidates"
    with st.expander("Review replacement evidence"):
        st.caption("Use a reviewed, site-scoped CSV or Excel source containing the site, item, asset, expected end-of-life year and effective date. Check each match before applying it.")
        include_resolved = st.checkbox("Change a previously resolved conflict", key=cache_key + "_include_resolved")
        if st.button("Find matching replacement evidence", key=cache_key + "_find"):
            candidates, notices = propose(draft, include_conflicts=True, include_resolved=include_resolved)
            st.session_state[cache_key] = (draft.fingerprint, candidates, notices)
        cached = st.session_state.get(cache_key)
        if not cached:
            return draft, blocks
        fingerprint, candidates, notices = cached
        if fingerprint != draft.fingerprint:
            st.info("The report changed. Find matching evidence again to review the current rows.")
            return draft, blocks
        for notice in notices:
            st.warning(notice)
        if not candidates:
            st.info("No new exact matches were found. Check the source, site and asset details or review the schedule manually.")
            return draft, blocks
        if len(candidates) > 200:
            st.warning("There are too many matches for one review. Upload a smaller, site-specific source to continue.")
            return draft, blocks
        sites = {site.key: site.title for site in draft.profile.facilities}
        def label(index):
            candidate = candidates[index]
            return f"{sites[candidate.site]} · {candidate.asset} · item {candidate.item} · {candidate.year} · {candidate.source_name} · {candidate.location}"
        choice = st.selectbox("Match to review", range(len(candidates)), format_func=label,
                              key=cache_key + "_choice_" + fingerprint[:12])
        candidate = candidates[choice]
        prior = ", ".join(dict.fromkeys(target.old_value or "blank" for target in candidate.targets))
        st.caption(f"Current value: {prior}. Proposed end-of-life year: {candidate.year}. Evidence effective: {candidate.effective}. Matching tables: {len(candidate.targets)}.")
        token = sha256(repr(candidate).encode()).hexdigest()[:20]
        conflict_confirmed = False
        if candidate.alternatives:
            st.warning("The sources disagree or include incomplete evidence for this asset. Compare them before choosing one.")
            for alternative in candidate.alternatives:
                st.text(f"{alternative.source_name} · {alternative.location}: "
                        f"{alternative.year or 'unverified'} · {alternative.effective or 'date unknown'}")
            conflict_confirmed = st.checkbox("I compared these records and chose the applicable source.",
                                               key=cache_key + "_conflict_" + token)
        confirmed = st.checkbox("I checked the source, site, asset and replacement year.",
                                key=cache_key + "_confirm_" + token)
        if st.button("Apply reviewed replacement year", disabled=not confirmed or bool(candidate.alternatives) and not conflict_confirmed,
                     key=cache_key + "_apply_" + token):
            try:
                changed = apply(draft, candidate, confirmed=confirmed, conflict_confirmed=conflict_confirmed)
            except (OSError, ValueError) as exc:
                st.warning(str(exc))
            else:
                from app.monthly_report_guided import _forget_block_widgets
                keys = {target.block for target in candidate.targets}
                _forget_block_widgets(prefix, keys)
                st.session_state[prefix + "_period_editor_refresh"] = True
                st.session_state.pop(cache_key, None)
                draft = changed
                blocks = {block.key: block for block in changed.blocks}
                st.success("The reviewed year was applied to the matching report tables.")
    return draft, blocks
