"""Diagnostics refuse unmarked or non-disposable report storage."""
import tempfile
from pathlib import Path

import pytest

from scripts.inspection_acceptance_diagnostic import require_diagnostic_root, validate_observations


WORKFLOW = Path('.github/workflows/inspection-acceptance-diagnostic.yml')
SETUP = """      - name: Install locked synthetic test tools
        timeout-minutes: 45
        run: |
          sudo python3 scripts/ci_ubuntu_mirror_priority.py
          sudo apt-get update -qq
          sudo apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc fonts-dejavu-core fonts-crosextra-carlito fonts-crosextra-caladea
          python -m pip install -r requirements-dev.lock playwright==1.58.0
          python scripts/patch_streamlit_frontend.py
          python scripts/patch_streamlit_date_input.py
          python -m playwright install --with-deps chromium webkit
          python -m pytest -q tests/test_inspection_acceptance_diagnostic.py
"""
JOURNEY = """      - name: Run the existing uninstrumented inspection journey
        timeout-minutes: 11
        run: |
          python scripts/ci_native_test_budget.py --minutes 10 <<'NATIVE_TEST'
          python scripts/qa_inspection_review_browser.py
          NATIVE_TEST
"""
OBSERVER = """      - name: Observe normal and controlled synthetic acceptance
        if: ${{ !cancelled() }}
        timeout-minutes: 8
        run: python scripts/qa_inspection_acceptance_diagnostic.py
"""


def validate_workflow(text):
    assert text.count(SETUP) == text.count(JOURNEY) == text.count(OBSERVER) == 1
    assert text.index(SETUP) < text.index(JOURNEY) < text.index(OBSERVER)
    assert '    timeout-minutes: 75\n' in text
    assert '      - \'tests/test_inspection_acceptance_diagnostic.py\'\n' in text
    assert 'uses: actions/cache@v4' not in text
    assert 'Dir::Cache::Archives' not in text
    assert 'continue-on-error' not in text
    assert "if: always()" in text and 'if-no-files-found: error' in text


def test_ci_setup_retains_trust_and_both_inspection_controls():
    validate_workflow(WORKFLOW.read_text())


@pytest.mark.parametrize(('old', 'new'), [
    ('sudo python3 scripts/ci_ubuntu_mirror_priority.py', 'true'),
    ('sudo apt-get update -qq', 'sudo apt-get update --allow-unauthenticated'),
    ('sudo apt-get install -y --no-install-recommends',
     'sudo apt-get install -y --allow-unauthenticated --no-install-recommends'),
    ('python -m playwright install --with-deps chromium webkit',
     'python -m playwright install chromium'),
    ('python scripts/qa_inspection_review_browser.py', 'true'),
    ('python scripts/qa_inspection_acceptance_diagnostic.py', 'true'),
    ('--minutes 10', '--minutes 11'),
    ('        timeout-minutes: 45', '        uses: actions/cache@v4\n        timeout-minutes: 45'),
    ('        timeout-minutes: 45', '        continue-on-error: true\n        timeout-minutes: 45'),
    ('if-no-files-found: error', 'if-no-files-found: warn'),
])
def test_ci_setup_rejects_weakened_trust_or_test_gates(old, new):
    text = WORKFLOW.read_text()
    assert old in text
    with pytest.raises(AssertionError):
        validate_workflow(text.replace(old, new, 1))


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
