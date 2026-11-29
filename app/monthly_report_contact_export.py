"""Contact-only model export. No sources, artwork, directory or draft metadata."""
import json


def contact_payload(spec, block):
    if block.key != 'contact_matrix' or spec.key != block.key:
        raise ValueError('Select facility contacts for this export.')
    primary = bool(block.rows or (spec.type == 'table' and spec.columns and not block.extra_tables))
    tables = []
    if primary:
        tables.append({'kind': 'primary', 'columns': [c.title for c in spec.columns],
                       'rows': [list(row) for row in block.rows]})
    tables.extend({'kind': 'extra', 'columns': list(t.columns),
                   'rows': [list(row) for row in t.rows]} for t in block.extra_tables)
    # Positional arrays preserve duplicate/blank labels, uneven rows, empty
    # cells and multiline values. Do not map labels to dictionary keys.
    return {'schema': 'msapo-contact-cells-v1', 'notes': block.text, 'tables': tables}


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
