"""The cover of a starting report names its account and its sites (#1780, point 17).

Hand-made covers write two sites as "Alder and ASH" or "Alder & Alder Specialty
Hospital". Site names here are invented, except in the one test which uploads
a synthetic report through the page and its real site list.
"""
from io import BytesIO
from types import SimpleNamespace

import pytest
from docx import Document
from streamlit.testing.v1 import AppTest

from app import monthly_report_entry_upload as entry
from app.contracts import RRH_CONTRACT
from app.monthly_report_model import Facility, ReportProfile
from app.monthly_report_start_import import cover_sites, source_sites

ALDER = Facility("alder", "Alder Hospital")
ALDER_SPECIALTY = Facility("alder_specialty", "Alder Specialty Hospital")
BIRCH = Facility("birch", "Birch-Stone Community Hospital")
CEDAR = Facility("cedar", "Cedar Falls Hospital & Clinic")
MAPLE = Facility("maple", "Maple Ridge Medical Center")
SITES = (ALDER, ALDER_SPECIALTY, BIRCH, CEDAR, MAPLE)


def cover(*lines, body=()):
    return SimpleNamespace(cover_title_candidates=lines, title_candidates=(*lines, *body), items=())


@pytest.mark.parametrize("lines, expected", [
    # One site, as before.
    (("Alder Hospital", "September 2026"), ("alder",)),
    (("Alder Specialty Hospital", "September 2026"), ("alder_specialty",)),
    (("Birch-Stone Community Hospital",), ("birch",)),
    # Both full names.
    (("Alder Hospital & Alder Specialty Hospital",), ("alder", "alder_specialty")),
    # A short name and the capitals of a longer one.
    (("Alder and ASH", "September 2026"), ("alder", "alder_specialty")),
    (("Alder & ASH Operations and Maintenance Monthly Review",), ("alder", "alder_specialty")),
    (("MONTHLY REPORT", "ALDER & ASH", "SEPTEMBER 2026"), ("alder", "alder_specialty")),
    (("Alder Hospital and ASH",), ("alder", "alder_specialty")),
    # Three sites that share the word "Hospitals".
    (("Birch-Stone, Cedar Falls and Alder Hospitals",), ("alder", "birch", "cedar")),
    # "and" for "&", and a site in capitals alone.
    (("Cedar Falls Hospital and Clinic",), ("cedar",)),
    (("MRMC", "September 2026"), ("maple",)),
])
def test_cover_names_every_site_it_writes(lines, expected):
    assert tuple(sorted(site.key for site in source_sites(cover(*lines), SITES))) == expected


@pytest.mark.parametrize("lines", [
    ("Alder Hospital, Cedar Falls, NY",),            # a town is no second site
    ("Alder Hospital / Cedar County",),
    ("Alder Hospital Operations and Maintenance",),  # "and" that joins no site
    ("Alder Hospital", "Prepared by: Synthetic Preparer, ASH"),
    ("Alder Hospital", "Submitted by Birch-Stone & Cedar Falls Partners"),
])
def test_cover_adds_no_site_it_does_not_name(lines):
    assert source_sites(cover(*lines), SITES) == (ALDER,)


def test_only_the_cover_counts_and_shared_capitals_name_nobody():
    assert source_sites(cover("Monthly Report", body=("Visited Alder and ASH.",)), SITES) == ()
    same_capitals = Facility("aspen", "Aspen Street Hospital")
    assert source_sites(cover("Alder and ASH"), (*SITES, same_capitals)) == ()
    short = Facility("alder", "Alder Hospital", aliases=("Alder",))
    assert source_sites(cover("Alder Specialty Hospital"), (short, ALDER_SPECIALTY)) == (ALDER_SPECIALTY,)


def test_a_saved_group_name_still_supplies_its_own_sites():
    group = ReportProfile("Synthetic Health", "lakeside", "Lakeside Group", (ALDER, BIRCH), "multi_site")
    assert cover_sites(cover("Lakeside Group"), "Synthetic Health", SITES, (group,)) == (ALDER, BIRCH)
    assert cover_sites(cover("Lakeside Group"), "Another Account", SITES, (group,)) == ()
    # A site outside the group is never dropped for the group's name.
    assert cover_sites(cover("Lakeside Group", "Maple Ridge Medical Center"),
                       "Synthetic Health", SITES, (group,)) == (MAPLE,)


@pytest.mark.parametrize("lines, expected", [
    # "Hospital" is one account's own site and part of most other sites' names.
    (("Alder Hospital & Alder Specialty Hospital", "September 2026"), ("Synthetic Health",)),
    (("Alder and ASH", "September 2026"), ("Synthetic Health",)),
    (("Conifer Hospital", "September 2026"), ("Conifer",)),
    (("Hospital Operations and Maintenance", "September 2026"), ()),
    # No site on the cover: the account's own name is enough.
    (("Synthetic Health", "Eastern Region", "September 2026"), ("Synthetic Health",)),
    # The same site in two accounts stays a question.
    (("Maple Ridge Medical Center",), ("Synthetic Health", "Juniper Partners")),
])
def test_cover_suggests_the_account_its_sites_belong_to(monkeypatch, lines, expected):
    accounts = {"Synthetic Health": SITES,
                "Conifer": (Facility("conifer_hospital", "Hospital"), Facility("conifer_rehab", "Rehab")),
                "Juniper Partners": (MAPLE,)}
    monkeypatch.setattr(entry.library, "list_profiles", lambda contract: ())
    monkeypatch.setattr(entry, "site_choices", lambda contract, profiles: accounts[contract])
    assert entry.inferred_contracts(cover(*lines), tuple(accounts)) == expected


def test_uploading_a_two_site_report_selects_its_contract_and_both_sites(monkeypatch, tmp_path):
    from test_monthly_report_ui import ROOT
    document = Document()
    document.add_heading("Unity and USH", 0)
    document.add_paragraph("Operations and Maintenance Monthly Review")
    document.add_paragraph("September 2026")
    document.add_page_break()
    document.add_heading("2 Monthly Activity Summary", 1)
    document.add_paragraph("Synthetic work at Newark-Wayne Community Hospital.")
    raw = BytesIO()
    document.save(raw)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    real = entry.st.file_uploader

    def uploader(label, *args, **kwargs):
        if not str(kwargs.get("key", "")).startswith("report_entry_upload"):
            return real(label, *args, **kwargs)
        upload = BytesIO(raw.getvalue())
        upload.name, upload.size = "synthetic-two-sites.docx", len(raw.getvalue())
        return upload

    monkeypatch.setattr(entry.st, "file_uploader", uploader)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=40).run()
    app.segmented_control[0].set_value("Monthly report").run()
    assert not app.exception
    assert app.session_state["report_contract"] == RRH_CONTRACT
    chosen = {box.label for box in app.checkbox if (box.key or "").startswith("report_sites_") and box.value}
    assert chosen == {"Unity Hospital", "Unity Specialty Hospital"}
