"""Synthetic-fixture-only preview queue observations; never import in production.

Events carry opaque process-local scope-incarnation aliases and allowlisted counts/booleans,
never report fields, identifiers, fingerprints, paths or exception text.
They are observations, not scheduling or publication decisions.
"""
from __future__ import annotations

from concurrent.futures import Future
from collections import defaultdict, deque
import json
import math
import os
from pathlib import Path
from threading import Lock, Thread
import tempfile
from time import monotonic
from weakref import ref

from scripts.workspace_browser_observations import require_synthetic_root

MAX_SCOPES = 16
MAX_EVENTS = 512
MAX_SAMPLES = 32
MAX_SESSION_KEYS = 4096
SAMPLE_SECONDS = 5
MAX_SAMPLER_SECONDS = 1800
_lock = Lock()
_scopes = {}
_events = 0
_dropped = 0
_lost_observation = False
_event_log = []
_alias_serial = 0
_sampler_started = False


class _Scope:
    """Owned by synthetic session state, not retained by the process registry."""
    __slots__ = ('state', 'owner', 'identity', 'alias', 'future', 'serial', '__weakref__')

    def __init__(self, state, owner, identity, alias):
        self.state, self.owner, self.identity = state, owner, identity
        self.alias, self.future, self.serial = alias, None, 0


_BUSY = object()


def _process_queue():
    """Best-effort counts; never wait for the production admission lock."""
    from app.monthly_report_visible_queue import QUEUE
    condition = QUEUE._condition
    if not condition.acquire(blocking=False):
        return {'available': False}
    try:
        live = visible = 0
        for index, item in enumerate(QUEUE._waiting):
            if index >= 64:
                return {'available': True, 'depth': live, 'visible': visible, 'truncated': True}
            if not item.cancelled:
                live += 1
                visible += bool(item.preview)
        return {'available': True, 'depth': live, 'visible': visible, 'truncated': False}
    finally:
        condition.release()


def _scope(state):
    """Use weak registry entries so abandoned synthetic sessions can be freed."""
    global _alias_serial, _lost_observation
    key = id(state)
    owner, identity = state.get('owner'), state.get('report_identity')
    if not _lock.acquire(blocking=False):
        _lost_observation = True
        return _BUSY
    try:
        reference = _scopes.get(key)
        prior = reference() if reference else None
        if prior is not None and prior.state is state and prior.owner == owner and prior.identity == identity:
            return prior
        for expired in tuple(key for key, value in _scopes.items() if value() is None):
            del _scopes[expired]
        if prior is None and len(_scopes) >= MAX_SCOPES:
            return None
        _alias_serial += 1
        current = _Scope(state, owner, identity, f'{_alias_serial:016x}')
        # This synthetic-only marker lets the weak registry observe live
        # session state without retaining retired drafts/assets globally.
        state['_qa_preview_observer_scope'] = current
        _scopes[key] = ref(current)
        return current
    finally:
        _lock.release()


def _future_status(future):
    """A best-effort snapshot that never waits for the Future condition."""
    if not isinstance(future, Future):
        return {'available': False}
    condition = future._condition
    if not condition.acquire(blocking=False):
        return {'available': False}
    try:
        state = future._state
        if state not in ('PENDING', 'RUNNING', 'FINISHED', 'CANCELLED', 'CANCELLED_AND_NOTIFIED'):
            return {'available': False}
        outcome = None
        if state in ('CANCELLED', 'CANCELLED_AND_NOTIFIED'):
            outcome = 'cancelled'
        elif state == 'FINISHED':
            result = future._result
            outcome = ('exception' if future._exception is not None else
                       'busy' if isinstance(result, dict) and result.get('busy') else
                       'error' if isinstance(result, dict) and result.get('error') else
                       'success' if isinstance(result, dict) and result.get('ticket') else 'other')
        return {'available': True, 'running': state == 'RUNNING',
                'done': state in ('FINISHED', 'CANCELLED', 'CANCELLED_AND_NOTIFIED'),
                'outcome': outcome}
    finally:
        condition.release()


def snapshot(state):
    """Copy a bounded activity-only state, with no raw keys or values."""
    scope = _scope(state)
    if scope is _BUSY:
        return {'available': False, 'observer_busy': True}
    if scope is None:
        return {'available': False, 'scope_limit_reached': True}
    wanted = state.get('wanted', {}).get('activity')
    request = state.get('requests', {}).get('activity')
    cache = state.get('cache', {}).get('activity') or {}
    running = state.get('running')
    activity_running = isinstance(running, tuple) and len(running) >= 3 and running[0] == 'activity'
    future = running[2] if activity_running else None
    running_fingerprint = running[1] if activity_running else None
    now = monotonic()
    retry = state.get('retry_after', 0)
    # A contended observer lock loses evidence rather than delaying application
    # scheduling. Both flags are approximate process-local diagnostics.
    events_truncated = _dropped > 0 or _lost_observation
    future_status = _future_status(future)
    return {'available': True, 'scope_incarnation': scope.alias,
            'events_truncated': events_truncated,
            'process_queue': _process_queue(),
            'activity_wanted': wanted is not None,
            'activity_request_registered': isinstance(request, tuple),
            'activity_request_matches': bool(isinstance(request, tuple) and request and request[0] == wanted),
            'activity_queued': 'activity' in state.get('queue', {}),
            'activity_visible': state.get('visible', {}).get('activity') is True,
            'activity_running': activity_running,
            'activity_future_done': future_status.get('done'),
            'activity_future_running': future_status.get('running'),
            'activity_future_outcome': future_status.get('outcome'),
            'running_matches_wanted': running_fingerprint == wanted if activity_running else None,
            'running_generation_current': state.get('running_generation')
                == state.get('generations', {}).get('activity', 0) if activity_running else None,
            'activity_cache_matches': bool(cache) and cache.get('fingerprint') == wanted,
            'activity_cache_error': bool(cache.get('error')),
            'activity_last_good': bool(state.get('last_good', {}).get('activity')),
            'generation_matches_request': state.get('generations', {}).get('activity', 0)
                == state.get('request_generations', {}).get('activity'),
            'retry_remaining_ms': max(0, min(120000, round((retry - now) * 1000)))
                if isinstance(retry, (int, float)) and math.isfinite(retry) else None}


def session_snapshot(session):
    """Do not guess ownership if more than one Activity state is registered."""
    matches = []
    truncated = False
    for index, (key, value) in enumerate(session.items()):
        if index >= MAX_SESSION_KEYS:
            truncated = True
            break
        if (isinstance(key, str) and key.endswith('_ordered_previews')
                and isinstance(value, dict) and 'activity' in value.get('wanted', {})):
            matches.append(value)
            if len(matches) > 1:
                break
    if len(matches) != 1 or truncated:
        return {'available': False, 'ambiguous_scope': len(matches) > 1,
                'session_scan_truncated': truncated}
    return snapshot(matches[0])


def _emit(event, scope, **fields):
    global _events, _dropped, _lost_observation
    if not _lock.acquire(blocking=False):
        _lost_observation = True
        return
    try:
        if _events >= MAX_EVENTS:
            _dropped += 1
            return
        _events += 1
        sequence = _events
        _event_log.append({'event': event, 'scope_incarnation': scope.alias,
                           'event_sequence': sequence, 'monotonic_ms': round(monotonic() * 1000), **fields})
    finally:
        _lock.release()


def observe_after_advance(state):
    """Record registration/harvest without waiting for Future or I/O locks."""
    global _lost_observation
    scope = _scope(state)
    if scope is None or scope is _BUSY:
        return
    running = state.get('running')
    future = running[2] if isinstance(running, tuple) and len(running) >= 3 and running[0] == 'activity' else None
    if not _lock.acquire(blocking=False):
        _lost_observation = True
        return
    try:
        prior_ref = scope.future
        prior = prior_ref() if prior_ref is not None else None
        if future is prior and (future is not None or prior_ref is None):
            return
        scope.future = ref(future) if isinstance(future, Future) else None
        if isinstance(future, Future):
            scope.serial += 1
            serial = scope.serial
    finally:
        _lock.release()
    if prior_ref is not None:
        _emit('activity_harvest_or_replace', scope, prior_done=_future_status(prior).get('done'))
    if not isinstance(future, Future):
        return
    _emit('activity_future_registered', scope, worker_serial=serial,
          running=_future_status(future).get('running'))


def _sample_once(rings):
    """Sample only known synthetic scopes; a stale scope gets no new entry."""
    with _lock:
        tracked = tuple(scope for reference in _scopes.values() if (scope := reference()) is not None)
    for scope in tracked:
        try:
            entry = snapshot(scope.state)
        except Exception:
            entry = {'available': False, 'scope_incarnation': scope.alias}
        entry['monotonic_ms'] = round(monotonic() * 1000)
        alias = entry.get('scope_incarnation')
        if alias:
            ring = rings[alias]
            entry['history_truncated'] = (len(ring) == MAX_SAMPLES or
                                           bool(ring and ring[-1].get('history_truncated')))
            ring.append(entry)
    # Bound aliases even if one synthetic session repeatedly changes identity.
    evicted = False
    while len(rings) > MAX_SCOPES:
        del rings[next(iter(rings))]
        evicted = True
    return evicted


def _sample_process(base):
    """Write bounded diagnostic-only snapshots without a Streamlit callback."""
    from time import sleep
    rings = defaultdict(lambda: deque(maxlen=MAX_SAMPLES))
    deadline = monotonic() + MAX_SAMPLER_SECONDS
    target = Path(base) / 'qa-preview-server-observer.json'
    temporary = target.with_suffix('.tmp')
    scopes_truncated = False
    while monotonic() < deadline:
        scopes_truncated = _sample_once(rings) or scopes_truncated
        with _lock:
            events = list(_event_log)
            events_truncated = _dropped > 0 or _lost_observation
        payload = {'scope_limit': MAX_SCOPES, 'sample_limit': MAX_SAMPLES,
                   'sample_period_seconds': SAMPLE_SECONDS,
                   'scope_history_truncated': scopes_truncated,
                   'events_truncated': events_truncated, 'events': events,
                   'scopes': {alias: list(entries) for alias, entries in rings.items()}}
        try:
            temporary.write_text(json.dumps(payload, separators=(',', ':')), encoding='utf-8')
            os.replace(temporary, target)
        except OSError:
            # Failure to record diagnostics cannot cancel a preview.
            pass
        sleep(SAMPLE_SECONDS)


def install(base):
    """Install in explicitly enabled, marked disposable fixture only."""
    require_synthetic_root(base)
    if os.environ.get('EPC_MONTHLY_PREVIEW_SERVER_OBSERVER') != '1':
        raise ValueError('The synthetic preview observer is not enabled.')
    root = Path(base).resolve()
    if root.parent != Path(tempfile.gettempdir()).resolve() or not root.name.startswith('qa491'):
        raise ValueError('The synthetic preview observer requires a dedicated temporary root.')
    global _sampler_started, _lost_observation
    if not _lock.acquire(blocking=False):
        _lost_observation = True
        return
    try:
        start_sampler = not _sampler_started
        _sampler_started = True
    finally:
        _lock.release()
    if start_sampler:
        try:
            Thread(target=_sample_process, args=(root,), daemon=True,
                   name='qa-preview-observer').start()
        except RuntimeError:
            # Failed diagnostic startup must not prevent the report workflow.
            _sampler_started = False
            _lost_observation = True
    from functools import wraps
    from app import monthly_report_section_preview_ui as preview
    original = preview._advance_preview_queue
    if getattr(original, '_qa_server_observer', False):
        return
    @wraps(original)
    def observed(state):
        try:
            return original(state)
        finally:
            try:
                observe_after_advance(state)
            except Exception:
                # A diagnostic must not change preview scheduling or mask the
                # application's own exception. Do not print exception content.
                pass
    observed._qa_server_observer = True
    preview._advance_preview_queue = observed
