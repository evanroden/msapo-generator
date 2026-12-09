"""The primary 85 MiB QA harness cannot touch a live report workspace."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("flag,marker", [("1", None), ("1", "wrong"), ("0", "synthetic-only")])
def test_primary_server_requires_explicit_marked_synthetic_root(tmp_path, flag, marker):
    if marker is not None:
        (tmp_path / ".msapo-synthetic-only").write_text(marker, encoding="utf-8")
    before = set(tmp_path.iterdir())
    env = dict(os.environ, EPC_DATA_DIR=str(tmp_path), MSAPO_PRIMARY_SYNTHETIC=flag)
    result = subprocess.run([sys.executable, "scripts/qa_85_primary_guided_app.py"],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "explicit disposable synthetic data root" in result.stderr
    assert set(tmp_path.iterdir()) == before


def test_primary_browser_refuses_nonlocal_service_before_opening_data(tmp_path):
    result = subprocess.run([
        sys.executable, "scripts/qa_85_primary_browser.py",
        "--source", str(tmp_path / "absent.docx"), "--data-root", str(tmp_path),
        "--output", str(tmp_path / "out"), "--url", "https://example.invalid/",
    ], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "only connect to a local test server" in result.stderr
    assert not (tmp_path / "out").exists()


def test_primary_browser_rejects_a_wrong_synthetic_marker(tmp_path):
    (tmp_path / ".msapo-synthetic-only").write_text("not-synthetic", encoding="utf-8")
    result = subprocess.run([
        sys.executable, "scripts/qa_85_primary_browser.py",
        "--source", str(tmp_path / "absent.docx"), "--data-root", str(tmp_path),
        "--output", str(tmp_path / "out"), "--url", "http://127.0.0.1:18525/",
    ], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "marked disposable synthetic data root" in result.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("trace_args", [
    ("--trace-above", "503316480"),
    ("--trace-after-browser", "synthetic-phases.jsonl"),
])
def test_cgroup_sampler_rejects_unpaired_trace_configuration(tmp_path, trace_args):
    result = subprocess.run([
        sys.executable, "scripts/qa_85_cgroup_sample.py", "--pid", "1",
        "--output", str(tmp_path / "samples.jsonl"), "--stop", str(tmp_path / "stop"),
        *trace_args,
    ], cwd=ROOT, capture_output=True, text=True, timeout=15)
    assert result.returncode != 0
    assert "must be provided together" in result.stderr
    assert not (tmp_path / "samples.jsonl").exists()
