"""A training progress report prints as pages in Training (#1780 item 5).

The hand-made reports show the supplied training progress report after the
Training Summary text. The app read such a PDF as Training but had no place
to put its pages, so the section printed only its divider. Synthetic only.
"""
from dataclasses import replace
from io import BytesIO

import pymupdf
from docx import Document
from docx.oxml.ns import qn

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import ReportDraft, ReportPeriod, known_sections, synthetic_profiles
from app.monthly_report_section_uploads import SECTION_UPLOADS, prepare_section_pages

TEXT = ("Training Record\nO&M training progress\nCourse: Lockout tagout\n"
        "Status: Completed\nDays since enrolled: 12")


def _pdf():
    with pymupdf.open() as doc:
        page = doc.new_page()
        for line, text in enumerate(TEXT.splitlines()):
            page.insert_text((50, 60 + 18 * line), text, fontsize=11)
        return doc.tobytes()


def _reviewed(content):
    source = content.source
    reviews = tuple((n, page_fingerprint(source, n)) for n in range(1, len(source.page_texts) + 1))
    return replace(content, source=replace(source, client_page_reviews=reviews))


def test_training_pages_route_to_the_training_section(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "training-progress.pdf", _pdf())
    assert content.source.classification == "Training"
    assert "training_summary" in SECTION_UPLOADS and "training_summary" in sources.PAGE_DESTINATIONS
    content = replace(_reviewed(content), source=replace(_reviewed(content).source,
                                                         facility=profile.facilities[0].title))
    decision, = route_pages((content,), profile)
    assert (decision.section, decision.destination, decision.action) == ("training", "training_summary", "ready")


def test_training_pages_print_in_the_training_section(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "training-progress.pdf", _pdf())
    content = _reviewed(replace(content, source=replace(
        content.source, facility=profile.facilities[0].key, service_date="2026-11-20")))
    block = prepare_section_pages(profile, (content,), "training_summary", {})["training_summary"]
    assert len(block.asset_hashes) == 1
    block = approve_all_assets(refresh_asset_source_context(
        replace(block, text="Training progress report supplied by the hospital."), (content.source,)))
    section = next(s for s in known_sections() if s.key == "training")
    draft = ReportDraft(profile, ReportPeriod(2026, 11), "Synthetic Editor", (section,), (block,),
                        sources=(content.source,))
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, draft.period).draft
    output = assemble_docx(reopened, acknowledged_fingerprint=reopened.fingerprint,
                           asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref))
    body = list(Document(BytesIO(output)).element.body.iterchildren())
    texts = ["".join(t.text or "" for t in node.iter(qn("w:t"))) for node in body]
    words = next(i for i, text in enumerate(texts) if "Training progress report supplied" in text)
    pictures = [i for i, node in enumerate(body) if node.findall(".//" + qn("w:drawing"))]
    assert pictures and pictures[-1] > words
