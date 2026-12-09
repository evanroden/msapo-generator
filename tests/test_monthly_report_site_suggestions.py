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


def test_filename_punctuation_and_case():
    assert keys(source("river_road-HEALTH Nov26.pdf")) == ["river-road-health"]


def test_initials_in_filename_and_capitals_in_text():
    assert keys(source("USH water.pdf")) == ["unity-specialty-hospital"]
    assert keys(source("scan.pdf", "Service at USH boiler room")) == ["unity-specialty-hospital"]
    assert keys(source("scan.pdf", "we ush the cart")) == []


def test_short_name_inside_longer_match_is_dropped():
    assert keys(source("Unity Specialty Hospital.pdf")) == ["unity-specialty-hospital"]


def test_two_sites_and_none():
    assert set(keys(source("a.pdf", "River Road Health and Unity Specialty Hospital"))) == {
        "river-road-health", "unity-specialty-hospital"}
    assert keys(source("invoice.pdf", "nothing here")) == []


def test_conflicting_site_labels_suggest_nothing():
    conflicted = source("River Road Health.pdf", "Site: River Road Health\nInspected pump.\n\nSite: Foreign South\nInspected pump.")
    assert keys(conflicted) == []
    assert keys(source("a.pdf", "Site: River Road Health\nInspected pump.")) == ["river-road-health"]
