"""Client reports leave automatic file-name labels off attached pages (#1780 item 2).

The hand-made reports print no "<file name> · page/item N" lines under
attached vendor, scorecard or water pages. Typed captions still print, and
the saved draft keeps every label for the editor. Synthetic data only.
"""
from dataclasses import replace
from io import BytesIO

import pytest
from docx import Document

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
from app.monthly_report_client_captions import hide_source_page_labels, is_source_page_label
from app.monthly_report_docx import assemble_docx
from app.monthly_report_mbcx_pdf import prepare_whole_pdf
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, known_sections, synthetic_profiles
from test_monthly_report_mbcx_pdf import pdf_bytes


@pytest.mark.parametrize("caption, automatic", [
    ("synthetic-scorecard.pdf · page/item 3", True),
    ("  Vendor Report (1).PDF · page/item 12 ", True),
    ("Chiller vibration readings, page 3", False),
    ("synthetic-scorecard.pdf · page/item 3 shows the trend", False),
    ("", False),
])
def test_only_the_automatic_label_is_hidden(caption, automatic):
    assert is_source_page_label(caption) is automatic


def test_render_view_leaves_the_saved_draft_alone():
    profile = synthetic_profiles()[0]
    block = ResolvedBlock("utility_analysis", "This month", asset_hashes=("a.png", "b.png"),
                          asset_captions=("scorecard.pdf · page/item 1", "Typed note"))
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Editor", (), (block,))
    view = hide_source_page_labels(draft)
    assert view.blocks[0].asset_captions == ("", "Typed note")
    assert draft.blocks[0].asset_captions == ("scorecard.pdf · page/item 1", "Typed note")
    plain = replace(draft, blocks=(replace(block, asset_captions=("Typed note", "")),))
    assert hide_source_page_labels(plain) is plain


def test_word_report_prints_typed_captions_but_not_file_names(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-scorecard.pdf", pdf_bytes())
    revised, additions = prepare_whole_pdf(profile, content, {}, destination="utility_analysis")
    source = replace(revised.source, service_date="2026-11-12", facility=profile.facilities[0].key)
    block = additions["utility_analysis"]
    assert all(is_source_page_label(caption) for caption in block.asset_captions)
    block = replace(block, asset_captions=(block.asset_captions[0], "Typed scorecard note", block.asset_captions[2]))
    block = approve_all_assets(refresh_asset_source_context(block, (source,)))
    section = next(s for s in known_sections() if s.key == "scorecards")
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Editor", (section,), (block,), sources=(source,))
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, draft.period).draft
    output = assemble_docx(reopened, acknowledged_fingerprint=reopened.fingerprint,
                           asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref))
    document = Document(BytesIO(output))
    text = "\n".join(p.text for p in document.paragraphs)
    assert len(document.inline_shapes) == 3
    assert "page/item" not in text and "synthetic-scorecard.pdf" not in text
    assert "Typed scorecard note" in text
    saved = library.load_snapshot(profile.contract, profile.key, draft.period).draft
    assert next(b for b in saved.blocks if b.key == "utility_analysis").asset_captions == block.asset_captions


def test_hidden_label_keeps_the_page_approval():
    from app.monthly_report_asset_review import asset_fingerprint, asset_reviewed
    from app.monthly_report_client_captions import hide_source_page_labels
    from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, synthetic_profiles
    block = ResolvedBlock("improvements", "This month", asset_hashes=("page.png",),
                          asset_captions=("synthetic-report.pdf · page/item 2",))
    block = ResolvedBlock(**{**block.__dict__, "client_asset_reviews": (asset_fingerprint(block, 0),)})
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 10), "Synthetic Editor", (), (block,))
    shown = hide_source_page_labels(draft).blocks[0]
    assert shown.asset_captions == ("",) and asset_reviewed(shown, 0)
    assert draft.blocks[0].asset_captions == ("synthetic-report.pdf · page/item 2",)
