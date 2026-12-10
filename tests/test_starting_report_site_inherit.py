from dataclasses import replace

from app.monthly_report_model import ReportSource, ResolvedBlock, synthetic_profiles
from app.monthly_report_source_details import inherit_report_site


def test_only_the_reports_own_file_inherits(monkeypatch):
    profile = replace(synthetic_profiles()[0], facilities=synthetic_profiles()[0].facilities[:1])
    own = ReportSource("s1", "starting.docx", "ab" * 32, ".docx")
    other = replace(own, sha256="cd" * 32)
    blocks = (ResolvedBlock("activity_summary", "This month", references=("docx:" + "ab" * 32 + ":p1",)),)
    assert inherit_report_site(own, profile, blocks).facility == profile.facilities[0].key
    assert inherit_report_site(other, profile, blocks).facility == ""
    named = replace(own, facility="somewhere-else")
    assert inherit_report_site(named, profile, blocks).facility == "somewhere-else"
