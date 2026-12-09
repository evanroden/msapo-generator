"""Synthetic pasted notes and prompt inspection; no external reader calls."""

from dataclasses import asdict, replace
import json

import pytest

from app import monthly_report_ai as ai
from app.monthly_report_ai_ui import copilot_source
from app.monthly_report_model import (
    BlockSpec, ColumnSpec, ReportPeriod, ReportTable, ResolvedBlock,
    SectionSpec, synthetic_draft, synthetic_profiles,
)
from app.monthly_report_prompts import DRAFT_PROMPT, copilot_prompt, parse_copilot


PROFILE = synthetic_profiles()[0]
PERIOD = ReportPeriod(2026, 9)


@pytest.mark.parametrize("statement", [
    "Work completed included replacing the pump seal",
    "Vendor visits were rescheduled",
    "Issues remained open after inspection",
    "Quotes were requested for the pump",
    "Meetings confirmed the shutdown plan",
    "Training was delivered to the facilities team",
    "Safety improvements were reviewed",
    "Upcoming work includes checking the seal",
])
def test_heading_words_in_cited_content_do_not_drop_or_retarget_notes(statement):
    notes = ("2. VENDOR VISITS & SERVICE REPORTS\n"
             f"{statement} [email from service team, 09/03]\n"
             "09/04 Inspected the pump [service report, 09/04]")
    source, unmatched, excluded = copilot_source(notes, PROFILE, PERIOD)
    assert not unmatched and excluded == 0
    assert [fact.kind for fact in source.facts] == ["finding", "finding"]
    assert [fact.text for fact in source.facts] == [statement, "09/04 Inspected the pump"]
    assert [fact.page for fact in source.facts] == [1, 2]
    assert source.page_texts[0] == statement + " [email from service team, 09/03]"
    assert all("verify the cited original" in fact.flags[0] for fact in source.facts)


@pytest.mark.parametrize("heading", [
    "Work completed needs checking", "Training status is unclear", "Safety observations",
])
def test_uncited_heading_like_prose_remains_visible_without_changing_section(heading):
    raw = "* " + heading
    lines, unmatched = parse_copilot("1. WORK COMPLETED\n" + raw + "\n09/04 Inspected pump")
    assert unmatched == ((2, raw),)
    assert [(line.section, line.source, line.line) for line in lines] == [
        (1, "Source not supplied", 3),
    ]


@pytest.mark.parametrize("section,heading", [
    (1, "## 1. WORK COMPLETED"),
    (2, "**2) Vendor visits & service reports:**"),
    (3, "3. Issues & equipment problems"),
    (4, "4. Quotes & proposals:"),
    (5, "5. MEETINGS & CLIENT COMMUNICATION"),
    (6, "__6. Training__"),
    (7, "7. Safety & improvements"),
    (8, "8. Upcoming / follow-ups"),
    (2, "VENDOR VISITS"),
    (3, "ISSUES"),
    (4, "QUOTES"),
    (5, "MEETINGS"),
    (7, "SAFETY"),
    (8, "UPCOMING"),
])
def test_complete_structural_headings_still_route_dated_content(section, heading):
    lines, unmatched = parse_copilot(heading + "\n09/03 Checked pump [email, 09/03]")
    assert not unmatched
    assert len(lines) == 1 and lines[0].section == section
    assert lines[0].text == "09/03 Checked pump"


def test_cited_exact_heading_is_content_and_absent_section_stays_unmatched():
    notes = "Training was delivered [meeting, 09/03]"
    assert parse_copilot(notes) == ((), ((1, notes),))
    lines, unmatched = parse_copilot("1. WORK COMPLETED\nTraining [meeting, 09/03]")
    assert not unmatched
    assert [(line.section, line.text) for line in lines] == [(1, "Training")]


@pytest.mark.parametrize("section,kind", [
    (1, "action"), (2, "finding"), (3, "issue"), (4, "proposal"),
    (5, "finding"), (6, "training"), (7, "improvement"), (8, "follow_up"),
])
@pytest.mark.parametrize("join_wrapped_description", [False, True])
def test_prompt_supplied_descriptive_headings_keep_their_section(section, kind, join_wrapped_description):
    prompt_lines = copilot_prompt(PROFILE, PERIOD).splitlines()
    start = next(i for i, line in enumerate(prompt_lines) if line.startswith(f"{section}. "))
    heading = prompt_lines[start]
    if join_wrapped_description:
        for line in prompt_lines[start + 1:]:
            if not line.startswith("   "):
                break
            heading += " " + line.strip()
    source, unmatched, excluded = copilot_source(
        "1. WORK COMPLETED\n" + heading + "\n09/03 Checked pump [email, 09/03]",
        PROFILE, PERIOD,
    )
    assert not unmatched and excluded == 0
    assert [fact.kind for fact in source.facts] == [kind]


@pytest.mark.parametrize("text", [
    "Training - training given or received yesterday",
    "Upcoming / follow-ups - scheduled work was cancelled",
])
def test_arbitrary_descriptions_are_still_content(text):
    lines, unmatched = parse_copilot("1. WORK COMPLETED\n" + text + " [email, 09/03]")
    assert not unmatched
    assert [(line.section, line.text) for line in lines] == [(1, text)]


def vendor_draft(columns, rows, extra_tables=()):
    spec = BlockSpec("subcontractor_matrix", "table", columns=tuple(
        ColumnSpec(f"column-{i}", title) for i, title in enumerate(columns)
    ))
    return replace(
        synthetic_draft(PROFILE, PERIOD),
        sections=(SectionSpec("subcontractors", "6", "Sub-Contractor Status", (spec,)),),
        blocks=(ResolvedBlock("subcontractor_matrix", "This month", rows=rows,
                              extra_tables=extra_tables),),
    )


@pytest.mark.parametrize("heading", [
    "Vendor", "Vendor name", "Company", "Company Name", "Contractor",
    "Contractor Name", "Subcontractor", "Sub-contractor name", "Supplier",
    "  COMPANY\n NAME  ",
])
def test_explicit_vendor_name_columns_preserve_spelling_and_order(heading):
    draft = vendor_draft((heading,), (("Synthetic Service",), ("",), (),
                                     ("Synthetic Service",), ("Other Synthetic Co.",)))
    assert ai.vendor_names(draft) == ("Synthetic Service", "Other Synthetic Co.")


@pytest.mark.parametrize("heading", [
    "Vendor Contact", "Company Contact Name", "Contractor Representative",
    "Vendor Email", "Company E-mail", "Contractor Phone", "Vendor / Contact",
    "Vendor Address", "Vendor Status", "Vendor Notes", "Vendor Contact / Company",
    "Contact at Company", "", "Name",
])
def test_contact_and_unrelated_columns_never_establish_vendor_names(heading):
    draft = vendor_draft(("Vendor", heading), (("Synthetic Service", "OMIT-CANARY"),))
    assert ai.vendor_names(draft) == ("Synthetic Service",)


def test_both_prompt_paths_minimize_custom_and_extra_tables_without_mutating_them():
    draft = vendor_draft(
        ("Vendor Contact", "Vendor", "Company Email", "Vendor Phone"),
        (("PERSON-CANARY", "Synthetic Service", "omit@example.invalid", "+1 202-555-0199"),),
        (ReportTable(("Company", "Contractor Contact", "Vendor Status"),
                     (("Other Synthetic Co.", "EXTRA-PERSON-CANARY", "STATUS-CANARY"),)),),
    )
    before = asdict(draft)
    vendors = ai.vendor_names(draft)
    assert vendors == ("Synthetic Service", "Other Synthetic Co.")
    prompt = copilot_prompt(PROFILE, PERIOD, vendors)
    source, _, _ = copilot_source("1. WORK COMPLETED\n09/03 Inspected pump [email, 09/03]",
                                  PROFILE, PERIOD)
    _, content, _ = ai.drafting_request("activity_summary", (source,), PERIOD, vendors)
    payload = json.loads(content[0]["text"][len(DRAFT_PROMPT) + 1:])
    assert payload["vendors"] == list(vendors)
    for canary in ("PERSON-CANARY", "omit@example.invalid", "+1 202-555-0199",
                   "EXTRA-PERSON-CANARY", "STATUS-CANARY"):
        assert canary not in prompt and canary not in content[0]["text"]
    assert asdict(draft) == before


def test_copilot_prompt_separates_report_sites_from_contract_thermal_lookup():
    from app.monthly_report_model import Facility, ReportPeriod

    thermal_only = Facility("synthetic-other", "Synthetic Other Thermal Site")
    prompt = copilot_prompt(PROFILE, ReportPeriod(2028, 2),
                            contract_facilities=(*PROFILE.facilities, thermal_only))
    monthly, standing = prompt.split("9. STANDING THERMAL SERVICES (REFERENCE ONLY)", 1)
    assert "2028-02-01 to 2028-02-29" in monthly
    assert "Outlook" in monthly and "calendar" in monthly and "SharePoint" in monthly
    assert "not proof that work happened" in monthly
    assert PROFILE.facilities[0].title in monthly
    assert thermal_only.title not in monthly
    assert PROFILE.facilities[0].title in standing
    assert standing.count(thermal_only.title) == 1 and "2028-02-29" in standing
    assert "Do not include cost totals" in standing


def test_copilot_thermal_appendix_stays_out_of_monthly_facts():
    answer = (
        "8. UPCOMING / FOLLOW-UPS\n"
        "09/25 Confirm pump repair scope [email: plan]\n"
        "## 9. Standing Thermal Services (Reference Only)\n"
        "08/11 Other Site | boiler | 800 kW [SharePoint: equipment register]\n"
        "| Other Site | chilled water | 100 tons | [SharePoint: service schedule] |"
    )
    source, unmatched, priced = copilot_source(answer, PROFILE, PERIOD)
    assert priced == 0
    assert len(source.facts) == 1 and source.facts[0].kind == "follow_up"
    assert (4, "08/11 Other Site | boiler | 800 kW [SharePoint: equipment register]") in unmatched
    assert any("100 tons" in row for _, row in unmatched)


@pytest.mark.parametrize("period, dates", [
    (ReportPeriod(2028, 2), "2028-02-01 to 2028-02-29"),
    (ReportPeriod(2026, 12), "2026-12-01 to 2026-12-31"),
    (ReportPeriod(2027, 1), "2027-01-01 to 2027-01-31"),
])
def test_copy_scope_uses_current_period_not_report_title_or_storage_ids(period, dates):
    profile = replace(PROFILE, title="REPORT-PROSE-CANARY", key="ACCOUNT-KEY-CANARY")
    text = copilot_prompt(profile, period)
    assert dates in text and "inclusive" in text
    assert "Contract facility catalog unavailable" in text
    assert "no activity" in text and "None found" in text
    assert "Capacity | Units | Source date" in text
    assert "REPORT-PROSE-CANARY" not in text and "ACCOUNT-KEY-CANARY" not in text


def test_copilot_catalog_alias_conflict_is_visible_and_not_sent_as_search_term():
    from app.monthly_report_model import Facility
    north = Facility("north-key", "Synthetic North", ("SHARED-ALIAS",))
    south = Facility("south-key", "Synthetic South", ("SHARED-ALIAS",))
    profile = replace(PROFILE, facilities=(north,))
    text = copilot_prompt(profile, PERIOD, contract_facilities=(north, south))
    monthly, standing = text.split("9. STANDING THERMAL SERVICES (REFERENCE ONLY)")
    assert "Synthetic North" in monthly and "Synthetic South" not in monthly
    assert "Synthetic North; Synthetic South" in standing
    assert "Some facility names overlap" in standing
    assert "SHARED-ALIAS" not in text and "north-key" not in text and "south-key" not in text


def test_saved_copilot_path_uses_only_selected_contract_catalog(monkeypatch):
    from app import monthly_report_ai_ui as ui, monthly_report_library as library
    from app import monthly_report_start_ui as start
    from app.monthly_report_model import Facility
    other = Facility("other", "Synthetic Contract Sibling")
    foreign = replace(PROFILE, contract="FOREIGN-CONTRACT-CANARY")
    def choices(contract, profiles):
        assert contract == PROFILE.contract
        assert profiles == (PROFILE,)
        return (*PROFILE.facilities, other)
    monkeypatch.setattr(library, "list_profiles", lambda contract: (PROFILE, foreign))
    monkeypatch.setattr(start, "site_choices", choices)
    draft = synthetic_draft(PROFILE, PERIOD)
    text = ui.saved_copilot_prompt(draft)
    monthly, standing = text.split("9. STANDING THERMAL SERVICES (REFERENCE ONLY)")
    assert other.title not in monthly and other.title in standing
    assert "FOREIGN-CONTRACT-CANARY" not in text


@pytest.mark.parametrize("heading", [
    "9. Standing Thermal Services (Reference Only)",
    "**9) Standing thermal services — reference only**",
    "9. STANDING THERMAL SERVICES",
    "9. Standing thermal services (all contract sites)",
    "### 9. Contract-wide thermal services: all sites",
    "**Standing thermal services — all contract facilities (reference only)**",
])
def test_thermal_appendix_cannot_restart_monthly_fact_routing(heading):
    notes = ("1. WORK COMPLETED\n09/03 Inspected pump [email: service]\n"
             + heading + "\n8. UPCOMING / FOLLOW-UPS\n"
             "09/06 Other Site | boiler | 800 kW [file: capacity]")
    source, unmatched, excluded = copilot_source(notes, PROFILE, PERIOD)
    assert len(source.facts) == 1 and excluded == 0
    assert any("800 kW" in text for _, text in unmatched)
    assert all("800 kW" not in text for text in source.page_texts)


def test_clipboard_component_payload_and_accessible_feedback(monkeypatch):
    from app import monthly_report_ai_ui as ui
    import re
    captured = []
    monkeypatch.setattr(ui.st, "iframe", lambda html, **kwargs: captured.append(html))
    text = copilot_prompt(PROFILE, PERIOD) + '\nSynthetic "quotes" & </script>'
    ui.copy_prompt(text)
    html = captured[0]
    payload = re.search(r"const text=(.*?);const button=", html).group(1)
    assert json.loads(payload) == text
    assert html.count("</script>") == 1
    assert 'role="status"' in html and 'aria-live="polite"' in html
    assert "Open View prompt text below to copy manually" in html


def test_monthly_thermal_sentence_cannot_switch_off_monthly_evidence():
    notes = ("8. UPCOMING / FOLLOW-UPS\n"
             "09/06 Standing thermal services at a selected site will be reviewed [email: follow-up]\n"
             "09/08 Check pump again [email: work]")
    source, unmatched, _ = copilot_source(notes, PROFILE, PERIOD)
    assert len(source.facts) == 2
    assert not unmatched


def test_conversational_thermal_heading_stops_open_followup_section():
    notes = ("8. UPCOMING / FOLLOW-UPS\n"
             "09/08 Check pump again [email: work]\n"
             "9. Standing thermal services (all contract sites)\n"
             "Other Site | boiler | 800 kW [file: capacity]")
    source, unmatched, _ = copilot_source(notes, PROFILE, PERIOD)
    assert len(source.facts) == 1
    assert any("800 kW" in text for _, text in unmatched)
    assert all("800 kW" not in text for text in source.page_texts)


def test_prompt_searches_late_documentation_without_redating_actual_work():
    period = ReportPeriod(2026, 11)
    text = copilot_prompt(PROFILE, period)
    monthly, _ = text.split("9. STANDING THERMAL SERVICES (REFERENCE ONLY)", 1)
    assert "one week at a time" in monthly
    assert "2026-10-25 through 2026-12-07" in monthly
    assert "another facility on the same contract" in monthly
    assert "service/event date first" in monthly
    assert "document or message date in the source citation" in monthly


def test_citation_only_and_date_only_notes_stay_visible_but_are_not_facts():
    citation_only = "[email: service evidence, 09/03]"
    date_only = "09/03 [email: service evidence, 09/03]"
    notes = ("1. WORK COMPLETED\n" + citation_only + "\n" + date_only +
             "\n09/04 Inspected the pump [report, 09/08]")
    source, unmatched, excluded = copilot_source(notes, PROFILE, PERIOD)
    assert unmatched == ((2, citation_only), (3, date_only))
    assert [fact.text for fact in source.facts] == ["09/04 Inspected the pump"]
    assert source.page_texts == ("09/04 Inspected the pump [report, 09/08]",)
    assert excluded == 0
