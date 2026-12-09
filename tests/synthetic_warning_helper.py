"""Earlier-dated wording is removed silently now, so it no longer raises a warning.

Tests of the "I checked these specific warnings" gate add one nonblocking
warning here instead of typing an earlier month.
"""
from app import monthly_report_guided as guided
from app.monthly_report_checks import ReportCheck


def always_warn(monkeypatch):
    original = guided.preflight
    monkeypatch.setattr(guided, "preflight", lambda *args: (
        *original(*args), ReportCheck("period", "Review the report month.", False, "activity_summary")))
