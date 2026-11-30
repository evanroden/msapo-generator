"""Monthly reports carry no size target or size warning (#1242).

Real reports run 20-100 MB and larger ones must still work, so the code
keeps sizes as plain information and never warns or blocks on a target.
"""

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
DOCS = ROOT / "docs"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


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


def test_docs_and_readme_have_no_size_target():
    for path in (
        DOCS / "MONTHLY_REPORT_GUIDE.md",
        DOCS / "MONTHLY_REPORT_PROGRESS.md",
        ROOT / "README.md",
    ):
        text = path.read_text(encoding="utf-8")
        assert "The target is under" not in text, path
        assert "output under 15 MB" not in text, path
        assert "estimated output above 15 MB" not in text, path
        assert "Aim for files under 15 MB" not in text, path


def test_preflight_has_no_size_check_at_large_estimate():
    from dataclasses import replace

    from app.monthly_report_checks import preflight
    from app.monthly_report_model import (
        ReportPeriod,
        default_sections,
        synthetic_draft,
        synthetic_profiles,
    )

    draft = synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11))
    draft = replace(draft, sections=default_sections())
    codes = {check.code for check in preflight(draft, estimated_bytes=100 * 1024 * 1024)}
    assert "size" not in codes
