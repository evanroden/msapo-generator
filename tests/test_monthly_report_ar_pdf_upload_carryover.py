"""AR statement PDF upload: reviewed pages print as-is, carry monthly, clear explicitly.

Owner decision (Refs #458, 9 December 2026): the Accounts Receivable section
takes client-facing PDF statement uploads. Checked pages print as uploaded,
amounts visible, stay attached across month rolls, and leave only through the
section's explicit clear. Since 11 December the section's typed text may name
ENFRA's billing amounts too; every other destination keeps the no-prices gate.
"""

from dataclasses import replace
from io import BytesIO

import pymupdf as fitz
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_financial_policy import financial_output_gate
from app.monthly_report_model import (
    ReportDraft, ReportPeriod, ResolvedBlock, optional_sections, synthetic_profiles,
)
from app.monthly_report_clear_section import clear_section
from app.monthly_report_setup import new_month_draft

AR = optional_sections()[0]
AR_PDF = "accounts_receivable_pdf"
OCT, NOV = ReportPeriod(2026, 10), ReportPeriod(2026, 11)


def statement_bytes(pages=2):
    with fitz.open() as pdf:
        for n in range(pages):
            page = pdf.new_page()
            page.insert_text((50, 50), f"Synthetic statement page {n + 1}. "
                                       "Invoice INV-100 balance due: $1,234.56.")
        return pdf.tobytes()


def reviewed_statement(monkeypatch, tmp_path, pages=2):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-statement.pdf", statement_bytes(pages))
    source = replace(content.source,
                     selected_pages=tuple(range(1, pages + 1)),
                     client_page_reviews=tuple(
                         (n, page_fingerprint(content.source, n)) for n in range(1, pages + 1)))
    return profile, replace(content, source=source)


def test_gate_allows_reviewed_priced_page_only_for_ar_upload(monkeypatch, tmp_path):
    _, content = reviewed_statement(monkeypatch, tmp_path)
    source = content.source
    from app.monthly_report_price_cover import needs_cover
    assert financial_output_gate(source=source, page=1, destination=AR_PDF).allowed
    # Elsewhere the same page prints only with its prices covered (#1780).
    assert not needs_cover(source, 1, AR_PDF) and needs_cover(source, 1, "water_reports")
    unreviewed = replace(source, client_page_reviews=())
    assert not financial_output_gate(source=unreviewed, page=1, destination=AR_PDF).allowed


def test_only_the_upload_field_prints_a_priced_source_page(monkeypatch, tmp_path):
    """Typed amounts are fine in the section's text; a file's page needs the upload field."""
    _, content = reviewed_statement(monkeypatch, tmp_path)
    for destination in ("accounts_receivable", "accounts_receivable_notes", AR_PDF):
        assert financial_output_gate(text="Balance due: $1,234.56", destination=destination).allowed
        assert financial_output_gate(source=content.source, page=1,
                                     destination=destination).allowed == (destination == AR_PDF)
    assert not financial_output_gate(text="Balance due: $1,234.56", destination="proposals").allowed


def test_prepare_pages_includes_priced_pages_for_ar_upload_only(monkeypatch, tmp_path):
    profile, content = reviewed_statement(monkeypatch, tmp_path)
    prepared = sources.prepare_pages(profile, (content,), ((content.source.id, AR_PDF),))
    assert len(prepared) == 1 and prepared[0].key == AR_PDF
    assert len(prepared[0].asset_hashes) == 2
    # In a vendor section the pages print, with the amounts covered (#1780).
    covered, = sources.prepare_pages(profile, (content,), ((content.source.id, "water_reports"),))
    assert len(covered.asset_hashes) == 2
    assert not set(covered.asset_hashes) & set(prepared[0].asset_hashes)


def _draft_with_statement(profile, content):
    block, = sources.prepare_pages(profile, (content,), ((content.source.id, AR_PDF),))
    assert block.asset_hashes, "reviewed statement pages prepare into the AR upload block"
    draft = ReportDraft(profile, OCT, "Synthetic Editor", (AR,), (block,),
                        sources=(content.source,))
    return draft, block


def test_statement_pages_carry_across_the_month_roll(monkeypatch, tmp_path):
    profile, content = reviewed_statement(monkeypatch, tmp_path)
    draft, block = _draft_with_statement(profile, content)
    rolled = new_month_draft(draft, NOV)
    carried = next(b for b in rolled.blocks if b.key == AR_PDF)
    assert carried.asset_hashes == block.asset_hashes
    assert carried.asset_captions == block.asset_captions
    assert carried.references == block.references
    assert content.source in rolled.sources
    assert rolled.period == NOV


def test_monthly_page_blocks_still_drop_on_the_roll(monkeypatch, tmp_path):
    profile, content = reviewed_statement(monkeypatch, tmp_path)
    draft, _ = _draft_with_statement(profile, content)
    monthly = ResolvedBlock("water_reports", "This month",
                            asset_hashes=("synthetic-page.png",),
                            asset_captions=("Synthetic page",))
    rolled = new_month_draft(replace(draft, blocks=(*draft.blocks, monthly)), NOV)
    dropped = next(b for b in rolled.blocks if b.key == "water_reports")
    assert dropped.asset_hashes == ()


def test_clear_all_removes_carried_statement_pages_and_prior_keeps_them(monkeypatch, tmp_path):
    profile, content = reviewed_statement(monkeypatch, tmp_path)
    draft, block = _draft_with_statement(profile, content)
    rolled = new_month_draft(draft, NOV)
    blocks = {b.key: b for b in rolled.blocks}
    kept_draft, kept = clear_section(rolled, blocks, "accounts_receivable", "prior")
    assert kept[AR_PDF].asset_hashes == block.asset_hashes
    cleared_draft, cleared = clear_section(rolled, kept, "accounts_receivable", "all")
    assert cleared[AR_PDF].asset_hashes == ()
    assert cleared[AR_PDF].asset_captions == ()
