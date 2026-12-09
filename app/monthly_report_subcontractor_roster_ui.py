"""Optional, explicit per-report subcontractor roster actions next to Section 6.

The ordinary native contact editor remains the authoritative report editor;
the report's table is the standing record (Tier 3). No stand-alone form or
passive rerun can promote its contents. A saved roster is published for
exactly this report's sites and copied only by an explicit report-scoped
action. Rosters saved contract-wide before the per-report rule stay usable,
labeled as legacy, until the selected site set publishes its own roster.
"""
from __future__ import annotations


import streamlit as st

from app.monthly_report_subcontractor_roster import (
    apply_roster, eligible_rosters, load_rosters, save_roster,
)


def _preview_rows(table):
    """Show every positional source cell, including repeated or blank headings.

    Labels are display-only. Saved roster columns and report output retain
    their original literal headings and exact cell positions.
    """
    reserved = {name for name in table.columns if name.strip()}
    labels, used = [], set()
    for index, heading in enumerate(table.columns, start=1):
        base = heading if heading.strip() else f"Column {index}"
        label, suffix = base, 2
        while label in used or (label != heading and label in reserved):
            label = f"{base} ({suffix})"
            suffix += 1
        labels.append(label)
        used.add(label)
    return [dict(zip(labels, row)) for row in table.rows[:200]]


def render_subcontractor_roster(draft, spec, block, prefix, field):
    if not draft.prepared_by.strip():
        return block
    key = prefix + "_contract_subcontractor_roster"
    try:
        state = load_rosters(draft.profile.contract)
    except (ValueError, OSError) as exc:
        st.warning("Shared subcontractor contacts are unavailable. This report's existing contacts are unchanged: " + str(exc))
        return block

    baseline_key = key + "_expected_revision"
    baseline = st.session_state.setdefault(baseline_key, state.revision)
    fresh = baseline == state.revision
    eligible = eligible_rosters(state, draft.profile)
    with st.expander("Subcontractors for these sites (optional)", expanded=False):
        st.caption(
            f"{len(eligible)} reusable subcontractor roster"
            f"{'' if len(eligible) == 1 else 's'} for these sites"
            f" · saved revision {state.revision}."
            if eligible else
            "No saved subcontractor roster covers these sites. Report-only contacts remain editable above."
        )
        st.caption("Your report-only edits do not change saved rosters. Saving requires an explicit approval.")
        st.caption("Saved status dates and contact roles are copied as recorded, not reconfirmed for this report month. Blank dates remain unverified.")
        if not fresh:
            st.warning("A shared subcontractor version changed after this form opened. Reload it before saving or using a roster; your report edits remain intact.")
            if st.button("Reload shared subcontractors", key=key + "_reload"):
                st.session_state[baseline_key] = state.revision
                st.rerun()
            return block

        if eligible:
            choices = {entry.id: entry for entry in eligible}
            chosen_key = key + "_selected_roster"
            if st.session_state.get(chosen_key) not in choices:
                st.session_state[chosen_key] = eligible[0].id

            def label(entry_id):
                entry = choices[entry_id]
                scope = ("Entire contract (saved before the per-report rule)"
                         if not entry.sites else
                         "Sites: " + ", ".join(entry.sites))
                count = sum(len(table.rows) for table in entry.tables)
                return f"{scope} · {count} source rows · saved {entry.saved_at}"

            chosen = st.selectbox("Saved subcontractor roster", tuple(choices),
                                  format_func=label, key=chosen_key)
            entry = choices[chosen]
            if not entry.sites:
                st.caption("This roster was saved for the entire contract before the per-report rule. It stays usable until these sites publish their own roster; saving this report's rows binds a roster to these sites.")
            if st.checkbox("Review saved roster rows", key=key + "_show_" + chosen):
                for table in entry.tables:
                    st.dataframe(_preview_rows(table), hide_index=True)
                    if len(table.rows) > 200:
                        st.caption("Showing the first 200 saved rows; no rows were discarded.")
            existing = bool(block.rows or any(table.rows for table in block.extra_tables))
            replace_key = key + "_replace_" + chosen + "_" + block.fingerprint
            allow_replace = (st.checkbox(
                "Replace this report's existing vendor tables (notes and attached pages are kept)",
                key=replace_key) if existing else True)
            if st.button("Use saved subcontractors in this report",
                         key=key + "_apply_" + chosen + "_" + block.fingerprint,
                         disabled=not allow_replace):
                try:
                    revised = apply_roster(
                        state, entry, draft.profile, block, spec,
                        replace_existing=bool(allow_replace))
                except (ValueError, OSError) as exc:
                    st.warning(str(exc))
                else:
                    st.success("Saved subcontractor rows are now in this report only. Shared contacts were not changed.")
                    st.session_state[prefix + "_period_editor_refresh"] = True
                    return revised

        if not (block.rows or any(table.rows for table in block.extra_tables)):
            st.caption("Add editable vendor contact rows above before saving a reusable roster for these sites.")
            return block

        st.markdown("**Save these report rows for future reuse**")
        selected_sites = tuple(facility.key for facility in draft.profile.facilities)
        st.caption("The roster is saved for exactly the sites in this report. Uploaded pages and report-specific notes stay here.")
        confirmation = st.checkbox(
            "I reviewed these vendor contacts and confirm saving them for these sites",
            key=key + "_confirm_" + block.fingerprint + "_" + str(selected_sites) + "_" + str(baseline),
        )
        if st.button("Save shared subcontractors",
                     key=key + "_save_" + block.fingerprint + "_" + str(selected_sites) + "_" + str(baseline),
                     disabled=not confirmation):
            try:
                saved = save_roster(
                    draft.profile, block, spec,
                    site_keys=selected_sites, expected_revision=baseline,
                    actor=draft.prepared_by, confirmed=bool(confirmation),
                )
            except (ValueError, OSError) as exc:
                st.warning("Shared roster was not changed: " + str(exc))
            else:
                st.session_state[baseline_key] = saved.revision
                if saved.revision == baseline:
                    st.info("This reviewed roster already matches the saved version for these sites; no new version was created.")
                else:
                    st.success("Saved a reviewed subcontractor roster for these sites. This report's contents are unchanged.")
                st.session_state[prefix + "_period_editor_refresh"] = True
    return block
