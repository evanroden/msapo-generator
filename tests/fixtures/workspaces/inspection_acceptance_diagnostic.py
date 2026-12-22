"""Instrument the actual inspection fixture, exclusively in disposable QA runs."""
from functools import wraps
import json
import os
from pathlib import Path
import runpy
import sys
import time

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts.inspection_acceptance_diagnostic import require_diagnostic_root

require_diagnostic_root(os.environ.get('EPC_DATA_DIR', ''))
import streamlit as st

if st.query_params:
    raise ValueError('Inspection diagnostics do not accept query parameters.')
_case = st.context.cookies.get('qa_accept_case', '')
if _case not in {'mixed-normal', 'mixed-controlled', 'named-normal', 'named-controlled'}:
    raise ValueError('Inspection diagnostics require a named synthetic case.')

# Install the same network boundary as the underlying fixture before importing
# application modules. The original fixture recognizes this installed guard.
if not getattr(sys, '_inspection_review_network_guard', False):
    def guard(event, args):
        if event in {'socket.connect', 'socket.getaddrinfo'}:
            address = args[1] if event == 'socket.connect' else args[0]
            host = address[0] if isinstance(address, tuple) else address
            if host not in {'127.0.0.1', 'localhost', '::1', None}:
                raise AssertionError('Synthetic inspection review blocked external network')
    sys.addaudithook(guard)
    sys._inspection_review_network_guard = True

from app import monthly_report_inspection_review as review
from app import monthly_report_source_manager_ui as source_ui


def _observe(kind, **fields):
    # Fixed fields only: no source text, values, names, paths, or cookies.
    case = st.context.cookies.get('qa_accept_case', '')
    if case not in {'mixed-normal', 'mixed-controlled', 'named-normal', 'named-controlled'}:
        raise ValueError('Inspection diagnostics require a named synthetic case.')
    count = st.session_state.get('_qa_accept_observation_count', 0)
    if count < 128:
        st.session_state['_qa_accept_observation_count'] = count + 1
        print('QA_ACCEPT ' + json.dumps({'case': case, 'event': kind, 'time': time.monotonic(), **fields}), flush=True)


if not getattr(st.button, '_qa_accept_observer', False):
    _button = st.button

    @wraps(_button)
    def observed_button(label, *args, **kwargs):
        result = _button(label, *args, **kwargs)
        if str(label).startswith('Accept these '):
            key = str(kwargs.get('key', ''))
            revision = key.rsplit('_', 1)[-1]
            _observe('button', pressed=bool(result), revision=revision if len(revision) == 16 else '')
        elif label == 'Review current inspection files':
            _observe('review_button', pressed=bool(result))
        return result
    observed_button._qa_accept_observer = True
    st.button = observed_button

if not getattr(review.begin, '_qa_accept_observer', False):
    _begin = review.begin

    @wraps(_begin)
    def observed_begin(*args, **kwargs):
        _observe('review_begin')
        result = _begin(*args, **kwargs)
        _observe('review_return', revision=review.revision(result))
        return result
    observed_begin._qa_accept_observer = True
    review.begin = observed_begin

if not getattr(review.accept_matching, '_qa_accept_observer', False):
    _accept = review.accept_matching

    @wraps(_accept)
    def observed_accept(draft, contents, bundle, *args, **kwargs):
        _observe('accept_enter', revision=review.revision(bundle), groups=len(kwargs.get('groups', ())),
                 confirmed=kwargs.get('confirmed') is True)
        try:
            result = _accept(draft, contents, bundle, *args, **kwargs)
        except Exception:
            _observe('accept_error')
            raise
        _observe('accept_return', revision=review.revision(result), decisions=len(result['decisions']))
        return result
    observed_accept._qa_accept_observer = True
    review.accept_matching = observed_accept

if not getattr(source_ui.render_guided_source_manager, '_qa_accept_observer', False):
    _render = source_ui.render_guided_source_manager

    @wraps(_render)
    def observed_render(*args, **kwargs):
        controlled = st.context.cookies.get('qa_accept_case') in {'mixed-controlled', 'named-controlled'}
        armed = controlled and st.button('QA start bounded rerun')
        result = _render(*args, **kwargs)
        if armed:
            _observe('hold_start')
            st.html('<span hidden data-qa-accept-hold="active"></span>')
            time.sleep(4)
            _observe('hold_end')
        return result
    observed_render._qa_accept_observer = True
    source_ui.render_guided_source_manager = observed_render

runpy.run_path(str(ROOT / 'tests/fixtures/workspaces/inspection_review_app.py'), run_name='__main__')
