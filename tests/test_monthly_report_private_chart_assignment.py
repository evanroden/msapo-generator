"""Scoped private-copy chart assignment: reviewed contact diagram to chart slot."""
from types import SimpleNamespace

import pytest

from app.monthly_report_private_build import (
    private_chart_assignment,
    private_chart_candidate,
)


def _picture(identity):
    return SimpleNamespace(kind="image", id=identity)


def _fixture(*, approved=True, destination="contact_matrix", sha="abc123", selected=True,
             extra=(), preserved=(), new=()):
    section = SimpleNamespace(key="organization", items=[_picture("pic5"), *extra])
    plan = {
        "key": "organization",
        "approved": approved,
        "omit": False,
        "source_sha256": sha,
        "selected": ["pic5"] if selected else [],
        "destinations": {"pic5": destination},
        "preserved_assets": list(preserved),
        "new_assets": list(new),
    }
    inspection = SimpleNamespace(sha256="abc123")
    return (section,), (plan, {"key": "cover", "selected": [], "destinations": {}}), inspection


def test_candidate_finds_single_reviewed_contact_diagram():
    sections, plans, inspection = _fixture()
    item = private_chart_candidate(sections, plans, inspection)
    assert item is not None and item.id == "pic5"


def test_assignment_moves_only_the_reviewed_picture():
    sections, plans, inspection = _fixture()
    moved = private_chart_assignment(sections, plans, inspection, ("abc123", "pic5"))
    org = next(p for p in moved if p.get("key") == "organization")
    cover = next(p for p in moved if p.get("key") == "cover")
    assert org["destinations"]["pic5"] == "org_chart"
    assert cover["destinations"] == {}
    # The shared plan objects are untouched.
    assert plans[0]["destinations"]["pic5"] == "contact_matrix"


def test_candidate_absent_when_chart_already_present():
    sections, plans, inspection = _fixture(destination="org_chart")
    assert private_chart_candidate(sections, plans, inspection) is None
    sections, plans, inspection = _fixture(preserved=[("org_chart", object())])
    assert private_chart_candidate(sections, plans, inspection) is None


def test_candidate_absent_without_approval_or_matching_source():
    sections, plans, inspection = _fixture(approved=False)
    assert private_chart_candidate(sections, plans, inspection) is None
    sections, plans, inspection = _fixture(sha="other")
    assert private_chart_candidate(sections, plans, inspection) is None


def test_candidate_absent_with_multiple_contact_diagrams():
    sections, plans, inspection = _fixture(extra=(_picture("pic6"),))
    plans[0]["selected"].append("pic6")
    plans[0]["destinations"]["pic6"] = "contact_matrix"
    assert private_chart_candidate(sections, plans, inspection) is None


def test_assignment_rejects_stale_choice():
    sections, plans, inspection = _fixture()
    with pytest.raises(ValueError):
        private_chart_assignment(sections, plans, inspection, ("abc123", "other"))
    with pytest.raises(ValueError):
        private_chart_assignment(sections, plans, inspection, ("stale", "pic5"))
