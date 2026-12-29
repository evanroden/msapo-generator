"""A preview is made while cached files fill the container's memory.

Everything a server reads or saves stays in its file cache until a program needs
the room. Run this in a container with a memory limit: it caches a synthetic
file until the plain counter leaves too little for a preview, then makes one.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

# This script is run by path in the production container, not as a module.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docx import Document

from app import monthly_report_render_jobs as jobs
from scripts.qa_monthly_report_resources import _memory, _memory_events

MIB = 1024 * 1024
CACHED_MIB = 320


def main():
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / 'synthetic-preview.docx'
        document = Document()
        document.add_paragraph('Synthetic preview page')
        document.save(report)
        free_before = jobs.memory_headroom()
        assert free_before is not None, 'Run this in a container with a memory limit'
        with (Path(folder) / 'cached').open('wb') as cached:
            for _ in range(CACHED_MIB):
                cached.write(bytes(MIB))
            cached.flush()
            os.fsync(cached.fileno())
        limit, charged = _memory()
        assert limit - charged < jobs.PREVIEW_HEADROOM_BYTES, 'The cached file does not fill this container'
        free = jobs.memory_headroom()
        assert free > free_before - 32 * MIB, 'Cached files were counted as used memory'
        with jobs.work_slot(preview=True):
            pdf = jobs.convert_to_pdf(report)
            try:
                assert pdf.read_bytes().startswith(b'%PDF-')
            finally:
                pdf.unlink(missing_ok=True)
        assert not _memory_events().get('oom_kill'), _memory_events()
        print(json.dumps({'limit_mib': limit // MIB, 'charged_mib': charged // MIB,
                          'free_before_mib': free_before // MIB, 'free_with_cached_file_mib': free // MIB}))


if __name__ == '__main__':
    main()
