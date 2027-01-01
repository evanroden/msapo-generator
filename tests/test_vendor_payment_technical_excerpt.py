"""Synthetic, source-bound excerpts from payment-bearing vendor PDFs."""
from dataclasses import replace
from io import BytesIO
import shutil
import subprocess
from zipfile import ZipFile

from docx import Document
import pymupdf
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_preview import preview_report, section_preview_docx
from app.monthly_report_source_scope import contribution_receipt
from app.monthly_report_vendor_excerpt import reviewed_excerpt_candidates
from tests.conftest import requires_libreoffice

PROFILE = synthetic_profiles()[0]
PERIOD = ReportPeriod(2026, 9)
TECHNICAL = "Actions: Inspected synthetic pump P-42 at 128 psi."
PAYMENT = "Bank account: 987654321"


def source_pdf(monkeypatch, tmp_path, *, technical=TECHNICAL, extra="", site=None):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        lines = ["Vendor service report", "Service date: 2026-09-12",
                 "Facility: " + (site or PROFILE.facilities[0].title), technical,
                 *([extra] if extra else []), PAYMENT]
        y = 40
        for line in lines:
            page.insert_text((40, y), line, fontsize=10)
            y += 18 * (1 + len(line.splitlines()))
        raw = pdf.tobytes()
    content, _ = sources.ingest(PROFILE, "synthetic-vendor.pdf", raw)
    source = replace(content.source, classification="Vendor service", service_date="2026-09-12",
                     facility=PROFILE.facilities[0].title, selected_pages=(1,))
    return source, raw


def test_bounded_payment_page_suggests_only_exact_native_technical_block(monkeypatch, tmp_path):
    source, raw = source_pdf(monkeypatch, tmp_path)
    proposal, = reviewed_excerpt_candidates(source, PROFILE, PERIOD)
    assert proposal.text == TECHNICAL
    assert proposal.page == 1 and proposal.source_fingerprint == source.fingerprint
    assert PAYMENT not in proposal.text
    assert sources.source_bytes(PROFILE, source) == raw
    from app.monthly_report_financial_policy import financial_output_gate
    reviewed = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    # The whole vendor page may print too, payment block included (#1780).
    assert financial_output_gate(source=reviewed, page=1, profile=PROFILE,
                                 destination="improvements").allowed


def test_nonfinancial_word_with_swift_prefix_remains_eligible(monkeypatch, tmp_path):
    technical = "Actions: Swiftly inspected the synthetic pump at 80 psi."
    source, _ = source_pdf(monkeypatch, tmp_path, technical=technical)
    proposal, = reviewed_excerpt_candidates(source, PROFILE, PERIOD)
    assert proposal.text == technical


@pytest.mark.parametrize("change", ["other_month", "unknown_month", "foreign_site", "scan", "changed_span"])
def test_unverified_scope_time_scan_and_stale_span_stay_held(monkeypatch, tmp_path, change):
    source, _ = source_pdf(monkeypatch, tmp_path)
    if change == "other_month":
        source = replace(source, service_date="2026-10-12")
    elif change == "unknown_month":
        source = replace(source, service_date="", service_month="")
    elif change == "foreign_site":
        source = replace(source, facility="Another campus")
    elif change == "scan":
        source = replace(source, needs_vision=(1,))
    else:
        source = replace(source, pdf_text_blocks=tuple((*row[:3], "0" * 64)
                                                       for row in source.pdf_text_blocks))
    assert reviewed_excerpt_candidates(source, PROFILE, PERIOD) == ()


@pytest.mark.parametrize("extra", ["Status: Work was not completed.",
                                   "Other note; Status: Work was not completed.",
                                   "Follow-up: Replacement is pending.",
                                   "Notes: Work remains pending.",
                                   "Service date: 2026-10-12",
                                   "Facility: Another campus",
                                   "Internal only"])
def test_page_qualifiers_or_conflicting_site_and_month_are_not_dropped(monkeypatch, tmp_path, extra):
    source, _ = source_pdf(monkeypatch, tmp_path, extra=extra)
    assert reviewed_excerpt_candidates(source, PROFILE, PERIOD) == ()


@pytest.mark.parametrize("technical", [
    "Actions: Inspected pump, payment instructions attached.",
    "Actions: Internal only; the synthetic pump was inspected.",
    "Actions: Inspected the synthetic pump but it did not",
    "Actions: Call 555-555-1234 for service.",
    "Actions: Inspected the synthetic pump. Signature: Example Name.",
    "Actions: Inspected the pump.\nBank account: 987654321",
    "Actions: Inspected the synthetic pump. IBAN: XY00 TEST 1234 5678 90.",
    "Actions: Inspected the synthetic pump. SWIFT/BIC: ABCDXY12XXX.",
])
def test_restricted_incomplete_or_mixed_native_block_is_not_suggested(monkeypatch, tmp_path, technical):
    source, _ = source_pdf(monkeypatch, tmp_path, technical=technical)
    assert reviewed_excerpt_candidates(source, PROFILE, PERIOD) == ()


def test_changed_original_refuses_to_offer_a_cached_excerpt(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    path = sources._existing_original_path(PROFILE, source.sha256, source.suffix)
    path.unlink()  # replace this temporary link, not a shared content-addressed object
    path.write_bytes(b"not the original")
    with pytest.raises(ValueError, match="integrity"):
        reviewed_excerpt_candidates(source, PROFILE, PERIOD)


APP = '''
from dataclasses import replace
import streamlit as st
from app.monthly_report_guided import _apply_pending_activity_intake
from app.monthly_report_vendor_excerpt_ui import render_vendor_excerpt_review
draft = st.session_state.draft
blocks = {b.key: b for b in draft.blocks}
_apply_pending_activity_intake(draft, blocks, 'vendor-test', dict(blocks))
render_vendor_excerpt_review(draft.profile, draft.period, 'vendor-test',
                             (st.session_state.content,), blocks)
st.session_state.draft = replace(draft, blocks=tuple(blocks.values()))
'''


def excerpt_app(source):
    section = SectionSpec("activity", "2", "Monthly Activity", (BlockSpec("activity_summary", "rich_text"),))
    draft = ReportDraft(PROFILE, PERIOD, "Synthetic Editor", (section,),
                        (ResolvedBlock("activity_summary", "This month", text="Existing manual text."),),
                        sources=(source,))
    app = AppTest.from_string(APP, default_timeout=30)
    app.session_state.draft = draft
    app.session_state.content = sources.SourceContent(source)
    app.run()
    assert not app.exception
    return app


def click(app, label):
    next(button for button in app.button if button.label == label).click().run()
    assert not app.exception


def test_explicit_passage_review_adds_once_without_exposing_payment(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    app = excerpt_app(source)
    click(app, "Find technical passages")
    assert TECHNICAL in [item.value for item in app.text]
    assert all("987654321" not in item.value for item in (*app.text, *app.caption))
    button = next(button for button in app.button if button.label == "Add reviewed passage to Activity")
    assert button.disabled
    app.checkbox[0].check().run()
    click(app, "Add reviewed passage to Activity")
    block = app.session_state.draft.blocks[0]
    assert block.text == "Existing manual text.\n\n" + TECHNICAL
    assert any(reference.startswith(source.id + ":1:") for reference in block.references)
    assert any(reference.startswith("source-scope-use:v1:") for reference in block.references)
    app.run()
    assert app.session_state.draft.blocks[0] == block
    assert not any(button.label == "Add reviewed passage to Activity" for button in app.button)


def test_changed_source_does_not_accept_a_stale_passage(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    app = excerpt_app(source)
    click(app, "Find technical passages")
    app.checkbox[0].check().run()
    changed = replace(source, service_date="2026-10-12")
    app.session_state.draft = replace(app.session_state.draft, sources=(changed,))
    app.session_state.content = sources.SourceContent(changed)
    click(app, "Add reviewed passage to Activity")
    assert app.session_state.draft.blocks[0].text == "Existing manual text."
    assert any("report changed" in warning.value for warning in app.warning)


@pytest.mark.parametrize("change", ["site_scope", "activity"])
def test_changed_scope_or_other_activity_edit_is_not_overwritten(monkeypatch, tmp_path, change):
    source, _ = source_pdf(monkeypatch, tmp_path)
    app = excerpt_app(source)
    click(app, "Find technical passages")
    app.checkbox[0].check().run()
    draft = app.session_state.draft
    if change == "site_scope":
        facility = replace(draft.profile.facilities[0], aliases=("changed alias",))
        draft = replace(draft, profile=replace(draft.profile, facilities=(facility,)))
        expected = "Existing manual text."
    else:
        expected = "A newer Activity edit."
        draft = replace(draft, blocks=(replace(draft.blocks[0], text=expected),))
    app.session_state.draft = draft
    click(app, "Add reviewed passage to Activity")
    assert app.session_state.draft.blocks[0].text == expected
    assert any("report changed" in warning.value for warning in app.warning)


def test_source_linked_activity_stays_with_its_existing_evidence_review(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    app = excerpt_app(source)
    draft = app.session_state.draft
    app.session_state.draft = replace(draft, blocks=(replace(draft.blocks[0], ai_written=True),))
    app.run()
    click(app, "Find technical passages")
    assert not any(button.label == "Add reviewed passage to Activity" for button in app.button)
    assert any("source-linked paragraphs" in caption.value for caption in app.caption)


def test_changed_original_after_review_does_not_accept_passage(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    app = excerpt_app(source)
    click(app, "Find technical passages")
    app.checkbox[0].check().run()
    path = sources._existing_original_path(PROFILE, source.sha256, source.suffix)
    path.unlink()
    path.write_bytes(b"changed original")
    click(app, "Add reviewed passage to Activity")
    assert app.session_state.draft.blocks[0].text == "Existing manual text."
    assert any("could not be verified" in warning.value for warning in app.warning)


def test_full_activity_upload_offers_review_and_keeps_existing_editor_text(monkeypatch, tmp_path):
    from app import monthly_report_ai as ai, monthly_report_upload_ui as ui
    from test_monthly_report_ui import monthly

    app = monthly(monkeypatch, tmp_path)
    _, raw = source_pdf(monkeypatch, tmp_path)
    stream = BytesIO(raw)
    stream.name = "synthetic-vendor.pdf"
    original = ui.st.file_uploader
    monkeypatch.setattr(ui.st, "file_uploader", lambda label, *args, **kwargs:
                        [stream] if label == "Add source files" else original(label, *args, **kwargs))
    monkeypatch.setattr(ai, "ANTHROPIC_API_KEY", "")
    app.run()
    assert not app.exception
    click(app, "Find technical passages")
    next(box for box in app.checkbox if box.label.startswith("I checked the original:")).check().run()
    click(app, "Add reviewed passage to Activity")
    editor = next(item for item in app.text_area if item.label == "Activity summary")
    assert "Synthetic initial activity." in editor.value and TECHNICAL in editor.value
    assert PAYMENT not in editor.value
    app.run()
    assert next(item for item in app.text_area if item.label == "Activity summary").value.count(TECHNICAL) == 1


def draft_with_excerpt(source):
    excerpt, = reviewed_excerpt_candidates(source, PROFILE, PERIOD)
    previous = ResolvedBlock("activity_summary", "This month")
    receipt = contribution_receipt(excerpt.reference, PROFILE, PERIOD, previous.key,
                                   text=excerpt.text, source=source, prior_block=previous)
    block = replace(previous, text=excerpt.text, references=(excerpt.reference, receipt))
    section = SectionSpec("activity", "2", "Monthly Activity", (BlockSpec("activity_summary", "rich_text"),))
    return ReportDraft(PROFILE, PERIOD, "Synthetic Editor", (section,), (block,), sources=(source,))


@requires_libreoffice
def test_explicitly_selected_excerpt_reaches_word_and_pdf_without_raw_page(monkeypatch, tmp_path):
    from app.monthly_report_docx import generate_report

    source, _ = source_pdf(monkeypatch, tmp_path)
    draft = draft_with_excerpt(source)
    preview = section_preview_docx(draft, "activity")
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.pdf, package.pdf_error
    for word in (preview, package.docx):
        assert TECHNICAL in "\n".join(p.text for p in Document(BytesIO(word)).paragraphs)
        with ZipFile(BytesIO(word)) as archive:
            assert all(b"987654321" not in archive.read(name) for name in archive.namelist())
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
        assert TECHNICAL in " ".join(text.split())
        assert "987654321" not in text


@requires_libreoffice
@pytest.mark.skipif(shutil.which("tesseract") is None, reason="Preview-pixel OCR is unavailable")
def test_raster_preview_contains_technical_text_without_payment(monkeypatch, tmp_path):
    source, _ = source_pdf(monkeypatch, tmp_path)
    preview = preview_report(draft_with_excerpt(source))
    recognized = []
    with pymupdf.open(stream=preview.pdf, filetype="pdf") as pdf:
        for page in pdf:
            png = page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
            result = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6"],
                                    input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    check=True, timeout=30)
            recognized.append(result.stdout.decode("utf-8", errors="replace"))
    text = " ".join(recognized).casefold()
    assert "synthetic pump" in text and "128" in text
    assert "987654321" not in text and "bank account" not in text
