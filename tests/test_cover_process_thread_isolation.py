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
