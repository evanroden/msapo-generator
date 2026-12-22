"""The warning-route CI setup retains trust and all test gates."""
from pathlib import Path
import re

import pytest


WORKFLOW = Path('.github/workflows/monthly-warning-routes.yml')
INSTALL = """      - name: Install locked app, real office rendering and both native browsers
        timeout-minutes: 45
        run: |
          sudo python3 scripts/ci_ubuntu_mirror_priority.py
          sudo apt-get update
          sudo apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc fonts-liberation
          python -m pip install -r requirements-dev.lock playwright==1.58.0
          python scripts/patch_streamlit_frontend.py
          python scripts/patch_streamlit_date_input.py
          python -m playwright install --with-deps chromium webkit
"""


def validate(text):
    assert text.count(INSTALL) == 1
    assert text.index(INSTALL) < text.index('      - name: Exact routes and financial output gates')
    assert 'uses: actions/cache@v4' not in text
    assert 'Dir::Cache::Archives' not in text
    assert 'continue-on-error' not in text
    assert '    timeout-minutes: 110\n' in text
    for path in ('scripts/ci_ubuntu_mirror_priority.py',
                 'tests/test_ci_ubuntu_mirror_priority.py',
                 'tests/test_ci_warning_install.py'):
        assert text.count(f"      - '{path}'\n") == 2


def test_setup_retains_package_trust_and_gates():
    validate(WORKFLOW.read_text())


def test_warning_job_reserves_time_for_all_capped_steps_and_setup():
    text = WORKFLOW.read_text()
    job = re.search(r'^    timeout-minutes: (\d+)$', text, re.M)
    steps = [int(value) for value in re.findall(r'^        timeout-minutes: (\d+)$', text, re.M)]
    assert job is not None and steps == [45, 10, 2, 35, 9, 3]
    # Checkout, tool setup and teardown have no individual caps here. Reserve
    # five minutes in addition to every capped stage, rather than claiming a
    # hard bound for those uncapped operations.
    assert int(job.group(1)) >= sum(steps) + 5


@pytest.mark.parametrize(('old', 'new'), [
    ('sudo apt-get update', 'sudo apt-get update --allow-unauthenticated'),
    ('sudo apt-get install -y --no-install-recommends',
     'sudo apt-get install -y --allow-unauthenticated --no-install-recommends'),
    ('sudo python3 scripts/ci_ubuntu_mirror_priority.py', 'true'),
    ('python -m playwright install --with-deps chromium webkit',
     'python -m playwright install chromium'),
    ('        timeout-minutes: 45', '        timeout-minutes: 90'),
    ('        timeout-minutes: 45', '        uses: actions/cache@v4\n        timeout-minutes: 45'),
    ('        timeout-minutes: 45', '        continue-on-error: true\n        timeout-minutes: 45'),
])
def test_rejects_untrusted_or_weakened_setup(old, new):
    text = WORKFLOW.read_text()
    assert old in text
    with pytest.raises(AssertionError):
        validate(text.replace(old, new, 1))
