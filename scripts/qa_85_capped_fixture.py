"""Create an invented 85 MiB source for the isolated capped browser check."""
from pathlib import Path
import argparse
import shutil
import tempfile
from zipfile import ZipFile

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
                        dst.write(data.replace(b'Synthetic Site A', b'Demo North')
                                  .replace(b'October 2026', b'August 2026'))
                    else:
                        shutil.copyfileobj(src, dst, length=1024 * 1024)
    size = args.output.stat().st_size
    assert 84 * 1024 * 1024 < size < 86 * 1024 * 1024
    print(f'Synthetic report bytes: {size}', flush=True)


if __name__ == '__main__':
    main()
