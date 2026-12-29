import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_typed_text_goes_out_once_its_field_works_again():
    run = subprocess.run(["node", str(ROOT / "tests" / "pending_text_test.cjs")],
                         cwd=ROOT, capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    assert "ok" in run.stdout


def test_pending_text_script_ships_with_the_workspace_component():
    source = (ROOT / "app" / "workspace_layout.py").read_text()
    assert "workspace_pending_text.js" in source
    assert "ENFRAPendingText.install(document)" in (ROOT / "app" / "workspace_layout.js").read_text()
