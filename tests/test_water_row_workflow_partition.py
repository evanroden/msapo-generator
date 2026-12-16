"""Exact mandatory relocation; no acceptance command or original gate is lost."""
from pathlib import Path
import hashlib
import re
import pytest

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_JOB = "  water-row-output:\n    runs-on: ubuntu-24.04\n    # Saved Water and row outputs have independent bounded workload.\n    # DOM25 + fresh Water8 + saved Water/rows8 = 41 native minutes total.\n    timeout-minutes: 15\n    steps:\n      - uses: actions/checkout@v4\n        with:\n          fetch-depth: 2\n      - uses: actions/setup-python@v5\n        with:\n          python-version: '3.12'\n          cache: pip\n          cache-dependency-path: requirements-dev.lock\n      - uses: actions/setup-node@v4\n        with:\n          node-version: '22'\n      - name: Install locked app and saved Water/row browser harness\n        timeout-minutes: 5\n        run: |\n          sudo python3 scripts/ci_ubuntu_mirror_priority.py\n          sudo apt-get update -qq\n          sudo apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc\n          python -m pip install -r requirements-dev.lock\n          python scripts/patch_streamlit_frontend.py\n          python -m pip install playwright==1.58.0\n          python -m playwright install --with-deps chromium webkit\n      - name: Apply exact locked scalar date compatibility repair\n        timeout-minutes: 9\n        run: |\n          python scripts/ci_native_test_budget.py --minutes 8 <<'NATIVE_TEST'\n          python scripts/patch_streamlit_date_input.py\n          NATIVE_TEST\n      - name: Water page management across desktop and narrow browser with actual output\n        if: ${{ !cancelled() }}\n        env:\n          EPC_MONTHLY_WATER_TASK: '1'\n        timeout-minutes: 9\n        run: |\n          python scripts/ci_native_test_budget.py --minutes 8 <<'NATIVE_TEST'\n          python scripts/qa_water_page_journey.py\n          NATIVE_TEST\n      - name: Native proposal and onsite row editing with actual output\n        if: ${{ !cancelled() }}\n        env:\n          EPC_MONTHLY_ROW_TASK: '1'\n        timeout-minutes: 9\n        run: |\n          python scripts/ci_native_test_budget.py --minutes 8 <<'NATIVE_TEST'\n          python scripts/qa_report_row_cards.py\n          NATIVE_TEST\n      - name: Preserve saved Water and row output evidence including first failures\n        if: always()\n        timeout-minutes: 2\n        uses: actions/upload-artifact@v4\n        with:\n          name: water-row-output-browser-evidence-${{ github.run_attempt }}\n          path: |\n            test-artifacts/water-page-journey/\n            test-artifacts/report-row-cards/\n          retention-days: 7\n          if-no-files-found: error\n\n"
ORIGINAL_WORKFLOW_SHA256 = '93cb2a0a6e15697491bdd4ec857f6a9d23da0ddade28c88f4f4ecac1bca4d9d3'
COMMANDS = ('qa_water_page_journey.py', 'qa_report_row_cards.py')

def _before_compact_portrait_additions(text):
    """Reverse only the exact additive Duo checks; retain every old gate byte."""
    trigger = "      - 'scripts/qa_duo_compact_portrait.py'\n"
    if trigger not in text:
        return text
    assert text.count(trigger) == 2
    text = text.replace(trigger, '')
    step = ('      - name: Synthetic WebKit compact navigation and open portrait\n'
            '        timeout-minutes: 3\n'
            '        run: python scripts/qa_duo_compact_portrait.py\n')
    assert text.count(step) == 1
    text = text.replace(step, '')
    upload = ('          path: |\n'
              '            test-artifacts/workflow-shell-width/\n'
              '            test-artifacts/duo-compact-portrait/\n')
    assert text.count(upload) == 1
    return text.replace(upload, '          path: test-artifacts/workflow-shell-width/\n')


def _before_system_appearance_additions(text):
    trigger = "      - 'scripts/qa_system_appearance.py'\n      - 'tests/test_system_appearance.py'\n      - '.streamlit/config.toml'\n"
    if trigger not in text:
        return text
    assert text.count(trigger) == 2
    text = text.replace(trigger, '')
    step = ('      - name: Automatic system light and dark appearance\n'
            '        timeout-minutes: 4\n'
            '        run: python scripts/qa_system_appearance.py\n')
    assert text.count(step) == 1
    text = text.replace(step, '')
    artifact = '            test-artifacts/system-appearance/\n'
    assert text.count(artifact) == 1
    return text.replace(artifact, '')


_INSTALL_RESILIENCE_LANES = {
    # lane: (apt cache set, new job timeout, original job timeout, original install timeout)
    'preview-first-paint': ('deps', 55, 30, 20),
    'synthetic-work-order-rows': ('lo-full', 70, 45, 20),
    'literal-labels': ('deps', 70, 45, 20),
    'import-picture-alt': ('deps', 55, 30, 20),
    'synthetic-progress-photos': ('lo-writer', 70, 45, 20),
    'synthetic-history': ('lo-writer', 75, 50, 20),
    'cover-first-display': ('lo-full', 70, 45, 20),
    'synthetic-dom': ('lo-writer-calc', 92, 67, 20),
    'water-row-output': ('lo-writer-calc', 60, 15, 5),
    'fresh-water': ('lo-writer-calc', 60, 15, 5),
    'synthetic-contact': ('lo-writer-calc', 70, 45, 20),
    'training-date': ('lo-writer-calc', 75, 50, 20),
    'monthly-site-geometry': ('deps', 65, 40, 20),
    'workflow-shell-width': ('deps', 75, 50, 20),
}

_PLAYWRIGHT_CACHE_STEP = (
    '      - name: Restore Playwright browser cache\n'
    '        uses: actions/cache@v4\n'
    '        with:\n'
    '          path: ~/.cache/ms-playwright\n'
    '          key: ms-playwright-ubuntu-24.04-1.58.0-chromium-webkit-v1\n'
)


def _apt_cache_step(apt_set):
    return (
        '      - name: Restore apt package cache\n'
        '        uses: actions/cache@v4\n'
        '        with:\n'
        '          path: ~/.cache/apt-archives\n'
        f"          key: apt-archives-ubuntu-24.04-{apt_set}-${{{{ hashFiles('.github/workflows/*.yml') }}}}\n"
        '          restore-keys: |\n'
        f'            apt-archives-ubuntu-24.04-{apt_set}-\n'
        '            apt-archives-ubuntu-24.04-\n'
    )


_APT_CACHE_WIRING = (
    '          mkdir -p ~/.cache/apt-archives/partial\n'
    '          printf \'Dir::Cache::Archives "%s/.cache/apt-archives";\\n\' "$HOME" | sudo tee /etc/apt/apt.conf.d/99msapo-apt-cache >/dev/null\n'
)


def before_install_resilience(text):
    """Reverse only the exact install-cache additions, restoring prior bytes.

    Slow-mirror evidence (Adaptive run 46736383420): install steps timed out
    at ~100 kB/s mirror draws before any test ran, failing every step on
    missing browsers. Each browser-harness job now restores the Playwright
    and apt caches before installing and allows 45 minutes for a cold-cache
    install; job timeouts rose by the install delta (synthetic-dom 67->92
    on the budget-patch base, so the budget reversal below still applies).
    Reversing exactly those additions must reproduce the pre-resilience
    workflow byte for byte; any weakened cache key, timeout, or lane set
    is rejected here.
    """
    head, sep, rest = text.partition('jobs:\n')
    assert sep
    lanes, order = {}, []
    for part in re.split(r'(?=^  [a-z][a-z-]+:\n)', rest, flags=re.M):
        if not part.strip():
            continue
        name = re.match(r'  ([\w-]+):', part).group(1)
        assert name not in lanes, f'duplicate lane {name}'
        lanes[name] = part
        order.append(name)
    assert set(lanes) == set(_INSTALL_RESILIENCE_LANES), (
        f'lane set changed: {sorted(set(lanes) ^ set(_INSTALL_RESILIENCE_LANES))}')
    for name, (apt_set, new_job, old_job, old_install) in _INSTALL_RESILIENCE_LANES.items():
        lane = lanes[name]
        assert lane.count(_PLAYWRIGHT_CACHE_STEP) == 1, name
        assert lane.count(_apt_cache_step(apt_set)) == 1, name
        assert lane.count(_APT_CACHE_WIRING) == 1, name
        assert lane.count('        timeout-minutes: 45\n') == 1, name
        assert lane.count(f'    timeout-minutes: {new_job}\n') == 1, name
        lane = lane.replace(_PLAYWRIGHT_CACHE_STEP, '')
        lane = lane.replace(_apt_cache_step(apt_set), '')
        lane = lane.replace(_APT_CACHE_WIRING, '')
        lane = lane.replace('        timeout-minutes: 45\n', f'        timeout-minutes: {old_install}\n')
        lane = lane.replace(f'    timeout-minutes: {new_job}\n', f'    timeout-minutes: {old_job}\n')
        lanes[name] = lane
    return head + sep + ''.join(lanes[name] for name in order)


def before_dom_runtime_allowance(text):
    """Reverse only the exact 7-minute aggregate increase, with command caps intact.

    Slow-runner evidence (Adaptive run 46736383420): synthetic-dom's native
    steps cumulated ~23m16s before the final About step (~2m48s), exhausting
    the 26-minute aggregate deadline during that step on two attempts. The
    aggregate deadline rises to 32 minutes; every per-command cap stays 25
    and the job timeout rises by the same formula (20 setup + 32 + 15).
    """
    start = text.index('  synthetic-dom:\n')
    boundary = re.search(r'\n  [a-z][a-z-]+:', text[start + 1:])
    assert boundary is not None
    end = start + 1 + boundary.start()
    lane = text[start:end]
    changed = '--minutes 32 --command-minutes 25'
    assert lane.count(changed) == 15
    assert '--minutes 25' not in lane
    assert lane.count('    timeout-minutes: 67\n') == 1
    assert lane.count('        timeout-minutes: 26\n') == 15
    lane = lane.replace(changed, '--minutes 25')
    lane = lane.replace('    timeout-minutes: 67\n', '    timeout-minutes: 60\n')
    return text[:start] + lane + text[end:]


EDIT_FLUSH_TRIGGER_LINES = (
    "      - 'scripts/streamlit_dataframe_edit_flush.py'\n",
    "      - 'tests/test_streamlit_dataframe_edit_flush.py'\n",
    "      - 'tests/dataframe_edit_flush_test.cjs'\n",
)


def _before_dataframe_edit_flush_triggers(text):
    """Reverse the three #1619 paths in each event without changing any jobs."""
    for event in ('pull_request', 'push'):
        match = re.search(
            rf"^  {event}:\n(?:    branches: [^\n]+\n)?    paths:\n"
            r"((?:      [^\n]+\n)+)",
            text,
            flags=re.M,
        )
        assert match is not None, f'Missing {event} path filters'
        paths = match.group(1)
        lines = paths.splitlines(keepends=True)
        for trigger in EDIT_FLUSH_TRIGGER_LINES:
            assert lines.count(trigger) == 1, f'{event} must list {trigger.strip()} exactly once'
            lines.remove(trigger)
        text = text[:match.start(1)] + ''.join(lines) + text[match.end(1):]
    return text


def validate_partition(text):
    text = _before_dataframe_edit_flush_triggers(text)
    text = before_install_resilience(text)
    text = before_dom_runtime_allowance(text)
    text = _before_system_appearance_additions(text)
    text = _before_compact_portrait_additions(text)
    parts = re.split(r'(?=^  [a-z][a-z-]+:\n)', text.split('jobs:\n', 1)[1], flags=re.M)
    jobs = {re.match(r'  ([\w-]+):', p).group(1):p for p in parts if p.strip()}
    assert 'water-row-output' in jobs
    assert jobs['water-row-output'] == EXPECTED_JOB
    # Reconstruct only the two approved relocations and compare the COMPLETE
    # original workflow, retaining every other gate/setup/pin/command/env byte.
    new_steps = re.split(r'(?=^      - )', EXPECTED_JOB, flags=re.M)
    moved = [s for s in new_steps if any('python scripts/'+c in s for c in COMMANDS)]
    assert len(moved) == 2
    for command in COMMANDS:
        assert text.count('python scripts/'+command) == 1
        assert command not in jobs['synthetic-dom']
    restored = jobs['synthetic-dom']
    marker = '      - name: Select explicitly requested one-shot native owner diagnostic\n'
    assert restored.count(marker) == 1
    originals = ''.join(s.replace('timeout-minutes: 9', 'timeout-minutes: 26').replace('--minutes 8', '--minutes 25') for s in moved)
    restored = restored.replace(marker, originals+marker)
    marker = '            test-artifacts/compact-contact-journey/\n'
    assert restored.count(marker) == 1
    restored = restored.replace(marker, '            test-artifacts/water-page-journey/\n            test-artifacts/report-row-cards/\n'+marker)
    reconstructed = text.replace(jobs['synthetic-dom'],restored).replace(EXPECTED_JOB,'')
    reconstructed = reconstructed.replace('# This lane retains its own 8-minute native ceiling; DOM remains25.', '# Native aggregate allowance rises from 25 to 33 minutes across these two jobs.')
    # Approved later edit (#1081): the synthetic-dom job also runs when the
    # shared Back/Next walk changes. Reverse only that path addition; every
    # other byte of the original workflow is still compared below.
    reconstructed = reconstructed.replace(
        "      # Shared Back/Next walk used by the text-hydration and adaptive journeys.\n"
        "      - 'scripts/monthly_sequential_navigation.py'\n"
        "      - 'tests/test_monthly_sequential_navigation_harness.py'\n",
        "")
    # Approved later edit (#820): pushes keep their active run instead of
    # cancelling it. Reverse only that concurrency block; every other byte
    # of the original workflow is still compared below.
    reconstructed = reconstructed.replace(
        "concurrency:\n"
        "  group: ${{ github.workflow }}-${{ github.event_name == 'pull_request' && format('pr-{0}', github.event.pull_request.number) || github.event_name == 'push' && github.ref || github.run_id }}\n"
        "  cancel-in-progress: ${{ github.event_name == 'pull_request' }}\n",
        "concurrency:\n"
        "  group: adaptive-dom-${{ github.event.pull_request.number || github.ref }}\n"
        "  cancel-in-progress: true\n")
    assert hashlib.sha256(reconstructed.encode()).hexdigest() == ORIGINAL_WORKFLOW_SHA256
    return jobs


def test_exact_workflow_partition_preserves_all_commands_pins_and_gates():
    jobs = validate_partition((ROOT/'.github/workflows/adaptive-workspaces.yml').read_text())
    assert len(jobs) == 14  # 13 previous Adaptive jobs plus mandatory Water/rows.
    assert '    if:' not in jobs['water-row-output'].split('    steps:',1)[0]
    assert 'continue-on-error' not in jobs['water-row-output']
    assert set(re.findall(r'--minutes (\d+)', jobs['water-row-output'])) == {'8'}
    assert set(re.findall(r'--minutes (\d+)', jobs['synthetic-dom'])) == {'25'}
    assert set(re.findall(r'--minutes (\d+)', jobs['fresh-water'])) == {'8'}
    # Only runtime installation repeats; acceptance commands remain exactly once.
    for command in COMMANDS:
        source=(ROOT/'scripts'/command).read_text()
        assert 'qa.main()' in source
    lifecycle=(ROOT/'scripts/qa_monthly_adaptive.py').read_text()
    assert 'tempfile.TemporaryDirectory(prefix="monthly-dom-synthetic-")' in lifecycle
    assert 'playwright.chromium' in lifecycle and 'playwright.webkit' in lifecycle


@pytest.mark.parametrize(('old','new'), [
    ('  water-row-output:', '  optional-water-row:'),
    ('    timeout-minutes: 60', '    timeout-minutes: 16'),
    ('        timeout-minutes: 45', '        timeout-minutes: 5'),
    ('--minutes 8', '--minutes 9'),
    ('--minutes 25', '--minutes 26'),
    ('chromium webkit', 'chromium'),
    ('playwright==1.58.0', 'playwright'),
    ("EPC_MONTHLY_WATER_TASK: '1'", "EPC_MONTHLY_WATER_TASK: '0'"),
    ("EPC_MONTHLY_ROW_TASK: '1'", "EPC_MONTHLY_ROW_TASK: '0'"),
    ('python scripts/qa_report_row_cards.py', 'true'),
    ('python scripts/qa_water_page_journey.py', 'python scripts/qa_water_page_journey.py --skip'),
    ('if: ${{ !cancelled() }}', 'if: success()'),
    ('if: always()', 'if: success()'),
    ('            test-artifacts/report-row-cards/', '            test-artifacts/other/'),
    ('retention-days: 7', 'retention-days: 1'),
    ('if-no-files-found: error', 'if-no-files-found: warn'),
])
def test_partition_rejects_lost_or_weakened_coverage(old,new):
    text=(ROOT/'.github/workflows/adaptive-workspaces.yml').read_text()
    assert old in text
    with pytest.raises(AssertionError): validate_partition(text.replace(old,new))


def test_partition_rejects_duplicate_suite_or_conditional_job():
    text=(ROOT/'.github/workflows/adaptive-workspaces.yml').read_text()
    for changed in (text.replace('python scripts/qa_report_row_cards.py','python scripts/qa_report_row_cards.py\n          python scripts/qa_report_row_cards.py'), text.replace('  water-row-output:\n','  water-row-output:\n    if: false\n')):
        with pytest.raises(AssertionError):validate_partition(changed)


@pytest.mark.parametrize('trigger', EDIT_FLUSH_TRIGGER_LINES)
def test_partition_requires_each_edit_flush_trigger_in_both_path_lists(trigger):
    text = (ROOT/'.github/workflows/adaptive-workspaces.yml').read_text()
    pull_request, push = text.split('  push:\n', 1)
    for first, second in (
        (pull_request.replace(trigger, '', 1), push),
        (pull_request, push.replace(trigger, '', 1)),
        (pull_request.replace(trigger, '', 1), push.replace(trigger, trigger * 2, 1)),
    ):
        with pytest.raises(AssertionError, match='must list .* exactly once'):
            validate_partition(first + '  push:\n' + second)


def test_compact_portrait_additions_cannot_weaken_old_gates():
    text = (ROOT/'.github/workflows/adaptive-workspaces.yml').read_text()
    for old, new in (
        ('timeout-minutes: 3\n        run: python scripts/qa_duo_compact_portrait.py',
         'timeout-minutes: 30\n        run: python scripts/qa_duo_compact_portrait.py'),
        ('run: python scripts/qa_duo_compact_portrait.py',
         'if: false\n        run: python scripts/qa_duo_compact_portrait.py'),
        ('test-artifacts/duo-compact-portrait/', 'test-artifacts/other/'),
    ):
        assert old in text
        with pytest.raises(AssertionError):
            validate_partition(text.replace(old, new))
