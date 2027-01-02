"""#1798 AI-reader items. Synthetic sources, mocked reader; no paid calls."""
from dataclasses import replace
import time

import pytest

from app import monthly_report_ai as ai
from app import monthly_report_ai_coverage as coverage
from app import monthly_report_structured_uploads as structured
from app.monthly_report_content_policy import (
    contains_private_detail, technical_source_text)
from app.monthly_report_fact_provenance import (
    verify_completed_claims, verify_draft_outcomes, verify_result_claims)
from app.monthly_report_model import ReportPeriod, ReportSource, synthetic_profiles
from app.monthly_report_prompts import DRAFT_PROMPT, EXTRACT_PROMPT
from app.monthly_report_sources import SourceContent

PROFILE = synthetic_profiles()[1]  # two sites: north, south
PERIOD = ReportPeriod(2026, 9)


def source(pages, **kw):
    return ReportSource(kw.pop("id", "src1798"), kw.pop("filename", "synthetic.pdf"),
                        "d" * 64, kw.pop("suffix", ".pdf"),
                        page_texts=tuple(pages), **kw)


def fact(page, kind, text, quote):
    return {"page": page, "kind": kind, "text": text, "quote": quote}


# 1. Water write-up: summarize readings, exclude technician/address/disclaimer.
def test_prompts_summarize_readings_and_exclude_private_boilerplate():
    for prompt in (EXTRACT_PROMPT, DRAFT_PROMPT):
        low = prompt.casefold()
        assert "summar" in low and "reading" in low
        assert "technician" in low and "address" in low and "disclaimer" in low


def test_technical_projection_strips_technician_address_and_disclaimer():
    page = ("Technician: Jane Doe\n123 Main Street, Buffalo, NY 14201\n"
            "Disclaimer: readings are for information only and do not guarantee results.\n"
            "Chlorine measured 1.2 ppm and remained within range.")
    projected = technical_source_text(page)
    assert "Jane Doe" not in projected
    assert "123 Main Street" not in projected
    assert "Disclaimer" not in projected
    assert "Chlorine measured 1.2 ppm" in projected


def test_private_or_boilerplate_fact_is_skipped_not_fatal_to_siblings():
    page = ("Technician Jane Doe recorded chlorine at 1.2 ppm. "
            "Disclaimer: this report does not guarantee results. "
            "The cooling tower was inspected and found clean.")
    value = {"facts": [
        fact(1, "reading", "Technician Jane Doe recorded chlorine at 1.2 ppm.",
             "Technician Jane Doe recorded chlorine at 1.2 ppm."),
        fact(1, "finding", "Disclaimer: this report does not guarantee results.",
             "Disclaimer: this report does not guarantee results."),
        fact(1, "action", "The cooling tower was inspected and found clean.",
             "The cooling tower was inspected and found clean."),
    ]}
    facts = ai.normalize_facts(value, source([page]), (1,), PROFILE, PERIOD)
    assert [f.text for f in facts] == ["The cooling tower was inspected and found clean."]


def test_draft_drops_disclaimer_paragraph_keeps_work():
    page = "The cooling tower was inspected and found clean."
    src = source([page])
    facts = ai.normalize_facts(
        {"facts": [fact(1, "action", page, page)]}, src, (1,), PROFILE, PERIOD)
    src = replace(src, facts=facts)
    block = ai.normalize_draft({"paragraphs": [
        {"text": "Disclaimer: readings do not guarantee results.",
         "fact_ids": [facts[0].id]},
        {"text": page, "fact_ids": [facts[0].id]},
    ]}, "activity_summary", facts, (src,))
    assert "Disclaimer" not in block.text and page in block.text


# 2. Evidence quote not found: case/whitespace/smart-punctuation variants of a
# real quote resolve to the exact source span instead of failing the read.
@pytest.mark.parametrize("page,quote", (
    ("The cooling tower was\ninspected and found clean.",
     "the cooling tower was inspected and found clean."),
    ("Chlorine — measured at 1.2 ppm.", "Chlorine - measured at 1.2 ppm."),
    ("The vendor said “within range” today.", 'The vendor said "within range" today.'),
    ("Conductivity:  1,200 µS/cm recorded.", "Conductivity: 1,200 µS/cm recorded."),
))
def test_quote_variants_resolve_to_exact_source_span(page, quote):
    facts = ai.normalize_facts(
        {"facts": [fact(1, "finding", quote, quote)]},
        source([page]), (1,), PROFILE, PERIOD)
    assert len(facts) == 1
    assert facts[0].quote in page  # stored quote is verbatim source text


def test_invented_quote_still_rejected():
    with pytest.raises(ValueError, match="evidence quote was not found"):
        ai.normalize_facts(
            {"facts": [fact(1, "finding", "Invented claim.", "Invented claim.")]},
            source(["Something else entirely."]), (1,), PROFILE, PERIOD)


# 3/4/5. Partial reads, training-PDF timeout, tracker workbook: smaller
# bounded chunks, parallel batches, one failure keeps siblings.
def test_reader_chunks_are_bounded_for_large_workbooks_and_pdfs():
    pages = ["x" * 9000] * 30  # tracker/training sized pages
    content = SourceContent(source(pages, suffix=".xlsx", classification="Vendor service",
                                   facility="north"))
    chunks, skipped, eligible = structured.reader_page_plan(
        (content,), "activity_summary", profile=PROFILE, period=PERIOD)
    assert not skipped and len(eligible) == 30
    assert len(chunks) > 1
    for chunk in chunks:
        assert len(chunk) <= 10
        assert sum(len(pages[n - 1]) for _, n in chunk) <= 30_000


def test_coverage_batches_are_bounded():
    pages = [("Training session completed for operators. " * 200) for _ in range(12)]
    plan = coverage.plan(source(pages, classification="Training"))
    assert len(plan.batches) > 1
    for batch in plan.batches:
        assert len(batch.regions) <= 10
        assert sum(len(r.text) for r in batch.regions) <= 24_000


def test_read_batches_partial_failure_keeps_siblings_and_runs_bounded(monkeypatch):
    calls = []

    def fake_read(payload):
        text = payload[0]["text"]
        calls.append(text)
        time.sleep(0.05)
        if "PAGE 2" in text:
            raise TimeoutError("slow chunk")
        refs = structured._payload_pages(payload)[0]
        return {"pages": [{"source": s, "page": n, "result": "read"} for s, n in refs],
                "items": []}

    monkeypatch.setattr(ai, "request_json", fake_read)
    sid = "a" * 64
    payloads = [[{"type": "text", "text": f"SOURCE {sid} PAGE {n}\nwork"}]
                for n in (1, 2, 3)]
    started = time.monotonic()
    result = structured.read_batches(payloads)
    elapsed = time.monotonic() - started
    statuses = [c["status"] for c in result["coverage"]]
    assert statuses == ["processed", "failed", "processed"]
    assert elapsed < 0.14  # bounded parallel, not three serial timeouts


# 6/7. Find-facts eligibility + source site re-asked after accept.
def test_accepted_multi_site_source_is_eligible_for_find_facts():
    from app.monthly_report_ai_ui import eligible_fact_sources
    from app.monthly_report_source_details import correct_source_details
    from app.monthly_report_source_scope import MULTIPLE_FACILITIES
    from app.monthly_report_model import synthetic_draft

    src = source(["Inspected the pump."], classification="Vendor service")
    accepted = correct_source_details(
        src, PROFILE, None, MULTIPLE_FACILITIES, chosen_facilities=("north", "south"))
    draft = synthetic_draft(PROFILE, PERIOD)
    eligible = eligible_fact_sources((SourceContent(accepted),), draft)
    assert [c.source.id for c in eligible] == [accepted.id]


def test_site_decision_survives_accepting_facts():
    from app.monthly_report_source_details import correct_source_details, detail_problems
    from app.monthly_report_source_scope import MULTIPLE_FACILITIES, reviewed_scope

    src = source(["Inspected the pump."], classification="Vendor service",
                 service_date="2026-09-03")
    accepted = correct_source_details(
        src, PROFILE, None, MULTIPLE_FACILITIES, chosen_facilities=("north", "south"))
    assert reviewed_scope(accepted, PROFILE) is not None
    facts = ai.normalize_facts(
        {"facts": [fact(1, "action", "Inspected the pump.", "Inspected the pump.")]},
        accepted, (1,), PROFILE, PERIOD)
    # Accepting facts writes facts only; extracted findings/actions are
    # scope content and still reopen the decision (main's v3 design).
    with_facts = replace(accepted, facts=facts)
    assert reviewed_scope(with_facts, PROFILE) is not None
    assert "site" not in " ".join(detail_problems(with_facts, PROFILE, PERIOD))


# Codex P2 (PR #1806): a readings summary is authored wording, so native
# contiguous-substring grounding rejected it and failed the whole chunk.
# Summaries now carry separately validated verbatim evidence passages.
READINGS_PAGE = (
    "Water treatment readings. Chlorine measured 1.2 ppm and was within range. "
    "pH measured 7.4 and was within range. "
    "Conductivity measured 2400 uS/cm and was not within range. "
    "The cooling tower was inspected and found clean. "
    "The cooling tower will be repaired next visit.")
READINGS_EVIDENCE = [
    "Chlorine measured 1.2 ppm and was within range.",
    "pH measured 7.4 and was within range.",
    "Conductivity measured 2400 uS/cm and was not within range.",
]
READINGS_SUMMARY = (
    "Water treatment readings were within range except conductivity at "
    "2400 uS/cm, which was not within range.")


def readings_content():
    return SourceContent(source([READINGS_PAGE], classification="Vendor service"))


def test_reader_prompt_requests_evidence_for_readings_summaries():
    payload = structured.reader_request(None, (readings_content(),), "activity_summary")
    prompt = payload[0]["text"]
    assert '"evidence":[]' in prompt
    assert "evidence must list the verbatim source passage" in prompt
    assert "Every other passage is copied verbatim with evidence empty" in prompt


def test_readings_summary_with_verbatim_evidence_keeps_siblings():
    content = readings_content()
    items = [
        {"source": content.source.id, "page": 1, "text": READINGS_SUMMARY,
         "evidence": READINGS_EVIDENCE, "row": []},
        {"source": content.source.id, "page": 1,
         "text": "The cooling tower was inspected and found clean.", "row": []},
    ]
    value = {"coverage": [{
        "pages": [[content.source.id, 1]], "skipped": [], "status": "processed",
        "items": items, "visual_pages": [], "reason": "",
    }]}
    block, _, processed, failed, _ = structured.reader_coverage_update(
        (content,), "activity_summary", value)
    assert processed == ((content.source.id, 1),) and not failed
    assert READINGS_SUMMARY in block.text
    assert "The cooling tower was inspected and found clean." in block.text
    # Individual readings are summarized, not listed.
    assert "Chlorine measured" not in block.text


@pytest.mark.parametrize("item", (
    # Summary without evidence is still ungrounded authored wording.
    {"text": READINGS_SUMMARY, "row": []},
    # Invented evidence passage.
    {"text": READINGS_SUMMARY, "row": [],
     "evidence": [*READINGS_EVIDENCE, "Bromine measured 9 ppm."]},
    # Number absent from the cited evidence.
    {"text": READINGS_SUMMARY.replace("2400", "9999"), "row": [],
     "evidence": READINGS_EVIDENCE},
    # Lost negative qualifier.
    {"text": "Water treatment readings were within range, including "
             "conductivity at 2400 uS/cm.", "row": [],
     "evidence": READINGS_EVIDENCE},
    # Invented completed work: numbers/qualifiers match, repair does not
    # appear in the evidence (Codex P2, PR #1806 round 2).
    {"text": "Water treatment readings were within range at 1.2 ppm; the "
             "cooling tower was repaired and returned to service.", "row": [],
     "evidence": [READINGS_EVIDENCE[0]]},
    {"text": READINGS_SUMMARY + " The conductivity sensor was fixed.",
     "row": [], "evidence": READINGS_EVIDENCE},
    {"text": READINGS_SUMMARY + " The tower was cleaned and back in service.",
     "row": [], "evidence": READINGS_EVIDENCE},
    # Planned work in the evidence is not completed work in the summary.
    {"text": "Water treatment readings were within range at 1.2 ppm; the "
             "cooling tower was repaired.", "row": [],
     "evidence": [READINGS_EVIDENCE[0],
                  "The cooling tower will be repaired next visit."]},
))
def test_ungrounded_readings_summary_still_rejected(item):
    content = readings_content()
    item = {"source": content.source.id, "page": 1, **item}
    with pytest.raises(ValueError):
        structured.reader_update(
            (content,), "activity_summary", {"items": [item]})


# Codex P2 (PR #1806): "operator" is an equipment label as well as a person.
def test_equipment_operator_finding_is_not_private_detail():
    finding = "Findings: Valve operator: failed to respond; replacement is pending."
    assert not contains_private_detail(finding)
    assert technical_source_text(finding) == finding
    assert technical_source_text(
        "Door operator: motor replaced and tested.") == \
        "Door operator: motor replaced and tested."
    facts = ai.normalize_facts(
        {"facts": [fact(1, "finding", finding, finding)]},
        source([finding]), (1,), PROFILE, PERIOD)
    assert [f.text for f in facts] == [finding]


def test_personal_operator_name_is_still_stripped():
    for text in ("Operator: Jane Doe inspected the pump.",
                 "Operator name: Jane Doe",
                 "Valve operator: Jane Doe",
                 "Valve operator: jane doe replaced the actuator."):
        assert contains_private_detail(text), text
    projected = technical_source_text(
        "Operator: Jane Doe; the pump was inspected and found clean.")
    assert "Jane Doe" not in projected
    assert "the pump was inspected and found clean." in projected
    page = ("Operator: Jane Doe inspected the pump. "
            "The cooling tower was inspected and found clean.")
    facts = ai.normalize_facts({"facts": [
        fact(1, "action", "Operator: Jane Doe inspected the pump.",
             "Operator: Jane Doe inspected the pump."),
        fact(1, "action", "The cooling tower was inspected and found clean.",
             "The cooling tower was inspected and found clean."),
    ]}, source([page]), (1,), PROFILE, PERIOD)
    assert [f.text for f in facts] == [
        "The cooling tower was inspected and found clean."]


def test_summary_completed_work_supported_by_evidence_is_kept():
    page = ("Chlorine measured 1.2 ppm and was within range. "
            "The cooling tower was repaired and returned to service.")
    content = SourceContent(source([page], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": "Readings were within range at 1.2 ppm; the cooling "
                    "tower was repaired and returned to service.",
            "evidence": ["Chlorine measured 1.2 ppm and was within range.",
                         "The cooling tower was repaired and returned "
                         "to service."]}
    block, *_ = structured.reader_update(
        (content,), "activity_summary", {"items": [item]})
    assert "returned to service" in block.text


# Codex P2 (PR #1812): a summary may not reverse the cited reading result.
@pytest.mark.parametrize("text,evidence", (
    # Within range in evidence, dangerously out of range in summary.
    ("Chlorine measured 1.2 ppm and was dangerously out of range.",
     ["Chlorine measured 1.2 ppm and was within range."]),
    # Out of range in evidence, all-clear in summary.
    ("Chlorine measured 1.2 ppm and was within range.",
     ["Chlorine measured 1.2 ppm and was out of range."]),
    # Invented exception: no cited reading is an exception.
    ("Readings were within range except chlorine at 1.2 ppm, which was "
     "above the limit.",
     ["Chlorine measured 1.2 ppm and was within range."]),
    # Overall verdict reversed.
    ("Water treatment results were unsatisfactory at 1.2 ppm.",
     ["Chlorine measured 1.2 ppm; results were satisfactory."]),
    ("Water treatment results were satisfactory at 1.2 ppm.",
     ["Chlorine measured 1.2 ppm; results were unsatisfactory."]),
    # Negated evidence does not support the affirmative claim.
    ("Chlorine measured 1.2 ppm and was within range.",
     ["Chlorine measured 1.2 ppm and was not within range."]),
))
def test_summary_result_reversal_rejected(text, evidence):
    page = " ".join(evidence)
    content = SourceContent(source([page], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": text, "evidence": evidence}
    with pytest.raises(ValueError):
        structured.reader_update(
            (content,), "activity_summary", {"items": [item]})


def test_summary_preserving_future_followup_is_kept():
    # Codex P2 (PR #1812): future/planned wording in the summary is not a
    # completed-work assertion needing completed evidence.
    page = ("Chlorine measured 1.2 ppm and was within range. "
            "The cooling tower will be repaired next visit. "
            "A filter replacement is planned.")
    content = SourceContent(source([page], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": "Readings were within range at 1.2 ppm; the cooling "
                    "tower will be repaired next visit and a filter "
                    "replacement is planned.",
            "evidence": ["Chlorine measured 1.2 ppm and was within range.",
                         "The cooling tower will be repaired next visit.",
                         "A filter replacement is planned."]}
    block, *_ = structured.reader_update(
        (content,), "activity_summary", {"items": [item]})
    assert "will be repaired next visit" in block.text


# Codex P2 (PR #1819): the non-verbatim exception is for grounded
# readings summaries only, not arbitrary Activity prose with evidence.
@pytest.mark.parametrize("text,evidence", (
    # Fabricated equipment attribution: no readings at all.
    ("The boiler was inspected and found clean.",
     ["The cooling tower was inspected and found clean."]),
    # Readings shape, but the subject equipment is invented.
    ("Boiler readings were within range at 1.2 ppm.",
     ["Chlorine measured 1.2 ppm and was within range."]),
    # Unnumbered adverse reading: an all-clear needs a named exception;
    # the empty opposite-number set accounts for nothing.
    ("All readings were within range.",
     ["Chlorine was within range.", "Conductivity was out of range."]),
))
def test_non_readings_or_unexcepted_summary_rejected(text, evidence):
    page = " ".join(evidence)
    content = SourceContent(source([page], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": text, "evidence": evidence}
    with pytest.raises(ValueError):
        structured.reader_update(
            (content,), "activity_summary", {"items": [item]})


def test_unnumbered_adverse_reading_with_named_exception_is_kept():
    evidence = ["Chlorine was within range.",
                "Conductivity was out of range."]
    content = SourceContent(source(
        [" ".join(evidence)], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": "All readings were within range except conductivity, "
                    "which was out of range.",
            "evidence": evidence}
    block, *_ = structured.reader_update(
        (content,), "activity_summary", {"items": [item]})
    assert "except conductivity" in block.text


# Codex P2 (PR #1812): device/network addresses are work evidence, not
# personal mailing or street addresses.
def test_technical_device_address_is_not_private_detail():
    for text in ("The controller BACnet address: 42 was corrected.",
                 "Modbus address: 17 conflicted with the second controller.",
                 "The gateway IP address: 192.168.1.10 was reassigned.",
                 "Device address: 5 did not respond on the network."):
        assert not contains_private_detail(text), text
        assert technical_source_text(text) == text, text
    page = ("The controller BACnet address: 42 was corrected. "
            "Address: 123 Main Street, Buffalo, NY 14201")
    facts = ai.normalize_facts(
        {"facts": [
            fact(1, "action",
                 "The controller BACnet address: 42 was corrected.",
                 "The controller BACnet address: 42 was corrected."),
            fact(1, "finding",
                 "Address: 123 Main Street, Buffalo, NY 14201",
                 "Address: 123 Main Street, Buffalo, NY 14201"),
        ]}, source([page]), (1,), PROFILE, PERIOD)
    assert [f.text for f in facts] == [
        "The controller BACnet address: 42 was corrected."]


def test_personal_address_fields_still_stripped():
    for text in ("Address: 123 Main Street, Buffalo, NY 14201",
                 "Mailing address: PO Box 9",
                 "Service address: 44 Oak Avenue",
                 "Email address: jane@example.com",
                 # A street value stays private even under a device label.
                 "BACnet address: 123 Main Street"):
        assert contains_private_detail(text), text
        assert "Main Street" not in technical_source_text(text), text


@pytest.mark.parametrize("text", (
    # Each numbered reading's result swapped for the other's.
    "Conductivity at 2400 uS/cm was within range, chlorine at 1.2 ppm "
    "was not within range.",
    # All-clear overall claim over a cited exception.
    "All readings were within range at 1.2 ppm.",
))
def test_summary_swapped_or_universal_result_rejected(text):
    content = SourceContent(source([READINGS_PAGE],
                                   classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": text, "evidence": READINGS_EVIDENCE}
    with pytest.raises(ValueError):
        structured.reader_update(
            (content,), "activity_summary", {"items": [item]})


# Codex P2 (PR #1812): an explicit exception is not an all-clear.
@pytest.mark.parametrize("text", (
    "All readings were within range except conductivity at 2400 uS/cm, "
    "which was not within range.",
    "All readings within range except conductivity at 2400 uS/cm.",
    "All readings were within range except conductivity, which was not "
    "within range.",
    "All readings, except conductivity at 2400 uS/cm, were within range.",
    "Except conductivity at 2400 uS/cm, all readings were within range.",
    "All readings were within range, with the exception of conductivity "
    "at 2400 uS/cm.",
))
def test_universal_result_with_explicit_exception_kept(text):
    verify_result_claims(text, READINGS_EVIDENCE)


@pytest.mark.parametrize("text", (
    # Unqualified all-clear over the cited exception.
    "All readings were within range.",
    # Exception naming a different numbered reading accounts for nothing.
    "All readings were within range except chlorine at 1.2 ppm.",
))
def test_universal_result_without_accounted_exception_rejected(text):
    with pytest.raises(ValueError):
        verify_result_claims(text, READINGS_EVIDENCE)


# Codex P2s (PR #1812 round 2): polarity reset, assertion-local negation,
# reading/result association across clauses, equipment drives.
def test_result_polarity_resets_for_each_match():
    evidence = ["Chlorine measured 1.2 ppm and was not within range. "
                "pH measured 7.4 and was within range."]
    verify_result_claims("pH at 7.4 was within range.", evidence)
    verify_result_claims(
        "Chlorine at 1.2 ppm was not within range and pH at 7.4 was "
        "within range.", evidence)
    with pytest.raises(ValueError):
        verify_result_claims(
            "Chlorine at 1.2 ppm was within range and pH at 7.4 was "
            "not within range.", evidence)


def test_trailing_negation_does_not_suppress_completion():
    from types import SimpleNamespace

    def fact(text):
        return SimpleNamespace(text=text, quote=text)

    inspected = [fact("The pump was inspected and no faults remained.")]
    with pytest.raises(ValueError, match="unsupported completed work"):
        verify_draft_outcomes(
            "The pump was repaired and no faults remained.", inspected)
    verify_draft_outcomes(
        "The pump was repaired and no faults remained.",
        [fact("The pump was repaired and no faults remained.")])
    # Negation and future/planned wording governing the assertion itself
    # still suppress it; a past-tense scheduled repair still asserts.
    verify_draft_outcomes("No repair was completed.", inspected)
    verify_draft_outcomes("The pump was not repaired.", inspected)
    verify_draft_outcomes("The pump will be repaired next visit.", inspected)
    verify_draft_outcomes(
        "The repair is planned to be completed.", inspected)
    with pytest.raises(ValueError, match="unsupported completed work"):
        verify_draft_outcomes("The scheduled repair was completed.", inspected)
    verify_draft_outcomes(
        "The scheduled repair was completed.",
        [fact("The scheduled repair was completed.")])


def test_result_clause_keeps_its_reading_number():
    verify_result_claims(
        "Chlorine at 1.2 ppm was within range.",
        ["Chlorine measured 1.2 ppm; result was within range."])
    evidence = ["Chlorine measured 1.2 ppm; result was within range.",
                "Conductivity measured 2400 uS/cm; result was not "
                "within range."]
    verify_result_claims(
        "Chlorine at 1.2 ppm was within range, conductivity at "
        "2400 uS/cm was not within range.", evidence)
    # The association must not let a claim borrow the other result.
    with pytest.raises(ValueError):
        verify_result_claims(
            "Chlorine at 1.2 ppm was not within range, conductivity at "
            "2400 uS/cm was within range.", evidence)


def test_equipment_drive_is_not_a_street_address():
    for text in ("AHU-1 Supply Fan Variable Frequency Drive was replaced.",
                 "Pump 1 Variable Speed Drive failed.",
                 "AHU-1 Supply Fan Drive was replaced."):
        assert not contains_private_detail(text), text
        assert technical_source_text(text) == text, text
    for text in ("123 Main Street", "42 Elm Drive",
                 "Address: 42 Elm Drive",
                 "Mailing: 123 Variable Speed Drive",
                 "123 Variable Speed Drive, Buffalo, NY 14201"):
        assert contains_private_detail(text), text


# Codex P2s (PR #1812 round 3): shared auxiliaries, non-compliant polarity,
# sanitized-empty pages aborting sibling chunks.
def test_shared_future_auxiliary_across_coordinated_verbs():
    future = ["The cooling tower will be cleaned and serviced."]
    # The shared "will be" governs both verbs: neither is completed work.
    for claim in ("The cooling tower was cleaned.",
                  "The cooling tower was serviced."):
        with pytest.raises(ValueError):
            verify_completed_claims(claim, future)
    # Preserving the future follow-up needs no completed evidence.
    verify_completed_claims(
        "The cooling tower will be cleaned and serviced.",
        ["Chlorine measured 1.2 ppm and was within range."])
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The cooling tower was serviced.",
            ["The cooling tower will be cleaned, inspected and serviced."])
    planned = ["The cooling tower is scheduled to be cleaned and serviced."]
    with pytest.raises(ValueError):
        verify_completed_claims("The cooling tower was serviced.", planned)
    # A later segment with its own tense is judged by that tense alone.
    verify_completed_claims(
        "The cooling tower was serviced.",
        ["The cooling tower will be cleaned and was serviced."])
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The cooling tower was serviced.",
            ["The cooling tower was cleaned and will be serviced."])
    # A shared past auxiliary still asserts both verbs.
    verify_completed_claims(
        "The cooling tower was cleaned and serviced.",
        ["The cooling tower was cleaned and serviced."])


def test_non_compliant_result_is_single_negative_polarity():
    for spelling in ("non-compliant", "noncompliant"):
        evidence = [f"Chlorine measured 1.2 ppm; result was {spelling}."]
        # Faithful summary: one negative result, not both polarities.
        verify_result_claims(
            f"All chlorine readings were {spelling} at 1.2 ppm.", evidence)
        with pytest.raises(ValueError):
            verify_result_claims(
                "All chlorine readings were compliant at 1.2 ppm.", evidence)
        with pytest.raises(ValueError):
            verify_result_claims(
                f"All chlorine readings were {spelling} at 1.2 ppm.",
                ["Chlorine measured 1.2 ppm; result was compliant."])


def test_disclaimer_only_final_page_skipped_siblings_read():
    pages = [f"Page {n}: The cooling tower was inspected and found clean."
             for n in range(1, 9)]
    pages.append(
        "Disclaimer: this report is provided for information only and "
        "does not guarantee results. Terms and conditions apply.")
    content = SourceContent(source(pages, classification="Vendor service"))
    chunks, skipped, eligible = structured.reader_page_plan(
        (content,), "activity_summary", profile=PROFILE, period=PERIOD)
    assert len(eligible) == 9
    assert skipped == ((content.source.id, 9),)  # explicit skip receipt
    assert [n for chunk in chunks for _, n in chunk] == list(range(1, 9))
    payloads = structured.reader_batches(
        PROFILE, (content,), "activity_summary", period=PERIOD)
    assert len(payloads) == 1
    outbound = "\n".join(part.get("text", "") for part in payloads[0])
    assert "PAGE 8" in outbound and "PAGE 9" not in outbound
    assert "Disclaimer" not in outbound
    # A sole sanitized-empty page is skipped, not a preparation failure.
    sole = SourceContent(source([pages[-1]], classification="Vendor service"))
    assert structured.reader_batches(
        PROFILE, (sole,), "activity_summary", period=PERIOD) == ()
    assert structured.reader_page_plan(
        (sole,), "activity_summary", profile=PROFILE,
        period=PERIOD)[1] == ((sole.source.id, 1),)


def test_reader_batch_preparation_failure_isolates_empty_chunk(monkeypatch):
    pages = [f"Page {n}: The cooling tower was inspected and found clean."
             for n in range(1, 10)]
    content = SourceContent(source(pages, classification="Vendor service"))
    real_request = structured.reader_request

    def flaky(profile, contents, destination, refs, *args, **kwargs):
        if any(page == 9 for _, page in refs):
            raise ValueError(
                "No policy-permitted readable source content. Review the "
                "original locally; no private page was sent.")
        return real_request(profile, contents, destination, refs,
                            *args, **kwargs)

    monkeypatch.setattr(structured, "reader_request", flaky)
    payloads = structured.reader_batches(
        PROFILE, (content,), "activity_summary", period=PERIOD)
    assert len(payloads) == 1
    assert "PAGE 8" in "\n".join(p.get("text", "") for p in payloads[0])


def test_reader_passage_private_clause_masked_work_kept():
    # A contact/disclaimer clause in a reader passage masks that clause;
    # it must not discard the safe work and negative tail beside it.
    page = ("Technician inspected the tower basin; "
            "call Synthetic Technician at 202-555-0176 with questions; "
            "the fan did not start.")
    content = SourceContent(source([page], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [], "text": page}
    block, *_ = structured.reader_update(
        (content,), "activity_summary", {"items": [item]})
    assert "Technician inspected the tower basin" in block.text
    assert "the fan did not start." in block.text
    assert "202-555-0176" not in block.text


# Codex P2s (PR #1819): an explicit exception already accounts for the
# adverse reading's negation, and a shared future auxiliary reaches
# comma-separated middle verbs in a coordinated list.
def test_explicit_exception_summary_keeps_siblings_in_reader_flow():
    content = readings_content()
    items = [
        {"source": content.source.id, "page": 1, "row": [],
         "text": "All readings were within range except conductivity at "
                 "2400 uS/cm.",
         "evidence": READINGS_EVIDENCE},
        {"source": content.source.id, "page": 1, "row": [],
         "text": "The cooling tower was inspected and found clean."},
    ]
    value = {"coverage": [{
        "pages": [[content.source.id, 1]], "skipped": [], "status": "processed",
        "items": items, "visual_pages": [], "reason": "",
    }]}
    block, _, processed, failed, _ = structured.reader_coverage_update(
        (content,), "activity_summary", value)
    assert processed == ((content.source.id, 1),) and not failed
    assert "except conductivity at 2400 uS/cm" in block.text
    assert "The cooling tower was inspected and found clean." in block.text


def test_exception_does_not_waive_unrelated_negation():
    # The exception accounts for the adverse reading only; a separate
    # negated finding in the evidence still needs its negation kept.
    page = ("Chlorine measured 1.2 ppm and was within range. "
            "Conductivity measured 2400 uS/cm and was not within range. "
            "The dosing pump did not start.")
    content = SourceContent(source([page], classification="Vendor service"))
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": "All readings were within range except conductivity "
                    "at 2400 uS/cm.",
            "evidence": [
                "Chlorine measured 1.2 ppm and was within range.",
                "Conductivity measured 2400 uS/cm and was not within range.",
                "The dosing pump did not start."]}
    with pytest.raises(ValueError):
        structured.reader_update(
            (content,), "activity_summary", {"items": [item]})


def test_shared_future_auxiliary_reaches_comma_middle_verbs():
    from types import SimpleNamespace

    def fact(text):
        return SimpleNamespace(text=text, quote=text)

    facts = [fact("The cooling tower will be inspected and cleaned "
                  "next visit."),
             fact("The cooling tower will be serviced next visit.")]
    # Faithful combination of the cited future work is not completed work.
    verify_draft_outcomes(
        "The cooling tower will be inspected, cleaned and serviced "
        "next visit.", facts)
    verify_completed_claims(
        "The cooling tower will be inspected, cleaned and serviced "
        "next visit.",
        ["Chlorine measured 1.2 ppm and was within range."])
    # The middle verb is future, so past-tense claims stay unsupported.
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The cooling tower was cleaned.",
            ["The cooling tower will be inspected, cleaned and serviced "
             "next visit."])
    # A past-tense list still asserts every verb, middle included, so it
    # supports the claim; a future list does not support a past list.
    verify_completed_claims(
        "The cooling tower was cleaned.",
        ["The cooling tower was inspected, cleaned and serviced."])
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The cooling tower was inspected, cleaned and serviced.",
            ["The cooling tower will be inspected, cleaned and serviced "
             "next visit."])
    verify_completed_claims(
        "The cooling tower was cleaned.",
        ["The cooling tower was inspected and cleaned."])
    # Negation shares across the comma list the same way.
    verify_completed_claims(
        "The cooling tower was not inspected, cleaned or serviced.",
        ["Chlorine measured 1.2 ppm and was within range."])


# Codex P2s (PR #1821): named exceptions bind to adverse subjects, summary
# evidence respects source token boundaries, normal results are recognized,
# and a scheduled subject does not make completed work future.
def test_named_exception_must_name_the_adverse_reading():
    evidence = ["Chlorine was within range.",
                "Conductivity was out of range."]
    # Reversed exception: chlorine was the in-range reading.
    with pytest.raises(ValueError):
        verify_result_claims(
            "All readings were within range except chlorine, which was "
            "out of range.", evidence)
    # The faithful exception still passes, as does naming both adverse
    # readings when there are two.
    verify_result_claims(
        "All readings were within range except conductivity, which was "
        "out of range.", evidence)
    two_adverse = evidence + ["Alkalinity was out of range."]
    with pytest.raises(ValueError):
        verify_result_claims(
            "All readings were within range except conductivity, which "
            "was out of range.", two_adverse)
    verify_result_claims(
        "All readings were within range except conductivity and "
        "alkalinity, which were out of range.", two_adverse)


def test_summary_evidence_respects_source_token_boundaries():
    page = "Chlorine measured 12 ppm and was within range."
    content = SourceContent(source([page], classification="Vendor service"))
    # Evidence starting inside the source quantity invents 2 ppm.
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": "Readings were within range at 2 ppm.",
            "evidence": ["2 ppm and was within range."]}
    with pytest.raises(ValueError):
        structured.reader_update(
            (content,), "activity_summary", {"items": [item]})
    item = {"source": content.source.id, "page": 1, "row": [],
            "text": "Readings were within range at 12 ppm.",
            "evidence": ["12 ppm and was within range."]}
    block, *_ = structured.reader_update(
        (content,), "activity_summary", {"items": [item]})
    assert "12 ppm" in block.text


def test_normal_reading_results_are_recognized():
    for evidence, text in (
            (["Chlorine measured 1.2 ppm and was within normal limits."],
             "All chlorine readings were within normal limits at 1.2 ppm."),
            (["Chlorine measured 1.2 ppm and was normal."],
             "All chlorine readings were normal at 1.2 ppm."),
            (["Chlorine measured 1.2 ppm and was within normal range."],
             "All chlorine readings were within normal range at 1.2 ppm.")):
        page = " ".join(evidence)
        content = SourceContent(source([page],
                                       classification="Vendor service"))
        item = {"source": content.source.id, "page": 1, "row": [],
                "text": text, "evidence": evidence}
        block, *_ = structured.reader_update(
            (content,), "activity_summary", {"items": [item]})
        assert "normal" in block.text
    # Normal is a positive result: it cannot support an adverse summary,
    # and an abnormal reading cannot support a normal one.
    with pytest.raises(ValueError):
        verify_result_claims(
            "All chlorine readings were abnormal at 1.2 ppm.",
            ["Chlorine measured 1.2 ppm and was within normal limits."])
    with pytest.raises(ValueError):
        verify_result_claims(
            "All chlorine readings were normal at 1.2 ppm.",
            ["Chlorine measured 1.2 ppm and was abnormal."])


def test_scheduled_subject_does_not_suppress_completion():
    from types import SimpleNamespace

    def fact(text):
        return SimpleNamespace(text=text, quote=text)

    pending = [fact("Scheduled maintenance is pending.")]
    # Terse completed work needs completed evidence even when the subject
    # carries a scheduling adjective.
    with pytest.raises(ValueError, match="unsupported completed work"):
        verify_draft_outcomes("Scheduled maintenance completed.", pending)
    verify_draft_outcomes(
        "Scheduled maintenance completed.",
        [fact("Scheduled maintenance completed.")])
    with pytest.raises(ValueError):
        verify_completed_claims(
            "Planned maintenance completed.",
            ["Planned maintenance is pending."])
    # A planning marker governing the predicate still suppresses it.
    verify_draft_outcomes(
        "The maintenance is scheduled to be completed.", pending)
    verify_completed_claims(
        "The maintenance is scheduled to be completed.",
        ["Chlorine measured 1.2 ppm and was within range."])


# Codex P2s (PR #1821, head 25a9ed1): thousands separators are not clause
# boundaries, and unnumbered subject claims bind to that subject's result.
def test_thousands_separators_are_not_clause_boundaries():
    # 2,400 in evidence is the same reading as 2400 in the summary, and
    # 12,400 the same as 12400, in either direction.
    verify_result_claims(
        "All conductivity readings were normal at 2400 uS/cm.",
        ["Conductivity measured 2,400 uS/cm and was normal."])
    verify_result_claims(
        "All conductivity readings were normal at 2,400 uS/cm.",
        ["Conductivity measured 2400 uS/cm and was normal."])
    verify_result_claims(
        "All conductivity readings were normal at 12400 uS/cm.",
        ["Conductivity measured 12,400 uS/cm and was normal."])
    # A different quantity still reverses: 2,400 is not 400 or 2.
    with pytest.raises(ValueError):
        verify_result_claims(
            "Conductivity readings were normal at 400 uS/cm.",
            ["Conductivity measured 2,400 uS/cm and was abnormal."])
    # An exception naming the comma-formatted adverse reading accounts
    # for it whole, not just its leading digit group.
    verify_result_claims(
        "All readings were within range except conductivity at "
        "2,400 uS/cm, which was not within range.",
        ["Chlorine measured 1.2 ppm and was within range.",
         "Conductivity measured 2,400 uS/cm and was not within range."])


def test_unnumbered_subject_claim_binds_to_its_subject():
    evidence = ["Chlorine was abnormal.", "Conductivity was normal."]
    # The normal result belongs to conductivity, not chlorine.
    with pytest.raises(ValueError):
        verify_result_claims("Chlorine readings were normal.", evidence)
    with pytest.raises(ValueError):
        verify_result_claims("Conductivity readings were abnormal.", evidence)
    # Faithful subject claims pass, as does a subjectless summary.
    verify_result_claims("Chlorine readings were abnormal.", evidence)
    verify_result_claims("Conductivity readings were normal.", evidence)
    verify_result_claims("Readings were normal.", evidence)
    # Naming both subjects with one polarity still reverses the other.
    with pytest.raises(ValueError):
        verify_result_claims(
            "Chlorine and conductivity readings were normal.", evidence)


# Codex P2s (PR #1821, head 4432083): summary measurements bind analyte,
# value and unit together; a future-visit mention after a past completion
# does not make it future work; private details are rechecked on the
# resolved source quotation.
def test_summary_measurement_binds_analyte_value_and_unit():
    evidence = ["Chlorine measured 1.2 ppm and was normal.",
                "Conductivity measured 2400 uS/cm and was normal."]
    page = " ".join(evidence)
    content = SourceContent(source([page], classification="Vendor service"))
    # Conductivity's value with chlorine's analyte and unit is invented.
    for text in ("Chlorine readings were normal at 2400 ppm.",
                 "Conductivity readings were normal at 1.2 uS/cm.",
                 "Chlorine readings were normal at 2400 uS/cm.",
                 "Conductivity readings were normal at 1.2 ppm."):
        item = {"source": content.source.id, "page": 1, "row": [],
                "text": text, "evidence": evidence}
        with pytest.raises(ValueError):
            structured.reader_update(
                (content,), "activity_summary", {"items": [item]})
    # Faithful analyte/value/unit combinations pass, together or alone,
    # as does a subjectless measurement and thousands formatting.
    for text in ("Chlorine readings were normal at 1.2 ppm.",
                 "Conductivity readings were normal at 2,400 uS/cm.",
                 "Chlorine at 1.2 ppm and conductivity at 2400 uS/cm "
                 "were normal.",
                 "Readings were normal at 1.2 ppm."):
        item = {"source": content.source.id, "page": 1, "row": [],
                "text": text, "evidence": evidence}
        block, *_ = structured.reader_update(
            (content,), "activity_summary", {"items": [item]})
        assert "normal" in block.text


def test_completion_ahead_of_next_visit_is_completed_work():
    from types import SimpleNamespace

    def fact(text):
        return SimpleNamespace(text=text, quote=text)

    pending = [fact("The pump repair is pending.")]
    # A past completion that merely precedes a future visit still needs
    # completed-work evidence.
    with pytest.raises(ValueError, match="unsupported completed work"):
        verify_draft_outcomes(
            "Acme completed the pump repair ahead of the next visit.",
            pending)
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The pump was repaired before the upcoming visit.",
            ["The pump repair is pending."])
    # Supported completion ahead of a visit passes, and genuinely future
    # timing still suppresses the assertion on either side.
    verify_draft_outcomes(
        "Acme completed the pump repair ahead of the next visit.",
        [fact("Acme completed the pump repair ahead of the next visit.")])
    verify_completed_claims(
        "The pump will be repaired at the next visit.",
        ["Chlorine measured 1.2 ppm and was within range."])
    verify_completed_claims(
        "The pump repair is to be completed by the next visit.",
        ["Chlorine measured 1.2 ppm and was within range."])


def test_private_detail_rechecked_after_quote_resolution():
    page = ("Inspector Jane Doe inspected the cooling tower. "
            "The cooling tower was inspected and found clean.")
    value = {"facts": [
        # Lowercase quote resolves to the named source span: skipped,
        # exactly as supplying the original quotation is.
        fact(1, "finding", "The cooling tower was inspected.",
             "inspector jane doe inspected the cooling tower."),
        fact(1, "action", "The cooling tower was inspected and found clean.",
             "The cooling tower was inspected and found clean."),
    ]}
    facts = ai.normalize_facts(value, source([page]), (1,), PROFILE, PERIOD)
    assert [f.text for f in facts] == [
        "The cooling tower was inspected and found clean."]
    assert all("Jane Doe" not in f.quote for f in facts)


def test_numbered_result_binds_subject_measurement_and_polarity():
    # Codex P2 (PR #1821, head 8110555): chlorine's abnormal 1.2 ppm
    # cannot borrow bromine's normal 1.2 ppm or chlorine's normal
    # 0.5 ppm; subject, measurement and polarity must match one cited
    # reading.
    evidence = ["Chlorine was abnormal at 1.2 ppm.",
                "Chlorine was normal at 0.5 ppm.",
                "Bromine was normal at 1.2 ppm."]
    with pytest.raises(ValueError):
        verify_result_claims(
            "Chlorine readings were normal at 1.2 ppm.", evidence)
    with pytest.raises(ValueError):
        verify_result_claims(
            "Bromine readings were abnormal at 1.2 ppm.", evidence)
    # Faithful combinations pass.
    verify_result_claims(
        "Chlorine readings were abnormal at 1.2 ppm.", evidence)
    verify_result_claims(
        "Chlorine readings were normal at 0.5 ppm.", evidence)
    verify_result_claims(
        "Bromine readings were normal at 1.2 ppm.", evidence)


# Codex P2 (PR #1821, head dd8267f): a planning marker governing a repair
# through an intervening object/subordinate clause is deferred work, not
# completed-work evidence.
def test_deferred_repairs_do_not_satisfy_completed_work():
    from types import SimpleNamespace

    def fact(text):
        return SimpleNamespace(text=text, quote=text)

    awaiting = [fact(
        "The motor is awaiting parts before it can be repaired.")]
    with pytest.raises(ValueError, match="unsupported completed work"):
        verify_draft_outcomes("The motor was repaired.", awaiting)
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The motor was repaired.",
            ["The motor is awaiting parts before it can be repaired."])
    with pytest.raises(ValueError):
        verify_completed_claims(
            "The motor was replaced.",
            ["The pump is scheduled to have its motor replaced."])
    # Preserving the deferred status itself needs no completed evidence,
    # and a scheduling adjective in the subject still asserts.
    verify_completed_claims(
        "The motor is awaiting parts before it can be repaired.",
        ["Chlorine measured 1.2 ppm and was within range."])
    verify_completed_claims(
        "Scheduled maintenance completed.",
        ["Scheduled maintenance completed."])
