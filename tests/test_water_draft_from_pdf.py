"""Water update drafting: deterministic draft from the water PDF, human-reviewed.

Owner decision (Evan, 2026-12-11): the tool drafts the monthly Water update
from the water PDF for human review. The draft is editable/approvable before
output; nothing is auto-published. PDF-only and update-only remain valid.
"""
from dataclasses import replace

import pytest

from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock,
)
from app.monthly_report_water_update import (
    apply_water_draft, auto_water_update, propose_water_update,
)

PERIOD = ReportPeriod(2026, 11)


def _draft(sources=(), blocks=()):
    profile = ReportProfile("synthetic-contract", "synthetic-profile", "Synthetic",
                            (Facility("north", "Synthetic North"),))
    return ReportDraft(profile, PERIOD, "Synthetic Preparer", (), blocks, sources=sources)


def _water_source(**changes):
    base = ReportSource(
        "a" * 64, "synthetic-water.pdf", "a" * 64, ".pdf", "Water treatment",
        vendor="Synthetic Water Co", service_month="2026-11", facility="north",
        findings="Glycol within range.",
        out_of_limit="Conductivity above limit in loop 2.",
        follow_ups="Re-test loop 2 next visit.",
        actions="Sampled both loops.",
        recommendations="Increase blowdown frequency.",
        page_texts=("Site: Synthetic North\nGlycol within range.\nConductivity above limit in loop 2.\n"
                    "Re-test loop 2 next visit.\nSampled both loops.\nIncrease blowdown frequency.",),
        selected_pages=(1,))
    return replace(base, **changes)


def _update(draft):
    return next((b for b in draft.blocks if b.key == "water_monthly_update"), None)


def test_proposal_drafts_from_extracted_fields_including_recommendations():
    proposal = propose_water_update(_draft(sources=(_water_source(),)))
    assert proposal is not None
    assert "Synthetic Water Co" in proposal.text
    assert "Glycol within range." in proposal.text
    assert "Out of range: Conductivity above limit in loop 2." in proposal.text
    assert "Follow-up: Re-test loop 2 next visit." in proposal.text
    assert "Sampled both loops." in proposal.text
    assert "Recommendation: Increase blowdown frequency." in proposal.text
    assert any(ref.startswith("a" * 64 + ":1:") for ref in proposal.references)
    # A proposal alone never changes the report.
    draft = _draft(sources=(_water_source(),))
    assert _update(draft) is None


def test_proposal_falls_back_to_labeled_page_text_when_fields_are_empty():
    source = _water_source(
        findings="", out_of_limit="", follow_ups="", actions="", recommendations="",
        page_texts=("Site: Synthetic North\n"
                    "Results: All loops sampled and within limits except loop 2.\n"
                    "Conductivity 1,250 units exceeds the control limit.\n"
                    "Recommendation: Increase blowdown frequency.\n"
                    "Invoice amount $500.00 due.\n"
                    "Call 202-555-0187 with questions.",))
    proposal = propose_water_update(_draft(sources=(source,)))
    assert proposal is not None
    assert "All loops sampled and within limits except loop 2." in proposal.text
    assert "Conductivity 1,250 units exceeds the control limit." in proposal.text
    assert "Increase blowdown frequency." in proposal.text
    assert "$500.00" not in proposal.text
    assert "202-555-0187" not in proposal.text


def test_no_proposal_without_eligible_evidence():
    stale = _water_source(service_month="2026-10", service_date="")
    foreign = _water_source(id="b" * 64, facility="south",
                            page_texts=("Site: Synthetic South\nGlycol within range.",))
    assert propose_water_update(_draft(sources=(stale, foreign))) is None
    assert propose_water_update(_draft()) is None


def test_apply_replace_and_add_make_the_draft_operator_owned():
    source = _water_source()
    proposal = propose_water_update(_draft(sources=(source,)))
    applied = apply_water_draft(_draft(sources=(source,)), proposal.text, proposal.references)
    block = _update(applied)
    assert block.text == proposal.text and block.source == "This month"
    assert set(proposal.references) <= set(block.references)
    assert not any(r.startswith("water-auto:") for r in block.references)
    # Operator-owned now: later source changes never rewrite it.
    assert _update(auto_water_update(replace(applied, sources=()))) == _update(applied)
    added = apply_water_draft(applied, "Operator addition.", (), mode="add")
    assert _update(added).text == proposal.text + "\n\nOperator addition."


def test_apply_refuses_empty_text_and_ai_owned_blocks():
    with pytest.raises(ValueError):
        apply_water_draft(_draft(), "  ", ())
    ai_block = ResolvedBlock("water_monthly_update", "This month", text="AI wording.",
                             ai_written=True)
    with pytest.raises(ValueError):
        apply_water_draft(_draft(blocks=(ai_block,)), "Draft text.", ())


def test_auto_fill_no_longer_publishes_without_review():
    """Silent creation is gone; drafting is offered, not applied."""
    draft = _draft(sources=(_water_source(),))
    assert auto_water_update(draft) == draft


def test_legacy_untouched_auto_fill_still_refreshes_and_withdraws():
    source = _water_source()
    proposal = propose_water_update(_draft(sources=(source,)))
    from app.monthly_report_water_update import _AUTO_PAGE, _MARKER, _digest
    legacy = ResolvedBlock("water_monthly_update", "This month", text=proposal.text,
                           references=(_MARKER + _digest(proposal.text), *proposal.references,
                           *(_AUTO_PAGE + r for r in proposal.references)))
    draft = _draft(sources=(source,), blocks=(legacy,))
    assert auto_water_update(draft) == draft
    withdrawn = auto_water_update(replace(draft, sources=()))
    assert not _update(withdrawn).text
    edited = replace(draft, blocks=(replace(legacy, text=legacy.text + "\n\nMine."),))
    assert auto_water_update(edited) == edited


def test_real_pdf_ingest_produces_a_reviewable_draft(monkeypatch, tmp_path):
    import pymupdf
    from app import monthly_report_sources as sources
    from app.monthly_report_model import synthetic_profiles

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=612, height=792)
        page.insert_text((42, 55),
                         "Water Treatment Results\n"
                         "Facility: Demonstration North Facility\n"
                         "Date: 2026-09-14\n"
                         "Results: Glycol within range in both loops.\n"
                         "Conductivity above limit in loop 2.\n"
                         "Recommendation: Re-test loop 2 next visit.\n"
                         "Invoice amount $500.00.\n")
        raw = pdf.tobytes()
    content, _ = sources.ingest(profile, "water-september.pdf", raw)
    # Page selection is the upload flow's inclusion step; mirror it here.
    selected = replace(content.source, selected_pages=(1,))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Preparer", (), (),
                        sources=(selected,))
    proposal = propose_water_update(draft)
    assert proposal is not None
    assert "Glycol within range in both loops." in proposal.text
    assert "Conductivity above limit in loop 2." in proposal.text
    assert "Re-test loop 2 next visit." in proposal.text
    assert "$500.00" not in proposal.text


def test_applied_draft_appears_once_before_pages_in_word():
    from io import BytesIO
    from docx import Document
    from app.monthly_report_docx import assemble_docx
    from app.monthly_report_model import default_sections, synthetic_profiles
    from app.monthly_report_asset_review import asset_fingerprint
    import pymupdf

    water = next(s for s in default_sections() if s.key == "water")
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=500)
        page.insert_text((30, 60), "SYNTHETIC WATER VENDOR PAGE")
        raw = page.get_pixmap().tobytes("png")
    profile = synthetic_profiles()[0]
    source = _water_source(facility=profile.facilities[0].key,
                           page_texts=(f"Site: {profile.facilities[0].title}\nGlycol within range.",),
                           findings="Glycol within range.", out_of_limit="",
                           follow_ups="", actions="", recommendations="")
    draft = ReportDraft(profile, PERIOD, "Synthetic Preparer", (water,), (), sources=(source,))
    proposal = propose_water_update(draft)
    assert proposal is not None
    pages = ResolvedBlock("water_reports", "This month", asset_hashes=("synthetic-water.png",),
                          asset_captions=("Synthetic vendor water page.",))
    pages = replace(pages, client_asset_reviews=(asset_fingerprint(pages, 0),))
    applied = apply_water_draft(replace(draft, blocks=(pages,)), proposal.text, proposal.references)
    word = Document(BytesIO(assemble_docx(
        applied, acknowledged_fingerprint=applied.fingerprint, asset_loader=lambda _: raw)))
    text = "\n".join(p.text for p in word.paragraphs)
    assert text.count("Glycol within range.") == 1
    assert text.index("Glycol within range.") < text.index("Synthetic vendor water page.")
