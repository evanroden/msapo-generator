"""Contact-only model export. No sources, artwork, directory or draft metadata."""
import json


def contact_payload(spec, block):
    if block.key != 'contact_matrix' or spec.key != block.key:
        raise ValueError('Select facility contacts for this export.')
    recovery = block.contact_recovery
    rows = recovery.rows if recovery is not None else block.rows
    extra_tables = recovery.tables if recovery is not None else block.extra_tables
    notes = recovery.text if recovery is not None else block.text
    primary = bool(rows or (spec.type == 'table' and spec.columns and not extra_tables))
    tables = []
    if primary:
        tables.append({'kind': 'primary', 'columns': [c.title for c in spec.columns],
                       'rows': [list(row) for row in rows]})
    tables.extend({'kind': 'extra', 'columns': list(t.columns),
                   'rows': [list(row) for row in t.rows]} for t in extra_tables)
    # Positional arrays preserve duplicate/blank labels, uneven rows, empty
    # cells and multiline values. Do not map labels to dictionary keys.
    return {'schema': 'msapo-contact-cells-v1', 'notes': notes, 'tables': tables}


def encode_contacts(spec, block):
    value = contact_payload(spec, block)
    def verify(text):
        if not isinstance(text, str) or any(0xD800 <= ord(char) <= 0xDFFF for char in text):
            raise ValueError('A contact value contains invalid Unicode. No export was prepared; the original value is unchanged.')
    verify(value['notes'])
    for table in value['tables']:
        for text in table['columns']:
            verify(text)
        for row in table['rows']:
            for text in row:
                verify(text)
    return json.dumps(value, ensure_ascii=False, indent=2).encode('utf-8')
