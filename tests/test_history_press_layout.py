"""Run the #1529 history-press layout-shift regression on the workspace JS."""
from pathlib import Path
import subprocess


def test_history_press_layout_contract():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(["node", "--test", "tests/history_press_layout_test.cjs"],
                            cwd=root, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
