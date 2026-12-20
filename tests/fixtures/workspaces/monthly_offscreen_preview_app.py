"""Synthetic, isolated fixture for off-screen paged preview preparation."""
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from app.monthly_report_model import ReportPeriod, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles
from app.monthly_report_paged_editor import prepare_next, render_page_surface
from app.monthly_report_section_preview_ui import STORE, render_section_preview, set_paged_preview_page

root = Path(os.environ.get('EPC_DATA_DIR', '')).resolve()
marker = root / 'monthly-dom-synthetic-only.marker'
if (os.environ.get('EPC_MONTHLY_DOM_FIXTURE') != '1' or not marker.is_file()
        or marker.read_text(encoding='ascii') != 'synthetic-monthly-dom-v1'):
    st.error('This fixture requires isolated synthetic test storage.')
    st.stop()

st.set_page_config(layout='wide')
st.session_state.setdefault('test_page', 'activity')
if st.button('Next test section'):
    st.session_state.test_page = 'water'
page = st.session_state.test_page
base = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 9))
sections = tuple(section for section in default_sections() if section.key in ('activity', 'water'))
activity_text = ('\n'.join(f'Synthetic activity note {i:03d} with verified scope and no client data.'
                           for i in range(125)) if st.query_params.get('multipage') == 'active'
                 else 'Synthetic activity preview.')
water_text = ('\n'.join(f'Synthetic water reading {i:03d} with verified scope and no client data.'
                        for i in range(125)) if st.query_params.get('multipage') == '1'
              else 'Synthetic water preview.')
draft = replace(base, sections=sections, blocks=(
    ResolvedBlock('activity_summary', 'This month', text=activity_text),
    ResolvedBlock('water_reports', 'This month', text=water_text)))
set_paged_preview_page('offscreen_browser', page, enabled=True)


@st.fragment(run_every=1)
def diagnostics():
    # Read-only observation: this fragment does not advance the preview queue.
    state = st.session_state.get('offscreen_browser_ordered_previews', {})
    owner = state.get('owner', '')
    ready, warm, page_counts, warm_pages = [], [], {}, {}
    for key, entry in state.get('cache', {}).items():
        ticket = entry.get('ticket')
        if ticket and STORE.available(owner, ticket):
            ready.append(key)
            page_counts[key] = ticket.pages
            warm_pages[key] = STORE.prepared_pages(owner, ticket, dpi=120)
            if warm_pages[key]:
                warm.append(key)
    value = {'active': state.get('paged_active'), 'ready': sorted(ready),
             'warm': sorted(warm), 'visible': state.get('visible', {}),
             'pageCounts': page_counts, 'warmPages': warm_pages,
             'queue': list(state.get('queue', {})),
             'preparing': state.get('preparing', ()),
             'running': ([state['running'][0], state['running'][2].done()]
                         if state.get('running') else None),
             'raster': ([state['raster_running'][0], state['raster_running'][2].done()]
                        if state.get('raster_running') else None)}
    encoded = json.dumps(value, separators=(',', ':'))
    st.markdown('<span id="offscreen-diagnostics" data-state=\'' + encoded + '\'></span>',
                unsafe_allow_html=True)


with st.container(key='epc_workspace_monthly'):
    # The real paged editor owns previews inside this workspace and publishes
    # the active page marker. Model that ownership in the synthetic fixture so
    # the stale-fragment guard can admit only this page's polling requests.
    render_page_surface(draft, page)
    diagnostics()
    st.markdown('<div style="height:2200px">Synthetic editor content; preview is below the fold.</div>',
                unsafe_allow_html=True)
    render_section_preview(draft, page, {}, 'offscreen_browser')
    prepare_next(draft, {}, 'offscreen_browser', page)
