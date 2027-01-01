"""Signed synthetic lab PDFs suggest review without issuing an upload receipt."""
from dataclasses import replace

import pymupdf as fitz
import pytest

from app import monthly_report_content_policy as policy, monthly_report_sources as sources
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_section_uploads import automatic_water_upload, prepare_section_pages

PERIOD = ReportPeriod(2026, 11)
PROFILE = synthetic_profiles()[0]
SITE = PROFILE.facilities[0].title


def _pdf(*rows, title="Water Treatment", signed=True, site=SITE, service_date="2026-11-12"):
    with fitz.open() as pdf:
        page = pdf.new_page()
        lines = (title, f"Facility: {site}", f"Service date: {service_date}", *rows)
        if signed:
            lines += ("Signed by: Synthetic Reviewer",)
        for i, text in enumerate(lines):
            page.insert_text((45, 60 + 17 * i), text, fontsize=11)
        return pdf.tobytes()


def _ingest(raw):
    return sources.ingest(PROFILE, "synthetic.pdf", raw)[0]


@pytest.fixture(autouse=True)
def _local_root(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))


@pytest.mark.parametrize("reading", ("pH: 7.4", "Conductivity: 1200 uS/cm", "Colony count: 0 CFU",
    "Chlorides: 175 mg/L", "Free chlorine: 0.8 mg/L", "ORP: 310 mV",
    "Dip slide: < 1,000 CFU/mL", "Legionella result: Not detected"))
def test_clean_signed_lab_result_is_suggested_and_prepared_only_after_existing_review(reading):
    raw = _pdf(reading)
    content = _ingest(raw)
    source = content.source
    assert source.classification == "Water treatment"
    assert source.selected_pages == (1,)
    assert _ingest(raw).source.selected_pages == (1,)  # Disposable warm cache agrees.
    assert not source.client_page_reviews
    assert not policy.page_allowed(source, 1, profile=PROFILE, destination="water_reports")
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert not plan.pages and not plan.content.source.client_page_reviews
    assert "visual review" in plan.exceptions[0]
    fingerprint = policy.page_fingerprint(source, 1)
    reviewed = replace(source, client_page_reviews=((1, fingerprint),))
    if policy.page_requires_deliberate_include(source, 1):
        assert not policy.page_allowed(reviewed, 1, profile=PROFILE, destination="water_reports")
        reviewed = replace(reviewed, client_page_include_overrides=((1, fingerprint),))
    prepared = prepare_section_pages(PROFILE, (replace(content, source=reviewed),),
                                     "water_reports", {}, only_pages={(source.id, 1)}, period=PERIOD)
    assert len(prepared["water_reports"].asset_hashes) == 1
    assert sources.source_bytes(PROFILE, source) == raw


@pytest.mark.parametrize("rows", (
    ("Equipment: TEST motor", "PH: 1 800 555 0100"),
    ("Equipment: TEST pump", "pH: 7.4 at 22 C"),
    ("Equipment: TEST motor", "PH: 1", "800 555 0100"),
    ("Equipment: TEST motor", "PH:", "1", "800 555 0100"),
))
def test_invalid_or_ambiguous_signed_rows_do_not_get_suggested_or_auto_approved(rows):
    raw = _pdf(*rows)
    content = _ingest(raw)
    assert content.source.classification == "Water treatment"
    assert not content.source.selected_pages
    assert not _ingest(raw).source.selected_pages
    # Fail closed even when restoring an old suggestion or forcing selection.
    stale = replace(content, source=replace(content.source, selected_pages=(1,)))
    plan = automatic_water_upload(PROFILE, PERIOD, stale, {})
    assert not plan.pages and not plan.content.source.client_page_reviews
    assert "visual review" in plan.exceptions[0]
    assert sources.source_bytes(PROFILE, content.source) == raw


@pytest.mark.parametrize("reading", ("Conductivity: 1200 uS/cm", "HPC: 2 CFU/mL"))
def test_new_suggestions_never_relax_the_deliberate_gate_in_vendor_slot(reading):
    for title, expected_selection in (("Service Report", ()), ("Water Treatment", (1,))):
        content = _ingest(_pdf(reading, title=title))
        source = content.source
        assert source.classification == ("Water treatment" if expected_selection else "Vendor service")
        assert source.selected_pages == expected_selection
        assert policy.page_requires_deliberate_include(source, 1)
        ordinary = replace(source, selected_pages=(1,), client_page_reviews=((1, policy.page_fingerprint(source, 1)),))
        assert not policy.page_allowed(ordinary, 1, profile=PROFILE, destination="vendor_reports")
        with pytest.raises(ValueError, match="Check page 1 .* before including it"):
            prepare_section_pages(PROFILE, (replace(content, source=ordinary),),
                                  "vendor_reports", {}, only_pages={(source.id, 1)}, period=PERIOD)


@pytest.mark.parametrize("rows,kind", (
    (("pH: 7.4", "Bank account: 000000000"), "pricing"),
    (("pH: 7.4", "Warranty disclaimer. Governing law applies."), "legal"),
    (("Chlorides: 175 mg/L", "Bank account: 000000000"), "pricing"),
    (("ORP: 310 mV", "Warranty disclaimer. Governing law applies."), "legal"),
))
def test_valid_signed_measurement_cannot_weaken_financial_or_legal_gate(rows, kind):
    content = _ingest(_pdf(*rows))
    assert policy.source_page_status(content.source, 1)[0] == kind
    assert not content.source.selected_pages
    assert not automatic_water_upload(PROFILE, PERIOD, content, {}).pages


def test_ordinary_clean_unsigned_water_page_keeps_the_existing_auto_path():
    content = _ingest(_pdf("Equipment: TEST pump", "Inspected the pump and replaced the filter.", signed=False))
    assert content.source.selected_pages == (1,)
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert plan.pages == (1,)
    assert plan.content.source.client_page_reviews == ((1, policy.page_fingerprint(content.source, 1)),)


@pytest.mark.parametrize("reading", ("Chlorides: 175 mg/L", "ORP: 310 mV",
    "Chloride: 1 200 mg/L", "ORP: 310 mV planned", "Legionella: Pending"))
def test_signed_results_with_technical_context_never_enter_automatically(reading):
    # A technical sentence used to bypass the signature-only classification.
    content = _ingest(_pdf(reading, "Inspection result recorded."))
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert not plan.pages and not plan.content.source.client_page_reviews
    assert any("visual review" in item for item in plan.exceptions)


def test_unsigned_ordinary_water_result_remains_eligible_for_automatic_upload():
    content = _ingest(_pdf("Chloride: 175 mg/L", "Inspection result recorded.", signed=False))
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert plan.pages == (1,)


def test_wrong_site_signed_result_stays_blocked_even_after_review_and_override():
    content = _ingest(_pdf("Chloride: 175 mg/L", "Inspection result recorded.",
                           site="Demonstration South Facility"))
    source = content.source
    fingerprint = policy.page_fingerprint(source, 1)
    reviewed = replace(source, client_page_reviews=((1, fingerprint),),
                       client_page_include_overrides=((1, fingerprint),))
    assert not policy.page_allowed(reviewed, 1, profile=PROFILE, destination="water_reports")
    assert not automatic_water_upload(PROFILE, PERIOD, replace(content, source=reviewed), {}).pages
    with pytest.raises(ValueError, match="wrong-site"):
        prepare_section_pages(PROFILE, (replace(content, source=reviewed),), "water_reports", {},
                              only_pages={(source.id, 1)}, period=PERIOD)


def test_unreadable_signed_result_never_gets_automatic_review():
    content = _ingest(_pdf("Chloride: 175 mg/L"))
    # Simulate a page that cannot be independently read after extraction.
    source = replace(content.source, needs_vision=(1,), client_page_reviews=())
    plan = automatic_water_upload(PROFILE, PERIOD, replace(content, source=source), {})
    assert not plan.pages and not plan.content.source.client_page_reviews


@pytest.mark.usefixtures("print_source_page_labels")  # Finds the page by its automatic label.
def test_reviewed_signed_result_survives_reopen_and_actual_word_pdf(tmp_path):
    from io import BytesIO
    from shutil import which
    import subprocess
    from zipfile import ZipFile

    from docx import Document
    from app import monthly_report_library as library, monthly_report_qa_fixture as fixture
    from app.monthly_report_docx import generate_report
    from app.monthly_report_testing import isolated

    if which("libreoffice") is None or which("tesseract") is None:
        pytest.skip("real PDF renderer or OCR unavailable")
    with isolated("1" * 32):
        draft = fixture.prepare("prefill")
        profile = fixture.profile()
        raw = _pdf("Chloride: 175 mg/L", "Inspection result recorded.",
                   site=profile.facilities[0].title, service_date="2026-09-12")
        content, _ = sources.ingest(profile, "signed-result.pdf", raw)
        source = content.source
        assert not automatic_water_upload(profile, draft.period, content, {}).pages
        fingerprint = policy.page_fingerprint(source, 1)
        reviewed = replace(source, client_page_reviews=((1, fingerprint),),
                           client_page_include_overrides=((1, fingerprint),))
        result = prepare_section_pages(profile, (replace(content, source=reviewed),),
                                       "water_reports", {}, only_pages={(source.id, 1)},
                                       period=draft.period)["water_reports"]
        draft = replace(draft, blocks=tuple(b for b in draft.blocks if b.key != "water_reports") + (result,),
                        sources=draft.sources + (reviewed,))
        reopened = library.draft_from_dict(library.shared_draft_dict(draft))
        package = generate_report(reopened, acknowledged_fingerprint=reopened.fingerprint,
            asset_loader=lambda ref: library.read_asset(profile.contract, profile.key, ref))
        assert package.docx and package.pdf, package.pdf_error
        word = "\n".join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
        original_render = library.read_asset(profile.contract, profile.key, result.asset_hashes[0])
        with ZipFile(BytesIO(package.docx)) as docx:
            assert original_render in [docx.read(name) for name in docx.namelist()
                                       if name.startswith("word/media/")]
        with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
            pdf_text = "\n".join(page.get_text() for page in pdf)
            rendered_images = [page.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png")
                               for page in pdf if page.get_images()]
        caption = "signed-result.pdf · page/item 1"
        assert word.count(caption) == pdf_text.count(caption) == 1
        ocr = "\n".join(subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6"],
                                      input=image, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      check=True).stdout.decode() for image in rendered_images)
        assert "Chloride" in ocr and "175 mg/L" in ocr


@pytest.mark.parametrize("rows", (
    # A certificate grid: the result sits in a column under its heading.
    ("Certificate of Legionella Analysis", "Sample Location", "Total", "Legionella", "CFU/mL",
     "SYNTHETIC TOWER BASIN", "ND", "Condition of sample: Acceptable", "Test method: synthetic culture method",
     "Comments: results are expressed in colony forming units per millilitre for this sample."),
    # A dip-slide service grid with unit rows under each label.
    ("Parameter", "Conductivity", "uS/cm", "Chlorides", "PPM", "Bacteria Plate Count", "1000",
     "Summary and recommendations: very slight bacteria counts on both synthetic towers.",
     "It is recommended that current treatment practices be maintained."),
))
def test_tabular_lab_results_are_offered_for_review_never_included(rows):
    """#1780: a Legionella certificate and a dip-slide grid were never offered."""
    raw = _pdf(*rows)
    content = _ingest(raw)
    source = content.source
    assert source.classification == "Water treatment"
    assert source.selected_pages == (1,)
    assert not policy.page_allowed(source, 1, profile=PROFILE, destination="water_reports")
    plan = automatic_water_upload(PROFILE, PERIOD, content, {})
    assert not plan.pages and "visual review" in plan.exceptions[0]
