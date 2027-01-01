"""One source manager, with direct re-entry for specific file problems."""
from dataclasses import replace
from app.monthly_report_source_choice_labels import source_choice_labels

import streamlit as st

from app.monthly_report_source_status import source_manager_status
from app.monthly_report_upload_ui import render_uploads
from app.monthly_report_model import used_source_ids


def _open_manager(manager_key, selection_key, source_id):
    st.session_state[manager_key] = True
    st.session_state[manager_key + "_open_request"] = True
    if source_id:
        st.session_state[selection_key] = source_id


def _pending_source_selection(prefix):
    """A single unsettled file task, independent of the number of old sources."""
    evidence = prefix + "_evidence"
    return bool(st.session_state.get(evidence + "_pending_acceptance")
                or st.session_state.get(evidence + "_accepted_failure")
                or any(value for key, value in st.session_state.items()
                       if key.startswith(evidence + "_")
                       and key.endswith("_failed_original"))
                or any(value for key, value in st.session_state.items()
                       if key.startswith(evidence + "_structured_")
                       and key.endswith(("_job", "_pending"))))


def _source_status_caption(states, pending):
    """Show one global pending task without manufacturing N file corrections."""
    count = len(states)
    if pending:
        if not count:
            return "Finish current file selection"
        return f"{count} source {'file' if count == 1 else 'files'} · Finish current file selection"
    if not count:
        return ""
    attention = sum(item.needs_correction for item in states)
    return (f"{count} source {'file' if count == 1 else 'files'}" +
            (f" · {attention} need details" if attention else ""))


def _source_summary_label(ids, cards, selected):
    """Make hidden, nonselected corrections discoverable without repeating them."""
    attention = sum(bool(cards[identity].needs_correction and cards[identity].reason)
                    for identity in ids if identity != selected and identity in cards)
    label = f"File summaries ({len(ids)})"
    if attention:
        label += f" · {attention} {'other needs' if attention == 1 else 'others need'} details"
    return label


def _statuses(draft, blocks, prefix):
    evidence = prefix + "_evidence"
    return source_manager_status(replace(draft, blocks=tuple(blocks.values())),
        st.session_state.get(evidence, ()),
        unavailable=st.session_state.get(prefix + "_unavailable_sources", ()),
        pending=_pending_source_selection(prefix))


def _render_saved_source_reuse(draft, prefix, field, *, visible):
    """One saved-original action next to the native Add source files control."""
    # The manager stays mounted while closed to preserve native form buffers.
    # Do not deserialize historical report snapshots on a hidden rerun.
    if not visible:
        return draft
    from app.monthly_report_saved_source_reuse import saved_source_choices, reuse_saved_source, starting_recovery_messages
    from app.monthly_report_source_details import source_date
    try:
        recovery = starting_recovery_messages(draft)
    except (ValueError, OSError):
        st.caption("Starting Report file recovery status is unavailable. Existing files are unchanged; add originals below.")
    else:
        if recovery:
            failures = any("Upload the original separately" in message and not message.startswith("Rendered pictures and tables")
                           for message in recovery)
            if failures:
                st.caption("Some Starting Report attachments need a separate upload. Add their originals here.")
            with st.expander("Starting Report file recovery"):
                for message in recovery:
                    st.text(message)
    evidence_key = prefix + "_evidence"
    contents = tuple(st.session_state.get(evidence_key, ()))
    existing = {identity for source in draft.sources
                for identity in (source.id, source.sha256)}
    existing.update(identity for content in contents
                    for identity in (content.source.id, content.source.sha256))
    try:
        choices = saved_source_choices(draft.profile, exclude_ids=existing)
    except (ValueError, OSError) as exc:
        # One damaged old snapshot must not take down the current report or
        # block uploading a fresh file. Never treat it as an empty catalog.
        st.warning("Saved-source catalog needs review; current report and original files were kept. " + str(exc))
        return draft
    st.markdown("**Already uploaded**")
    if not choices:
        st.caption("No other saved files for this exact contract and site selection.")
        return draft
    st.caption("Choose a saved original instead of uploading it again. Its saved source details and page decisions are retained.")
    options = {choice.period.key + ":" + choice.source.sha256: choice for choice in choices}
    choice_key = field(prefix + "_source_reuse_choice", next(iter(options)))
    # If a saved report changed since the selector was displayed, do not
    # replace the old click target with whichever file now sorts first.
    stale_selection = st.session_state[choice_key] not in options
    if stale_selection:
        st.session_state[choice_key] = next(iter(options))
        st.warning("The saved-file list changed. Review the current selection before reusing it.")
    selected = st.selectbox("Saved source", tuple(options), key=choice_key,
                            format_func=lambda identity: options[identity].label)
    if st.button("Reuse saved source", key=prefix + "_reuse_saved_source",
                 disabled=stale_selection):
        choice = options[selected]
        try:
            content = reuse_saved_source(draft.profile, choice)
        except (ValueError, OSError, RuntimeError) as exc:
            st.warning(str(exc))
        else:
            if content.source.id not in {item.source.id for item in contents}:
                st.session_state[evidence_key] = (*contents, content)
            if content.source.id not in {source.id for source in draft.sources}:
                draft = replace(draft, sources=(*draft.sources, content.source))
            st.session_state[prefix + "_evidence_selected"] = content.source.id
            st.session_state[prefix + "_source_active_selected"] = content.source.id
            st.session_state[prefix + "_period_editor_refresh"] = True
            st.session_state[prefix + "_reuse_origin"] = (
                content.source.id, choice.period.key)
            st.success("Saved original reused without a new upload. Review its existing file details below.")
            when = source_date(content.source.service_date)
            if (choice.period != draft.period or when is None
                    or not draft.period.start <= when <= draft.period.end):
                st.warning("This file was saved for " + choice.period.label +
                           ". Confirm or correct its source date and site before including it in "
                           + draft.period.label + ". Prior report approval does not approve this month.")
    origin = st.session_state.get(prefix + "_reuse_origin")
    if origin and origin[1] != draft.period.key:
        source = next((item for item in draft.sources if item.id == origin[0]), None)
        when = source_date(source.service_date) if source is not None else None
        if source is not None and (when is None or not draft.period.start <= when <= draft.period.end):
            st.caption("Earlier-month source retained: correct its date/site in the existing File to review controls.")
    return draft


def open_source_review(prefix, source_id, target, page=None):
    """Native navigation callback; no source or report content changes."""
    from uuid import uuid4
    _open_manager(prefix + "_batch_files_open", prefix + "_evidence_selected", source_id)
    st.session_state[prefix + "_source_review_target"] = (source_id, target, uuid4().hex)
    if type(page) is int and page > 0:
        st.session_state[prefix + "_evidence_" + source_id + "_page"] = page
    st.session_state[prefix + "_source_review_context"] = source_id


def _resident_source_forms(prefix, available, requested, selected, opened, needed=()):
    """Mount only visited source forms, never drop an unsubmitted native form.

    Streamlit form fields are sent to Python only on Submit. Simply caching
    their defaults cannot recover a user's browser-only, unsubmitted date/site
    edits. Keep every *visited* form mounted, even when hidden or Done, in
    first-visit order so earlier delta paths do not move during source switches.
    A source that needs a date/site correction (``needed``) keeps its one
    canonical resolver from a cold render, as before lazy mounting: resumed
    reports and source warnings correct it there. Other unvisited files
    require no metadata widgets. Drop forms for removed IDs.
    """
    key = prefix + "_source_resident_forms"
    available_ids = set(available)
    resident = [identity for identity in st.session_state.get(key, ())
                if identity in available_ids]
    for identity in (*((selected, requested) if opened else ()), *needed):
        if identity in available_ids and identity not in resident:
            resident.append(identity)
    st.session_state[key] = tuple(resident)
    return tuple(resident)


def render_guided_source_manager(draft, blocks, prefix, field, apply_prepared, keep_missing, *,
                                 assets=None, table_columns=None, parked=False):
    """One stable source workspace; hiding never retires buffered native forms."""
    from html import escape
    from hashlib import sha256
    from app.monthly_report_guided import _current_source_detail, _forget_block_widgets
    from app.monthly_report_source_scope import artwork_scope_keys
    from app.monthly_report_source_details import detail_problems
    from app.monthly_report_upload_ui import (
        render_source_details, render_structured_uploads, render_workorder_metrics,
        _remember_delivered_source_edit,
    )
    st.session_state[prefix + "_source_native_changes"] = {}
    selection_key = prefix + "_evidence_selected"
    active_key = prefix + "_source_active_selected"
    pending = _pending_source_selection(prefix)
    states = _statuses(draft, blocks, prefix)
    # The source workspace (with Add source files) is open whenever the report
    # opens, with or without files. Seed only once so an explicit Done is
    # remembered for the session; completing sources never closes it.
    manager_key = field(prefix + "_batch_files_open", True)
    status_key = prefix + "_source_manager_resolution"
    previous = st.session_state.get(status_key)
    open_requested = st.session_state.pop(manager_key + "_open_request", False)
    resolution = {item.source_id: item.resolved for item in states}
    # Acceptance can be consumed by the Activity editor before this renderer.
    # Compare the prior render so completion does not require an extra Done.
    # An explicit native open (including a warning link) takes precedence,
    # even when resolution changed in the same render. The request is consumed
    # once so later independent acceptance can still close the workspace.
    opened = bool(st.session_state[manager_key])
    st.markdown('<span id="monthly-step-sources" class="po-step-anchor" aria-hidden="true"></span>',
                unsafe_allow_html=True)
    # The status line, coverage ledger and manifest audit are filled after
    # this render's corrections, additions and page decisions have been
    # applied (see the end of this function), so the counts a newcomer
    # reads always describe the draft the review panel is gating on —
    # never the snapshot this render opened with.
    status_slot = st.empty()
    st.button("Done with source files" if opened else "Manage source files",
              key=prefix + "_source_manager_" + str(opened),
              on_click=_open_manager if not opened else _close_manager,
              args=(manager_key, selection_key, "") if not opened else (manager_key,))
    coverage_slot = st.empty()
    manifest_slot = st.empty()
    panel_key = prefix + "_source_manager_panel"
    # Keep child keys and delta paths stable. Native form buffers are not sent
    # by an unrelated file-selection click and cannot be reconstructed in Python.
    st.markdown('<style>.st-key-' + panel_key + '{display:' + ("block" if opened else "none") +
                ';}</style>', unsafe_allow_html=True)
    with st.container(key=panel_key):
        st.markdown('<span class="enfra-source-correction-owner" data-report-identity="' +
                    sha256(prefix.encode()).hexdigest()[:24] + '" aria-hidden="true"></span>',
                    unsafe_allow_html=True)
        entry_sources = draft.sources
        before_sources = {source.id: source.fingerprint for source in draft.sources}
        before_sources.update((content.source.id, content.source.fingerprint)
                              for content in st.session_state.get(prefix + "_evidence", ()))
        before_ids = set(before_sources)
        has_activity = any(section.key == "activity" for section in draft.sections)
        if has_activity:
            sources, additions, _ = render_structured_uploads(
                draft.profile, draft.period, prefix, field, "activity_summary", blocks=blocks,
                assets=assets, table_columns=table_columns, managed=True)
        else:
            sources, additions = draft.sources, {}
        draft = replace(draft, sources=keep_missing(prefix, sources))
        with st.container(key=prefix + "_source_reuse_slot"):
            draft = _render_saved_source_reuse(draft, prefix, field, visible=opened and not parked)
        if additions:
            from app.monthly_report_guided import merge_blocks, _advance_rich_text_receipt
            for key, block in additions.items():
                previous = blocks.get(key)
                blocks[key] = merge_blocks(blocks.get(key), block) if key == "improvements" else block
                _advance_rich_text_receipt(prefix, previous, blocks[key])
            _forget_block_widgets(prefix, additions)
        contents = st.session_state.get(prefix + "_evidence", ())
        ordered = {source.id: source for source in draft.sources}
        ordered.update((content.source.id, content.source) for content in contents)
        ids = tuple(ordered)
        from app.monthly_report_guided import _rich_text_scope
        from app.monthly_report_source_expander import prune_defaults
        manager_scope = (_rich_text_scope(prefix), draft.profile.contract, draft.profile.key,
                         tuple(site.key for site in draft.profile.facilities), draft.period.key)
        defaults_key = prefix + "_source_expander_defaults"
        prune_defaults(st.session_state, defaults_key, manager_scope, ids)
        shown_page = []
        if ids:
            fresh = tuple(identity for identity in ids if identity not in before_ids)
            field(selection_key, ids[0])
            if fresh:
                st.session_state[selection_key] = fresh[0]
            if st.session_state[selection_key] not in ordered:
                st.session_state[selection_key] = ids[0]
            requested = st.selectbox("File to review", ids,
                format_func=source_choice_labels({identity: source.filename for identity, source in ordered.items()}).get, key=selection_key)
            selected = st.session_state.setdefault(active_key, requested)
            if selected not in ordered:
                selected = requested
                st.session_state[active_key] = selected
            # Every retained file has its own actionable card, but all edits
            # continue through the one mounted native form and page workspace.
            # The Edit callback changes only the existing file selector; the
            # canonical selected source is switched after the former source's
            # delivered controls have been processed below.
            from app.monthly_report_source_card_summary import source_card_evidence, batch_summary
            current = replace(draft, blocks=tuple(blocks.values()))
            cards = {item.source_id: item for item in _statuses(current, blocks, prefix)}
            summary = batch_summary((source_card_evidence(ordered[identity], cards[identity], current)
                                     for identity in ids if identity in cards), include_attention=False)
            if len(summary) > 1 or len(ids) > 1:
                with st.container(key=prefix + "_source_batch_summary", border=True):
                    st.markdown("**What was read**")
                    for line in summary:
                        st.caption(line)
            # Keep every card available, but do not put a long batch between
            # the file selector and its editor. The separate disclosure stays
            # mounted on reruns, keeping later form paths stable in this layout.
            with st.expander(_source_summary_label(ids, cards, selected), expanded=False,
                             key=prefix + "_source_summaries"):
                for identity in ids:
                    item = cards.get(identity)
                    if item is None:
                        continue
                    source = ordered[identity]
                    evidence = source_card_evidence(source, item, current)
                    card_key = prefix + "_source_card_" + sha256(identity.encode()).hexdigest()[:16]
                    with st.container(key=card_key, border=True):
                        st.text(source.filename)
                        st.caption("Type: " + evidence.source_type + " · Site evidence: " +
                                   evidence.site + " · Month evidence: " + evidence.month)
                        st.caption("Destination: " + evidence.destination)
                        st.caption("Contribution: " + evidence.contribution)
                        if evidence.warning and identity != selected:
                            st.warning(evidence.warning)
                        st.button("Edit", key=card_key + "_edit", on_click=_open_manager,
                                  args=(manager_key, selection_key, identity))
            current = replace(draft, blocks=tuple(blocks.values()))
            included = used_source_ids(current)
            corrected = {}
            # Lightweight anchor shells stay at their original source positions
            # so cold source-warning links and later browser delta paths remain
            # valid. Only a visited source installs date/site/native form widgets.
            current_sources = {source_id: _current_source_detail(ordered[source_id], contents)
                               for source_id in ids}
            problems = {source_id: detail_problems(source, draft.profile, draft.period,
                                                   in_report=source_id in included, draft=current)
                        for source_id, source in current_sources.items()}
            residents = set(_resident_source_forms(prefix, ids, requested, selected, opened,
                                                   needed=tuple(i for i in ids if problems[i])))
            for source_id in ids:
                source = current_sources[source_id]
                owner_key = prefix + "_managed_source_" + source.id
                st.markdown('<style>.st-key-' + owner_key + '{display:' +
                            ("block" if source.id == selected else "none") + ';}</style>',
                            unsafe_allow_html=True)
                with st.container(key=owner_key):
                    st.markdown('<a class="enfra-source-review-return" data-source-id="' +
                                escape(source.id, quote=True) + '" href="#report-review" hidden>Return to review</a>',
                                unsafe_allow_html=True)
                    if source.id not in residents:
                        # The existing native warning/navigation adapter expects
                        # source-details-ID (and date/site aliases) before its
                        # first click, even when the manager is closed. Its
                        # content is an anchor-only shell, *not* a hidden form.
                        p = prefix + "_evidence_" + source.id + "_source_details"
                        anchor = "source-details-" + escape(source.id, quote=True)
                        with st.container(key="source_detail_editor_" + p):
                            st.markdown("".join('<span id="' + anchor + suffix + '"></span>'
                                for suffix in ("", "--site", "--date")), unsafe_allow_html=True)
                        continue
                    def source_preview(source_id=source.id):
                        if parked or not opened or selected != source_id or st.session_state.get(prefix + "_source_review_context") != source_id:
                            return
                        content = next((item for item in contents if item.source.id == source_id), None)
                        if content is None:
                            st.caption("This original is unavailable. Re-upload its unchanged file to inspect this page.")
                            return
                        page = st.session_state.get(prefix + "_evidence_" + source_id + "_page", 1)
                        from app.monthly_report_page_context_ui import render_correction_page
                        shown = render_correction_page(draft.profile, content, page)
                        if shown is not None:
                            shown_page.append(shown)
                    corrected[source.id] = render_source_details(
                        source, draft.profile, prefix + "_evidence_" + source.id, field,
                        artwork_keys=artwork_scope_keys(current, source.id), manager_owner=True,
                        manager_scope=manager_scope, manager_defaults_key=defaults_key, period=draft.period,
                        source_preview=source_preview,
                        compact_problems=problems[source.id])
                    _remember_delivered_source_edit(prefix, source, corrected[source.id])
                    if corrected[source.id].fingerprint != source.fingerprint:
                        # A saved correction finishes the navigation request. Left in place, the
                        # focus marker would be emitted again for the new revision and pull the
                        # page back into this source's editor instead of staying on review.
                        # Automatic normalization of another resident source
                        # cannot retire the exact pending correction elsewhere.
                        request = st.session_state.get(prefix + "_source_detail_navigation_open")
                        requested_source = getattr(request.get("target"), "source_id", "") if isinstance(request, dict) else ""
                        persistent_route = st.session_state.get(prefix + "_source_review_target")
                        if not requested_source and isinstance(persistent_route, tuple) and len(persistent_route) == 3:
                            requested_source = persistent_route[0]
                        if requested_source == source.id:
                            st.session_state.pop(prefix + "_source_review_target", None)
                            st.session_state.pop(prefix + "_source_detail_navigation_open", None)
                    from app.monthly_report_source_detail_navigation import render_marker
                    render_marker(prefix,corrected[source.id],_rich_text_scope(prefix))
                    target = st.session_state.get(prefix + "_source_review_target")
                    if target and target[0] == selected == source.id:
                        st.markdown('<span class="enfra-source-review-target" data-source-id="' +
                            escape(source.id, quote=True) + '" data-field="' + escape(target[1], quote=True) +
                            '" data-token="' + escape(target[2], quote=True) + '"></span>', unsafe_allow_html=True)
            contents = tuple(replace(content, source=corrected.get(content.source.id, content.source))
                             for content in contents)
            st.session_state[prefix + "_evidence"] = contents
            st.session_state[prefix + "_unavailable_sources"] = tuple(
                corrected.get(source.id, source)
                for source in st.session_state.get(prefix + "_unavailable_sources", ()))
            draft = replace(draft, sources=tuple(corrected.get(source.id, source) for source in draft.sources))
            selected_status = next((item for item in _statuses(draft, blocks, prefix)
                                    if item.source_id == selected), None)
            if selected_status and not _pending_source_selection(prefix):
                # The batch cards are collapsed, so keep the selected file's
                # actionable warning visible beside its editor as well.
                selected_source = next((source for source in draft.sources if source.id == selected), ordered[selected])
                if selected_status.needs_correction:
                    warning = source_card_evidence(selected_source, selected_status,
                        replace(draft, blocks=tuple(blocks.values()))).warning
                    if warning:
                        st.warning(warning)
                elif selected_status.summary:
                    st.caption(selected_status.filename + " · " + selected_status.summary)
        else:
            selected = requested = None
        from app.monthly_report_section_uploads import source_destinations
        water_is_present = any(section.key == "water" and section.included for section in draft.sections)
        page_owners = source_destinations(contents, st.session_state.get(prefix + "_evidence_section_routes", {}), blocks)
        section_page_owners = tuple(identity for identity, owners in page_owners.items()
                                    if water_is_present and owners == {"water_reports"})
        sources, additions, incoming_specs = render_uploads(
            draft.profile, draft.period, prefix, field, attached_blocks=blocks,
            scope_draft=replace(draft, blocks=tuple(blocks.values())),
            included_source_ids=used_source_ids(replace(draft, blocks=tuple(blocks.values()))),
            show_intake=not has_activity, selected_source_id=selected, visible=opened,
            shown_source_page=shown_page[0] if shown_page else None, section_page_owners=section_page_owners)
        from app.monthly_report_page_captions import synchronize_source_captions
        current_sources = keep_missing(prefix, sources)
        from app.monthly_report_source_details import inherit_report_site
        inherited = tuple(inherit_report_site(item, draft.profile, tuple(blocks.values())) for item in current_sources)
        if inherited != tuple(current_sources):
            changed = {new.id: new for old, new in zip(current_sources, inherited) if new != old}
            current_sources = inherited
            st.session_state[prefix + "_evidence"] = tuple(
                replace(c, source=changed.get(c.source.id, c.source))
                for c in st.session_state.get(prefix + "_evidence", ()))
        # Compare with the sources this render opened with: caption corrections
        # above and page decisions in the intake both reach included pages.
        blocks, conflicts = synchronize_source_captions(blocks, entry_sources, current_sources,
            decision=st.session_state.pop(prefix + "_evidence_page_decision", None),
            profile=draft.profile)
        draft = replace(draft, sources=current_sources)
        for conflict in conflicts:
            source = next(source for source in draft.sources if source.id == conflict.source_id)
            block = blocks[conflict.block_key]
            st.warning(f"{source.filename} · page {conflict.number}: the report and source have different captions. Choose which wording to keep, then review this page.")
            st.caption("Report caption: " + (conflict.report_caption or "(blank)"))
            st.caption("Source caption: " + (conflict.source_caption or "(blank)"))
            stamp = prefix + "_caption_conflict_" + block.fingerprint + "_" + source.fingerprint + "_" + str(conflict.number)
            use_source, keep_report = st.columns(2)
            selected_caption = None
            if use_source.button("Use source caption in report", key=stamp + "_source"):
                selected_caption = conflict.source_caption
            if keep_report.button("Keep report caption", key=stamp + "_report"):
                selected_caption = conflict.report_caption
            if selected_caption is not None:
                from app.monthly_report_page_controls import revise_included_page
                revised, source = revise_included_page(block, source, conflict.number, "caption",
                    caption=selected_caption, all_sources=draft.sources)
                source = replace(source, client_page_reviews=tuple((number, receipt)
                    for number, receipt in source.client_page_reviews if number != conflict.number))
                blocks[block.key] = revised
                draft = replace(draft, sources=tuple(source if item.id == source.id else item for item in draft.sources))
                evidence_key = prefix + "_evidence"
                st.session_state[evidence_key] = tuple(replace(content, source=source)
                    if content.source.id == source.id else content for content in st.session_state.get(evidence_key, ()))
                forms = st.session_state.get("_monthly_source_detail_forms")
                if isinstance(forms, dict):
                    forms[source.id] = source
                st.session_state[prefix + "_period_editor_refresh"] = True
        if before_sources != {source.id: source.fingerprint for source in draft.sources}:
            # Intake/read controls precede metadata and page controls. Finish
            # their delivered edits/defaults, then bind the displayed read
            # request to the settled source. This is not paid-read consent.
            # Classification also routes on this action, not a second click.
            # A newer full render already refreshes these controls. Keep this
            # specific request separate from other period editor actions.
            st.session_state[prefix + "_source_manager_refresh"] = True
        if additions:
            previous_blocks = blocks
            draft, blocks = apply_prepared(draft, blocks, additions, incoming_specs, prefix)
            if blocks is not previous_blocks:
                # The page decisions above are bound to what the report holds. Until they
                # are drawn again, the next press on one of them would do nothing.
                st.session_state[prefix + "_period_editor_refresh"] = True
        if selected and has_activity:
            render_workorder_metrics(draft.profile, draft.period, prefix,
                st.session_state.get(prefix + "_evidence", ()), blocks, selected_id=selected)
        if selected:
            from app.monthly_report_inspection_review import open_sections
            from app.monthly_report_vendor_excerpt_ui import render_vendor_excerpt_review
            render_vendor_excerpt_review(draft.profile, draft.period, prefix,
                st.session_state.get(prefix + "_evidence", ()), blocks, selected_id=selected,
                destinations=open_sections(replace(draft, blocks=tuple(blocks.values()))))
        if selected:
            selected_content = next((item for item in st.session_state.get(prefix + "_evidence", ())
                                     if item.source.id == selected), None)
            if selected_content:
                from app.monthly_report_work_order_review_ui import render_reviewed_rows
                draft, blocks = render_reviewed_rows(draft, blocks, prefix, selected_content)
        from app.monthly_report_inspection_review_ui import render as render_inspection_review
        draft, blocks = render_inspection_review(draft, blocks, prefix,
            st.session_state.get(prefix + "_evidence", ()), selected)
        if requested != selected:
            # The old source's ordinary inputs were delivered with this select
            # event. Commit them before switching its page controls; all native
            # metadata forms remain mounted throughout.
            st.session_state[active_key] = requested
            st.session_state[prefix + "_period_editor_refresh"] = True
    if st.session_state.pop(manager_key + "_close_request", False):
        st.session_state[manager_key] = False
        st.session_state[prefix + "_period_editor_refresh"] = True
    # Fill the status surfaces from the settled state of this render: the
    # correction, page decision or addition delivered above must be the
    # state the counts describe, in this same interaction.
    final_states = _statuses(draft, blocks, prefix)
    with status_slot.container():
        with st.container(key=prefix + "_source_file_status"):
            status_line = _source_status_caption(
                final_states, _pending_source_selection(prefix))
            if status_line:
                st.caption(status_line)
    from app.monthly_report_coverage_ui import render_coverage
    with coverage_slot.container():
        draft = render_coverage(draft, st.session_state.get(prefix + "_evidence", ()),
                                prefix, blocks)
    # Operator-only, read-only ledger. Keep source acceptance/generation unchanged.
    from app.monthly_report_source_manifest_ui import render_source_manifest_audit
    with manifest_slot.container():
        render_source_manifest_audit(replace(draft, blocks=tuple(blocks.values())),
            st.session_state.get(prefix + "_evidence", ()), prefix)
    st.session_state[status_key] = {item.source_id: item.resolved
                                    for item in _statuses(draft, blocks, prefix)}
    return draft, blocks


def _close_manager(manager_key):
    # Done changes presentation only. Its native callback already starts a
    # full render, and previously mounted source forms stay resident even
    # while hidden, so delivered controls still use the same commit path.
    # The separate report-page action keeps its deferred close/refresh.
    st.session_state[manager_key] = False
