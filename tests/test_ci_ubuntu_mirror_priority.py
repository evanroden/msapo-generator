"""No network or system mutation: validate the hosted runner mirror transform."""
from pathlib import Path
import re
import shlex

import pytest

from scripts import ci_ubuntu_mirror_priority as mirror


ORIGINAL = ''.join(f'{uri}\tpriority:{priority}\n' for uri, priority in mirror.ORIGINAL.items())
PREFERRED = ''.join(f'{uri}\tpriority:{priority}\n' for uri, priority in mirror.PREFERRED.items())


def test_only_priority_digits_change_and_reapplication_is_noop():
    assert mirror.prefer_official_archive(ORIGINAL) == PREFERRED
    assert mirror.prefer_official_archive(PREFERRED) == PREFERRED
    strip_priority = lambda value: re.sub(r'priority:[1-3]', 'priority:X', value)
    assert strip_priority(ORIGINAL) == strip_priority(PREFERRED)


@pytest.mark.parametrize('source', [
    ORIGINAL.rstrip('\n'),
    ORIGINAL.replace('\n', '\r\n'),
    '# Runner mirrors\n\n' + ORIGINAL,
    ''.join(reversed(ORIGINAL.splitlines(keepends=True))),
])
def test_comments_line_endings_and_order_are_preserved(source):
    result = mirror.prefer_official_archive(source)
    assert re.sub(r'priority:[1-3]', 'priority:X', source) == re.sub(r'priority:[1-3]', 'priority:X', result)
    assert mirror.prefer_official_archive(result) == result


@pytest.mark.parametrize('source', [
    '', ORIGINAL.splitlines(keepends=True)[0],
    ORIGINAL + ORIGINAL.splitlines(keepends=True)[0],
    ORIGINAL + 'https://untrusted.invalid/ubuntu/\tpriority:1\n',
    ORIGINAL.replace('https://archive.ubuntu.com/', 'http://archive.ubuntu.com/'),
    ORIGINAL.replace('https://archive.ubuntu.com/', 'https://archive.ubuntu.com.evil.invalid/'),
    ORIGINAL.replace('priority:1', 'priority:0'),
    ORIGINAL.replace('priority:1', 'priority:2'),
    ORIGINAL.replace('priority:1', 'priority:1 trusted:yes'),
    ORIGINAL.replace('priority:1', 'priority:1 type:deb'),
    ORIGINAL.replace('\tpriority:', ' priority:'),
])
def test_unknown_configuration_fails_before_write(source, tmp_path, monkeypatch):
    target = tmp_path / 'apt-mirrors.txt'
    target.write_text(source)
    monkeypatch.setattr(mirror, 'MIRROR_FILE', target)
    with pytest.raises(ValueError):
        mirror.main()
    assert target.read_text() == source


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_main_changes_only_mirror_file_preserves_mode_and_is_idempotent(tmp_path, monkeypatch, newline):
    target = tmp_path / 'apt-mirrors.txt'
    target.write_bytes(ORIGINAL.replace('\n', newline).encode())
    target.chmod(0o640)
    other = tmp_path / 'ubuntu.sources'
    other.write_text('existing suite, key and signature settings')
    monkeypatch.setattr(mirror, 'MIRROR_FILE', target)
    mirror.main()
    mirror.main()
    assert target.read_bytes() == PREFERRED.replace('\n', newline).encode()
    assert target.stat().st_mode & 0o777 == 0o640
    assert other.read_text() == 'existing suite, key and signature settings'


def test_symlink_is_rejected_without_mutating_target(tmp_path, monkeypatch):
    target = tmp_path / 'actual'
    target.write_text(ORIGINAL)
    link = tmp_path / 'apt-mirrors.txt'
    link.symlink_to(target)
    monkeypatch.setattr(mirror, 'MIRROR_FILE', link)
    with pytest.raises(ValueError):
        mirror.main()
    assert target.read_text() == ORIGINAL


def test_each_native_setup_prefers_existing_mirror_before_dependency_fetch():
    workflow = Path('.github/workflows/adaptive-workspaces.yml').read_text()
    for name in ('literal-labels', 'synthetic-progress-photos', 'synthetic-history', 'synthetic-dom', 'training-date'):
        section = workflow.split(f'\n  {name}:', 1)[1]
        section = re.split(r'^  [a-z][a-z-]+:', section, maxsplit=1, flags=re.MULTILINE)[0]
        command = 'sudo python3 scripts/ci_ubuntu_mirror_priority.py'
        assert section.count(command) == 1
        assert section.index(command) < section.index('python -m playwright install --with-deps')
        if 'sudo apt-get update' in section:
            assert section.index(command) < section.index('sudo apt-get update')
    events = re.split(r'^  (pull_request|push):\n', workflow.split('\npermissions:', 1)[0], flags=re.MULTILINE)
    for paths in events[2::2]:
        assert "      - 'scripts/ci_ubuntu_mirror_priority.py'" in paths
        assert "      - 'tests/test_ci_ubuntu_mirror_priority.py'" in paths


def test_browser_harness_installs_restore_caches_with_consistent_playwright_version():
    """Slow apt mirrors must not eat the install budget: caches restore first.

    Adaptive run 46736383420: install steps timed out at ~100 kB/s mirror
    draws before any test ran, failing every step on missing browsers.
    Every in-scope browser-harness job restores the Playwright and apt
    caches before installing, the cache key pins the exact Playwright
    version the install step requests, the apt cache is wired before any
    fetch, and the cold-cache install allowance is 45 minutes.
    """
    workflows = ('adaptive-workspaces', 'fixture-cleanup', 'native-capital-row-cards',
                 'monthly-simplicity', 'monthly-period-first-paint')
    jobs = 0
    for name in workflows:
        text = Path(f'.github/workflows/{name}.yml').read_text()
        versions = set(re.findall(r'playwright==(\d+\.\d+\.\d+)', text))
        keys = set(re.findall(r'key: ms-playwright-ubuntu-24\.04-(\d+\.\d+\.\d+)-chromium-webkit-v1', text))
        assert versions and versions == keys, name
        lanes = re.split(r'^  [a-z][a-z-]+:\n', text.split('\njobs:', 1)[1], flags=re.MULTILINE)[1:]
        for lane in lanes:
            if 'playwright install --with-deps' not in lane:
                continue
            jobs += 1
            assert lane.count('uses: actions/cache@v4') == 2
            assert lane.count('key: ms-playwright-ubuntu-24.04-') == 1
            assert lane.count('key: apt-archives-ubuntu-24.04-') == 1
            assert lane.count('        timeout-minutes: 45\n') == 1
            install = lane.index('- name: Install')
            assert lane.index('Restore Playwright browser cache') < install
            assert lane.index('Restore apt package cache') < install
            assert lane.count('mkdir -p ~/.cache/apt-archives/partial') == 1
            assert lane.index('mkdir -p ~/.cache/apt-archives/partial') < lane.index('playwright install --with-deps')
    assert jobs == 18


def test_pytest_renderer_setup_is_bounded_and_preserves_packages_and_trust():
    workflow = Path('.github/workflows/tests.yml').read_text()
    job = workflow.split('\n  pytest:', 1)[1].split('\n  pytest-shards:', 1)[0]
    shards = workflow.split('\n  pytest-shards:', 1)[1].split('\n  container:', 1)[0]
    for lane in (job, shards):
        setup = lane.split('      - name: Install document renderers\n', 1)[1]
        setup = setup.split('      - uses: actions/setup-python@v5', 1)[0]
        assert '        timeout-minutes: 20\n' in setup
        assert not re.search(r'^        if:', setup, flags=re.MULTILINE)
        command = setup.split('        run: |\n', 1)[1]
        assert shlex.split(command.replace('\\\n', '')) == [
            'sudo', 'python3', 'scripts/ci_ubuntu_mirror_priority.py',
            'sudo', 'apt-get', 'update',
            'sudo', 'apt-get', 'install', '-y', '--no-install-recommends',
            'libreoffice-writer', 'libreoffice-calc', 'tesseract-ocr', 'fontconfig',
            'fonts-dejavu-core', 'fonts-dejavu-extra', 'fonts-liberation',
            'fonts-crosextra-carlito', 'fonts-crosextra-caladea', 'fonts-texgyre',
            'fonts-opensymbol', 'fonts-urw-base35',
        ]
    assert '    timeout-minutes: 180\n' in job
    assert 'continue-on-error' not in job
    assert '          python runtime/check_renderer.py\n' in job
    # PRs run only the affected tests (scripts/ci_select_tests.py writes
    # the selected files; an empty file means the full suite). The command
    # is still pinned exactly -- only the selection file was added.
    assert '        run: python -m pytest -q --junitxml=test-results.xml $(cat selected-tests.txt)\n' in job
    assert '      - name: Select tests for this event\n' in job
    select = job.split('      - name: Select tests for this event\n', 1)[1]
    select = select.split('      - ', 1)[0]
    assert 'scripts/ci_select_tests.py' in select
    assert '--event "${{ github.event_name }}"' in select
    assert '--base "${{ github.event.pull_request.base.sha }}"' in select
    assert '--out selected-tests.txt' in select
    assert not re.search(r'^        if:', select, flags=re.MULTILINE)
    for name in ('Validate environment and Python sources', 'Run tests'):
        step = job.split(f'      - name: {name}\n', 1)[1]
        step = step.split('      - ', 1)[0]
        assert not re.search(r'^        if:', step, flags=re.MULTILINE)
