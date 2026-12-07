"""Create an invented 85 MiB source for the isolated capped browser check."""
from pathlib import Path
import argparse
import shutil
import tempfile
from copy import deepcopy
from zipfile import ZipFile

from docx import Document
from lxml import etree

from scripts.qa_large_starting_report_fixture import write_source


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='qa85-source-') as temporary:
        original_path = write_source(Path(temporary) / 'invented-original.docx')
        with ZipFile(original_path) as original, ZipFile(args.output, 'x') as output:
            for item in original.infolist():
                with original.open(item) as src, output.open(item, 'w') as dst:
                    if item.filename == 'word/document.xml':
                        data = src.read()
                        assert b'Synthetic Site A' in data and b'October 2026' in data
                        data = (data.replace(b'Synthetic Site A', b'Demo North')
                                .replace(b'October 2026', b'August 2026'))
                        # Add a real Word contact table beside the three
                        # standing diagrams, like a supported prior report.
                        # The table remains part of the verified source; no
                        # table geometry is fabricated by the report writer.
                        sample = Document()
                        table = sample.add_table(rows=2, cols=5)
                        table.style = 'Table Grid'
                        for row, values in zip(table.rows, (
                                ('Facility', 'Role', 'Name', 'Phone', 'Email'),
                                ('Demo North', 'Engineer', 'Synthetic Person North', '555-0100', ''),
                        )):
                            for cell, value in zip(row.cells, values):
                                cell.text = value
                        root = etree.fromstring(data)
                        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
                        body = root.find('w:body', ns)
                        assert body is not None
                        headings = [child for child in body
                                    if ''.join(child.xpath('.//w:t/text()', namespaces=ns))
                                    == '2 Monthly Activity Summary']
                        assert len(headings) == 1
                        body.insert(body.index(headings[0]), deepcopy(table._element))
                        dst.write(etree.tostring(root, xml_declaration=True, encoding='UTF-8', standalone=True))
                    else:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
    size = args.output.stat().st_size
    assert 84 * 1024 * 1024 < size < 86 * 1024 * 1024
    print(f'Synthetic report bytes: {size}', flush=True)


if __name__ == '__main__':
    main()
