from app.config import (
    FACILITY_SHORT_NAMES,
    MANUAL_COST_CODE_SITES,
    SITE_COST_CODE_LETTERS,
    facility_key_from_name,
    lookup_cost_code,
    valid_categories_for_site,
)


def test_submission_side_treats_unity_specialty_as_st_marys():
    from app.config import (FACILITIES, LEGACY_FACILITY_KEYS, SUBMISSION_SITE_LABELS,
                            canonical_facility_key)
    assert facility_key_from_name("Unity Specialty Hospital") == "st_marys"
    assert facility_key_from_name("St. Mary's Medical Campus") == "st_marys"
    assert lookup_cost_code("st_marys", "repairs") == "02GEAR"
    assert canonical_facility_key("unity_specialty") == "st_marys"
    assert canonical_facility_key("unity") == "unity"
    assert "Unity Specialty" not in SUBMISSION_SITE_LABELS.values()
    assert "St. Mary's" in SUBMISSION_SITE_LABELS.values()
    # The monthly report still has both as separate catalog entries.
    assert "unity_specialty" in FACILITIES and "unity_specialty" in FACILITY_SHORT_NAMES


def test_every_rrh_site_has_an_automatic_or_explicit_manual_cost_code_decision():
    from app.config import SUBMISSION_SITE_LABELS
    configured = set(SUBMISSION_SITE_LABELS)
    automatic = set(SITE_COST_CODE_LETTERS)

    assert configured == automatic | set(MANUAL_COST_CODE_SITES)
    assert automatic.isdisjoint(MANUAL_COST_CODE_SITES)
    assert MANUAL_COST_CODE_SITES == frozenset()
