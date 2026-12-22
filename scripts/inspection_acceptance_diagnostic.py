"""Safety gate for the disposable inspection acceptance diagnostic fixture."""
import os
from pathlib import Path
import tempfile

from scripts.workspace_browser_observations import require_synthetic_root


def require_diagnostic_root(base):
    root = Path(base).resolve()
    if (os.environ.get('EPC_INSPECTION_DIAGNOSTIC') != '1'
            or os.environ.get('EPC_INSPECTION_REVIEW_FIXTURE') != '1'
            or root.parent != Path(tempfile.gettempdir()).resolve()
            or not root.name.startswith('inspection-diagnostic-')):
        raise ValueError('Inspection diagnostics require a dedicated disposable synthetic root.')
    require_synthetic_root(root)


def validate_observations(events, records, expected, controlled):
    """Reject missing instrumentation; never infer the cause of a lost click."""
    captured = [event for event in events if event.get('phase') == 'capture' and event.get('trusted')]
    assert {'pointerdown', 'pointerup', 'click'} <= {event.get('type') for event in captured}
    clicks = [event for event in captured if event.get('type') == 'click'
              and event.get('target', {}).get('kind') == 'accept'
              and event['target'].get('count') == expected]
    assert len(clicks) == 1
    revision = clicks[0]['target'].get('revision', '')
    assert len(revision) == 16
    assert any(record.get('event') == 'button' and record.get('pressed') is True
               and record.get('revision') == revision for record in records)
    entries = [index for index, record in enumerate(records)
               if record.get('event') == 'accept_enter'
               and record.get('revision', '').startswith(revision)
               and record.get('groups') == expected and record.get('confirmed') is True]
    assert len(entries) == 1
    entry = entries[0]
    assert any(record.get('event') == 'accept_return' and record.get('decisions') == expected
               for record in records[entry + 1:])
    if controlled:
        assert any(record.get('event') == 'hold_start' for record in records[:entry])
        assert not any(record.get('event') == 'hold_end' for record in records[:entry])
