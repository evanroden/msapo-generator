"""Small opt-in synthetic CI journals. No report or protocol payloads."""
from __future__ import annotations

import json
import os
import re
from time import monotonic_ns
from urllib.parse import urlparse

COVER_BROWSER = frozenset('trigger_registered click_begin click_trusted trigger_sent click_returned docx_visible docx_saved pdf_visible pdf_saved'.split())
COVER_SERVICE = frozenset('accepted rejected_context rejected_generation completed dispatch_begin slot_entered pdf_begin pdf_returned dispatch_returned'.split())
PREVIEW = frozenset('health browser_launch context bootstrap fixture_ready first_activity upload review_selector gallery gallery_done gallery_guard first_thumbnail durable_edit updated_preview large_first large_late navigation'.split())


def enabled(url=None):
    if os.getenv('MSAPO_CI_STAGE_RECEIPTS') != '1':
        return False
    if url is None:
        return True
    p = urlparse(url)
    return p.scheme == 'http' and p.hostname == '127.0.0.1' and p.username is None


def journal(lane, *, url=None, path=None, shared_clock=False):
    if not enabled(url):
        return lambda *a, **k: None
    allowed = {'cover_browser': COVER_BROWSER, 'cover_service': COVER_SERVICE,
               'preview_capped': PREVIEW, 'preview_larger': PREVIEW}[lane]
    sha = os.getenv('GITHUB_SHA') or os.getenv('MSAPO_SHA') or ''
    sha = sha if re.fullmatch('[0-9a-f]{40}', sha) else 'unreported'
    started = monotonic_ns()
    sequence = 0

    def emit(stage, edge='seen', *, engine=None, sample=None):
        nonlocal sequence
        if stage not in allowed or edge not in {'begin', 'end', 'seen'} or sequence >= 384:
            return
        if engine not in {None, 'chromium', 'webkit'} or (sample is not None and sample not in (0, 1, 2)):
            return
        sequence += 1
        now = monotonic_ns()
        row = dict(schema=1, lane=lane, sha=sha, stage=stage, edge=edge, seq=sequence,
                   elapsed_ms=(now - started) // 1_000_000)
        if shared_clock:
            row['monotonic_ns'] = now
        if engine is not None:
            row['engine'] = engine
        if sample is not None:
            row['sample'] = sample
        try:
            line = json.dumps(row, separators=(',', ':'))
            if path is None:
                print('MSAPO_STAGE ' + line, flush=True)
            else:
                # A closed append is readable even if the job kills this process
                # before Python can run its exception/finally handlers.
                with path.open('a', encoding='utf-8') as out:
                    out.write(line + '\n')
        except (OSError, ValueError):
            pass  # A diagnostic I/O failure must not change the gate result.
    return emit
