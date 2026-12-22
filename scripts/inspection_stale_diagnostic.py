"""Redacted helpers for an isolated synthetic inspection-binding observer."""
import os
import re

from scripts.inspection_acceptance_diagnostic import require_diagnostic_root

_ALIAS = re.compile(r'r[1-9][0-9]{0,2}\Z')
_LIMIT = 128


def require_stale_root(base):
    require_diagnostic_root(base)
    if os.environ.get('EPC_INSPECTION_STALE_DIAGNOSTIC') != '1':
        raise ValueError('The synthetic stale-binding diagnostic must be explicitly enabled.')


class Aliases:
    """Small per-session opaque revision aliases; never emit the inputs."""
    def __init__(self):
        self._values = {}

    def get(self, value):
        if not isinstance(value, str) or not value or len(value) > 128:
            return None
        if value not in self._values:
            if len(self._values) >= _LIMIT:
                return None
            self._values[value] = f'r{len(self._values) + 1}'
        return self._values[value]


def _bounded_count(value):
    if not isinstance(value, (list, tuple)):
        return None
    return min(len(value), _LIMIT)


def guard_comparison(bundle, current_scope, current_sources):
    """The pre-validation UI guard compares only scope and eligible triples."""
    if not isinstance(bundle, dict) or not isinstance(current_sources, (list, tuple)):
        return {}
    saved = bundle.get('sources')
    if not isinstance(saved, (list, tuple)):
        return {}
    return {'scope_equal': bundle.get('scope') == current_scope,
            'source_triples_equal': saved == current_sources,
            'saved_sources': _bounded_count(saved), 'current_sources': _bounded_count(current_sources),
            'counts_capped': len(saved) > _LIMIT or len(current_sources) > _LIMIT}


def comparison(bundle, current_scope, current_sources, current_fingerprint):
    """Compare exactly the three binding inputs, returning only booleans/counts."""
    if not isinstance(bundle, dict) or not isinstance(current_sources, (list, tuple)):
        return {}
    saved = bundle.get('sources')
    if not isinstance(saved, (list, tuple)):
        return {}
    return {
        'scope_equal': bundle.get('scope') == current_scope,
        'source_triples_equal': saved == current_sources,
        'proposal_fingerprint_equal': bundle.get('source_fingerprint') == current_fingerprint,
        'saved_sources': _bounded_count(saved),
        'current_sources': _bounded_count(current_sources),
        'counts_capped': len(saved) > _LIMIT or len(current_sources) > _LIMIT,
    }


_FIELDS = {
    'seq', 'session', 'revision', 'expected_revision', 'saved_revision', 'decisions', 'saved_sources', 'current_sources',
    'scope_equal', 'source_triples_equal', 'proposal_fingerprint_equal', 'counts_capped', 'pressed', 'decisions_capped',
    'confirmed', 'ok', 'comparison_available', 'guard_available',
}
_EVENTS = {'button_review', 'button_separate', 'begin_enter', 'begin_exit', 'separate_enter', 'separate_exit',
           'save_enter', 'save_exit', 'validate_enter', 'validate_exit', 'render_enter', 'render_exit', 'observation_limit', 'probe_scope',
           'render_guard_warning', 'validation_warning', 'ui_probe_scope', 'ui_probe_sources', 'ui_probe_done',
           'probe_sources', 'probe_fingerprint', 'probe_done'}
_ALIAS_FIELDS = {'revision', 'expected_revision', 'saved_revision'}
_BOOL_FIELDS = {'scope_equal', 'source_triples_equal', 'proposal_fingerprint_equal', 'counts_capped', 'decisions_capped',
                'pressed', 'confirmed', 'ok', 'comparison_available', 'guard_available'}


def record(event, **fields):
    """Whitelist finite types/keys so diagnostic output cannot contain input data."""
    if event not in _EVENTS or not set(fields) <= _FIELDS:
        raise ValueError('Unsupported synthetic observation')
    for key, value in fields.items():
        if key in _ALIAS_FIELDS:
            valid = value is None or (isinstance(value, str) and _ALIAS.fullmatch(value) is not None)
        elif key in _BOOL_FIELDS:
            valid = value is None or type(value) is bool
        else:
            valid = value is None or (type(value) is int and 0 <= value <= _LIMIT)
        if not valid:
            raise ValueError('Invalid synthetic observation value')
    return {'event': event, **fields}


def validate_browser_events(events):
    """Keep only the fixed, bounded browser gesture schema."""
    if not isinstance(events, list) or len(events) > 64:
        raise ValueError('Invalid synthetic browser observations')
    for event in events:
        if not isinstance(event, dict):
            raise ValueError('Invalid synthetic browser observation')
        if event == {'type': 'overflow'}:
            continue
        if (set(event) != {'type', 'phase', 'kind', 'trusted', 'disabled', 'stale', 'run'}
                or event['type'] not in {'pointerdown', 'pointerup', 'click'}
                or event['phase'] not in {'capture', 'bubble'}
                or event['kind'] not in {'review', 'separate', 'other'}
                or event['run'] not in {'running', 'notRunning', 'other'}
                or any(type(event[key]) is not bool for key in ('trusted', 'disabled', 'stale'))):
            raise ValueError('Invalid synthetic browser observation')
    return events
