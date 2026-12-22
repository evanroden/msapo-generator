"""Observe inspection binding only in a marked, disposable synthetic fixture."""
from contextvars import ContextVar
from functools import wraps
from itertools import count
import json
import os
from pathlib import Path
import runpy
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from scripts.inspection_stale_diagnostic import Aliases, comparison, guard_comparison, record, require_stale_root

require_stale_root(os.environ.get('EPC_DATA_DIR', ''))
import streamlit as st
if st.query_params or st.context.cookies.get('qa_stale_case') not in {
        'stale-normal', 'stale-scope', 'stale-sources', 'stale-fingerprint', 'guard-scope', 'guard-sources'}:
    raise ValueError('Use the named synthetic stale-binding case without query parameters.')

# Keep the underlying fixture's loopback-only network restriction in force.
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
from app import monthly_report_inspection_review_ui as inspection_ui

# A process-local sequence is only a pairing label. It contains no digest,
# cookie, source identity or client data, and is bounded like the event log.
if not hasattr(sys, '_qa_stale_sessions'):
    sys._qa_stale_sessions = count(1)
if '_qa_stale_session' not in st.session_state:
    st.session_state['_qa_stale_session'] = next(sys._qa_stale_sessions)
if '_qa_stale_aliases' not in st.session_state:
    st.session_state['_qa_stale_aliases'] = Aliases()


def _emit(event, **fields):
    """Observer failure never changes a review or masks its real exception."""
    try:
        seq = st.session_state.get('_qa_stale_events', 0)
        session = st.session_state.get('_qa_stale_session')
        if seq >= 128 or not isinstance(session, int) or session > 128:
            return
        payload = (record('observation_limit', session=session, seq=seq + 1) if seq == 127
                   else record(event, session=session, seq=seq + 1, **fields))
        st.session_state['_qa_stale_events'] = seq + 1
        print('QA_STALE ' + json.dumps(payload, separators=(',', ':')), flush=True)
    except Exception:
        pass


def _alias(value):
    try:
        return st.session_state['_qa_stale_aliases'].get(value)
    except Exception:
        return None


def _bundle_meta(value):
    try:
        return {'revision': _alias(review.revision(value)),
                'decisions': min(len(value['decisions']), 128),
                'decisions_capped': len(value['decisions']) > 128}
    except Exception:
        return {'revision': None, 'decisions': None, 'decisions_capped': None}


def _saved_alias(draft):
    try:
        value = review.saved(draft)
        return _alias(review.revision(value)) if value else None
    except Exception:
        return None


# Capture the exact sources/proposal returned to validate. No input is changed,
# no parser is run twice, and a context-local slot avoids cross-session mixing.
if not hasattr(review, '_qa_stale_capture'):
    review._qa_stale_capture = ContextVar('qa_stale_capture', default=None)
_capture = review._qa_stale_capture
if not getattr(review._current, '_qa_stale_observer', False):
    _current = review._current

    @wraps(_current)
    def observed_current(draft, contents):
        result = _current(draft, contents)
        slot = _capture.get()
        if slot is not None:
            try:
                proposal, sources = result
                slot.update(comparison(slot['bundle'], review.scope(draft), sources, proposal.fingerprint))
            except Exception:
                pass
        return result
    observed_current._qa_stale_observer = True
    review._current = observed_current

if not getattr(review.validate, '_qa_stale_observer', False):
    _validate = review.validate

    @wraps(_validate)
    def observed_validate(draft, contents, bundle):
        slot = {'bundle': bundle}
        token = _capture.set(slot)
        _emit('validate_enter', **_bundle_meta(bundle))
        try:
            result = _validate(draft, contents, bundle)
        except Exception:
            fields = {key: value for key, value in slot.items() if key != 'bundle'}
            _emit('validate_exit', ok=False, comparison_available=bool(fields), **_bundle_meta(bundle), **fields)
            raise
        else:
            fields = {key: value for key, value in slot.items() if key != 'bundle'}
            _emit('validate_exit', ok=True, comparison_available=bool(fields), **_bundle_meta(bundle), **fields)
            return result
        finally:
            _capture.reset(token)
    observed_validate._qa_stale_observer = True
    review.validate = observed_validate

if not getattr(review.begin, '_qa_stale_observer', False):
    _begin = review.begin

    @wraps(_begin)
    def observed_begin(draft, contents):
        _emit('begin_enter', saved_revision=_saved_alias(draft))
        try:
            result = _begin(draft, contents)
        except Exception:
            _emit('begin_exit', ok=False)
            raise
        _emit('begin_exit', ok=True, **_bundle_meta(result))
        return result
    observed_begin._qa_stale_observer = True
    review.begin = observed_begin

if not getattr(review.separate, '_qa_stale_observer', False):
    _separate = review.separate

    @wraps(_separate)
    def observed_separate(draft, contents, bundle, *args, **kwargs):
        _emit('separate_enter', confirmed=kwargs.get('confirmed') is True,
              saved_revision=_saved_alias(draft), **_bundle_meta(bundle))
        try:
            result = _separate(draft, contents, bundle, *args, **kwargs)
        except Exception:
            _emit('separate_exit', ok=False, saved_revision=_saved_alias(draft), **_bundle_meta(bundle))
            raise
        _emit('separate_exit', ok=True, saved_revision=_saved_alias(draft), **_bundle_meta(result))
        return result
    observed_separate._qa_stale_observer = True
    review.separate = observed_separate

if not getattr(review.save, '_qa_stale_observer', False):
    _save = review.save

    @wraps(_save)
    def observed_save(draft, contents, bundle, *args, **kwargs):
        before = _saved_alias(draft)
        expected = _alias(kwargs.get('expected_revision', ''))
        _emit('save_enter', expected_revision=expected, saved_revision=before, **_bundle_meta(bundle))
        try:
            result = _save(draft, contents, bundle, *args, **kwargs)
        except Exception:
            _emit('save_exit', ok=False, expected_revision=expected, saved_revision=before, **_bundle_meta(bundle))
            raise
        _emit('save_exit', ok=True, expected_revision=expected, saved_revision=_saved_alias(result), **_bundle_meta(bundle))
        return result
    observed_save._qa_stale_observer = True
    review.save = observed_save

if not getattr(st.button, '_qa_stale_observer', False):
    _button = st.button

    @wraps(_button)
    def observed_button(label, *args, **kwargs):
        result = _button(label, *args, **kwargs)
        if isinstance(label, str) and label == 'Review current inspection files':
            _emit('button_review', pressed=bool(result))
        elif isinstance(label, str) and label == 'Review as separate readings':
            _emit('button_separate', pressed=bool(result))
        return result
    observed_button._qa_stale_observer = True
    st.button = observed_button

# Capture the actual pre-validation UI guard's eligible sources and saved
# bundle in the same render. No source bytes are opened or reparsed.
if not hasattr(inspection_ui, '_qa_guard_capture'):
    inspection_ui._qa_guard_capture = ContextVar('qa_guard_capture', default=None)
_guard_capture = inspection_ui._qa_guard_capture

if not getattr(inspection_ui._candidates, '_qa_stale_observer', False):
    _candidates = inspection_ui._candidates

    @wraps(_candidates)
    def observed_candidates(draft, contents):
        result = _candidates(draft, contents)
        slot = _guard_capture.get()
        if slot is not None:
            try:
                slot['sources'] = sorted([[item.source.id, item.source.sha256, item.source.fingerprint]
                                          for item in result])
            except Exception:
                pass
        return result
    observed_candidates._qa_stale_observer = True
    inspection_ui._candidates = observed_candidates

if not getattr(review.saved, '_qa_stale_observer', False):
    _saved = review.saved

    @wraps(_saved)
    def observed_saved(draft):
        result = _saved(draft)
        slot = _guard_capture.get()
        if slot is not None and 'bundle' not in slot:
            slot['bundle'] = result
            slot['draft'] = draft
        return result
    observed_saved._qa_stale_observer = True
    review.saved = observed_saved

if not getattr(st.warning, '_qa_stale_observer', False):
    _warning = st.warning

    @wraps(_warning)
    def observed_warning(body, *args, **kwargs):
        if isinstance(body, str) and body == ('The report or source files changed. The earlier review and any '
                                               'included table are retained until you review the current files.'):
            slot = _guard_capture.get()
            fields = {}
            try:
                if slot is not None and slot.get('bundle') is not None and 'sources' in slot:
                    fields = guard_comparison(slot['bundle'], review.scope(slot['draft']), slot['sources'])
            except Exception:
                pass
            _emit('render_guard_warning', guard_available=bool(fields),
                  revision=_bundle_meta(slot.get('bundle'))['revision'] if slot else None, **fields)
            try:
                st.session_state['_qa_ui_guard_warnings'] = st.session_state.get('_qa_ui_guard_warnings', 0) + 1
            except Exception:
                pass
        elif isinstance(body, str) and body == ('The report or inspection sources changed. The saved review '
                                                 'remains unchanged; review current evidence.'):
            _emit('validation_warning')
        return _warning(body, *args, **kwargs)
    observed_warning._qa_stale_observer = True
    st.warning = observed_warning

if not getattr(inspection_ui.render, '_qa_stale_observer', False):
    _inspection_render = inspection_ui.render

    @wraps(_inspection_render)
    def observed_inspection_render(*args, **kwargs):
        token = _guard_capture.set({})
        try:
            return _inspection_render(*args, **kwargs)
        finally:
            _guard_capture.reset(token)
    observed_inspection_render._qa_stale_observer = True
    inspection_ui.render = observed_inspection_render


if not getattr(source_ui.render_guided_source_manager, '_qa_stale_observer', False):
    _render = source_ui.render_guided_source_manager

    @wraps(_render)
    def observed_render(draft, *args, **kwargs):
        _emit('render_enter', saved_revision=_saved_alias(draft))
        try:
            result = _render(draft, *args, **kwargs)
        except Exception:
            _emit('render_exit', ok=False, saved_revision=_saved_alias(draft))
            raise
        try:
            after = _saved_alias(result[0])
        except Exception:
            after = None
        _emit('render_exit', ok=True, saved_revision=after)
        return result
    observed_render._qa_stale_observer = True
    source_ui.render_guided_source_manager = observed_render

runpy.run_path(str(ROOT / 'tests/fixtures/workspaces/inspection_review_app.py'), run_name='__main__')


# Explicit negative controls mutate only a copied synthetic review value. The
# real guard still receives current originals and runs without modification;
# the saved report and its decisions are never changed by these checks.
_case = st.context.cookies.get('qa_stale_case')
if _case in {'stale-scope','stale-sources','stale-fingerprint'} and st.button('QA probe copied binding'):
    from copy import deepcopy
    _draft = st.session_state.get('draft')
    _contents = st.session_state.get('inspection_browser_evidence', ())
    _value = review.saved(_draft)
    if _value:
        _before = review.revision(_value)
        _copy = deepcopy(_value)
        _key = {'stale-scope':'scope', 'stale-sources':'sources',
                'stale-fingerprint':'source_fingerprint'}[_case]
        if _key == 'sources':
            _old = _copy['sources'][0][0]
            _copy['sources'][0][0] = ('e' if _old[0] == 'f' else 'f') + _old[1:]
        else:
            _old = _copy[_key]
            _copy[_key] = ('e' if _old[0] == 'f' else 'f') + _old[1:]
        _emit({'stale-scope':'probe_scope', 'stale-sources':'probe_sources',
               'stale-fingerprint':'probe_fingerprint'}[_case], saved_revision=_alias(_before))
        try:
            review.validate(_draft, _contents, _copy)
        except ValueError:
            _blocked = True
        else:
            _blocked = False
        _after = review.saved(_draft)
        _ok = _blocked and bool(_after) and review.revision(_after) == _before
        _emit('probe_done', ok=_ok, saved_revision=_alias(review.revision(_after)) if _after else None)
        st.session_state['_qa_stale_probe_ok'] = _ok
if st.session_state.get('_qa_stale_probe_ok'):
    st.html('<span hidden data-qa-stale-probe="blocked-unchanged"></span>')

# These controls render the real UI once with a copied synthetic draft or
# source descriptor. Its returned draft is discarded and the original saved
# review is checked unchanged; no original bytes or approval are modified.
if _case in {'guard-scope', 'guard-sources'} and st.button('QA probe UI guard'):
    from dataclasses import replace
    from app.monthly_report_model import ReportPeriod
    _draft = st.session_state.get('draft')
    _contents = tuple(st.session_state.get('inspection_browser_evidence', ()))
    _value = review.saved(_draft)
    if _value and _contents:
        _before = review.revision(_value)
        _warnings_before = st.session_state.get('_qa_ui_guard_warnings', 0)
        _probe_draft, _probe_contents = _draft, _contents
        if _case == 'guard-scope':
            _probe_draft = replace(_draft, period=ReportPeriod(_draft.period.year + 1, _draft.period.month))
        else:
            _source = _contents[0].source
            _new_sha = ('e' if _source.sha256[0] == 'f' else 'f') + _source.sha256[1:]
            _changed = replace(_source, sha256=_new_sha)
            _probe_contents = (replace(_contents[0], source=_changed), *_contents[1:])
            _probe_draft = replace(_draft, sources=tuple(_changed if item.id == _source.id else item
                                                         for item in _draft.sources))
        _emit('ui_probe_scope' if _case == 'guard-scope' else 'ui_probe_sources', saved_revision=_alias(_before))
        with st.container():
            inspection_ui.render(_probe_draft, {b.key: b for b in _probe_draft.blocks},
                                 'qa_synthetic_guard_probe', _probe_contents, _probe_contents[0].source.id)
        _after = review.saved(_draft)
        _ok = (st.session_state.get('_qa_ui_guard_warnings', 0) > _warnings_before
               and bool(_after) and review.revision(_after) == _before)
        _emit('ui_probe_done', ok=_ok, saved_revision=_alias(review.revision(_after)) if _after else None)
        st.session_state['_qa_ui_guard_ok'] = _ok
if st.session_state.get('_qa_ui_guard_ok'):
    st.html('<span hidden data-qa-ui-guard="warning-unchanged"></span>')
