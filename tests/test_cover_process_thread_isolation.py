"""The live process probe must be tested inside its documented scan bounds."""
import subprocess
import sys

from scripts import workspace_cover_process_observations as probe
from tests.test_cover_process_observations import (
    test_actual_thread_owned_python_child_is_seen_without_launching_browser as exercise_actual_probe,
)


def test_live_probe_test_survives_unrelated_children_in_pytest_process():
    unrelated = []
    try:
        for _ in range(probe.MAX_PROCESSES + 1):
            unrelated.append(subprocess.Popen(
                [sys.executable, '-c', 'import sys;sys.stdin.read()'],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ))
        assert probe.processes()['process_scan_truncated']
        exercise_actual_probe()
    finally:
        for child in unrelated:
            child.communicate(timeout=5)


def test_live_probe_check_does_not_depend_on_global_fallback_scan():
    from pathlib import Path

    script = r'''
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from scripts import workspace_cover_process_observations as probe
from tests.test_cover_process_observations import _exercise_actual_thread_owned_python_child

real_read = probe._read
real_scandir = probe.os.scandir

def missing_thread_children(path, limit=probe.MAX_READ):
    if Path(path).name == 'children':
        raise FileNotFoundError('Synthetic kernel without thread children')
    return real_read(path, limit)

@contextmanager
def full_global_scan():
    yield iter(SimpleNamespace(name='not-a-pid') for _ in range(probe.MAX_FALLBACK_ENTRIES + 1))

def crowded_proc(path):
    if isinstance(path, (str, Path)) and Path(path) == Path('/proc'):
        return full_global_scan()
    return real_scandir(path)

with patch.object(probe, '_read', missing_thread_children), patch.object(probe.os, 'scandir', crowded_proc):
    _exercise_actual_thread_owned_python_child()
'''
    result = subprocess.run([sys.executable, '-c', script], cwd=Path(__file__).resolve().parents[1],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
