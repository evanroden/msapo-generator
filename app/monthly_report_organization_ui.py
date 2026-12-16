"""Content-first organization workspace with one part open for changes at a time."""

from dataclasses import replace

import streamlit as st

from app import monthly_report_library as library
from app.monthly_report_model import ResolvedBlock
from app.monthly_report_ui_text import literal
from app.monthly_report_workflow_standards import WORKFLOW_KEYS


ORGANIZATION_PARTS = (
    ("org_chart", "Team chart"),
    ("business_hours_workflow", "Business-hours outage procedure"),
    ("after_hours_workflow", "After-hours outage procedure"),
    ("contact_matrix", "Facility contacts"),
)


def _preview_table(columns, rows):
    """Show every imported cell, including tables with blank/repeated headings."""
    if not rows:
        return
    width = max(len(columns), max(map(len, rows), default=0))
    names = []
    for index in range(width):
        original = columns[index] if index < len(columns) else ""
        name = original or "Column " + str(index + 1)
        while name in names:
            name += " · " + str(index + 1)
        names.append(name)
    st.dataframe(
        {name: [row[index] if index < len(row) else "" for row in rows]
         for index, name in enumerate(names)},
        hide_index=True,
        width="stretch",
    )


def _preview_part(draft, spec, block, prefix, assets, title, *, show_preview=True):
    has_content = bool(block.text.strip() or block.rows or block.extra_tables
                       or block.asset_hashes or block.org_nodes)
    if block.source == "Omit":
        st.caption("Not included in this report." + (" Saved content is shown below." if has_content else ""))
    elif has_content:
        # Report count summaries are derived from actual saved objects, not
        # a claim of substantive review or completion.
        details = []
        if block.org_nodes:
            count = len(block.org_nodes)
            details.append(f"{count} {'position' if count == 1 else 'positions'}")
        if block.rows:
            count = sum(any(value.strip() for value in row) for row in block.rows)
            if count:
                unit = ("contact" if count == 1 else "contacts") if block.key == "contact_matrix" else ("row" if count == 1 else "rows")
                details.append(f"{count} {unit}")
        if block.extra_tables:
            count = sum(any(value.strip() for value in row)
                        for table in block.extra_tables for row in table.rows)
            if count:
                unit = ("contact" if count == 1 else "contacts") if block.key == "contact_matrix" else ("table row" if count == 1 else "table rows")
                details.append(f"{count} {unit}")
        if block.asset_hashes:
            count = len(block.asset_hashes)
            details.append(f"{count} {'page' if count == 1 else 'pages'}")
        st.caption(" · ".join(details) if details else ("Notes included" if block.text.strip() else "No entries recorded"))
    else:
        st.caption("Not added yet")
    if not show_preview:
        for node in block.org_nodes:
            details = " · ".join(value for value in (node.name, node.role, node.team) if value)
            st.caption(literal(details) if details else "Position details not entered")
        return
    if block.text.strip():
        st.text(block.text)
    _preview_table(tuple(c.title for c in spec.columns), block.rows)
    for table in block.extra_tables:
        _preview_table(table.columns, table.rows)
    if block.org_nodes:
        from app.monthly_report_visuals import org_groups, org_page

        try:
            count = len(org_groups(block.org_nodes))
            page = _preview_page(prefix, block.key + "_chart", count, title)
            st.image(org_page(block.org_nodes, page), width="stretch")
        except ValueError as exc:
            st.warning("This chart needs a correction: " + str(exc))
    if block.asset_hashes:
        page = _preview_page(prefix, block.key, len(block.asset_hashes), title)
        ref = block.asset_hashes[page]
        try:
            raw = assets.get(ref) or library.read_asset(draft.profile.contract, draft.profile.key, ref)
            caption = block.asset_captions[page] if page < len(block.asset_captions) else ""
            st.image(raw, caption=caption or None, width="stretch")
        except (ValueError, OSError):
            st.warning("This saved page is unavailable. Choose Edit to replace or remove it.")


def _preview_page(prefix, key, count, title):
    if count <= 1:
        return 0
    return int(st.number_input(
        title + " page", min_value=1, max_value=count, value=1,
        key=prefix + "_organization_preview_" + key + "_" + str(count),
    )) - 1


def _notes_baseline(block):
    return ResolvedBlock(block.key, "Omit" if block.source == "Omit" else "This month",
                         text=block.text, references=block.references)


def _delivered_notes(block, prefix):
    """Include a delivered note before a sibling Add/Remove/Done can rerun."""
    if block.ai_paragraphs:
        return block
    from app.monthly_report_guided import _edited_rich_text, _rich_text_editor_key, _rich_text_scope
    key = _rich_text_editor_key(prefix, block)
    receipt = st.session_state.get(key + "_explicitly_edited")
    if (isinstance(receipt, dict) and receipt.get("scope") == _rich_text_scope(prefix)
            and receipt.get("baseline") == _notes_baseline(block).fingerprint
            and isinstance(receipt.get("text"), str)
            and receipt["text"] == st.session_state.get(key)):
        return _edited_rich_text(block, receipt["text"])
    return block


def _edit_notes(block, prefix, field, *, canonical_before):
    """Specialized chart/contact editors must also retain their imported notes."""
    if block.ai_paragraphs:
        st.caption("Source-linked notes can be changed in the wording and sources editor.")
        st.text(block.text)
        return block
    from app.monthly_report_guided import (
        _edited_rich_text, _mark_explicit_rich_text_edit, _rich_text_editor_key,
        _rich_text_scope, _render_rich_text_recovery,
    )
    # A contact row or chart position can change in the same native submission.
    # Bind the note receipt to its own wording/source/incarnation, so those
    # independent edits cannot invalidate an accepted note or be overwritten.
    baseline = _notes_baseline(canonical_before)
    key = _rich_text_editor_key(prefix, block)
    marker = key + "_explicitly_edited"
    scope = _rich_text_scope(prefix)
    displayed = st.session_state.get(key, block.text)
    receipt = st.session_state.get(marker)
    valid = (isinstance(receipt, dict) and isinstance(receipt.get("text"), str)
             and receipt.get("scope") == scope)
    if valid and receipt.get("result") == baseline.fingerprint:
        st.session_state.pop(marker, None)
        valid = False
    submitted = (valid and receipt.get("baseline") == baseline.fingerprint
                 and receipt["text"] == displayed)
    if valid and not submitted:
        st.session_state[marker + "_recovery"] = receipt
    if displayed != block.text and not submitted:
        st.session_state[key] = block.text
    text = st.text_area(
        "Notes included with this part",
        value=receipt["text"] if submitted else block.text,
        key=field(key, block.text),
        height=120,
        on_change=_mark_explicit_rich_text_edit,
        args=(marker, key, baseline, scope),
    )
    if submitted:
        if text != block.text:
            block = _edited_rich_text(block, text)
    else:
        st.session_state.pop(marker, None)
    _render_rich_text_recovery(marker, key, baseline, scope)
    return block


def _change_part(prefix, active_key, selected):
    """Preserve a contact's input receipt when the parent editor is hidden."""
    current = st.session_state.get(active_key)
    if selected == "org_chart" and current != "org_chart":
        # Each chart-editor open remounts its fields under a fresh epoch so
        # they seed from the saved chart. Stable keys let stale widget
        # values retained across unmount (blank after generation) replay
        # over the chart content on reopen.
        epoch_key = prefix + "_chart_editor_epoch"
        st.session_state[epoch_key] = st.session_state.get(epoch_key, 0) + 1
    if current != selected and (current == "contact_matrix" or selected == "contact_matrix"):
        from app.monthly_report_visual_ui import _contact_widget_prefix
        from app.monthly_report_contact_cards_ui import parent_visibility
        root = _contact_widget_prefix(prefix, "contact_matrix")
        editor_key = st.session_state.get(root + "_compact_editor_key")
        if isinstance(editor_key, str) and editor_key.startswith(root + "_compact_"):
            parent_visibility(editor_key, opening=selected == "contact_matrix")
            if current == "contact_matrix" and selected != "contact_matrix":
                record = st.session_state.get(editor_key, {})
                if isinstance(record, dict) and record.get('pending'):
                    # Keep the parent mounted for one normal render/save path.
                    # The delivered fields must become canonical before Done hides it.
                    st.session_state[prefix + "_deferred_contact_switch"] = {
                        "selected": selected, "editor_key": editor_key}
                    return
    st.session_state[active_key] = selected



def _contact_summary_tables(spec, block):
    """Use the identical visible row/schema order as the authoritative editor."""
    from app.monthly_report_visual_ui import _contact_block_tables
    has_primary = bool(block.rows or (spec.type == "table" and spec.columns and not block.extra_tables))
    return tuple(_contact_block_tables(block, spec, has_primary))


def _visible_contact_summary(columns, row, index):
    """Show identifying fields without normalizing the imported table schema."""
    from app.monthly_report_visual_ui import _contact_label

    summary = _contact_label(columns, row, index)
    details = tuple((str(name).strip().casefold(), str(value or "").strip())
                    for name, value in zip(columns, row))

    def first(names):
        return next((value for name, value in details if name in names and value), "")

    # Role and site are included in _contact_label; vendor and email should
    # not be hidden behind an extra click. Duplicate imported headings and
    # special characters remain literal, while every native cell is retained.
    return " · ".join(dict.fromkeys(value for value in (
        summary,
        first({"vendor", "vendor name", "contractor", "company", "supplier"}),
        first({"email", "email address"}),
    ) if value))


def _open_contact_from_summary(prefix, active_key, spec, block, table_index, row_index, scope, signature):
    """Open only the row represented by the current visible summary snapshot."""
    from uuid import uuid4
    from app.monthly_report_editor import _signature
    from app.monthly_report_guided import _rich_text_scope
    from app.monthly_report_visual_ui import _contact_widget_prefix

    if (scope != _rich_text_scope(prefix)
            or st.session_state.get(prefix + "_organization_contact_binding") != (scope, signature)
            or st.session_state.get(active_key) == "contact_matrix"):
        return  # A stale/hidden row action cannot target a different contact.
    tables = _contact_summary_tables(spec, block)
    if (table_index >= len(tables) or row_index >= len(tables[table_index].rows)):
        return
    root = _contact_widget_prefix(prefix, "contact_matrix")
    editor_key = root + "_compact_" + _signature((
        tuple(table.columns for table in tables),
        tuple(ref for ref in block.references
              if not ref.startswith(("directory:", "directory-add-intent:"))),
    ))
    existing = st.session_state.get(editor_key)
    st.session_state[root + "_compact_editor_key"] = editor_key
    if isinstance(existing, dict) and existing.get("pending"):
        # Expose an unresolved correction rather than replace its receipt.
        _change_part(prefix, active_key, "contact_matrix")
        return
    record = (dict(existing) if isinstance(existing, dict)
              and existing.get("tables") == tables else {})
    record.update(tables=tables, active=(table_index, row_index),
                  editor_slot=(table_index, row_index), fields=(),
                  field_scope=uuid4().hex, epoch=uuid4().hex,
                  edit_snapshot=tables)
    record.pop("pending", None)
    st.session_state[editor_key] = record
    _change_part(prefix, active_key, "contact_matrix")


def _render_contact_summary_actions(spec, block, prefix, active_key):
    """Put Edit beside saved contact summaries; keep bulk Add/Undo separately."""
    if block.source == "Omit":
        return
    from app.monthly_report_editor import _signature
    from app.monthly_report_guided import _rich_text_scope
    from app.monthly_report_visual_ui import _contact_label

    tables = _contact_summary_tables(spec, block)
    if not any(table.rows for table in tables):
        return
    from app.monthly_report_widget_identity import widget_references
    signature = _signature((tuple((table.columns, table.rows) for table in tables), widget_references(block)))
    scope = _rich_text_scope(prefix)
    st.session_state[prefix + "_organization_contact_binding"] = (scope, signature)
    for table_index, table in enumerate(tables):
        for row_index, row in enumerate(table.rows):
            # Native flex wrapping reserves the action's readable content width.
            # Fixed fractional columns squeezed its label into single letters
            # beside the reference pane in open portrait windows.
            with st.container(horizontal=True, vertical_alignment="center"):
                st.text(_visible_contact_summary(table.columns, row, row_index), width="stretch")
                st.button("Edit contact",
                          key=f"{prefix}_organization_contact_{scope}_{signature}_{table_index}_{row_index}",
                          on_click=_open_contact_from_summary,
                          args=(prefix, active_key, spec, block, table_index, row_index, scope, signature))


def render_organization(draft, blocks, specs, prefix, assets, field, edit_content, *, show_preview=True):
    """Return updated blocks; only an explicit Edit opens a part's editor.

    ``edit_content(spec, block)`` supplies the existing procedure/image editor.
    Original tables, pages, notes and provenance are passed through unchanged
    when a part stays closed. This wrapper never converts imported charts.
    """
    from app.monthly_report_visual_ui import edit_contacts, edit_org_chart

    if not draft.prepared_by.strip():
        st.info("[Enter Prepared by](#report-prepared-by) to view or edit saved people and contacts. Saved contact layout and export have not been checked; your data is unchanged.")
        return blocks
    updated = dict(blocks)
    active_key = prefix + "_organization_change"

    def render_part(key, title):
        if key not in specs:
            return
        spec = specs[key]
        canonical_before = updated.get(key, ResolvedBlock(key, "This month" if spec.required else "Omit"))
        block = _delivered_notes(canonical_before, prefix) if key in ("contact_matrix", "org_chart") else canonical_before
        if block != canonical_before:
            updated[key] = block
        st.markdown("#### " + title)
        current_draft = replace(draft, blocks=tuple(updated.values()))
        if key == 'contact_matrix':
            from app.monthly_report_contact_export import encode_contacts
            try:
                encode_contacts(spec, block)
            except ValueError:
                st.warning('A contact cell or note contains invalid text encoding. Normal contact preview, editing and export cannot safely display this saved value. This diagnostic does not repair invalid encoding. Your original data is unchanged; other report sections remain available.')
                return
        _preview_part(current_draft, spec, block, prefix, assets, title, show_preview=show_preview)
        # A deferred Done must fill the same summary position as a closed rerun.
        contact_summary = st.empty() if key == "contact_matrix" else None
        if contact_summary is not None and st.session_state.get(active_key) != key:
            from app.monthly_report_contact_export_ui import render_contact_export
            render_contact_export(current_draft, spec, block, prefix)
            with contact_summary.container():
                _render_contact_summary_actions(spec, block, prefix, active_key)
        if st.session_state.get(active_key) != key:
            action = {
                "org_chart": "Edit chart",
                "contact_matrix": "Edit contacts",
                "business_hours_workflow": "Edit business-hours outage procedure",
                "after_hours_workflow": "Edit after-hours outage procedure",
            }[key]
            st.button(action, key=prefix + "_organization_open_" + key,
                      on_click=_change_part, args=(prefix, active_key, key))
            return
        contract_inclusion = False
        def render_editor():
            nonlocal contract_inclusion
            st.button("Done", key=prefix + "_organization_close_" + key,
                      on_click=_change_part, args=(prefix, active_key, ""))
            # The specialized editors retain the explicit Include of a left-out part.
            from app.monthly_report_guided import _include_left_out
            if key == "contact_matrix":
                changed = _include_left_out(spec, block, prefix)
                changed = edit_contacts(current_draft, spec, changed, prefix, assets, field,
                                        show_preview=show_preview, directory_baseline=canonical_before)
                changed = _edit_notes(changed, prefix, field, canonical_before=canonical_before)
                from app.monthly_report_contact_export_ui import render_contact_export
                render_contact_export(current_draft, spec, changed, prefix, editing=True)
                return changed
            if key == "org_chart":
                # Every editor open (and saved-chart adoption below) remounts
                # only this chart's registered fields under a fresh epoch;
                # stale values retained under retired keys must not replay
                # over the saved chart.
                epoch = st.session_state.get(prefix + "_chart_editor_epoch", 0)
                def chart_field(name, default):
                    return field(name + ("_chart_epoch_" + str(epoch) if epoch else ""), default)
                if block.org_nodes:
                    changed = _include_left_out(spec, block, prefix)
                    changed = edit_org_chart(current_draft, changed, prefix, assets, chart_field, show_preview=show_preview)
                    return _edit_notes(changed, prefix, field, canonical_before=canonical_before)
                changed = edit_content(spec, block)
                with st.expander("Build an editable team chart (optional)"):
                    changed = edit_org_chart(
                        replace(current_draft, blocks=tuple(changed if b.key == key else b for b in current_draft.blocks)),
                        changed, prefix, assets, chart_field, show_preview=show_preview,
                    )
                return changed
            from app.monthly_report_workflow_defaults_ui import render_contract_procedure
            changed = edit_content(spec, block)
            changed, contract_inclusion = render_contract_procedure(
                current_draft, changed, assets, prefix)
            return changed

        switch_key = prefix + "_deferred_contact_switch"
        settling = key == "contact_matrix" and isinstance(st.session_state.get(switch_key), dict)
        if settling:
            close_slot = st.empty()
            with close_slot.container():
                changed = render_editor()
        else:
            changed = render_editor()
        chart_included = False
        if key == "org_chart":
            from app.monthly_report_org_chart_defaults_ui import render_chart_defaults
            chart_draft = replace(current_draft, blocks=tuple(changed if b.key == key else b for b in current_draft.blocks))
            changed, chart_included = render_chart_defaults(chart_draft, changed, assets, prefix)
            if chart_included:
                epoch_key = prefix + "_chart_editor_epoch"
                st.session_state[epoch_key] = st.session_state.get(epoch_key, 0) + 1
        # Opening and closing an unchanged part must not invalidate its saved
        # review; an explicit Include of a left-out part is a real change.
        from app.monthly_report_guided import included_left_out
        updated[key] = (changed if chart_included or contract_inclusion or included_left_out(prefix, key)
                        or replace(changed, source=block.source) != block else block)
        if settling:
            request = st.session_state[switch_key]
            from app.monthly_report_visual_ui import _contact_widget_prefix
            root = _contact_widget_prefix(prefix, "contact_matrix")
            current_key = st.session_state.get(root + "_compact_editor_key")
            receipts = (st.session_state.get(request['editor_key']),
                        st.session_state.get(current_key) if isinstance(current_key, str) else None)
            unresolved = any(isinstance(receipt, dict) and receipt.get('pending')
                             for receipt in receipts)
            unresolved = unresolved or any(ref.startswith('directory-pending-correction:')
                                           for ref in changed.references)
            st.session_state.pop(switch_key, None)
            if unresolved:
                # Leave the recovery editor visible; it must not become an
                # invisible receipt whose user has already clicked Done.
                st.warning("The contact change needs review before this editor can close.")
            else:
                # The normal render path above has now consumed the delivered
                # edit and returned the canonical block to the workflow saver.
                st.session_state[active_key] = request['selected']
                close_slot.empty()
                with contact_summary.container():
                    _render_contact_summary_actions(spec, updated[key], prefix, active_key)
                st.button("Edit contacts", key=prefix + "_organization_open_" + key,
                          on_click=_change_part, args=(prefix, active_key, key))
    parts = [(key, title) for key, title in ORGANIZATION_PARTS if key not in WORKFLOW_KEYS]
    # A switch deferred by a pending contact edit completes inside the contact
    # part. Render that part first so a part shown above it (the team chart)
    # opens in the same action. Fixed slots keep the page order unchanged.
    slots = {key: st.container() for key, _ in parts}
    if isinstance(st.session_state.get(prefix + "_deferred_contact_switch"), dict):
        parts.sort(key=lambda part: part[0] != "contact_matrix")
    for key, title in parts:
        with slots[key]:
            render_part(key, title)
    from app.monthly_report_asset_review import pending_asset_indexes
    pending_procedures = [title for key, title in ORGANIZATION_PARTS if key in WORKFLOW_KEYS
                          and key in specs and key in updated and updated[key].source != "Omit"
                          and updated[key].asset_hashes
                          and pending_asset_indexes(updated[key], draft.sources)]
    if pending_procedures:
        st.info("Review the pictures in " + " and ".join(pending_procedures)
                + " before they can be saved as contract defaults. Open Contract outage procedures below to review them.")
    with st.expander("Contract outage procedures", expanded=False):
        st.caption("Use this contract’s procedures. Reviewed pictures are retained as defaults when you save a shared report.")
        for key, title in ORGANIZATION_PARTS:
            if key in WORKFLOW_KEYS:
                render_part(key, title)
    return updated
