"""Catalog collision refusal must preserve actual isolated saved records."""

import pytest

from app import monthly_report_directory as directory
from app import monthly_report_library as library
from app import monthly_report_site_catalog as catalog
from app.monthly_report_model import Facility, ReportPeriod, synthetic_draft, synthetic_profiles


@pytest.mark.parametrize("names", [
    ("Synthetic North/A", "Synthetic North-A"),
    ("N" * 65 + "-west", "N" * 65 + "-east"),
    ("Synthetic North", "Synthetic North"),
])
def test_catalog_collision_preserves_persisted_directory_and_snapshot(tmp_path, monkeypatch, names):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    contract = profile.contract
    facility = profile.facilities[0]
    saved_directory = directory.save_directory(
        contract, (directory.DirectorySite(facility.key, facility.title),),
        expected_revision=0, actor="Synthetic Editor", confirmed=True,
    )
    library.save_profile(
        profile, expected_revision=0, actor="Synthetic Editor", confirmed=True,
    )
    draft = synthetic_draft(profile, ReportPeriod(2026, 9))
    library.save_snapshot(draft, expected_revision=0)
    saved = library.load_snapshot(contract, profile.key, draft.period)

    def records():
        return {
            path.relative_to(library._root()): path.read_bytes()
            for path in library._root().rglob("*.json")
        }

    before = records()
    assert before
    assert saved.draft == draft

    monkeypatch.setattr(catalog.contracts, "sites_for_contract", lambda _: names)
    with pytest.raises(ValueError, match="same report site key"):
        catalog.site_options(contract)

    assert records() == before
    assert directory.load_directory(contract) == saved_directory
    assert directory.load_directory(contract, 1) == saved_directory
    assert library.load_profile(contract, profile.key).profile == profile
    assert library.load_snapshot(contract, profile.key, draft.period) == saved

    # A corrected catalog can be used immediately with the original standing
    # site identity and stable order; no repair or migration of saved IDs.
    monkeypatch.setattr(
        catalog.contracts, "sites_for_contract",
        lambda _: (facility.title, "Synthetic East", "Synthetic West"),
    )
    assert catalog.site_options(contract) == (
        saved_directory.sites[0].facility,
        Facility("synthetic-east", "Synthetic East"),
        Facility("synthetic-west", "Synthetic West"),
    )
    assert records() == before
