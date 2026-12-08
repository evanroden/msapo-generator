"""Test-only synthetic browser phase trace; logs resource counters, never content."""
import json
import os
import sys
import threading
import time

_NAMES = frozenset({'_prepare_merge', 'build_starting_import', '_build_starting_import',
                    '_read_import_image', '_normalize_report_image_source',
                    'save_report_setup', 'store_file', 'inspect_docx',
                    'read_native_document', 'read_asset', '_verified_source_view',
                    'render_section_setup', '_build_docx', 'rendering_docx',
                    'render_first_upload', '_stage', 'read_import_image'})


def _profile(frame, event, arg):
    if (event not in ('call', 'return') or frame.f_code.co_name not in _NAMES
            or not frame.f_code.co_filename.startswith('/app/app/')):
        return
    try:
        with open('/sys/fs/cgroup/memory.current', encoding='utf-8') as stream:
            current = int(stream.read())
        with open('/sys/fs/cgroup/memory.stat', encoding='utf-8') as stream:
            stats = dict(line.split() for line in stream)
        with open('/proc/self/status', encoding='utf-8') as stream:
            rss = next(int(line.split()[1]) * 1024 for line in stream if line.startswith('VmRSS:'))
        record = {'time': time.time(), 'name': frame.f_code.co_name, 'event': event,
                  'current': current, 'rss': rss, 'anon': int(stats['anon']), 'file': int(stats['file'])}
        descriptor = os.open('/qa-data/import-phases.jsonl', os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        try:
            os.write(descriptor, (json.dumps(record) + '\n').encode())
        finally:
            os.close(descriptor)
    except (OSError, ValueError, KeyError, StopIteration):
        pass


threading.setprofile(_profile)
sys.setprofile(_profile)
