import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_date_input_blurs_before_button_click_and_on_enter():
    run = subprocess.run(["node", str(ROOT / "tests" / "date_commit_test.cjs")],
                         cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    assert "ok" in run.stdout


def test_date_commit_script_ships_with_the_workspace_component():
    source = (ROOT / "app" / "workspace_layout.py").read_text()
    assert "monthly_report_date_commit.js" in source
    assert "ENFRADateCommit" in (ROOT / "app" / "workspace_layout.js").read_text()
