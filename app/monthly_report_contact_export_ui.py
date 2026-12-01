"""Read-only diagnosis/export for legacy contact tables without native geometry."""
from dataclasses import replace
import streamlit as st
from app.monthly_report_contact_export import encode_contacts


def render_contact_export(draft, spec, block, prefix, *, editing=False):
    if (block.source == 'Omit' or block.key != 'contact_matrix'
            or not (block.contact_recovery is not None or block.rows
                    or any(t.rows for t in block.extra_tables))):
        return
    if not draft.prepared_by.strip():
        st.info('Enter Prepared by to inspect the saved contact layout or prepare a contact-only export. Contacts remain unchanged; Word/PDF capability has not been checked.')
        return
    from app.monthly_report_visual_ui import _contact_widget_prefix
    root = _contact_widget_prefix(prefix, block.key)
    if block.contact_recovery is not None:
        if editing:
            st.caption('Finish editing the restored contact-page picture before downloading the privately retained contact cells and notes.')
            return
        st.caption('This report prints the restored source contact page. The prior editable cells and notes are retained privately and are not printed.')
        with st.expander('Download retained contact cells and notes'):
            st.caption('This contact-only JSON preserves every retained column label, row position, empty cell, table and line break. It includes contact notes, which may contain sensitive information. Save it privately. It does not include pictures, source files, history or other report sections.')
            try:
                raw = encode_contacts(spec, block)
            except ValueError:
                st.warning('A retained contact cell or note contains invalid text encoding. No export was prepared and no characters were replaced. Your original contact data is unchanged.')
                return
            from hashlib import sha256
            st.download_button('Download retained contact cells and notes', data=raw,
                               file_name='retained-facility-contact-cells.json', mime='application/json',
                               key=root + '_recovered_contact_export_' + sha256(raw).hexdigest(), on_click='ignore')
        return
    if editing:
        st.caption('Finish contact and note edits, then choose Done before checking layout or preparing a contact-only export.')
        return
    if not st.button('Check contact layout and prepare export', key=root + '_check_contact_export'):
        return
    from app.monthly_report_contact_capability import can_create_contact_fields
    current = replace(draft, blocks=tuple(block if b.key == block.key else b for b in draft.blocks))
    try:
        if can_create_contact_fields(current):
            return
    except Exception:
        # Source parsing/verification is a read-only diagnostic boundary. Do
        # not let malformed or unexpected provider/package state crash the
        # organization editor or expose internal paths in the warning.
        st.warning('The saved report design could not be verified. Your contacts are unchanged. This check does not establish whether Word/PDF can print them.')
    else:
        st.warning('This verified report design has no direct plain native table prototype for these editable contacts. The current native renderer cannot output these table rows with this design. Other Word/PDF checks still apply. Your contacts are unchanged.')
    editor_key = st.session_state.get(root + '_compact_editor_key')
    record = st.session_state.get(editor_key, {}) if isinstance(editor_key, str) else {}
    pending = bool(record.get('pending') or (record.get('active') is not None and not record.get('parent_hidden')))
    pending = pending or any(st.session_state.get(k, original) != original for k, original in record.get('fields', ()))
    from app.monthly_report_guided import _rich_text_editor_key
    note_key = _rich_text_editor_key(prefix, block)
    pending = pending or bool(st.session_state.get(note_key + '_explicitly_edited_recovery'))
    pending = pending or (note_key in st.session_state and st.session_state[note_key] != block.text)
    if block.ai_paragraphs:
        st.caption('Source-linked contact notes need review in the wording and sources editor. No contact-only export is prepared here because it would leave out structured notes.')
        return
    pending = pending or any(r.startswith('directory-pending-correction:') for r in block.references)
    if editing or pending:
        st.caption('Finish contact and note edits, then choose Done to prepare a current contact-only download. No export is prepared while this editor is open or changes need review.')
        return
    with st.expander('Copy or download current contact cells and notes'):
        st.caption('Contact-only JSON preserves every column label, row position, empty cell, table and line break. It includes contact notes, which may contain sensitive information. Save it privately. It does not include pictures, source files, history, other report sections or recovery metadata, and it does not fix Word/PDF generation.')
        try:
            raw = encode_contacts(spec, block)
        except ValueError:
            st.warning('A contact cell or note contains invalid text encoding. No export was prepared and no characters were replaced. Your original contact data is unchanged.')
            return
        from app.monthly_report_contact_export import contact_payload
        value = contact_payload(spec, block)
        st.text('Contact notes')
        st.text(value['notes'] if value['notes'] else '(empty)')
        for number, table in enumerate(value['tables'], 1):
            st.text(f'Contact table {number}')
            for row_number, row in enumerate(table['rows'], 1):
                st.text(f'Row {row_number}')
                for index in range(max(len(table['columns']), len(row))):
                    label = table['columns'][index] if index < len(table['columns']) else '(no saved column label)'
                    cell = row[index] if index < len(row) else '(no saved cell at this position)'
                    st.text(f'Column {index + 1}: {label}')
                    st.text(cell if cell else '(empty cell)')
        from hashlib import sha256
        st.download_button('Download contact cells and notes', data=raw,
                           file_name='facility-contact-cells.json', mime='application/json',
                           key=root + '_contact_export_' + sha256(raw).hexdigest(), on_click='ignore')
        st.code(raw.decode('utf-8'), language='json', wrap_lines=True)
