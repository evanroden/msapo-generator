"""Compact contact presentation; retained source rows are never draft placeholders.

Callbacks capture the delivered active fields before navigation or removal, as
in the reviewed row-card editor. One block-wide receipt binds actions to the
rendered schema/rows and epoch, not a contact name or a shifting row label.
"""
from dataclasses import replace
import re
from uuid import uuid4

import streamlit as st

from app.monthly_report_ui_text import literal


def _key_class(key):
    return "st-key-" + re.sub(r"[^a-zA-Z0-9_-]", "-", key.strip())


def _finish_card(key):
    """Retire this card's replaced elements when its native render completes.

    Streamlit 1.61.1 retains a former editor's stale fields inside the card
    until the entire report finishes rendering, so switching contact editors
    could show the previous row's fields below its summary card. Only direct
    stale children of this one keyed card are hidden, and only after the last
    current card element arrives (mirrors the row-card rule). Remove this
    compatibility rule when a pinned Streamlit upgrade retires replaced card
    children before later native actions become available.
    """
    if getattr(st, "__version__", None) != "1.61.1":
        return
    selector = "." + _key_class(key)
    child = ' > [data-testid="stElementContainer"]'
    marker = '[data-enfra-card-finished]'
    current = child + '[data-stale="false"] ' + marker
    st.html('<span hidden data-enfra-card-finished="true"></span><style>'
            + selector + ':has(' + current + ')' + child
            + '[data-stale="true"]{display:none;}'
            + selector + child + ':has(' + marker + '){display:none;}'
            + '</style>')


def _vendor_summary(columns, row, label):
    """Show original agreement values and ambiguous imported columns literally."""
    fields = [(str(name).strip(), str('' if value is None else value).strip()) for name, value in zip(columns, row)]
    identity = {'name', 'contact name', 'contact', 'person', 'employee', 'vendor', 'vendor name',
                'contractor', 'company', 'supplier'}
    known = identity | {'discipline', 'trade', 'category', 'site', 'facility', 'building',
                        'location', 'hospital', 'role', 'title', 'position', 'job title',
                        'phone', 'telephone', 'phone number', 'email', 'email address',
                        'msa', 'agreement status', 'agreement status (msa)'}
    pieces = [label]
    if not any(name.casefold() in identity and value for name, value in fields):
        unknown = [(name, value) for name, value in fields if name and value and name.casefold() not in known]
        if len(unknown) == 1:
            pieces.append(f'{unknown[0][0]}: {unknown[0][1]}')
    for name, value in fields:
        if name.casefold() in {'msa', 'agreement status', 'agreement status (msa)'}:
            pieces.append(f'{name}: {value or "Not provided"}')
    return ' · '.join(pieces)


def _category_index(table):
    return next((index for index, title in enumerate(table.columns)
                 if " ".join(title.casefold().split()) in {"discipline", "trade", "category"}), None)


def _capture(tables, active, fields):
    result = list(tables)
    if active is None or not fields:
        return tuple(result)
    table_index, row_index = active
    table = result[table_index]
    values = tuple(original if st.session_state.get(key, original) == original
                   else st.session_state[key] for key, original in fields)
    rows = list(table.rows)
    if row_index < len(rows):
        # Clearing a source row retains its occurrence, including blank cells.
        rows[row_index] = (rows[row_index] if all(value == original for value, (_, original) in zip(values, fields))
                           else (*values, *rows[row_index][len(values):]))
    elif any(str(value or '').strip() for value in values):
        # A prefilled trade is not itself a new contact. The user must enter
        # at least one other field before a new row is persisted.
        category_index = _category_index(table)
        if category_index is None or any(str(value or '').strip()
                                         for index, value in enumerate(values) if index != category_index):
            rows.append(values)
    result[table_index] = replace(table, rows=tuple(rows))
    return tuple(result)


def _queue(key, epoch, expected, active, fields, action, target=None):
    record = dict(st.session_state.get(key, {}))
    if record.get('epoch') != epoch:
        return  # Old report/render controls cannot mutate a newer incarnation.
    prior = record.get('pending')
    if prior and action == 'edit' and prior['action'] != 'edit':
        return  # A late field echo must not undo its delivered Close/Remove.
    if action == 'cancel':
        # Discard every change since this editor opened, including autosaves
        # already committed: the pending result is the exact tables captured
        # at open/Add, so the parent reverts the draft (and any directory
        # correction) to them. Field text delivered with the Cancel click
        # itself is never captured.
        snapshot = record.pop('edit_snapshot', None)
        result = snapshot if snapshot is not None else expected
        record['pending'] = dict(expected=expected, corrected=result, result=result,
                                 active=None, action='cancel')
        st.session_state[key] = record
        return
    corrected = _capture(expected, active, fields)
    result = list(corrected)
    next_active = active
    if action == 'open':
        next_active = target
        record.pop('add_category', None)
        record['edit_snapshot'] = corrected
    elif action == 'add':
        table_index, category = target if isinstance(target, tuple) else (target, "")
        next_active = (table_index, len(result[table_index].rows))
        record['add_category'] = category
        record['edit_snapshot'] = corrected
    elif action == 'close':
        next_active = None
        record.pop('edit_snapshot', None)
    elif action == 'remove':
        table_index, row_index = target
        table = result[table_index]
        if row_index < len(table.rows):
            result[table_index] = replace(table, rows=tuple(
                row for index, row in enumerate(table.rows) if index != row_index))
        next_active = None
        record.pop('edit_snapshot', None)
    record['pending'] = dict(expected=expected, corrected=corrected,
                             result=tuple(result), active=next_active, action=action)
    st.session_state[key] = record



def _resolve_conflict(key, expected, pending, use_pending):
    record = dict(st.session_state.get(key, {}))
    if record.get('pending') != pending:
        return
    record.pop('edit_snapshot', None)
    result = pending['corrected'] if use_pending else expected
    record['pending'] = dict(expected=expected, corrected=result, result=result,
                             active=None, action='close')
    st.session_state[key] = record


def parent_visibility(key, *, opening):
    """Carry delivered fields across a parent Done and renew on real re-entry."""
    record = st.session_state.get(key)
    if not isinstance(record, dict):
        return
    record = dict(record)
    if opening:
        if record.pop('parent_hidden', False):
            record['field_scope'] = uuid4().hex
            record['epoch'] = uuid4().hex  # Retire controls from the hidden editor.
        st.session_state[key] = record
        return
    if record.get('active') is not None and record.get('fields') and record.get('tables'):
        corrected = _capture(record['tables'], record['active'], record['fields'])
        if corrected != record['tables'] or record.get('pending'):
            _queue(key, record.get('epoch'), record['tables'], record['active'], record['fields'], 'edit')
            record = dict(st.session_state.get(key, record))
    record['parent_hidden'] = True
    record['epoch'] = uuid4().hex  # Old controls cannot act after the parent closes.
    st.session_state[key] = record


def edit_contact_tables(tables, key, field, label, *, vendor=False, prepare=None, can_edit=None):
    """Return exact tables and a removal's edit-only intermediate receipt."""
    tables = tuple(tables)
    record = dict(st.session_state.get(key, {}))
    prior_tables = record.get('tables')
    prior_active = record.get('active')
    pending = record.get('pending')
    consumed_action = bool(pending and tables in (pending['expected'], pending['result']))
    intermediate = None
    if pending:
        if tables == pending['expected']:
            if pending['action'] == 'remove' and pending['corrected'] != tables:
                intermediate = pending['corrected']
            tables = pending['result']
            record.update(active=pending['active'], tables=tables)
            if pending['action'] in {'open', 'add'}:
                record['field_scope'] = uuid4().hex
                record['editor_slot'] = pending['active']
            record.pop('pending', None)
        elif tables == pending['result']:
            record.update(active=pending['active'], tables=tables)
            if pending['action'] in {'open', 'add'}:
                record['field_scope'] = uuid4().hex
                record['editor_slot'] = pending['active']
            record.pop('pending', None)
        else:
            record['epoch'] = uuid4().hex
            st.session_state[key] = record
            st.warning('Contacts changed after this editor opened. Compare both versions before continuing.')
            st.caption('Current contacts')
            for table in tables:
                st.write(table.rows)
            st.caption('Pending contact fields')
            for table in pending['corrected']:
                st.write(table.rows)
            st.caption('Use pending contact edits replaces these tables with the pending field version; it does not repeat a pending removal. Keep current contacts discards the pending edits.')
            st.button('Use pending contact edits', key=key + '_use',
                      on_click=_resolve_conflict, args=(key, tables, pending, True))
            st.button('Keep current contacts', key=key + '_keep',
                      on_click=_resolve_conflict, args=(key, tables, pending, False))
            return tables, None
    if record.get('tables') != tables:
        # External canonical changes retire row-index bindings, including duplicates.
        record['active'] = None
        record.pop('edit_snapshot', None)
    active = record.get('active')
    if prepare is not None:
        prepared = tuple(prepare(tables, intermediate))
        if prepared != tables and active is not None:
            ti, ri = active
            # Directory normalization may group an explicitly appended row by
            # site. Bind the same full row occurrence, never a person's name.
            if ti < len(prepared) and ri < len(tables[ti].rows):
                row = tables[ti].rows[ri]
                ordinal = sum(value == row for value in tables[ti].rows[:ri])
                matches = [index for index, value in enumerate(prepared[ti].rows) if value == row]
                active = (ti, matches[ordinal]) if ordinal < len(matches) else None
            else:
                active = None
        tables = prepared
        record['active'] = active
    # A passive Streamlit rerun has not invalidated a visible Edit action.
    # Rotate only after a delivered action or a real canonical/row transition;
    # a stale callback from another editor/report still fails its epoch guard.
    if (not record.get('epoch') or consumed_action
            or prior_tables != tables or prior_active != active):
        record['epoch'] = uuid4().hex
    record['tables'] = tables
    epoch = record['epoch']
    if can_edit is not None and not can_edit():
        record['active'] = None
        st.session_state[key] = record
        return tables, intermediate
    fields = ()
    if active is not None:
        ti, ri = active
        table = tables[ti]
        row = table.rows[ri] if ri < len(table.rows) else tuple('' for _ in table.columns)
        if vendor and ri == len(table.rows) and record.get('add_category'):
            category_index = _category_index(table)
            if category_index is not None:
                values = list(row)
                values[category_index] = record['add_category']
                row = tuple(values)
        fields = tuple((key + '_' + record.setdefault('field_scope', uuid4().hex) + f'_field_{ci}', row[ci] if ci < len(row) else '')
                       for ci in range(len(table.columns)))
    record['fields'] = fields
    st.session_state[key] = record
    args = (key, epoch, tables, active, fields)
    noun = 'vendor contact' if vendor else 'contact'
    for ti, table in enumerate(tables):
        if len(tables) > 1:
            st.write(f'Contact table {ti + 1}')
        entries = [(ri, row) for ri, row in enumerate(table.rows) if active != (ti, ri)]
        if active is not None and active[0] == ti:
            ri = active[1]
            row = table.rows[ri] if ri < len(table.rows) else tuple('' for _ in table.columns)
            # Preserve the opened/Add presentation slot until explicit closure.
            # Directory grouping still updates canonical rows and action bindings;
            # it must not move the native editor between positional parent blocks.
            slot = record.get('editor_slot', active)[1]
            entries.insert(min(slot, len(entries)), (ri, row))
        category_index = _category_index(table) if vendor else None
        previous_category = None
        for ri, row in entries:
            if category_index is not None:
                category = str(row[category_index] if category_index < len(row) else '').strip()
                if category != previous_category:
                    # Display imported group names literally, not as Markdown.
                    st.text('Trade: ' + (category or 'Unassigned'))
                    previous_category = category
            editing = active == (ti, ri)
            card_key = key + '_active_editor' if editing else key + f'_row_{ti}_{ri}'
            with st.container(key=card_key, border=True):
                if editing:
                    st.write('Edit ' + noun)
                    _fields(table, fields, field, args, vendor)
                else:
                    summary = label(table.columns, row, ri)
                    st.write(literal(_vendor_summary(table.columns, row, summary) if vendor else summary))
                    st.button('Edit ' + noun, key=key + f'_open_{ti}_{ri}',
                              on_click=_queue, args=(*args, 'open', (ti, ri)))
                _finish_card(card_key)
        if category_index is not None:
            seen_categories = []
            for row in table.rows:
                category = str(row[category_index] if category_index < len(row) else '').strip()
                if category and category not in seen_categories:
                    seen_categories.append(category)
            for group_index, category in enumerate(seen_categories):
                st.button(literal('Add vendor contact to ' + category),
                          key=key + f'_add_group_{ti}_{group_index}',
                          on_click=_queue, args=(*args, 'add', (ti, category)))
        st.button('Add ' + noun, key=key + f'_add_{ti}',
                  on_click=_queue, args=(*args, 'add', ti))
    return tables, intermediate


def _fields(table, fields, field, args, vendor):
    for ci, (key, original) in enumerate(fields):
        heading = table.columns[ci]
        label = ('Agreement status (MSA)' if vendor and heading.strip().casefold() == 'msa'
                 else heading if heading.strip() else f'Detail {ci + 1}')
        # Original blank/duplicate headings remain untouched in the table schema.
        # Supply the saved text in the native element's first-mount default,
        # not an empty element followed by a session-state hydration effect.
        # Keep field registration, but let Streamlit seed a genuinely new key
        # from that default; never remove or replace an existing delivered edit.
        existing_keys = set(st.session_state)
        native_key = field(key, original)
        initial = st.session_state.get(native_key, original)
        if native_key not in existing_keys:
            st.session_state.pop(native_key, None)
        st.text_input(literal(label), value=initial, key=native_key, max_chars=500,
                      on_change=_queue, args=(*args, 'edit'))
    st.button('Close editing', key=args[0] + '_close', on_click=_queue, args=(*args, 'close'))
    cancel_suffix = f'_cancel_{args[3][0]}_{args[3][1]}' if args[3] is not None else '_cancel'
    st.button('Cancel editing', key=args[0] + cancel_suffix,
              on_click=_queue, args=(*args, 'cancel'),
              help='Discards every change made since this editor opened, including changes already saved while typing.')
    st.button('Remove contact', key=args[0] + '_remove', on_click=_queue,
              args=(*args, 'remove', args[3]))
