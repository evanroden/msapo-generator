"""Isolated synthetic browser fixture for Sources-to-Cover preview preparation."""
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import time

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_paged_editor import prepare_next
from app.monthly_report_section_preview_ui import STORE, render_section_preview, set_paged_preview_page

root = Path(os.environ.get('EPC_DATA_DIR', '')).resolve()
marker = root / 'monthly-dom-synthetic-only.marker'
if (os.environ.get('EPC_MONTHLY_DOM_FIXTURE') != '1' or not marker.is_file()
        or marker.read_text(encoding='ascii') != 'synthetic-monthly-dom-v1'):
    st.error('This fixture requires isolated synthetic test storage.')
    st.stop()

st.set_page_config(layout='wide')
if os.environ.get('EPC_SYNTHETIC_SLOW_COVER') == '1':
    from app import monthly_report_preview
    if not getattr(monthly_report_preview.pdf_converter.convert_to_pdf, '_synthetic_delayed', False):
        convert = monthly_report_preview.pdf_converter.convert_to_pdf
        def delayed(*args, **kwargs):
            time.sleep(3)
            return convert(*args, **kwargs)
        delayed._synthetic_delayed = True
        monthly_report_preview.pdf_converter.convert_to_pdf = delayed
st.session_state.setdefault('test_page', 'sources')
if st.button('Open cover'):
    st.session_state.test_page = 'cover'
preparer = st.text_input('Prepared by', value='Synthetic reviewer')
draft = replace(synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9)),
                sections=(), blocks=(), prepared_by=preparer)
page = st.session_state.test_page
set_paged_preview_page('source_cover_browser', page, enabled=True)


@st.fragment(run_every=1)
def diagnostics():
    # Observe a completed worker without advancing or mutating the queue.
    state = st.session_state.get('source_cover_browser_ordered_previews', {})
    owner = state.get('owner', '')
    entry = state.get('cache', {}).get('cover', {})
    running = state.get('running')
    if not entry and running and running[0] == 'cover' and running[2].done():
        try:
            entry = running[2].result()
        except Exception:
            entry = {}
    ticket = entry.get('ticket')
    warm = bool(ticket and STORE.prepared_pages(owner, ticket, dpi=120))
    value = {'page': page, 'ticket': ticket.key if ticket else '', 'warm': warm,
             'running': bool(running and not running[2].done()),
             'generation': state.get('generations', {}).get('cover', 0),
             'result_generation': entry.get('_prefetch_generation', 0),
             'cached': bool(state.get('cache', {}).get('cover', {}).get('ticket'))}
    st.markdown('<span id="source-cover-diagnostics" data-state=\'' +
                json.dumps(value, separators=(',', ':')) + '\'></span>', unsafe_allow_html=True)


diagnostics()
if page == 'cover':
    render_section_preview(draft, 'cover', {}, 'source_cover_browser')
prepare_next(draft, {}, 'source_cover_browser', page)
