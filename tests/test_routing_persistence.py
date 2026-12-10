from types import SimpleNamespace

from app import web_ui


def _analysis(*, work_category="repairs"):
    return SimpleNamespace(
        facility_name="United Memorial Medical Center",
        facility_address="127 North St, Batavia, NY 14020",
        work_category=work_category,
    )


def test_generation_prefers_confirmed_routing_when_widget_keys_are_missing(
    monkeypatch,
):
    monkeypatch.setattr(
        web_ui.contracts,
        "match_facility",
        lambda *_args: ("Rochester Regional Health", "UMMC"),
    )
    monkeypatch.setattr(
        web_ui.contracts,
        "sites_for_contract",
        lambda contract: ["Tulane Medical Center"] if contract == "Tulane" else [],
    )
    monkeypatch.setattr(
        web_ui.contracts,
        "is_known_contract",
        lambda contract: contract in {"Rochester Regional Health", "Tulane"},
    )
    monkeypatch.setattr(
        web_ui,
        "st",
        SimpleNamespace(
            session_state={
                "routing_quote123": {
                    "contract": "Tulane",
                    "site": "Tulane Medical Center",
                }
            }
        ),
    )

    contract, site, facility, address = web_ui._routing_for_generation(
        _analysis(), "Batavia quote", "quote123"
    )

    assert contract == "Tulane"
    assert site == "Tulane Medical Center"
    assert facility == "Tulane Medical Center"
    assert address == ""


def test_generation_falls_back_to_detected_routing_before_confirmation(monkeypatch):
    monkeypatch.setattr(
        web_ui.contracts,
        "match_facility",
        lambda *_args: ("Rochester Regional Health", "UMMC"),
    )
    monkeypatch.setattr(
        web_ui,
        "st",
        SimpleNamespace(session_state={}),
    )

    contract, site, facility, address = web_ui._routing_for_generation(
        _analysis(), "Batavia quote", "quote123"
    )

    assert contract == "Rochester Regional Health"
    assert site == "UMMC"
    assert facility == "United Memorial Medical Center"
    assert address == "127 North St, Batavia, NY 14020"


def test_unconfigured_mirrored_contract_is_rejected(monkeypatch):
    monkeypatch.setattr(
        web_ui.contracts,
        "match_facility",
        lambda *_args: ("Rochester Regional Health", "UMMC"),
    )
    monkeypatch.setattr(
        web_ui,
        "st",
        SimpleNamespace(
            session_state={
                "routing_quote123": {
                    "contract": "Unconfigured Contract",
                    "site": "Invented Site",
                }
            }
        ),
    )

    contract, site, facility, _ = web_ui._routing_for_generation(
        _analysis(), "Batavia quote", "quote123"
    )

    assert contract == "Rochester Regional Health"
    assert site == "UMMC"
    assert facility == "United Memorial Medical Center"


def test_missing_or_invalid_rrh_category_stays_unresolved(monkeypatch):
    monkeypatch.setattr(web_ui, "st", SimpleNamespace(session_state={}))

    for category in (None, "not_a_real_category"):
        snapshot = web_ui._routing_snapshot(
            _analysis(work_category=category), "Batavia quote", "quote123"
        )

        assert snapshot.contract == "Rochester Regional Health"
        assert snapshot.site == "UMMC"
        assert snapshot.category_label == ""
        assert snapshot.cost_code == ""


def test_explicit_routing_placeholders_do_not_fall_back_to_detection(monkeypatch):
    monkeypatch.setattr(
        web_ui,
        "st",
        SimpleNamespace(
            session_state={"contract_quote123": web_ui.CONTRACT_PLACEHOLDER}
        ),
    )
    contract_cleared = web_ui._routing_snapshot(
        _analysis(), "Batavia quote", "quote123"
    )
    assert contract_cleared.contract == ""

    web_ui.st.session_state = {
        "contract_quote123": "Rochester Regional Health",
        "site_quote123": web_ui.SITE_PLACEHOLDER,
    }
    site_cleared = web_ui._routing_snapshot(
        _analysis(), "Batavia quote", "quote123"
    )
    assert site_cleared.contract == "Rochester Regional Health"
    assert site_cleared.site == ""


def test_explicit_category_placeholder_stays_unresolved(monkeypatch):
    monkeypatch.setattr(
        web_ui,
        "st",
        SimpleNamespace(
            session_state={
                "contract_quote123": "Rochester Regional Health",
                "site_quote123": "UMMC",
                "cat_quote123_united_memorial": web_ui.CATEGORY_PLACEHOLDER,
            }
        ),
    )

    snapshot = web_ui._routing_snapshot(
        _analysis(), "Batavia quote", "quote123"
    )
    assert snapshot.category_label == ""
    assert snapshot.cost_code == ""


def test_retired_unity_specialty_category_survives_and_current_selection_wins(monkeypatch):
    state = {
        "contract_quote123": "Rochester Regional Health",
        "site_quote123": "Unity Specialty",
        "cat_quote123_unity_specialty": "Electrical PM",
    }
    monkeypatch.setattr(web_ui, "st", SimpleNamespace(session_state=state))
    analysis = _analysis(work_category="repairs")
    result = web_ui._routing_snapshot(analysis, "Synthetic quote", "quote123")
    assert result.site == "St. Mary's"
    assert result.category_label == "Electrical PM"
    state["cat_quote123_st_marys"] = web_ui.CATEGORY_PLACEHOLDER
    result = web_ui._routing_snapshot(analysis, "Synthetic quote", "quote123")
    assert result.category_label == ""
    state["site_quote123"] = "Unity"
    result = web_ui._routing_snapshot(analysis, "Synthetic quote", "quote123")
    assert result.site == "Unity"
    assert result.category_label == "Repairs"


def test_po_routing_controls_reopen_retired_facility_with_reviewed_category():
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_string("""
from types import SimpleNamespace
import streamlit as st
from app.web_ui import _render_routing_controls
st.session_state.setdefault("contract_quote123", "Rochester Regional Health")
st.session_state.setdefault("site_quote123", "Unity Specialty")
st.session_state.setdefault("cat_quote123_unity_specialty", "Electrical PM")
_render_routing_controls(
    SimpleNamespace(facility_name="Unity Specialty Hospital", work_category="repairs"),
    "Synthetic Unity Specialty quote", "quote123"
)
""").run()
    assert not app.exception
    assert next(field for field in app.selectbox if field.label == "Site *").value == "St. Mary's"
    assert next(field for field in app.selectbox if field.label == "Work category *").value == "Electrical PM"
    app.session_state["cat_quote123_st_marys"] = web_ui.CATEGORY_PLACEHOLDER
    app.run()
    assert next(field for field in app.selectbox if field.label == "Work category *").value == web_ui.CATEGORY_PLACEHOLDER
