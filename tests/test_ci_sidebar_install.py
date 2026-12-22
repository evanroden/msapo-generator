"""Bounded sidebar setup retains trusted packages and both browser journeys."""
from pathlib import Path

import pytest


WORKFLOW = Path('.github/workflows/mobile-sidebar.yml')
INSTALL = """      - name: Install locked application and touch browser runtimes
        timeout-minutes: 45
        run: |
          sudo python3 scripts/ci_ubuntu_mirror_priority.py
          sudo apt-get update -qq
          sudo apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc
          python -m pip install -r requirements-dev.lock
          python scripts/patch_streamlit_frontend.py
          python -m pip install playwright==1.58.0
          python -m playwright install --with-deps chromium webkit
"""
TESTS = """      - name: Regression tests for sidebar, directory, and application
        timeout-minutes: 12
        run: |
          python -m pytest -q tests/test_sidebar_navigation.py tests/test_monthly_report_directory_sidebar.py tests/test_web_ui_app.py
      - name: Real synthetic Monthly, purchase-order and expense touch hit tests
        timeout-minutes: 27
        run: |
          python scripts/ci_native_test_budget.py --minutes 26 <<'NATIVE_TEST'
          python scripts/qa_mobile_sidebar.py
          NATIVE_TEST
"""


def validate(text):
    assert text.count(INSTALL) == text.count(TESTS) == 1
    assert text.index(INSTALL) < text.index(TESTS)
    assert 'uses: actions/cache@v4' not in text
    assert 'Dir::Cache::Archives' not in text
    assert 'continue-on-error' not in text
    assert '    timeout-minutes: 90\n' in text
    for path in ('scripts/ci_ubuntu_mirror_priority.py',
                 'tests/test_ci_ubuntu_mirror_priority.py',
                 'tests/test_ci_sidebar_install.py'):
        assert text.count(f"      - '{path}'\n") == 2


def test_sidebar_install_and_test_contract():
    validate(WORKFLOW.read_text())


@pytest.mark.parametrize(('old', 'new'), [
    ('sudo apt-get update -qq', 'sudo apt-get update --allow-unauthenticated'),
    ('sudo apt-get install -y --no-install-recommends',
     'sudo apt-get install -y --allow-unauthenticated --no-install-recommends'),
    ('sudo python3 scripts/ci_ubuntu_mirror_priority.py', 'true'),
    ('python -m playwright install --with-deps chromium webkit',
     'python -m playwright install chromium'),
    ('        timeout-minutes: 45', '        uses: actions/cache@v4\n        timeout-minutes: 45'),
    ('        timeout-minutes: 45', '        continue-on-error: true\n        timeout-minutes: 45'),
    ('python scripts/qa_mobile_sidebar.py', 'true'),
    ('--minutes 26', '--minutes 30'),
])
def test_sidebar_setup_and_tests_fail_closed_on_mutation(old, new):
    text = WORKFLOW.read_text()
    assert old in text
    with pytest.raises(AssertionError):
        validate(text.replace(old, new, 1))
