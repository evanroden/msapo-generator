"""A14: deterministic per-page placement; originals and manual decisions prevail."""
from dataclasses import replace
from hashlib import sha256

import pymupdf
import pytest

from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import ReportSource, synthetic_profiles
from app.monthly_report_sources import SourceContent, prepare_pages, source_reference


def content(*texts, classification="Reference only", facility=None, selected=None, reviewed=True):
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title if facility is None else facility
    digest = sha256("\n".join(texts).encode()).hexdigest()
    source = ReportSource(digest, "synthetic-mixed.pdf", digest, ".pdf",
        classification=classification, facility=site, page_texts=tuple(texts),
        selected_pages=tuple(range(1, len(texts) + 1)) if selected is None else tuple(selected))
    if reviewed:
        source = replace(source, client_page_reviews=tuple(
            (n, page_fingerprint(source, n)) for n in range(1, len(texts) + 1)))
    return SourceContent(source)


@pytest.mark.parametrize("heading,section,destination", [
    ("SERVICE REPORT\nPump inspected.", "activity", "improvements"),
    ("WATER TREATMENT REPORT\nConductivity 250 uS/cm.", "water", "water_reports"),
    ("MBCx REPORT\nAHU performance verified.", "mbcx", "mbcx_report"),
    ("UTILITY ANALYSIS\nEnergy use 120 kWh.", "utility", "utility_analysis"),
    ("PROPOSAL\nReplacement pending review.", "proposals", None),
    ("CAPITAL RENEWAL\nEquipment condition documented.", "capital", None),
    ("TRAINING RECORD\nSession completed.", "training", "training_summary"),
    ("WORK ORDER SUMMARY\nPM closed.", "work_orders", None),
    ("PROGRESS PHOTO\nReplacement documented.", "photos", "improvements"),
    ("ORGANIZATIONAL CHART\nReporting lines.", "standing", None),
])
def test_ten_section_matrix(heading, section, destination):
    decision, = route_pages((content(heading),), synthetic_profiles()[0])
    assert decision.section == section
    assert decision.destination == destination
    assert decision.action == ("ready" if destination else "reference")


def test_priced_adjacent_page_and_review_or_scope_fail_closed():
    profile = synthetic_profiles()[0]
    src = content("QUOTE TOTAL: $7,500", "SERVICE REPORT\nVerified chiller test.")
    first, second = route_pages((src,), profile)
    # A vendor's priced page prints with its prices covered (#1780).
    assert (first.page, first.action, first.destination) == (1, "ready", "improvements")
    assert (second.page, second.action, second.destination) == (2, "ready", "improvements")
    unreviewed = replace(src, source=replace(src.source, client_page_reviews=()))
    assert route_pages((unreviewed,), profile)[1].action == "review"
    foreign = replace(src, source=replace(src.source, facility="Unrelated facility"))
    assert all(choice.action == "blocked" for choice in route_pages((foreign,), profile))
    unknown = replace(src, source=replace(src.source, facility=""))
    assert [choice.action for choice in route_pages((unknown,), profile)] == ["ready", "ready"]
    assert route_pages((replace(unknown, source=replace(unknown.source, client_page_reviews=())),), profile)[1].action == "review"


def test_duplicate_import_existing_owner_manual_omission_and_override():
    profile = synthetic_profiles()[0]
    src = content("SERVICE REPORT\nVisited.", "WATER TREATMENT REPORT\nReadings.")
    duplicate = route_pages((src, src), profile)
    assert len(duplicate) == 2
    owned = {(src.source.id, 1): {"improvements"}}
    prior = route_pages((src,), profile, owned=owned)
    assert prior[0].action == "retained" and prior[1].destination == "water_reports"
    omitted = replace(src.source, selected_pages=(2,),
        client_page_exclusions=((1, page_fingerprint(src.source, 1)),))
    decisions = route_pages((replace(src, source=omitted),), profile)
    assert decisions[0].action == "excluded"
    assert decisions[1].action == "ready"
    override = route_pages((src,), profile, overrides={src.source.id: "utility_analysis"})
    assert [d.destination for d in override] == ["utility_analysis", "utility_analysis"]
    assert route_pages((src,), profile, owned={(src.source.id, 1): {"improvements", "water_reports"}})[0].action == "blocked"


def test_same_source_page_can_be_prepared_once_from_mixed_routes(monkeypatch, tmp_path):
    from app import monthly_report_sources as sources
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 50), "QUOTE TOTAL: $7,500")
        page = pdf.new_page()
        page.insert_text((50, 50), "SERVICE REPORT: Chiller pressure checked.")
        raw = pdf.tobytes()
    original, _ = sources.ingest(profile, "mixed.pdf", raw)
    source = replace(original.source, facility=profile.facilities[0].title,
        selected_pages=(1, 2))
    source = replace(source, client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in (1, 2)))
    reviewed = replace(original, source=source)
    planned = route_pages((reviewed,), profile)
    assert [d.action for d in planned] == ["ready", "ready"]
    route = (source.id, planned[1].destination, 2)
    before = sources.source_bytes(profile, source)
    result = prepare_pages(profile, (reviewed,), (route,))
    assert len(result) == 1 and len(result[0].asset_hashes) == 1
    assert result[0].references == (source_reference(source, 2),)
    assert sources.source_bytes(profile, source) == before == raw
    with pytest.raises(ValueError, match="once|duplicate"):
        prepare_pages(profile, (reviewed,), (route, route))
    # The priced page prepares too, as its picture with the price covered (#1780).
    covered, = prepare_pages(profile, (reviewed,), ((source.id, "improvements", 1),))
    assert covered.asset_hashes == (sources.covered_page_asset(profile, source, 1),)



def test_mixed_source_foreign_page_identity_cannot_ride_same_site_metadata():
    profile = synthetic_profiles()[0]
    site = profile.facilities[0].title
    src = content("SERVICE REPORT\nSite: " + site + "\nPump inspected.",
                  "SERVICE REPORT\nSite: Different Hospital\nMotor replaced.")
    first, second = route_pages((src,), profile)
    assert first.action == "ready" and first.destination == "improvements"
    assert second.action == "blocked" and second.destination is None
    assert second.page == 2 and "site" in second.reason


def test_report_period_warning_does_not_reclassify_previous_month_activity():
    from app.monthly_report_model import ReportPeriod
    src = content("SERVICE REPORT\nRoutine inspection performed.")
    dated = replace(src, source=replace(src.source, service_date="2026-08-12"))
    decision, = route_pages((dated,), synthetic_profiles()[0], period=ReportPeriod(2026, 9))
    assert decision.action == "blocked" and "month" in decision.reason
    assert decision.page == 1
    assert route_pages((dated,), synthetic_profiles()[0], period=ReportPeriod(2026, 8))[0].action == "ready"


def test_no_empty_mbcx_or_narrative_cross_section_duplicate():
    src = content("SERVICE REPORT\nInspection reviewed the water treatment team's notes.",
                  "UTILITY ANALYSIS\nMonthly meter consumption data.")
    result = route_pages((src,), synthetic_profiles()[0])
    assert [(item.page, item.destination, item.action) for item in result] == [
        (1, "improvements", "ready"), (2, "utility_analysis", "ready")]
    assert all(item.destination != "mbcx_report" for item in result)


def test_duplicate_source_with_conflicting_human_edits_fails_closed():
    src = content("SERVICE REPORT\nFilter replaced.")
    changed = replace(src, source=replace(src.source, classification="MBCx"))
    with pytest.raises(ValueError, match="Conflicting revisions"):
        route_pages((src, changed), synthetic_profiles()[0])


def test_missing_and_malformed_inputs_do_not_invent_routes():
    profile = synthetic_profiles()[0]
    assert route_pages((), profile) == ()
    assert route_pages((content(),), profile) == ()
    src = content("SERVICE REPORT\nInspected.", selected=(2,))
    with pytest.raises(ValueError, match="Selected source page"):
        route_pages((src,), profile)


def test_reviewed_mbcx_financial_page_routes_only_to_mbcx(monkeypatch, tmp_path):
    """Codex review on #959: a priced ENFRA MBCx page with a valid financial-page
    review stays admissible for the MBCx section and nowhere else."""
    from tests.test_monthly_report_mbcx_financial_pages import reviewed, setup
    from app.monthly_report_auto_page_routing import route_pages
    from app.monthly_report_model import ReportPeriod

    profile, content, _ = setup(monkeypatch, tmp_path)
    period = ReportPeriod(2026, 9)
    unreviewed, = route_pages((content,), profile, period=period)
    assert unreviewed.action in {"blocked", "excluded"}
    approved = reviewed(profile, content)
    route, = route_pages((approved,), profile, period=period)
    assert (route.destination, route.action) == ("mbcx_report", "ready")
    moved, = route_pages((approved,), profile, period=period,
                         overrides={approved.source.id: "water_reports"})
    assert (moved.destination, moved.action) == (None, "blocked")


def _two_page_pdf(*texts):
    with pymupdf.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            page.insert_text((50, 50), text)
        return pdf.tobytes()


def test_retained_page_of_omitted_section_is_not_prepared_again(monkeypatch, tmp_path):
    # Review finding on #959: a page owned by a deliberately omitted section was
    # prepared again with every new addition, and merging it switched the
    # section back on. Only the new page may be added.
    from streamlit.testing.v1 import AppTest
    from app import monthly_report_sources as sources
    from app.monthly_report_model import ReportPeriod
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = _two_page_pdf("UTILITY ANALYSIS. Energy use 120 kWh.", "SERVICE REPORT. Pump inspected.")
    ingested, _ = sources.ingest(profile, "synthetic-mixed-retained.pdf", raw)
    source = replace(ingested.source, classification="Reference only", service_date="2026-09-02",
                     facility=profile.facilities[0].key, captions=(), selected_pages=(1, 2))
    source = replace(source, client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in (1, 2)))
    content_ = replace(ingested, source=source)
    block, = sources.prepare_pages(profile, (content_,), ((source.id, "utility_analysis", 1),))
    omitted = replace(block, source="Omit")
    app = AppTest.from_string('''
import streamlit as st
from app.monthly_report_upload_ui import render_uploads
from app.monthly_report_ui import _field
st.session_state['returned'] = render_uploads(
    st.session_state['profile'], st.session_state['period'], 'retained_test', _field,
    attached_blocks=st.session_state['blocks'])
''', default_timeout=30)
    app.session_state["profile"] = profile
    app.session_state["period"] = ReportPeriod(2026, 9)
    app.session_state["retained_test_evidence"] = (content_,)
    app.session_state["blocks"] = {omitted.key: omitted}
    app.run()
    assert not app.exception
    add = next(b for b in app.button if b.label == "Add selected pages and tables to report")
    assert not add.disabled
    add.click().run()
    assert not app.exception
    _, additions, _ = app.session_state["returned"]
    assert "utility_analysis" not in additions
    assert set(additions) == {"improvements"}


def test_work_order_identifier_fields_are_not_section_headings():
    # Review finding on #959: "Work order: WO-123" on a service report made the
    # page ambiguous (no destination), or overrode its Vendor service type.
    profile = synthetic_profiles()[0]
    service = content("SERVICE REPORT\nWork order: WO-123\nPump inspected.")
    route, = route_pages((service,), profile)
    assert (route.action, route.destination) == ("ready", "improvements")
    vendor = content("Work order # 123\nPump inspected.", classification="Vendor service")
    route, = route_pages((vendor,), profile)
    assert (route.action, route.destination) == ("ready", "improvements")
    summary = content("WORK ORDER SUMMARY\nPM closed.", classification="Vendor service")
    assert route_pages((summary,), profile)[0].section == "work_orders"


def _intake_app(profile, content_, blocks, key):
    from streamlit.testing.v1 import AppTest
    from app.monthly_report_model import ReportPeriod
    app = AppTest.from_string(f'''
import streamlit as st
from app.monthly_report_upload_ui import render_uploads
from app.monthly_report_ui import _field
st.session_state['returned'] = render_uploads(
    st.session_state['profile'], st.session_state['period'], {key!r}, _field,
    attached_blocks=st.session_state['blocks'])
''', default_timeout=30)
    app.session_state["profile"] = profile
    app.session_state["period"] = ReportPeriod(2026, 9)
    app.session_state[key + "_evidence"] = (content_,)
    app.session_state["blocks"] = blocks
    app.run()
    assert not app.exception
    return app


def _ingested(monkeypatch, tmp_path, profile, *texts, classification="Reference only", selected=None):
    from app import monthly_report_sources as sources
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    ingested, _ = sources.ingest(profile, "synthetic-routing-" + str(len(texts)) + ".pdf", _two_page_pdf(*texts))
    pages = tuple(range(1, len(texts) + 1))
    source = replace(ingested.source, classification=classification, service_date="2026-09-02",
                     facility=profile.facilities[0].key, captions=(),
                     selected_pages=pages if selected is None else selected)
    source = replace(source, client_page_reviews=tuple((n, page_fingerprint(source, n)) for n in pages))
    return replace(ingested, source=source)


def test_unselected_retained_page_does_not_abort_another_addition(monkeypatch, tmp_path):
    # Review finding on #959: a deselected page that a report block still owns
    # was prepared again, and preparation refused it and dropped the whole Add.
    from app import monthly_report_sources as sources
    profile = synthetic_profiles()[0]
    full = _ingested(monkeypatch, tmp_path, profile,
                     "UTILITY ANALYSIS. Energy use 120 kWh.", "SERVICE REPORT. Pump inspected.")
    block, = sources.prepare_pages(profile, (full,), ((full.source.id, "utility_analysis", 1),))
    deselected = replace(full, source=replace(full.source, selected_pages=(2,)))
    app = _intake_app(profile, deselected, {block.key: block}, "deselected_test")
    add = next(b for b in app.button if b.label == "Add selected pages and tables to report")
    add.click().run()
    assert not app.exception and not app.error
    _, additions, _ = app.session_state["returned"]
    assert set(additions) == {"improvements"}


def test_keep_as_reference_only_can_override_automatic_routing(monkeypatch, tmp_path):
    # Review finding on #959: a "Reference only" file showed "Keep as reference
    # only" by default while its service page was routed to Activity, and
    # choosing the option already shown recorded nothing.
    from app.monthly_report_upload_ui import AUTO_PAGE_ROUTE
    profile = synthetic_profiles()[0]
    reference = _ingested(monkeypatch, tmp_path, profile, "SERVICE REPORT. Pump inspected.")
    app = _intake_app(profile, reference, {}, "reference_test")
    selector = next(s for s in app.selectbox
                    if s.label == "Report section for " + reference.source.filename)
    assert selector.value == AUTO_PAGE_ROUTE
    assert not next(b for b in app.button if b.label == "Add selected pages and tables to report").disabled
    selector.set_value("Do not embed").run()
    assert not app.exception
    add = next(b for b in app.button if b.label == "Add selected pages and tables to report")
    assert add.disabled
    selector = next(s for s in app.selectbox
                    if s.label == "Report section for " + reference.source.filename)
    selector.set_value(AUTO_PAGE_ROUTE).run()
    assert not next(b for b in app.button if b.label == "Add selected pages and tables to report").disabled


def test_unclassified_reviewed_page_routes_to_activity():
    """#1169 Step 6: a selected page whose classification names no section
    used to vanish from the Add with no warning. A reviewed page now goes to
    the general activity home; an unreviewed one keeps its destination so the
    Add fails closed until it is reviewed, exactly like a headed page."""
    profile = synthetic_profiles()[0]
    plain = content("Inspection notes. Pump checked.", classification="Reference only")
    route, = route_pages((plain,), profile)
    assert (route.section, route.destination, route.action) == ("unclassified", "improvements", "ready")
    unreviewed = replace(plain, source=replace(plain.source, client_page_reviews=()))
    route, = route_pages((unreviewed,), profile)
    assert (route.destination, route.action) == ("improvements", "review")


def test_typed_destinationless_sections_keep_reference_behavior():
    """The unclassified fallback must not swallow sections that have their own
    structured editors. Training progress pages print in Training (#1780)."""
    profile = synthetic_profiles()[0]
    for heading in ("PROPOSAL\nReplacement pending review.",
                    "CAPITAL RENEWAL\nEquipment condition documented.",
                    "WORK ORDER SUMMARY\nPM closed.",
                    "ORGANIZATIONAL CHART\nReporting lines."):
        route, = route_pages((content(heading),), profile)
        assert route.destination is None and route.action == "reference"


def test_ready_delegated_water_page_reaches_activity_add():
    """#1169 Step 6: a reviewed water page owned by the Water section's page
    manager is no longer excluded from the Activity Add. An unreviewed one
    stays with the Water manager, and an omitted water section is never
    switched back on (the #959 invariant)."""
    from app.monthly_report_auto_page_routing import batch_destinations
    profile = synthetic_profiles()[0]
    water = content("WATER TREATMENT REPORT\nConductivity 250 uS/cm.",
                    classification="Water treatment")
    ready, = route_pages((water,), profile)
    assert (ready.destination, ready.action) == ("water_reports", "ready")
    selected = {water.source.id: frozenset((1,))}
    owners = (water.source.id,)
    assert batch_destinations((ready,), owners, (), selected) == [
        (water.source.id, "water_reports", 1)]
    assert batch_destinations((ready,), owners, ("water_reports",), selected) == []
    unreviewed = replace(water, source=replace(water.source, client_page_reviews=()))
    review, = route_pages((unreviewed,), profile)
    assert (review.destination, review.action) == ("water_reports", "review")
    assert batch_destinations((review,), owners, (), selected) == []
