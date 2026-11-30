"""Monthly reports carry no size target or size warning (#1242).

Real reports run 20-100 MB and larger ones must still work, so the code
keeps sizes as plain information and never warns or blocks on a target.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
DOCS = ROOT / "docs"


def test_python_sources_have_no_size_target():
    for name in (
        "monthly_report_guided.py",
        "monthly_report_checks.py",
        "monthly_report_editor.py",
    ):
        text = (APP / name).read_text(encoding="utf-8")
        assert "15 * 1024 * 1024" not in text, name
        assert "15 MB" not in text, name
        assert "Target: under" not in text, name


def test_guide_has_no_size_target():
    text = (DOCS / "MONTHLY_REPORT_GUIDE.md").read_text(encoding="utf-8")
    assert "15 MB" not in text
    assert "under 15" not in text
