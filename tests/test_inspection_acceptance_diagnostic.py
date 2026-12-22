"""Diagnostics refuse unmarked or non-disposable report storage."""
import tempfile

import pytest

from scripts.inspection_acceptance_diagnostic import require_diagnostic_root
from scripts.qa_inspection_acceptance_diagnostic import validate_observations


def test_diagnostics_require_all_fixture_flags_and_a_marked_temporary_root(tmp_path, monkeypatch):
    root = tmp_path / 'inspection-diagnostic-fixture'
    root.mkdir()
    monkeypatch.setattr(tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_INSPECTION_REVIEW_FIXTURE', '1')
    monkeypatch.setenv('EPC_INSPECTION_DIAGNOSTIC', '1')
    with pytest.raises(ValueError):
        require_diagnostic_root(root)
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    require_diagnostic_root(root)
    for key in ('EPC_DATA_DIR', 'EPC_MONTHLY_DOM_FIXTURE', 'EPC_INSPECTION_REVIEW_FIXTURE', 'EPC_INSPECTION_DIAGNOSTIC'):
        with monkeypatch.context() as missing:
            missing.delenv(key)
            with pytest.raises(ValueError):
                require_diagnostic_root(root)
    other = tmp_path / 'real-data'
    other.mkdir()
    (other / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1')
    monkeypatch.setenv('EPC_DATA_DIR', str(other))
    with pytest.raises(ValueError):
        require_diagnostic_root(other)


def test_observer_rejects_missing_events_wrong_revision_and_inactive_hold():
    revision = 'a' * 16
    events = [dict(type=kind, phase='capture', trusted=True,
                   target={'kind': 'accept', 'count': 2, 'revision': revision})
              for kind in ('pointerdown', 'pointerup', 'click')]
    records = [dict(event='hold_start'), dict(event='button', pressed=True, revision=revision),
               dict(event='accept_enter', revision=revision + 'b' * 48, groups=2, confirmed=True),
               dict(event='accept_return', decisions=2), dict(event='hold_end')]
    validate_observations(events, records, 2, True)
    with pytest.raises(AssertionError):
        validate_observations(events[:-1], records, 2, True)
    with pytest.raises(AssertionError):
        validate_observations(events, [dict(record, revision='c' * 64)
                                       if record['event'] == 'accept_enter' else record
                                       for record in records], 2, True)
    with pytest.raises(AssertionError):
        validate_observations(events, [records[-1], *records[:-1]], 2, True)
