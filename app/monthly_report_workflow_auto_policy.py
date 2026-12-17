"""Contract-scoped opt-in for automatically adopting titled workflows."""
from dataclasses import dataclass
import re

from app import monthly_report_library as library
from app import monthly_report_workflow_standards as workflows


@dataclass(frozen=True)
class Policy:
    revision: int = 0
    enabled: bool = False
    baseline_period: str = ''


def load(contract):
    path = workflows._path(contract) / 'automatic-updates.json'
    if not path.exists():
        return Policy()
    try:
        value = library._read(path)
        if (value.get('schema') != 1 or value.get('contract') != workflows._contract(contract)
                or type(value.get('revision')) is not int or value['revision'] < 1
                or type(value.get('enabled')) is not bool
                or not isinstance(value.get('baseline_period'), str)
                or value['enabled'] and not re.fullmatch(r'20\d{2}-(?:0[1-9]|1[0-2])', value['baseline_period'])
                or not isinstance(value.get('actor'), str) or not value['actor']):
            raise ValueError('Invalid automatic workflow policy')
        return Policy(value['revision'], value['enabled'], value['baseline_period'])
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise library.LibraryError('Automatic workflow settings could not be read.') from exc


def set_enabled(contract, enabled, *, actor, expected_revision, confirmed, baseline_period=''):
    actor = library._confirmation(actor, confirmed)
    if type(enabled) is not bool or type(expected_revision) is not int or expected_revision < 0:
        raise library.LibraryError('Review the current automatic workflow setting first.')
    if enabled and not re.fullmatch(r'20\d{2}-(?:0[1-9]|1[0-2])', baseline_period or ''):
        raise library.LibraryError('Choose the latest report month before enabling automatic updates.')
    path = workflows._path(contract)
    with library._locked(path):
        current = load(contract)
        if current.revision != expected_revision:
            raise library.RevisionConflict('The automatic workflow setting changed. Review it again.')
        if current.enabled == enabled and (not enabled or current.baseline_period == baseline_period):
            return current
        value = {'schema': 1, 'contract': workflows._contract(contract), 'revision': current.revision + 1,
                 'enabled': enabled, 'baseline_period': baseline_period if enabled else current.baseline_period,
                 'actor': actor, 'saved_at': library._now()}
        raw = library._store_json_bytes(value)
        library._atomic_write(path / 'automatic-updates-history' / f"{value['revision']:08d}.json", raw)
        library._atomic_write(path / 'automatic-updates.json', raw)
        return Policy(value['revision'], enabled, value['baseline_period'])
