"""A sentence that says there is nothing to report prints as written and ends with its month.

It used to become an issue: "Ongoing — No equipment performance issues to report.",
carried on into the next month as an open one. All names here are synthetic.
"""
from dataclasses import replace
from io import BytesIO
import itertools
import signal

import pytest
from docx import Document
from streamlit.testing.v1 import AppTest

from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx
from app.monthly_report_followups import problems, report_text, seed_followups
from app.monthly_report_issues import canonical_issues, remove_issue_statement
from app.monthly_report_model import (
    Facility, ReportDraft, ReportFollowUp, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock, default_sections,
)
from app.monthly_report_nothing_to_report import nothing_row, nothing_to_report
from app.monthly_report_preview import section_preview_docx
from app.monthly_report_setup import merge_drafts, new_month_draft

PROFILE = ReportProfile("Synthetic Health", "synthetic", "Synthetic", (
    Facility("north", "North Valley Hospital", ("NVH",)), Facility("ann", "St. Ann's Medical Center", ())), "multi_site")
SENTENCE = "No equipment performance issues to report."

NOTHING = """
No equipment performance issues to report.|There were no equipment issues this month.|None.|None|N/A|n.a.|-|—|(None)|“No issues.”
No equipment performance issues were identified during this period.|There are currently no open equipment issues.|0 equipment issues.
There are no equipment performance issues to report, at this time.|We have no equipment issues to report for October 2026.
Nothing to report this month.|None to report.|None noted.|Equipment Performance Issues: None|Issues – none|Equipment issues: N/A
No equipment performance issues to report. All equipment is operating normally.|None – all equipment operating normally
All systems remained operational during the month of November 2026.|No issues or concerns to report.|No equipment/system issues.
No equipment failures or outages were reported in November.|Ongoing — No equipment performance issues to report.
No equipment performance issues to report as of October 31, 2026.|No issues as of Dec. 1, 2026.|No issues reported during 12/2026
No equipment-related issues this month.|No performance issues noted with any equipment.|No equipment was down this month.
At this time, there are no equipment performance issues to report.|No equipment performance issues were identified by ENFRA.
No major breakdowns or malfunctions in Q4.|There have been no equipment outages since the last report.|Equipment failures: 0
ENFRA did not experience any equipment issues this month.|All equipment operated within normal parameters in November.
Nothing of significance to report|No deficiencies were noted during rounds.|No further action required.|No issues with the fire alarm system.
North Valley Hospital: No issues to report.|NVH - none|St. Ann’s Medical Center: No equipment issues this month.|Both sites are operating normally.
No issues at North Valley Hospital.|No equipment issues at NVH or St. Ann's Medical Center.|No issues with chillers, boilers, or pumps.
Chillers: No issues|Boilers: None|CH-2: no issues|Chillers 1, 2 and 3: no issues|AHU-1: none|Hot water: no issues|CH-1 is operating normally.
Equipment out of service: None|Open issues: 0|Equipment status: normal|Building 2: no issues|No chillers are down.
"""
AN_ISSUE = """
No new equipment issues; CH-2 vibration remains ongoing.|No current equipment issues. CH-2 inspection is pending.|No issues, except CH-2
No equipment issues at AHU-1; CH-2 remains under investigation.|No issues at St. Mary's Medical Center, chiller failed
No major issues were identified, but the BAS lost communication.|No failures found; root cause unknown.|No equipment issues at Unknownville.
No cooling in OR 3.|No flow at CHWP-2|No power to the panel|No power|No heat|No chilled water at the hospital|No hot water issues|Hot water: none
No spare parts for CH-1|No response from vendor on open issues.|No repair completed|No maintenance was performed|No issues resolved this month.
None of the chillers start.|None of the equipment is operational|Nothing works at the plant.|Nothing is running|No equipment is running
No downtime on CH-1; bearing noise continues|CH-2 surging: no issues this month|CH-1 operational and CH-2 down|CH-1 online, CH-2 offline
All equipment is down.|All equipment is running hot.|All equipment operational with CH-2 offline|Equipment is down|Both chillers are down
Equipment failure. No other issues.|Equipment outage reported, no other issues|Open issues: 1|Equipment failures: 3|Equipment out of service
Equipment out of service: CH-2|Problems reported by the hospital: none resolved|Boiler 2 repair: none scheduled|CH-2: N/A until repair
CH-2 vibration|CH-2 open|Issue 4|No. 2 boiler issues|#2 boiler issue|Equipment issues|Ongoing|Chillers|North Valley Hospital|0
"""
REAL = ("CH-2 is down", "Boiler tube leak", "repair pending", "AHU-3 offline", "Pump 4 replaced", "CH-2 pending",
        "2 units down", "power outage at NVH", "an active alarm", "No power", "no chilled water")
SAID = ("No equipment issues", "No issues to report", "None", "Nothing to report", "No other issues", "N/A",
        "All other equipment is operating normally", "Chillers: no issues", "No issues at NVH", "No issues with CH-1")


def lines(block):
    return [text for line in block.strip().split("\n") for text in line.split("|")]


def test_every_usual_wording_counts_and_nothing_with_an_issue_does():
    assert [text for text in lines(NOTHING) if not nothing_to_report(text, profile=PROFILE)] == []
    assert [text for text in (*lines(AN_ISSUE), "", "  ") if nothing_to_report(text, profile=PROFILE)] == []
    assert not nothing_to_report("No issues at North Valley Hospital.")  # Without its report the name says nothing.
    joined = [text for real, said, mark in itertools.product(
        REAL, SAID, (", ", "; ", ". ", "\n", " - ", ": ", " but ", " and ", " except ", " with ", " (", "\n- "))
        for text in (real + mark + said, said + mark + real)]
    assert [text for text in joined if nothing_to_report(text, profile=PROFILE)] == []


def test_proposals_have_words_of_their_own():
    for text in ("None", "No proposals this month.", "There are no pending proposals at this time.", "Proposals: none",
                 "No new proposals were submitted this month.", "No quotes or proposals to report."):
        assert nothing_to_report(text, "proposal"), text
    for text in ("Proposal 1182", "No response on proposal 1182", "No approval yet", "No equipment issues",
                 "No proposals this month; CH-2 quote is pending with the client"):
        assert not nothing_to_report(text, "proposal"), text


def test_a_long_line_is_read_at_once():
    """A pattern with two readings of the same words would take minutes here."""
    def late(*_):
        raise AssertionError("reading one line took seconds")
    before = signal.signal(signal.SIGALRM, late)
    try:
        for start, unit in itertools.product(
                ("", "no issues ", "none ", "no "),
                ("no ", "new open current ", "chillers and boilers, ", "the plant ", "issues or issues ", "at this time, ",
                 "none to report ", "hot water ", "chillers: ", "reported at the site ", "- ", "no issues. ", "ok normally ")):
            signal.setitimer(signal.ITIMER_REAL, 5)
            assert not nothing_to_report((start + unit * 200)[:390] + " leak")
        assert not nothing_to_report("No issues. " * 40)  # Longer than any such sentence.
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


@pytest.mark.parametrize("row, said", [
    (("North Valley Hospital", "None", "N/A"), "North Valley Hospital: None"),
    (("NVH", "No issues to report", ""), "NVH: No issues to report"),
    (("North Valley Hospital", "Chillers", "None"), "North Valley Hospital, Chillers: None"),
    (("None", "", ""), ""), (("1", "None", "N/A"), ""), (("-", "-", "-"), ""),  # A template row.
    (("Unknownville", "None", "N/A"), None), (("CH-2 leaks", "None", "N/A"), None), (("Chilled water", "None", ""), None),
    (("NVH", "No heat", "None"), None), (("NVH", "None", "Open"), None), (("", "", ""), None),
])
def test_a_table_row_that_reports_nothing(row, said):
    assert nothing_row(row, profile=PROFILE) == said


def report(text="", *tables, follow_ups=(), blocks=None, sections=("issues",), month=8):
    return ReportDraft(PROFILE, ReportPeriod(2026, month), "Synthetic Operator",
                       tuple(section for section in default_sections() if section.key in sections),
                       blocks or (ResolvedBlock("equipment_issues", "This month", text=text, extra_tables=tables),),
                       follow_ups=follow_ups, synthetic=True)


def printed(draft):
    document = Document(BytesIO(assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)))
    return [paragraph.text for paragraph in document.paragraphs]


def cards(draft):
    return [item.text for item in draft.follow_ups if item.included]


@pytest.mark.parametrize("text", [SENTENCE, "None.", "North Valley Hospital: none\n\nSt. Ann's Medical Center: none"])
def test_a_section_without_an_issue_has_no_card_and_nothing_to_carry(text):
    draft = canonical_issues(report(text))
    assert not draft.follow_ups and draft.blocks[0].text == text
    assert canonical_issues(draft) == draft
    assert not any("Ongoing" in line for line in printed(draft))
    assert not new_month_draft(draft, ReportPeriod(2026, 9)).follow_ups
    if text == SENTENCE:  # It can be taken out, and the same import does not bring it back.
        emptied = remove_issue_statement(draft)
        assert not emptied.blocks[0].text and not canonical_issues(merge_drafts(emptied, report(text))).blocks[0].text


def test_beside_an_issue_such_a_line_keeps_its_place_and_prints_without_a_status():
    draft = canonical_issues(report("- North Valley Hospital: no issues\n- Boiler 2 tube leak\n- Chillers: none"))
    assert cards(draft) == ["North Valley Hospital: no issues", "Boiler 2 tube leak", "Chillers: none"]
    assert not draft.blocks[0].text and not any(problems(item, draft) for item in draft.follow_ups)
    lines = [line for line in printed(draft) if "issues" in line or "leak" in line or "none" in line]
    assert lines[-3:] == ["North Valley Hospital: no issues", "Ongoing — Boiler 2 tube leak", "Chillers: none"]
    preview = Document(BytesIO(section_preview_docx(draft, "issues")))
    assert "Chillers: none" in [paragraph.text for paragraph in preview.paragraphs]
    assert cards(new_month_draft(draft, ReportPeriod(2026, 9))) == ["Boiler 2 tube leak"]


def test_an_item_saved_before_is_read_the_same_way_unless_someone_wrote_more():
    saved = ReportFollowUp("issue-old", "issue", SENTENCE, "2026-07")
    draft = report(follow_ups=(saved,))
    assert report_text(saved) == SENTENCE and SENTENCE in printed(draft)
    assert not seed_followups(replace(draft, period=ReportPeriod(2026, 9)))
    for more in (replace(saved, update="CH-2 tripped on the 3rd."), replace(saved, status="resolved"),
                 replace(saved, text=SENTENCE + " CH-2 inspection is pending.")):
        assert report_text(more).startswith(("Ongoing — ", "Resolved — "))
    assert len(seed_followups(report(follow_ups=(replace(saved, update="CH-2 tripped."),), month=9))) == 1


REGISTER = ("Site", "Issue", "Status", "Owner", "Date")


def test_a_register_row_without_an_issue_does_not_print_its_status_or_owner():
    table = ReportTable(REGISTER, (("North Valley Hospital", "None", "Closed", "J. Smith", "8/31/2026"),
                                   ("St. Ann's Medical Center", "Pump 4 leak", "Open", "J. Smith", "8/12/2026")), "source:one")
    draft = canonical_issues(report("", table))
    assert cards(draft)[0] == "North Valley Hospital: None" and cards(draft)[1].startswith("Pump 4 leak\n")
    assert not draft.follow_ups[0].references and draft.follow_ups[1].references == ("source:one",)
    assert canonical_issues(merge_drafts(draft, report("", table))).follow_ups == draft.follow_ups
    assert len(new_month_draft(draft, ReportPeriod(2026, 9)).follow_ups) == 1


@pytest.mark.parametrize("columns, row", [
    (REGISTER, ("", "None", "Closed", "J. Smith", "8/31/2026")), (("Equipment", "Finding"), ("None", "N/A")),
])
def test_a_template_row_prints_none_only_where_nothing_else_stands(columns, row):
    alone = canonical_issues(report("", ReportTable(columns, (row,), "source:one")))
    assert not alone.follow_ups and alone.blocks[0].text == "None"
    beside = canonical_issues(report("Boiler 2 tube leak", ReportTable(columns, (row,), "source:one")))
    assert cards(beside) == ["Boiler 2 tube leak"] and not beside.blocks[0].text


def test_a_month_without_proposals_offers_nothing_to_carry_over():
    text = "No proposals this month."
    prior = report(sections=("proposals",), blocks=(ResolvedBlock("proposals", "This month", text=text),))
    assert text in printed(prior)
    assert not new_month_draft(prior, ReportPeriod(2026, 9)).follow_ups
    item = ReportFollowUp("proposal-old", "proposal", text, "2026-07", status="not_confirmed")
    draft = replace(prior, blocks=(ResolvedBlock("proposals", "Omit"),), follow_ups=(item,))
    assert report_text(item) == text and not problems(item, draft)
    assert not [check for check in preflight(draft) if check.block_key == item.key]


def test_the_card_says_why_it_prints_without_a_status():
    app = AppTest.from_string("""
import streamlit as st
from app.monthly_report_issues import render_issue_cards
from app.monthly_report_ui import _field
st.session_state["draft"] = render_issue_cards(st.session_state["draft"], "issue_probe", _field)
""", default_timeout=20)
    app.session_state["draft"] = report("- Chillers: none\n- Boiler 2 tube leak")
    app.run()
    assert not app.exception
    assert [caption.value for caption in app.caption].count(
        "Prints as written, without a status. Next month's report starts without it.") == 1
