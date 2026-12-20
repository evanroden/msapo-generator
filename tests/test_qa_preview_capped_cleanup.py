"""The synthetic capped-browser cleanup preserves failures and evidence."""
import os
from pathlib import Path
import shlex
import subprocess
import textwrap

import pytest


@pytest.mark.parametrize("status", [0, 7])
def test_cleanup_only_dumps_threads_after_failure_and_preserves_exit(tmp_path, status):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/monthly-preview-latency.yml").read_text()
    block = workflow.split("          cleanup() {\n", 1)[1].split(
        "\n          }\n          trap cleanup EXIT", 1)[0]
    cleanup = "cleanup() {\n" + textwrap.dedent(block) + "\n}\n"
    (tmp_path / "test-artifacts/monthly-preview-latency").mkdir(parents=True)
    root = tmp_path / "synthetic-root"
    root.mkdir()
    trace = tmp_path / "docker-calls.txt"
    shell = f'''set -e
qa_root={shlex.quote(str(root))}
docker() {{ printf '%s\\n' "$*" >> "$TRACE"; printf 'synthetic\\n'; }}
timeout() {{ shift; "$@"; }}
{cleanup}
trap cleanup EXIT
exit {status}
'''
    result = subprocess.run(["bash", "-c", shell], cwd=tmp_path,
                            env={**os.environ, "TRACE": str(trace)}, capture_output=True, text=True)
    calls = trace.read_text().splitlines()
    assert result.returncode == status
    assert any(call.startswith("inspect ") for call in calls)
    assert any(call.startswith("exec ") for call in calls)
    assert any(call.startswith("logs ") for call in calls)
    aborts = [call for call in calls if call.startswith("kill --signal=SIGABRT ")]
    assert len(aborts) == (1 if status else 0)
    if aborts:
        assert calls.index(next(call for call in calls if call.startswith("exec "))) < calls.index(aborts[0])
        assert calls.index(aborts[0]) < calls.index(next(call for call in calls if call.startswith("logs ")))
    assert not root.exists()
