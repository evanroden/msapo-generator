"""F15a combined source-summary acceptance with deterministic reader responses.

No paid reader, hosted app, genuine report or native Microsoft Word claim.
"""
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path

from docx import Document
import pymupdf as fitz
import pytest

from app import monthly_report_ai as ai
from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import pdf_converter
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec,
    synthetic_profiles,
)
from app.monthly_report_render_compat import rendering_docx
from app.monthly_report_source_details import correct_source_details, detail_problems


SERVICE = "2026-09-12: Valve pressure 25.1 PSID; no repair approved."
CHEMICAL = "2026-09-13: Chlorides 340 ppm; chemical correction pending."
MANUAL = "Independent operator note remains unchanged."
PRIVATE = "PRIVATE-CANARY-OMEGA"
PRICE = "76543.21"


def _pdf(*lines):
    with fitz.open() as document:
        for line in lines:
            page = document.new_page()
            page.insert_text((42, 72), line, fontsize=12)
        return document.tobytes()


@pytest.fixture
def summary(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "library"))

    def deny_paid(*args, **kwargs):
        pytest.fail("Deterministic source summaries must not call a paid reader")

    monkeypatch.setattr(ai, "reserve_call", deny_paid)
    monkeypatch.setattr(ai, "request_json", deny_paid)
    profile = synthetic_profiles()[0]
    period = ReportPeriod(2026, 9)
    originals = (
        ("synthetic-service.pdf", _pdf(SERVICE, f"Quote total: ${PRICE} {PRIVATE}")),
        ("synthetic-chemical.pdf", _pdf(CHEMICAL)),
    )
    contents, messages = sources.ingest_batch(profile, originals)
    assert len(contents) == 2
    assert not messages
    reviewed = []
    for content, wording, day in zip(contents, (SERVICE, CHEMICAL), (12, 13)):
        source = correct_source_details(
            content.source, profile, date(2026, 9, day), profile.facilities[0].key)
        # This task reads facts, not original page pictures. Never silently
        # approve the priced second page or create an image attachment.
        source = replace(source, classification="Reference only", selected_pages=())
        assert wording in source.page_texts[0]
        facts = ai.normalize_facts({"facts": [{
            "kind": "reading", "page": 1, "quote": wording, "text": wording,
            "date": f"2026-09-{day}", "facility": profile.facilities[0].title,
            "source_id": source.id, "source_sha256": source.sha256,
        }]}, source, (1,), profile, period)
        assert len(facts) == 1
        fact = facts[0]
        assert fact.date == f"2026-09-{day}"
        assert fact.source_sha256 == source.sha256
        assert fact.source_id == source.id and fact.page == 1
        assert fact.text == wording and fact.quote == wording
        assert not fact.flags
        # Facts/classification are part of the scope-bound source revision.
        # The earlier site decision cannot authorize this changed revision.
        source = replace(source, facts=facts)
        assert detail_problems(source, profile, period, in_report=True) == (
            "source scope changed; review its sites",)
        source = correct_source_details(
            source, profile, date(2026, 9, day), profile.facilities[0].key)
        assert not detail_problems(source, profile, period, in_report=True)
        reviewed.append(source)

    reviewed = tuple(reviewed)
    facts = tuple(f for source in reviewed for f in source.facts)
    suggestion = ai.normalize_draft(
        {"paragraphs": [{"text": wording, "fact_ids": [fact.id]}
                        for wording, fact in zip((SERVICE, CHEMICAL), facts)]},
        "activity_summary", facts, reviewed)
    assert suggestion.references == tuple(sources.source_reference(s, 1) for s in reviewed)
    assert not suggestion.reviewed
    block = ai.apply_suggestion(
        ResolvedBlock("activity_summary", "This month", text=MANUAL),
        suggestion, reviewed)
    assert block.reviewed
    assert block.text == f"{MANUAL}\n- {SERVICE}\n- {CHEMICAL}"
    draft = ReportDraft(
        profile, period, "Synthetic Reviewer",
        (SectionSpec("activity", "2", "Monthly Activity",
                     (BlockSpec("activity_summary", "rich_text", True),)),),
        (block,), sources=reviewed, synthetic=True,
    )
    return draft, facts, originals, suggestion


def test_reviewed_service_chemical_summary_survives_reopen_and_ordinary_output(
        summary, monkeypatch, tmp_path):
    draft, facts, originals, suggestion = summary
    profile, period = draft.profile, draft.period
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, period).draft
    assert reopened == draft
    block = reopened.blocks[0]
    assert block.reviewed
    assert tuple(p.fact_ids for p in block.ai_paragraphs) == tuple((f.id,) for f in facts)
    assert tuple(p.references for p in block.ai_paragraphs) == tuple(
        (sources.source_reference(s, 1),) for s in reopened.sources)
    assert [sources.source_bytes(profile, s) for s in reopened.sources] == [
        raw for _, raw in originals]
    docx = assemble_docx(reopened, acknowledged_fingerprint=reopened.fingerprint,
                         asset_loader=lambda ref: library.read_asset(
                             profile.contract, profile.key, ref))
    word = Document(BytesIO(docx))
    word_text = " ".join("".join(p.xpath(".//w:t/text()"))
                         for p in word.element.body.xpath(".//w:p"))
    path = tmp_path / "summary.docx"
    path.write_bytes(rendering_docx(docx))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    pdf = Path(pdf_converter.convert_to_pdf(path)).read_bytes()
    with fitz.open(stream=pdf, filetype="pdf") as result:
        pdf_text = " ".join(page.get_text() for page in result)
    for output in (word_text, pdf_text):
        text = " ".join(output.split())
        for wording in (MANUAL, SERVICE, CHEMICAL):
            assert text.count(wording) == 1
        assert text.index(MANUAL) < text.index(SERVICE) < text.index(CHEMICAL)
        assert PRICE not in text and PRIVATE not in text


@pytest.mark.parametrize("wording,index", [
    ("The valve was repaired.", 0),
    ("Chemical correction was completed.", 1),
])
def test_pending_or_negated_work_cannot_become_completed(summary, wording, index):
    draft, facts, _, _ = summary
    with pytest.raises(ValueError, match="unsupported completed work"):
        ai.normalize_draft(
            {"paragraphs": [{"text": wording, "fact_ids": [facts[index].id]}]},
            "activity_summary", facts, draft.sources)


def test_summary_review_rejects_changed_evidence_and_unsupported_quantity(summary):
    draft, facts, _, suggestion = summary
    source, chemical = draft.sources
    stale = replace(source, service_date="2026-08-12")
    with pytest.raises(ValueError, match="Evidence changed"):
        ai.reviewed_block(suggestion, (stale, chemical))
    unknown = correct_source_details(source, draft.profile, None, "")
    # The body dates all sit inside the report month, so clearing the typed
    # date leaves the month established (#1451); only the site stays unknown.
    assert set(detail_problems(unknown, draft.profile, draft.period, in_report=True)) == {
        "site unknown"}
    invalid = ai.normalize_draft(
        {"paragraphs": [{"text": "Chlorides 999 ppm; chemical correction pending.",
                         "fact_ids": [facts[1].id]}]},
        "activity_summary", facts, draft.sources)
    with pytest.raises(ValueError, match="unsupported numerical"):
        ai.reviewed_block(invalid, draft.sources)
    assert draft.blocks[0].reviewed
    assert draft.blocks[0].text == f"{MANUAL}\n- {SERVICE}\n- {CHEMICAL}"
