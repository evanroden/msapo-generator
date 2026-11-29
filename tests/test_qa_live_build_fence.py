"""No stale run or genuine failure can qualify as successful acceptance."""
import json
from types import SimpleNamespace
import pytest
from scripts.qa_live_build_fence import run_fenced, QualificationBlocked

SHA = 'a' * 40
NEW = 'b' * 40


@pytest.mark.parametrize('before,after,returncode,passed', [
    (SHA, SHA, 0, True), (NEW, NEW, 0, False),
    (SHA, NEW, 0, False), (SHA, SHA, 1, False),
    (SHA, NEW, 1, False),
])
def test_fail_closed_with_original_returncode(tmp_path, before, after, returncode, passed):
    observations = iter([before, after])
    commands = []
    def execute(command, check):
        commands.append(command)
        assert check is False
        return SimpleNamespace(returncode=returncode)
    path = tmp_path / 'proof.json'
    def action():
        run_fenced(['synthetic'], SHA, path, observe=lambda: next(observations), run=execute)
    if passed:
        action()
    else:
        with pytest.raises(QualificationBlocked):
            action()
    data = json.loads(path.read_text())
    assert (data['result'] == 'stage passed on current main') is passed
    assert len(commands) == (0 if before != SHA else 1)
    if commands:
        assert data['command_returncode'] == returncode
        assert data['command_failed'] is bool(returncode)
        assert data['superseded'] is (after != SHA)


@pytest.mark.parametrize('fail_at', [0, 1])
def test_unverifiable_main_fails_without_erasing_original_failure(tmp_path, fail_at):
    observations = []
    def observe():
        if len(observations) == fail_at:
            raise OSError('unavailable')
        observations.append(SHA)
        return SHA
    path = tmp_path / 'proof.json'
    with pytest.raises(OSError):
        run_fenced(['synthetic'], SHA, path, observe=observe,
                   run=lambda *a, **k: SimpleNamespace(returncode=7))
    data = json.loads(path.read_text())
    assert data['result'] == 'blocked'
    if fail_at:
        assert data['command_returncode'] == 7


def test_workflow_final_fresh_fence_and_no_retry():
    from pathlib import Path
    text = (Path(__file__).parents[1] / '.github/workflows/monthly-live-qa.yml').read_text()
    assert 'run: python -m scripts.qa_live_build_fence final' in text
    assert 'run: python -m scripts.qa_live_build_fence preparer' in text
    assert '::error::Blocked superseded tested main' in text
    assert 'exit 1' in text
    assert 'continue-on-error' not in text


def test_current_main_requires_one_full_revision(monkeypatch):
    from scripts import qa_live_build_fence as fence
    def valid(command, **kwargs):
        assert command == ['git', 'ls-remote', 'origin', 'refs/heads/main']
        assert kwargs['check'] is True and kwargs['timeout'] == 30
        return SimpleNamespace(stdout=SHA + '\trefs/heads/main\n')
    monkeypatch.setattr(fence.subprocess, 'run', valid)
    assert fence.current_main() == SHA
    for output in ('', 'abc\trefs/heads/main', SHA + '\trefs/heads/other',
                   SHA + '\trefs/heads/main\n' + NEW + '\trefs/heads/main'):
        monkeypatch.setattr(fence.subprocess, 'run', lambda *a, **k: SimpleNamespace(stdout=output))
        with pytest.raises(QualificationBlocked):
            fence.current_main()


@pytest.mark.parametrize('marker,passed', [('Running code: ' + SHA, True),
                                          ('Running code: ' + NEW, False), ('', False),
                                          ('  Running code: ' + SHA + '\n', True)])
def test_final_served_check_uses_fresh_readonly_isolated_page(monkeypatch, marker, passed):
    from scripts import qa_live_build_fence as fence
    from scripts import qa_public_build
    import sys
    from types import ModuleType
    package = ModuleType("playwright")
    api = ModuleType("playwright.sync_api")
    package.sync_api = api
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", api)
    visits, launches, closes = [], [], []
    class Page:
        def goto(self, url, **kwargs):
            visits.append(url)
    page = Page()
    browser = SimpleNamespace(new_page=lambda: page, close=lambda: closes.append(True))
    def launch(**kwargs):
        launches.append(kwargs)
        return browser
    class Context:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        def __exit__(self, *args):
            pass
    monkeypatch.setattr(api, 'sync_playwright', Context, raising=False)
    monkeypatch.setattr(qa_public_build, 'running_code_marker',
                        lambda observed: SimpleNamespace(text_content=lambda: marker))
    monkeypatch.setenv('MONTHLY_QA_PUBLIC_URL', 'https://example.invalid/')
    if passed:
        fence.verify_served(SHA)
    else:
        with pytest.raises(QualificationBlocked):
            fence.verify_served(SHA)
    assert len(launches) == len(closes) == 1
    assert visits == ['https://example.invalid/?workflow=monthly&monthly_qa=isolated']


@pytest.mark.parametrize('stage,module', [('first', 'scripts.qa_monthly_live'),
                                         ('second', 'scripts.qa_monthly_live'),
                                         ('preparer', 'scripts.qa_monthly_preparer_live'),
                                         ('final', 'scripts.qa_live_build_fence')])
def test_cli_dispatches_exact_stage_and_evidence(monkeypatch, stage, module):
    import sys
    from pathlib import Path
    from scripts import qa_live_build_fence as fence
    calls = []
    monkeypatch.setattr(sys, 'argv', ['fence', stage])
    monkeypatch.setenv('MONTHLY_QA_EXPECTED_COMMIT', SHA.upper())
    monkeypatch.setattr(fence, 'run_fenced', lambda *args: calls.append(args))
    fence.main()
    command, expected, destination = calls[0]
    assert expected == SHA
    assert command[:3] == [sys.executable, '-m', module]
    assert command[3:] == (['--verify-served', SHA] if stage == 'final' else [])
    assert destination == Path('test-artifacts/monthly-live-isolated') / (stage + '-build-fence.json')
    if stage != 'final':
        import os
        assert os.environ['MONTHLY_QA_RUN_LABEL'] == stage
