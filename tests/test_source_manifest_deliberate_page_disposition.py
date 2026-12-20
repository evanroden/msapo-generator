"""Coverage must distinguish deliberately included exceptional pages from holds."""
from dataclasses import asdict, replace

import pymupdf
import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_content_policy import page_fingerprint, source_page_status
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, SectionSpec, synthetic_profiles
from app.monthly_report_section_uploads import prepare_section_pages
from app.monthly_report_source_manifest import report_manifest, source_manifest

PROFILE = synthetic_profiles()[0]
PERIOD = ReportPeriod(2026, 11)
SECTION = SectionSpec("activity", "2", "Monthly Activity", (BlockSpec("improvements", "pdf_pages"),))


def _fixture(monkeypatch, tmp_path, content, kind):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((50, 75), content)
        raw = pdf.tobytes()
    item, _ = sources.ingest(PROFILE, "synthetic-exception.pdf", raw)
    ordinary = replace(item.source, facility=PROFILE.facilities[0].title,
                       service_date="2026-11-12", selected_pages=(1,))
    assert source_page_status(ordinary, 1)[0] == kind
    proof = page_fingerprint(ordinary, 1)
    return item, replace(ordinary, client_page_reviews=((1, proof),)), proof


def _page_record(draft, item):
    return next(record for record in source_manifest(draft, item.source, item).items if record.key == "page:1")


@pytest.mark.parametrize("kind,content", (
    ("signature", "Signed by: Synthetic Reviewer"),
    ("legal", "Terms and conditions with limitation of liability and governing law."),
))
def test_manifest_reports_scope_of_exactly_and_deliberately_included_page(monkeypatch, tmp_path, kind, content):
    item, ordinary, proof = _fixture(monkeypatch, tmp_path, content, kind)
    held = ReportDraft(PROFILE, PERIOD, "Synthetic Reviewer", (SECTION,), (), sources=(ordinary,))
    assert _page_record(held, replace(item, source=ordinary)).status == "excluded"
    exact = replace(ordinary, client_page_include_overrides=((1, proof),))
    approved = replace(item, source=exact)
    prepared = prepare_section_pages(PROFILE, (approved,), "improvements", {}, period=PERIOD)
    draft = replace(held, blocks=(prepared["improvements"],), sources=(exact,))
    record = _page_record(draft, approved)
    assert record.status == "extracted" and record.section == "Monthly Activity"
    restored = library.draft_from_dict(asdict(draft))
    assert _page_record(restored, replace(item, source=restored.sources[0])) == record
    # Caption change expires the old ordinary and deliberate receipts. A
    # prepared occurrence without the current exact receipt must not get credit.
    stale = replace(exact, captions=((1, "changed synthetic caption"),))
    assert _page_record(replace(draft, sources=(stale,)), replace(item, source=stale)).status != "extracted"


def test_manifest_does_not_change_the_pricing_exclusion(monkeypatch, tmp_path):
    item, ordinary, proof = _fixture(monkeypatch, tmp_path, "Synthetic price: $1,200", "pricing")
    attempted = replace(ordinary, client_page_include_overrides=((1, proof),))
    rejected = replace(item, source=attempted)
    with pytest.raises(ValueError, match="Check page 1"):
        prepare_section_pages(PROFILE, (rejected,), "improvements", {}, period=PERIOD)
    draft = ReportDraft(PROFILE, PERIOD, "Synthetic Reviewer", (SECTION,), (), sources=(attempted,))
    assert _page_record(draft, rejected).status == "excluded"


@pytest.mark.parametrize("case", ("revoked", "excluded", "duplicate-contradiction", "duplicate-identical"))
def test_exceptional_page_cannot_get_credit_from_stale_or_nonunique_draft_source(monkeypatch, tmp_path, case):
    item, ordinary, proof = _fixture(monkeypatch, tmp_path, "Signed by: Synthetic Reviewer", "signature")
    exact = replace(ordinary, client_page_include_overrides=((1, proof),))
    approved = replace(item, source=exact)
    prepared = prepare_section_pages(PROFILE, (approved,), "improvements", {}, period=PERIOD)
    revoked = replace(ordinary, client_page_reviews=())
    current = {
        "revoked": (revoked,),
        "excluded": (replace(revoked, selected_pages=(), client_page_exclusions=((1, proof),)),),
        "duplicate-contradiction": (exact, revoked),
        "duplicate-identical": (exact, exact),
    }[case]
    draft = ReportDraft(PROFILE, PERIOD, "Synthetic Reviewer", (SECTION,),
                        (prepared["improvements"],), sources=current)
    assert _page_record(draft, approved).status == "blocked"
    manifest, = report_manifest(draft, (approved,))
    assert all(record.status != "extracted" for record in manifest.items)
    if case.startswith("duplicate"):
        assert any(record.key == "source:duplicate" and record.status == "blocked" for record in manifest.items)


@pytest.mark.parametrize("case", ("revoked", "duplicate-contradiction", "duplicate-identical"))
def test_ordinary_page_cannot_get_credit_from_stale_or_nonunique_draft_source(monkeypatch, tmp_path, case):
    item, reviewed, _ = _fixture(monkeypatch, tmp_path, "Inspected synthetic pump.", "technical")
    approved = replace(item, source=reviewed)
    prepared = prepare_section_pages(PROFILE, (approved,), "improvements", {}, period=PERIOD)
    revoked = replace(reviewed, client_page_reviews=())
    current = {"revoked": (revoked,), "duplicate-contradiction": (reviewed, revoked),
               "duplicate-identical": (reviewed, reviewed)}[case]
    draft = ReportDraft(PROFILE, PERIOD, "Synthetic Reviewer", (SECTION,),
                        (prepared["improvements"],), sources=current)
    # A caller holding an older content object must never receive extraction
    # credit after the report source was revoked, replaced, or duplicated.
    record = _page_record(draft, approved)
    assert record.status == "blocked"
    assert not any(item.status == "extracted" for item in source_manifest(draft, reviewed, approved).items)


def test_stale_source_cannot_credit_an_old_accepted_table_row():
    from app.monthly_report_model import ColumnSpec, ResolvedBlock
    from app.monthly_report_source_scope import contribution_receipt
    from tests.test_monthly_report_source_manifest import source, draft_for, PERIOD as ROW_PERIOD

    original = source(suffix=".csv", texts=("Work order,Task\n001,Synthetic inspection",))
    table = sources.SourceTable("synthetic CSV", ("Work order", "Task"),
                                (("001", "Synthetic inspection"),))
    reference = sources.source_reference(original, 1)
    receipt = contribution_receipt(reference, PROFILE, ROW_PERIOD, "activity_summary",
                                   columns=table.columns, rows=table.rows, source=original)
    block = ResolvedBlock("activity_summary", "Human", rows=table.rows,
                          references=(reference, receipt))
    section = SectionSpec("activity", "2", "Monthly Activity", (
        BlockSpec("activity_summary", "table", columns=(
            ColumnSpec("wo", "Work order"), ColumnSpec("task", "Task"))),))
    draft = draft_for(original, block, section=section)
    content = sources.SourceContent(original, (table,))
    assert next(i for i in source_manifest(draft, original, content).items
                if i.key == "table:1:row:1").status == "extracted"
    stale_draft = replace(draft, sources=(replace(original, service_date="2026-09-08"),))
    result = source_manifest(stale_draft, original, content)
    assert next(i for i in result.items if i.key == "table:1:row:1").status == "blocked"
    assert next(i for i in result.items if i.key == "table:1").status == "blocked"


def test_word_photo_cannot_override_a_blocked_exceptional_source_revision(monkeypatch, tmp_path):
    from io import BytesIO
    from docx import Document
    from docx.shared import Inches
    from PIL import Image

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    photo = BytesIO()
    Image.new("RGB", (380, 250), "navy").save(photo, format="PNG")
    photo.seek(0)
    word = Document()
    word.add_heading("2 Monthly Activity Summary", 1)
    word.add_paragraph("Improvement Highlights")
    cell = word.add_table(rows=1, cols=1).cell(0, 0)
    cell.add_paragraph("Terms and conditions with limitation of liability and governing law.")
    cell.add_paragraph().add_run().add_picture(photo, width=Inches(3))
    out = BytesIO()
    word.save(out)
    item, _ = sources.ingest(PROFILE, "synthetic-word-exception.docx", out.getvalue())
    number, = sources.image_numbers(item)
    assert source_page_status(item.source, number)[0] == "legal"
    ordinary = replace(item.source, facility=PROFILE.facilities[0].title,
                       service_date="2026-11-12", selected_pages=(number,))
    proof = page_fingerprint(ordinary, number)
    exact = replace(ordinary, client_page_reviews=((number, proof),),
                    client_page_include_overrides=((number, proof),))
    approved = replace(item, source=exact)
    prepared = prepare_section_pages(PROFILE, (approved,), "improvements", {}, period=PERIOD)
    draft = ReportDraft(PROFILE, PERIOD, "Synthetic Reviewer", (SECTION,),
                        (prepared["improvements"],), sources=(exact,))
    current, = report_manifest(draft, (approved,))
    by_key = {record.key: record for record in current.items}
    assert by_key[f"photo:{number}"].status == "extracted"
    assert by_key[f"photo:{number}"].section == "Monthly Activity"
    revoked = replace(ordinary, client_page_reviews=())
    duplicate_draft = replace(draft, sources=(exact, revoked))
    duplicate, = report_manifest(duplicate_draft, (approved,))
    rows = {record.key: record for record in duplicate.items}
    assert rows["source:duplicate"].status == "blocked"
    assert rows[f"page:{number}"].status == "blocked"
    assert rows[f"photo:{number}"].status == "blocked"
    stale = source_manifest(replace(draft, sources=(revoked,)), exact, approved)
    assert all(row.status != "extracted" for row in stale.items)
