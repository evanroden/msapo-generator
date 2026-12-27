"""Explicit inspection-source review in the existing source manager."""
from dataclasses import replace
from hashlib import sha256
from html import escape
import json

import streamlit as st

from app.monthly_report_inspection_measurements import offers_review
from app import monthly_report_inspection_review as review


# A selection rerun can display the new form before the server has finished
# registering it. A click in that interval can otherwise disappear, or reach
# a form whose other fields are still changing. Defer only a real user action
# on this review form, and only while its exact scope and values stay intact.
# The original server-side source, revision and review checks still run.
_SUBMIT_GUARD = r"""<script>
(() => {
    const key = '__enfraInspectionSubmitGuard';
    if (window[key]) return;
    // A picker can show the new reading while the previous form is still
    // visible in Streamlit's stale transition. Keep its layout and any field
    // already being edited, but do not let a new focus/gesture enter its inputs.
    const staleFields = document.createElement('style');
    staleFields.textContent = `
        [data-testid="stForm"]:has([data-enfra-inspection-token])
            [data-stale="true"] :is(input, textarea):not(:focus),
        [data-stale="true"] [data-testid="stForm"]:has([data-enfra-inspection-token])
            :is(input, textarea):not(:focus),
        [data-testid="stForm"]:has([data-enfra-inspection-token])[data-stale="true"]
            :is(input, textarea):not(:focus) { visibility: hidden; }
    `;
    document.head.append(staleFields);
    const stats = {queued:0, delivered:0, cancelled:0};
    window[key] = {stats};
    const actions = new Set(['Mark reading ready', 'Mark ready and review next', 'Leave reading out']);
    const edited = new WeakMap();
    let pending = null;
    const state = () => document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state');
    const fresh = node => Boolean(node?.isConnected && !node.closest('[data-stale="true"], [inert]'));
    const snapshot = form => JSON.stringify([...form.querySelectorAll('input,textarea,select')]
        .filter(node => node.type !== 'hidden')
        .map(node => [node.getAttribute('aria-label') || node.name || '', node.type || '',
                      node.value, Boolean(node.checked)]));
    function matchesRenderedFields(marker, form, token) {
        let defaults;
        try { defaults = JSON.parse(marker.getAttribute('data-enfra-inspection-defaults')); }
        catch (_) { return false; }
        if (!defaults || typeof defaults !== 'object' || Array.isArray(defaults)) return false;
        const keys = Object.keys(defaults);
        if (!keys.length) return false;
        const controls = [...form.querySelectorAll('input,textarea')];
        return keys.every(label => {
            const matching = controls.filter(node => node.getAttribute('aria-label') === label);
            const record = edited.get(form);
            const changed = record?.marker === marker && record.token === token && record.labels.has(label);
            return matching.length === 1 && typeof defaults[label] === 'string' &&
                (changed || matching[0].value === defaults[label]);
        });
    }
    function notice(message, dismiss) {
        let node = document.querySelector('[data-enfra-inspection-notice]');
        if (!message) { node?.remove(); return; }
        if (!node) {
            node = document.createElement('div');
            node.setAttribute('data-enfra-inspection-notice', '');
            node.setAttribute('role', 'status');
            node.setAttribute('aria-live', 'polite');
            node.style.cssText = 'position:fixed;right:1rem;bottom:1rem;z-index:2147483000;max-width:24rem;padding:.75rem 1rem;background:#fff;color:#173d38;border:1px solid #72938c;border-radius:.4rem;box-shadow:0 2px 12px #0002';
            document.body.appendChild(node);
        }
        node.replaceChildren(document.createTextNode(message));
        if (dismiss) {
            const close = document.createElement('button');
            close.type = 'button';
            close.textContent = 'Dismiss';
            close.style.cssText = 'margin-left:.75rem;color:inherit;background:transparent;border:0;text-decoration:underline;cursor:pointer';
            close.addEventListener('click', () => node.remove());
            node.appendChild(close);
        }
    }
    function cancel(job) {
        if (pending !== job) return;
        pending = null;
        edited.delete(job.form);
        stats.cancelled++;
        notice('The action was not saved while the reading was loading. Check it and choose the action again.', true);
    }
    function candidate(job) {
        const markers = [...document.querySelectorAll('[data-enfra-inspection-token]')]
            .filter(marker => marker.getAttribute('data-enfra-inspection-token') === job.token && fresh(marker));
        if (markers.length !== 1) return null;
        const form = markers[0].closest('[data-testid="stForm"]');
        if (!fresh(form) || snapshot(form) !== job.values ||
            !matchesRenderedFields(markers[0], form, job.token)) return null;
        const buttons = [...form.querySelectorAll('button')].filter(button =>
            fresh(button) && !button.disabled && button.textContent.trim() === job.action);
        return buttons.length === 1 ? buttons[0] : null;
    }
    function wait(job) {
        if (pending !== job) return;
        if (document.visibilityState === 'hidden' || performance.now() > job.deadline) { cancel(job); return; }
        if (state() !== 'notRunning') { setTimeout(() => wait(job), 40); return; }
        requestAnimationFrame(() => {
            if (pending !== job) return;
            if (state() !== 'notRunning') { setTimeout(() => wait(job), 40); return; }
            const button = candidate(job);
            if (!button) { cancel(job); return; }
            requestAnimationFrame(() => {
                if (pending !== job) return;
                if (state() !== 'notRunning') { setTimeout(() => wait(job), 40); return; }
                if (candidate(job) !== button) { cancel(job); return; }
                pending = null;
                edited.delete(job.form);
                stats.delivered++;
                notice('', false);
                // The user already chose this action; the scope, fields and target
                // are still identical. The normal form submit performs all checks.
                button.click();
            });
        });
    }
    document.addEventListener('click', event => {
        const button = event.target?.closest?.('button');
        const action = button?.textContent?.trim();
        const form = button?.closest?.('[data-testid="stForm"]');
        if (!form || !actions.has(action)) return;
        const marker = form.querySelector('[data-enfra-inspection-token]');
        const owner = form.closest('[data-testid="stExpander"]');
        const heading = owner?.querySelector('summary')?.textContent || '';
        if (!marker && !heading.includes('Inspection measurements')) return;
        if (state() === 'notRunning') { notice('', false); return; }
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!event.isTrusted) return;
        if (pending) cancel(pending);
        const token = marker?.getAttribute('data-enfra-inspection-token');
        if (!marker || !/^[0-9a-f]{64}$/.test(token || '') || button.disabled ||
            !matchesRenderedFields(marker, form, token)) {
            notice('The reading is still loading. Check it and choose the action again.', true);
            stats.cancelled++;
            return;
        }
        const job = {token, action, form, values:snapshot(form), deadline:performance.now() + 10000};
        pending = job;
        stats.queued++;
        notice('Finishing the selected reading…', false);
        setTimeout(() => wait(job), 0);
    }, true);
    document.addEventListener('input', event => {
        if (!event.isTrusted) return;
        const form = event.target?.closest?.('[data-testid="stForm"]');
        const marker = form?.querySelector('[data-enfra-inspection-token]');
        const token = marker?.getAttribute('data-enfra-inspection-token');
        const label = event.target?.getAttribute?.('aria-label');
        if (form && marker && token && label) {
            let record = edited.get(form);
            if (!record || record.marker !== marker || record.token !== token) {
                record = {marker, token, labels:new Set()};
                edited.set(form, record);
            }
            record.labels.add(label);
        }
    }, true);
    for (const type of ['pointerdown', 'keydown', 'input']) {
        document.addEventListener(type, event => {
            if (!pending || !event.isTrusted) return;
            // A new gesture or edit supersedes a waiting action. The original
            // pointer/key event happens before its click and never reaches here.
            cancel(pending);
        }, true);
    }
})();
</script>"""


def _ready_grid_height(count):
    """Give the native grid a stable viewport while its browser module loads.

    Streamlit owns the viewport and its keyboard/touch scrolling. Its height
    grows for up to ten entries; every row remains available in the grid.
    """
    return max(160, 80 + 34 * min(count, 10))


def _submit_guard_token(draft, bundle, selected_key, chosen_key):
    value = (draft.fingerprint, bundle['scope'], bundle['source_fingerprint'],
             review.revision(bundle), selected_key, chosen_key)
    return sha256(json.dumps(value, separators=(',', ':')).encode('utf-8')).hexdigest()


def _submit_guard_marker(token, defaults):
    return ('<span hidden data-enfra-inspection-token="' + token
            + '" data-enfra-inspection-defaults="' + escape(json.dumps(defaults), quote=True)
            + '"></span>')


# Focus the newly selected form after an explicit save-and-next action. Focusing
# its container, rather than a text field, avoids opening a mobile keyboard.
# Only run while focus has fallen back to the document; never take focus from a
# person who has already moved elsewhere during the rerun.
_FOCUS_NEXT_FORM = r"""<script>
(() => {
    const marker = document.currentScript;
    const owner = marker?.closest('[data-testid="stExpander"]');
    if (!owner) return;
    let attempts = 0;
    let cancelled = false;
    const cleanup = () => {
        document.removeEventListener('pointerdown', cancel, true);
        document.removeEventListener('keydown', cancel, true);
    };
    const cancel = () => { cancelled = true; cleanup(); };
    // A new interaction may begin before its target acquires focus, especially
    // on touch devices. Never move focus while that interaction is in flight.
    document.addEventListener('pointerdown', cancel, true);
    document.addEventListener('keydown', cancel, true);
    const apply = () => {
        if (cancelled || !marker.isConnected || !owner.isConnected || ++attempts > 120) {
            cleanup(); return;
        }
        if (document.activeElement && document.activeElement !== document.body) {
            cleanup(); return;
        }
        const fresh = node => node && !node.closest('[data-stale="true"], [inert]');
        const forms = [...owner.querySelectorAll('[data-testid="stForm"]')].filter(form => {
            const readings = form.querySelectorAll('input[aria-label="Reading"]');
            const receipts = form.querySelectorAll('[data-enfra-inspection-token]');
            const fields = form.querySelectorAll('input, textarea, select');
            // Streamlit can retain an unmarked form wrapper while making its
            // individual children stale. The new receipt follows the fields;
            // neither an outgoing reading nor an outgoing receipt identifies
            // the current form. Never hide or mutate either form here.
            return fresh(form) && readings.length === 1 && receipts.length === 1 &&
                fresh(readings[0]) && fresh(receipts[0]) && [...fields].every(fresh);
        });
        if (forms.length !== 1) { requestAnimationFrame(apply); return; }
        forms[0].setAttribute('tabindex', '-1');
        cleanup();
        forms[0].focus({preventScroll:true});
    };
    requestAnimationFrame(apply);
})();
</script>"""


def _candidates(draft, contents):
    current = {source.id: source.fingerprint for source in draft.sources}
    return tuple(content for content in contents if content.source.id in current
                 and current[content.source.id] == content.source.fingerprint and offers_review(content))


def _restart_review(draft, contents, bundle):
    fresh = review.begin(draft, contents)
    if bundle:
        # Existing included tables remain until the new review is published.
        fresh["published"] = bundle["published"]
        fresh["published_decisions"] = bundle["published_decisions"]
    draft = review.save(draft, contents, fresh,
                        expected_revision=review.revision(bundle) if bundle else "")
    return draft, fresh


def _next_unreviewed(entries, selected_key, decisions):
    """Find the next undecided reading, wrapping without revisiting this one."""
    identities = [entry[0] for entry in entries]
    if selected_key not in identities:
        return None
    start = identities.index(selected_key)
    for offset in range(1, len(identities)):
        candidate = identities[(start + offset) % len(identities)]
        if candidate != selected_key and candidate not in decisions:
            return candidate
    return None


def show_included_table(table):
    """Included readings are read-only in a section; their review owns every value."""
    st.caption("Edit these inspection readings in Manage source files, where their original rows remain visible.")
    st.dataframe([dict(zip(table.columns, row)) for row in table.rows], hide_index=True, width="stretch")


def _section_block(blocks, name):
    from app.monthly_report_model import ResolvedBlock
    return blocks.get(name) or ResolvedBlock(name, "This month")


def _open_sections(draft):
    """Sections this report prints that can hold readings; Activity by default."""
    from app.monthly_report_model import used_block_keys
    used = used_block_keys(draft)
    omitted = {block.key for block in draft.blocks if block.source == "Omit"}
    return [name for name in review.DESTINATIONS if name in used and name not in omitted] or ["activity_summary"]


def render(draft, blocks, prefix, contents, selected):
    """Keep original evidence and explicit decisions in the current report."""
    contents = _candidates(draft, contents)
    draft = replace(draft, blocks=tuple(blocks.values()))
    try:
        bundle = review.saved(draft)
        included_in = review.published_destination(bundle) if bundle else ""
    except (ValueError, TypeError) as exc:
        st.warning(str(exc))
        return draft, blocks
    if selected not in {content.source.id for content in contents}:
        # Still offer a safe way to remove an old table if its last eligible
        # original was removed. Other selected files do not acquire this UI.
        if contents or not bundle or not bundle["published"]:
            return draft, blocks
    names = {content.source.id: content.source.filename for content in contents}
    sites = {facility.key: facility.title for facility in draft.profile.facilities}
    key = prefix + "_inspection_review"
    with st.expander("Inspection measurements", expanded=bool(bundle), key=key + "_panel"):
        st.caption("Compare readings from the original files. Nothing is added until you review and include it.")
        if any(content.source.suffix == ".pdf" for content in contents):
            st.caption("Inspection-table pages remain in the original; review any separate page narrative there.")
        if included_in:
            st.caption(f"Included in {review.DESTINATIONS[included_in]}."
                       + (" To use another section, remove the included tables first."
                          if set(_open_sections(draft)) - {included_in} else ""))
            if st.button("Remove included inspection tables", key=key + "_remove_" + review.revision(bundle)[:16]):
                try:
                    block = _section_block(blocks, included_in)
                    draft = review.remove_published(draft, bundle, expected_revision=review.revision(bundle),
                                                    expected_block=block.fingerprint, confirmed=True)
                    blocks = {item.key: item for item in draft.blocks}
                    from app.monthly_report_guided import _forget_block_widgets
                    _forget_block_widgets(prefix, {included_in})
                    st.session_state[prefix + "_period_editor_refresh"] = True
                    return draft, blocks
                except (ValueError, OSError) as exc:
                    st.warning(str(exc))
        if not contents:
            st.warning("The inspection originals are no longer available in this report. Remove the included tables or add their current source files again.")
            return draft, blocks
        stale = False
        if bundle:
            current = sorted([[item.source.id, item.source.sha256, item.source.fingerprint] for item in contents])
            stale = bundle["scope"] != review.scope(draft) or bundle["sources"] != current
        if not bundle or stale:
            start_area = st.empty()
            with start_area.container():
                if stale:
                    st.warning("The report or source files changed. The earlier review and any included table are retained until you review the current files.")
                start = st.button("Review current inspection files", key=key + "_start")
            if start:
                try:
                    draft, bundle = _restart_review(draft, contents, bundle)
                    st.session_state[prefix + "_period_editor_refresh"] = True
                    # Retire the completed start UI before streaming reading
                    # controls. The post-commit rerun must not remove this
                    # button from above an already visible click target.
                    start_area.empty()
                except (ValueError, OSError) as exc:
                    st.warning(str(exc))
                    return draft, blocks
            else:
                return draft, blocks
        try:
            # Cache only display candidates for this browser session. Every
            # Save/Include action independently rechecks the original bytes,
            # scope and exact receipt through the review service.
            stamp = (bundle["scope"], tuple(tuple(row) for row in bundle["sources"]),
                     bundle["source_fingerprint"])
            cached = st.session_state.get(key + "_display_cache")
            if not isinstance(cached, tuple) or len(cached) != 2 or cached[0] != stamp:
                proposal = review.validate(draft, contents, bundle)
                st.session_state[key + "_display_cache"] = (stamp, proposal)
            else:
                proposal = cached[1]
        except (ValueError, OSError) as exc:
            st.warning(str(exc))
            if (isinstance(exc, ValueError) and str(exc) ==
                    "The report or inspection sources changed. The saved review remains unchanged; review current evidence."):
                if st.button("Review current inspection files", key=key + "_recheck"):
                    try:
                        draft, bundle = _restart_review(draft, contents, bundle)
                        st.session_state[prefix + "_period_editor_refresh"] = True
                    except (ValueError, OSError) as retry_exc:
                        st.warning(str(retry_exc))
            return draft, blocks
        if included_in:
            from app.monthly_report_model import ReportTable
            block = _section_block(blocks, included_in)
            altered = any(
                [table for table in block.extra_tables if table.reference == saved["reference"]] != [
                    ReportTable(tuple(saved["columns"]), tuple(tuple(row) for row in saved["rows"]), saved["reference"])]
                for saved in bundle["published"])
            if altered:
                stamp = review.revision(bundle) + "_" + block.fingerprint
                plan_key = key + "_edited_plan"
                st.warning("An included inspection table was edited. Review its changes before creating the report.")
                if st.button("Review inspection table changes", key=key + "_edit_review_" + stamp):
                    try:
                        changes = review.edited_table_changes(draft, contents, bundle,
                            expected_revision=review.revision(bundle), expected_block=block.fingerprint)
                        st.session_state[plan_key] = (stamp, changes)
                    except (ValueError, OSError) as exc:
                        st.session_state.pop(plan_key, None)
                        st.warning(str(exc))
                plan = st.session_state.get(plan_key)
                if isinstance(plan, tuple) and len(plan) == 2 and plan[0] == stamp:
                    st.dataframe(plan[1], hide_index=True, width="stretch")
                    # Submit the confirmation and action together. A separate
                    # checkbox rerun could still be in flight when the user
                    # clicked the enabled button, losing the review action.
                    with st.form(key + "_edit_review_form_" + stamp):
                        checked = st.checkbox("I checked these changes against the original inspection evidence",
                                              key=key + "_edit_confirm_" + stamp)
                        accept = st.form_submit_button("Keep reviewed inspection changes")
                    if accept and not checked:
                        st.warning("Check the confirmation after comparing these changes with the original inspection evidence.")
                    elif accept:
                        try:
                            draft = review.accept_edited_tables(draft, contents, bundle,
                                expected_revision=review.revision(bundle), expected_block=block.fingerprint,
                                confirmed=checked)
                            blocks = {item.key: item for item in draft.blocks}
                            from app.monthly_report_guided import _forget_block_widgets
                            _forget_block_widgets(prefix, {included_in})
                            st.session_state.pop(plan_key, None)
                            st.session_state[prefix + "_period_editor_refresh"] = True
                            return draft, blocks
                        except (ValueError, OSError) as exc:
                            st.warning(str(exc))
        for notice in proposal.notices:
            st.warning(notice)
        decisions = {item["group"]: item for item in bundle["decisions"]}
        ready = [group for group in proposal.groups
                 if not group.conflict and review.group_key(group) not in decisions][:50]
        if ready:
            show_parameter = any(group.options[0][0].parameter for group in ready)
            st.caption("These readings have no detected conflicts. Check them before accepting them together.")
            st.dataframe([{"Site": sites.get(group.identity[0], group.identity[0]), "Equipment": group.identity[1],
                           "Date": group.identity[2],
                           **({"Measurement": group.options[0][0].parameter} if show_parameter else {}),
                           "Reading": group.options[0][0].reading,
                           "Unit": group.options[0][0].unit, "Note": group.options[0][0].note,
                           "Sources": "; ".join(names.get(row.source_id, "Source") + " · " + row.location
                                                for row in group.options[0])}
                          for group in ready], hide_index=True, width="stretch",
                         height=_ready_grid_height(len(ready)))
            if st.button(f"Accept these {len(ready)} readings", key=key + "_accept_" + review.revision(bundle)[:16]):
                try:
                    updated = review.accept_matching(draft, contents, bundle,
                        groups=tuple(review.group_key(group) for group in ready), confirmed=True)
                    draft = review.save(draft, contents, updated, expected_revision=review.revision(bundle))
                    bundle = updated
                    decisions = {item["group"]: item for item in bundle["decisions"]}
                    st.session_state[prefix + "_period_editor_refresh"] = True
                except (ValueError, OSError) as exc:
                    st.warning(str(exc))
        separated = review.separated_groups(proposal, bundle)
        entries = []
        for group in proposal.groups:
            identity = review.group_key(group)
            if identity in separated:
                entries.extend((review.split_row_key_for(identity, row), row, None, group)
                               for row in separated[identity][1])
            else:
                entries.append((identity, group.options[0][0], group, None))
        entries.extend((review.unresolved_key(row), row, None, None) for row in proposal.needs_review)
        if entries:
            indexes = {identity: (row, group, original) for identity, row, group, original in entries}
            labels = {}
            for identity, (item, _, original) in indexes.items():
                labels[identity] = ((item.equipment or "Unidentified equipment") + " · "
                    + (item.date or "Date needs review") + " · "
                    + ((item.parameter + " · ") if item.parameter else "")
                    + ((names.get(item.source_id, "Source") + " · " + item.location + " · ") if original else "")
                    + ("Reviewed" if identity in decisions else "Needs review"))
            selection_key = key + "_selected"
            displayed_key = key + "_displayed_selection"
            next_selection = st.session_state.pop(key + "_next_selection", None)
            focus_next = next_selection in indexes and next_selection not in decisions
            if focus_next:
                # A successful form submission requested this navigation. Apply
                # it before instantiating the selectbox on the next rerun.
                st.session_state[selection_key] = next_selection
            identity = st.session_state.get(selection_key)
            displayed = st.session_state.get(displayed_key)
            if (identity in labels and displayed and displayed[0] == identity
                    and displayed[1] != labels[identity]):
                # The selectbox sends its formatted string to the browser. Refresh
                # that value while keeping the same widget key and reading identity.
                st.session_state[selection_key] = identity
            selected_key = st.selectbox("Reading to review", tuple(indexes), key=selection_key,
                                         format_func=lambda identity: labels[identity])
            st.session_state[displayed_key] = (selected_key, labels[selected_key])
            row, group, original = indexes[selected_key]
            if group and group.conflict:
                st.caption("Choose one original when these are alternate records of the same reading. "
                           "If they are distinct observations, review each one separately.")
                if st.button("Review as separate readings", key=key + "_separate_" + selected_key[:20]):
                    try:
                        updated = review.separate(draft, contents, bundle, group=selected_key, confirmed=True)
                        draft = review.save(draft, contents, updated, expected_revision=review.revision(bundle))
                        st.session_state[prefix + "_period_editor_refresh"] = True
                        return draft, blocks
                    except (ValueError, OSError) as exc:
                        st.warning(str(exc))
            if original:
                st.caption("Review each original reading separately. Leave out duplicate evidence.")
                if st.button("Review as one conflicting reading", key=key + "_combine_" + review.group_key(original)[:20]):
                    try:
                        updated = review.combine(draft, contents, bundle, group=review.group_key(original), confirmed=True)
                        draft = review.save(draft, contents, updated, expected_revision=review.revision(bundle))
                        st.session_state[prefix + "_period_editor_refresh"] = True
                        return draft, blocks
                    except (ValueError, OSError) as exc:
                        st.warning(str(exc))
            options = tuple(candidate for option in group.options for candidate in option) if group else (row,)
            option_keys = tuple(candidate.key for candidate in options)
            current = decisions.get(selected_key)
            initial = option_keys.index(current["choice"]) if current and current["choice"] in option_keys else 0
            if original:
                chosen_key = option_keys[0]
            else:
                chosen_key = st.selectbox("Original reading", option_keys, index=initial,
                    key=key + "_source_" + selected_key[:20],
                    format_func=lambda identity: next(
                        names.get(candidate.source_id, "Source") + " · " + candidate.location
                        + " · " + candidate.reading + " " + candidate.unit
                        for candidate in options if candidate.key == identity))
            chosen = next(candidate for candidate in options if candidate.key == chosen_key)
            next_unreviewed = _next_unreviewed(entries, selected_key, decisions)
            with st.form(key + "_row_" + selected_key[:20] + "_" + chosen_key[:12]):
                st.caption("Site: " + sites.get(chosen.site, chosen.site or "Needs review") + " · Source date: " + chosen.date)
                if chosen.parameter:
                    st.caption("Measurement in original: " + chosen.parameter)
                for issue in chosen.issues:
                    st.warning(issue)
                editable = not chosen.issues or review.correctable(chosen)
                prior = current["values"] if current and current["included"] and current["choice"] == chosen_key else None
                values = {}
                defaults = {}
                for field, label in (("equipment", "Equipment"), ("reading", "Reading"),
                                     ("unit", "Unit"), ("note", "Note")):
                    defaults[label] = prior[field] if prior else getattr(chosen, field)
                    values[field] = st.text_input(label, value=defaults[label],
                                                  disabled=not editable, max_chars=500)
                values["date"] = chosen.date
                # The marker follows every field and precedes the buttons, so a
                # partly streamed replacement cannot claim the new form token.
                token = _submit_guard_token(draft, bundle, selected_key, chosen_key)
                st.html(_submit_guard_marker(token, defaults) + _SUBMIT_GUARD,
                        unsafe_allow_javascript=True)
                include = st.form_submit_button("Mark reading ready", disabled=not editable)
                include_next = (st.form_submit_button("Mark ready and review next", disabled=not editable)
                                if next_unreviewed else False)
                omit = st.form_submit_button("Leave reading out")
            if focus_next:
                st.html(_FOCUS_NEXT_FORM, unsafe_allow_javascript=True)
            if include or include_next or omit:
                try:
                    updated = review.decide(draft, contents, bundle, group=selected_key, choice=chosen_key,
                                            included=include or include_next, values=values, confirmed=True)
                    draft = review.save(draft, contents, updated, expected_revision=review.revision(bundle))
                    bundle = updated
                    decisions = {item["group"]: item for item in bundle["decisions"]}
                    if include_next:
                        st.session_state[key + "_next_selection"] = next_unreviewed
                    st.session_state[prefix + "_period_editor_refresh"] = True
                except (ValueError, OSError) as exc:
                    st.warning(str(exc))
        else:
            st.caption("No supported inspection rows were found in these files.")
        pending = len(entries) - sum(identity in decisions for identity, _, _, _ in entries)
        st.caption(f"{len(entries) - pending} of {len(entries)} readings reviewed.")
        if entries and not pending:
            # One button per section, rather than a picker and a button: one
            # click carries both the choice and the approval.
            for name in ([included_in] if included_in else _open_sections(draft)):
                place = "" if name == "activity_summary" else name + "_"
                if st.button("Add reviewed inspection tables to " + review.DESTINATIONS[name],
                             key=key + "_publish_" + place + review.revision(bundle)[:16]):
                    try:
                        draft = review.publish(draft, contents, bundle, expected_revision=review.revision(bundle),
                                               expected_block=_section_block(blocks, name).fingerprint,
                                               confirmed=True, destination=name)
                        blocks = {item.key: item for item in draft.blocks}
                        from app.monthly_report_guided import _forget_block_widgets
                        _forget_block_widgets(prefix, {name})
                        st.session_state[prefix + "_period_editor_refresh"] = True
                    except (ValueError, OSError) as exc:
                        st.warning(str(exc))
    return draft, blocks
