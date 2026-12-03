"""Disposable synthetic section owner with the production report mirror.

Not an alternate application entry point or a persistence acceptance fixture.
Run only as the localhost child of qa_source_caption_remount.py.
"""
from dataclasses import replace
import json
import os
from pathlib import Path

import pymupdf
import streamlit as st

from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_setup import merge_blocks
from app.monthly_report_sources import ingest
from app.monthly_report_ui import _field, preserve_report_draft_state, restore_report_draft_state
from app.monthly_report_upload_ui import render_section_uploads

root = Path(os.environ['EPC_DATA_DIR']).resolve()
if not root.name.startswith('source-caption-remount-synthetic-') or not (root / '.synthetic-only').is_file():
    raise RuntimeError('Requires the marked disposable synthetic root')
st.set_page_config(layout='wide')
st.title('Synthetic source caption remount')
restore_report_draft_state()
profile = synthetic_profiles()[0]
if 'synthetic_evidence' not in st.session_state:
    contents = []
    for pages in (2, 1):
        with pymupdf.open() as document:
            for number in range(1, pages + 1):
                document.new_page().insert_text((40, 65),
                    f'Synthetic water technical inspection. Demo North. September 2026. Page {number} of {pages}.')
            raw = document.tobytes()
        content, _ = ingest(profile, 'synthetic-water.pdf', raw)
        source = replace(content.source, captions=tuple(
            (number, f'CAPTION {pages} PAGES ITEM {number}') for number in range(1, pages + 1)))
        source = replace(source, client_page_reviews=tuple(
            (number, page_fingerprint(source, number)) for number in range(1, pages + 1)))
        contents.append(replace(content, source=source))
    st.session_state['synthetic_evidence'] = tuple(contents)
    blocks = {}
    for content in contents:
        for key, addition in prepare_section_pages(profile, (content,), 'water_reports', blocks).items():
            blocks[key] = merge_blocks(blocks.get(key), addition)
    st.session_state['synthetic_blocks'] = blocks
blocks = st.session_state['synthetic_blocks']
sources, additions, _ = render_section_uploads(profile, ReportPeriod(2026, 9),
    'synthetic', _field, 'water_reports', blocks=blocks)
for key, addition in additions.items():
    blocks[key] = merge_blocks(blocks.get(key), addition)
st.session_state['synthetic_evidence'] = tuple(replace(content,
    source=next(source for source in sources if source.id == content.source.id))
    for content in st.session_state['synthetic_evidence'])
# These are synthetic server values, read by the browser oracle independently
# of the native field. Merely displaying a blank must not be called data loss.
st.text('SYNTHETIC_MODEL ' + json.dumps({'source_captions': [list(source.captions) for source in sources],
         'block_captions': list(blocks['water_reports'].asset_captions)}))
preserve_report_draft_state(finalize=True)
