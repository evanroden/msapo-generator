"""#498 reproducibility boundary: interpretation proposes, review accepts,
saved state is canonical, rendering never re-interprets.

These tests pin the boundary documented in docs/REPRODUCIBILITY_BOUNDARY.md:

- assembling the same saved draft twice is byte-identical (volatile zip
  timestamps are canonicalized by ``canonical_docx``);
- the render path never calls the AI reader (no model response is needed
  at export time);
- unreviewed AI-written content blocks assembly, and accepted AI content
  carries its source provenance through save/reopen;
- a failed or unsupported interpretation cannot be blessed into the
  accepted report, and applying a suggestion never overwrites manual text;
- three synthetic layout variants render through the same contract with
  the same standardized section order.
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document

from app import monthly_report_ai as ai
from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import (
    DraftParagraph,
    EvidenceFact,
    OrgChartNode,
    ReportDraft,
    ReportPeriod,
    ResolvedBlock,
    default_sections,
    synthetic_profiles,
)
from app.monthly_report_sources import ReportSource

PERIOD = ReportPeriod(2026, 11)


@pytest.fixture
def private_storage(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "reproducibility-boundary"))


def _required_blocks():
    return (
        ResolvedBlock("org_chart", "This month", org_nodes=(
            OrgChartNode("synthetic-lead", "Synthetic Lead", "Asset Manager"),
        )),
        ResolvedBlock("activity_summary", "This month",
                      text="Synthetic monthly activity reviewed."),
        ResolvedBlock("equipment_issues", "This month",
                      text="Synthetic equipment issue review completed."),
        ResolvedBlock("training_summary", "This month",
                      text="Synthetic training summary reviewed."),
    )


def _draft(extra_blocks=()):
    profile = synthetic_profiles()[0]
    draft = ReportDraft(profile, PERIOD, "Synthetic Reviewer",
                        default_sections(), (*_required_blocks(), *extra_blocks))
    assert not [c.message for c in preflight(draft) if c.blocking], (
        "Synthetic fixture must satisfy the real preflight, not bypass it.")
    return draft


def _assemble(draft):
    return assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint)


def _section_title_positions(raw, draft):
    document = Document(BytesIO(raw))
    text = "\n".join(p.text for p in document.paragraphs)
    positions = []
    for section in draft.sections:
        title = section.title.strip()
        if title and title in text:
            positions.append((title, text.index(title)))
    return positions


def test_same_saved_draft_assembles_byte_identically(private_storage):
    draft = _draft()
    saved = library.save_snapshot(draft, expected_revision=0,
                                  entered_editor="Synthetic Reviewer")
    reopened = library.load_snapshot(draft.profile.contract, draft.profile.key, PERIOD)
    assert reopened is not None and reopened.draft.fingerprint == saved.draft.fingerprint

    first = _assemble(reopened.draft)
    second = _assemble(reopened.draft)
    assert first == second
    # Reopening the saved state again changes nothing: assembly depends on
    # the saved draft alone, never on session or wall-clock state.
    again = library.load_snapshot(draft.profile.contract, draft.profile.key, PERIOD)
    assert _assemble(again.draft) == first


from tests.conftest import requires_libreoffice


@requires_libreoffice
def test_full_generation_reproduces_word_and_pdf_content():
    import pymupdf
    from app.monthly_report_docx import generate_report

    draft = _draft()
    first = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    second = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert first.docx == second.docx
    assert first.fingerprint == second.fingerprint == draft.fingerprint
    # PDF package timestamps are volatile; compare content semantics.
    def pdf_text(raw):
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            return [" ".join(page.get_text().split()) for page in doc]
    assert pdf_text(first.pdf) == pdf_text(second.pdf)


def test_rendering_never_calls_the_ai_reader(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("rendering must not start an AI interpretation")

    monkeypatch.setattr(ai, "request_json", forbidden)
    from app import ai_client
    monkeypatch.setattr(ai_client, "make_client", forbidden)
    raw = _assemble(_draft())
    assert raw[:2] == b"PK"


def test_render_modules_do_not_import_the_ai_reader():
    repo = Path(__file__).resolve().parents[1]
    probe = (
        "import sys\n"
        "import app.monthly_report_docx\n"
        "import app.monthly_report_preview\n"
        "bad = [m for m in sys.modules if m.startswith('app.monthly_report_ai')]\n"
        "print(','.join(sorted(bad)))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], cwd=repo,
        capture_output=True, text=True, timeout=180)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", (
        f"render modules pulled in the AI reader: {result.stdout.strip()}")


def _source_with_fact():
    fact = EvidenceFact(
        id="fact-1", source_id="synthetic-source", page=1, kind="action",
        text="Synthetic pump inspection completed during the month.",
        quote="Synthetic pump inspection completed during the month.")
    return ReportSource(
        "synthetic-source", "synthetic.pdf", "a" * 64, ".pdf",
        facility="Demonstration North Facility",
        service_date="2026-11-15",
        page_texts=("Synthetic pump inspection completed during the month.",),
        selected_pages=(1,),
        facts=(fact,))


def _ai_block(source, *, reviewed=False):
    from app.monthly_report_sources import source_reference
    source_ref = source_reference(source, 1)
    paragraph = DraftParagraph(
        text="Synthetic pump inspection completed during the month.",
        fact_ids=("fact-1",), references=(source_ref,))
    block = ResolvedBlock(
        "activity_summary", "This month", ai_written=True,
        text=paragraph.text, references=(source_ref,),
        ai_paragraphs=(paragraph,))
    return block


def test_unreviewed_ai_content_blocks_assembly_until_reviewed():
    draft = _draft()
    source = _source_with_fact()
    ai_block = _ai_block(source)
    blocks = tuple(ai_block if b.key == "activity_summary" else b
                   for b in draft.blocks)
    unreviewed = replace(draft, blocks=blocks)
    review_checks = [c for c in preflight(unreviewed)
                     if c.code == "review" and c.blocking]
    assert review_checks, "unreviewed AI text must block export"
    with pytest.raises(ValueError, match="Review the AI draft"):
        _assemble(unreviewed)

    stamped = replace(ai_block, ai_evidence_fingerprint=ai.evidence_fingerprint(
        (source,), ai.ai_references(ai_block)))
    accepted = ai.reviewed_block(stamped, (source,))
    assert accepted.reviewed
    from app.monthly_report_sources import source_reference
    assert accepted.references == (source_reference(source, 1),)
    reviewed = replace(draft, sources=(source,), blocks=tuple(
        accepted if b.key == "activity_summary" else b for b in draft.blocks))
    assert _assemble(reviewed)[:2] == b"PK"


def test_accepted_provenance_survives_save_and_reopen(private_storage):
    draft = _draft()
    source = _source_with_fact()
    source = _source_with_fact()
    ai_block = _ai_block(source)
    stamped = replace(ai_block, ai_evidence_fingerprint=ai.evidence_fingerprint(
        (source,), ai.ai_references(ai_block)))
    accepted = ai.reviewed_block(stamped, (source,))
    draft = replace(draft, sources=(source,), blocks=tuple(
        accepted if b.key == "activity_summary" else b for b in draft.blocks))
    library.save_snapshot(draft, expected_revision=0,
                          entered_editor="Synthetic Reviewer")
    reopened = library.load_snapshot(draft.profile.contract, draft.profile.key, PERIOD)
    block = next(b for b in reopened.draft.blocks if b.key == "activity_summary")
    assert block.ai_written and block.reviewed
    from app.monthly_report_sources import source_reference
    assert block.references == (source_reference(source, 1),)
    assert block.ai_paragraphs[0].fact_ids == ("fact-1",)
    assert block.ai_evidence_fingerprint == accepted.ai_evidence_fingerprint


def test_unsupported_interpretation_cannot_be_blessed():
    source = _source_with_fact()
    block = _ai_block(source)
    stamped = replace(block, ai_evidence_fingerprint=ai.evidence_fingerprint(
        (source,), ai.ai_references(block)))
    # The cited fact disappears (source re-read without it): review refuses.
    empty_source = replace(source, facts=())
    with pytest.raises(ValueError, match="cited fact is missing"):
        ai.reviewed_block(stamped, (empty_source,))
    # Evidence changed since drafting: review refuses until refreshed.
    changed = replace(source, sha256="b" * 64)
    with pytest.raises(ValueError, match="Evidence changed|missing|Read the source"):
        ai.reviewed_block(stamped, (changed,))


def test_applying_a_suggestion_preserves_manual_text():
    source = _source_with_fact()
    manual = ResolvedBlock("activity_summary", "This month",
                           text="Operator-written summary stays authoritative.")
    suggestion = _ai_block(source)
    stamped = replace(suggestion, ai_evidence_fingerprint=ai.evidence_fingerprint(
        (source,), ai.ai_references(suggestion)))
    merged = ai.apply_suggestion(manual, stamped, (source,))
    assert merged.text.startswith("Operator-written summary stays authoritative.")
    assert "Synthetic pump inspection" in merged.text
    from app.monthly_report_sources import source_reference
    assert source_reference(source, 1) in merged.references


def test_three_layout_variants_share_the_rendering_contract():
    base = _draft()
    table_variant = _draft(extra_blocks=(
        ResolvedBlock("scorecards", "This month",
                      text="Synthetic scorecard note."),
    ))
    org_variant = replace(base, blocks=tuple(
        replace(b, org_nodes=(
            OrgChartNode("lead", "Synthetic Lead", "Asset Manager"),
            OrgChartNode("tech", "Synthetic Tech", "Technician"),
        )) if b.key == "org_chart" else b for b in base.blocks))
    expected_order = None
    for variant in (base, table_variant, org_variant):
        raw = _assemble(variant)
        positions = _section_title_positions(raw, variant)
        assert positions, "assembled output must carry the section structure"
        order = [title for title, _ in sorted(positions, key=lambda p: p[1])]
        assert order == [title for title, _ in positions], (
            "section order in output must follow the saved section order")
        if expected_order is None:
            expected_order = order
        else:
            assert order == expected_order
        assert _assemble(variant) == raw
