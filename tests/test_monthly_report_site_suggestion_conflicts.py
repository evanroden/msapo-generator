from dataclasses import dataclass

from app.monthly_report_model import Facility, ReportSource
from app.monthly_report_source_details import suggest_sites

SITES = (Facility("unity-specialty-hospital", "Unity Specialty Hospital", ("Unity SH",)),
         Facility("unity", "Unity"),
         Facility("river-road-health", "River Road Health"))


def source(name, *pages):
    return ReportSource(id="s", filename=name, sha256="0" * 64, suffix=".pdf", page_texts=tuple(pages))


def keys(src):
    return [s.key for s in suggest_sites(src, SITES)]


def test_conflicting_site_labels_suggest_nothing():
    conflicted = source("River Road Health.pdf", "Site: River Road Health\nInspected pump.\n\nSite: Foreign South\nInspected pump.")
    assert keys(conflicted) == []
    assert keys(source("a.pdf", "Site: River Road Health\nInspected pump.")) == ["river-road-health"]
