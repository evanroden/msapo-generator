"""Invented native-contact variant, distinct from picture-only recovery."""
from pathlib import Path
from tempfile import TemporaryDirectory

from docx import Document
from scripts.qa_four_slot_recovery_fixture import build_sources

HEADERS = ('Facility', 'Role', 'Name', 'Phone', 'Email')
ROW = ('Demo North', 'TEST Engineer', 'Invented Contact', '202-555-0100', 'test@example.invalid')


def build_native_contact_sources(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    paths = tuple(output / (revision + '-native-contact.docx') for revision in ('A', 'B'))
    if any(path.exists() for path in paths):
        raise FileExistsError('Use a fresh output directory; sources are never overwritten')
    with TemporaryDirectory() as temporary:
        originals = build_sources(Path(temporary) / 'originals')
        for original, path in zip(originals, paths):
            doc = Document(original)
            anchor = next(p for p in doc.paragraphs if 'Monthly Activity Summary' in p.text)
            table = doc.add_table(rows=2, cols=5)
            table.style = 'Table Grid'
            for row, values in zip(table.rows, (HEADERS, ROW)):
                for cell, value in zip(row.cells, values):
                    cell.text = value
            anchor._p.addprevious(table._tbl)
            doc.save(path)
    return paths


if __name__ == '__main__':
    import sys
    if len(sys.argv) != 2:
        raise SystemExit('Usage: qa_four_slot_native_contacts.py OUTPUT')
    for path in build_native_contact_sources(sys.argv[1]):
        print(path)
