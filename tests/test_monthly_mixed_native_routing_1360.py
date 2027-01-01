"""Synthetic ordinary-source intake coverage for #1358/#1360.

This is not a first-screen browser or native export acceptance test. It
exercises the real streamed intake with supported originals and recorded OCR.
"""
from dataclasses import replace
from hashlib import sha256
from io import BytesIO

import pymupdf
import pytest
from docx import Document
from PIL import Image, ImageDraw

from app import monthly_report_library as library, monthly_report_sources as sources
from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_model import ReportPeriod, synthetic_profiles
from app.monthly_report_pre_model_routing import classify_page, title_source_type
from app.monthly_report_streamed_upload import ingest_uploaded_selection


@pytest.mark.parametrize("title", [
    "Preventive Maintenance Job Summary",
    "PM Job Summary",
    "VFD Inspection Data",
    "Variable-Frequency-Drive Inspection Report",
])
def test_native_service_titles_are_not_quote_or_reference(title):
    assert title_source_type(title + "\nWork order: DEMO-01\nQuote amount: $98765.43")[0] == "Vendor service"


@pytest.mark.parametrize("title", [
    "VFD Inspection Proposal",
    "A vendor will send a PM Job Summary",
    "Quotation for VFD inspection",
])
def test_title_does_not_turn_proposals_or_prose_into_service(title):
    assert title_source_type(title)[0] != "Vendor service"


@pytest.mark.parametrize("text,expected", [
    ("Service date: November 12, 2026", "2026-11-12"),
    ("Inspection date: 13 Nov 2026", "2026-11-13"),
    ("Report date: 2026-11-30\nService date: 10/12/2026", "2026-10-12"),
    ("Service date: November 2026", ""),
    ("Service date: 2026-10-12\nService date: 2026-11-12", ""),
    ("Service date: February 30, 2026\nReport date: 2026-11-30", ""),
    ("Service date: 2026-10-12 to 2026-11-12", ""),
    ("Filename: November_12_2026.pdf", ""),
])
def test_native_labeled_dates_do_not_invent_or_relabel_work(text, expected):
    assert sources._labeled_service_date(text) == expected


def pdf_bytes(*pages):
    with pymupdf.open() as doc:
        for page_text in pages:
            page = doc.new_page()
            page.insert_text((50, 50), page_text, fontsize=11)
        return doc.tobytes()


def photo(color, caption):
    buf = BytesIO()
    image = Image.new("RGB", (320, 220), color)
    ImageDraw.Draw(image).text((15, 15), caption, fill="white")
    image.save(buf, "PNG")
    return buf.getvalue()


def upload(name, raw):
    file = BytesIO(raw)
    file.name = name
    file.size = len(raw)
    return file


def test_real_mixed_streamed_batch_preserves_originals_and_safe_routes(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[1]
    period = ReportPeriod(2026, 11)
    north, south = [f.title for f in profile.facilities]
    library.save_profile(profile, expected_revision=0, actor="Synthetic Editor", confirmed=True)

    reference = Document()
    reference.add_heading("Synthetic Monthly Reference", 0)
    reference.add_paragraph("October 2026 historical context only.")
    ref_buf = BytesIO()
    reference.save(ref_buf)
    scan_bytes = photo("navy", "Uncertain scan of synthetic readings")
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_image(pymupdf.Rect(50, 50, 500, 650), stream=scan_bytes)
        scan_pdf = doc.tobytes()

    # Use the actual PDF decoder and page geometry. Only the unavailable OCR
    # result is recorded here; it is explicitly NOT a visual approval.
    original_read = sources.pdf_reader.read_page
    def recorded_read(page, number, **kwargs):
        if page.get_images() and not kwargs.get("native_text"):
            text = "Pressure reading uncertain"
            return sources.pdf_reader.PageRead(
                text, needs_vision=True, notice="Synthetic OCR requires review.",
                ocr_spans=((number, 0, len(text), 80.0, (50., 50., 200., 80.)),),
                attempted_ocr=True,
            )
        return original_read(page, number, **kwargs)
    monkeypatch.setattr(sources.pdf_reader, "read_page", recorded_read)

    pm = pdf_bytes(
        f"Preventive Maintenance Job Summary\nSite: {north}\nService date: November 12, 2026\nCompleted: Inspected pump DEMO-01.\nWork order: DEMO-01",
        "Quote amount: $98,765.43",
    )
    originals = {
        "reference.docx": ref_buf.getvalue(),
        "water.pdf": pdf_bytes(
            f"Water Treatment Report\nSite: {north}\nDate: November 11, 2026\nConductivity measured at 250 uS/cm.",
            "For internal distribution only",
        ),
        "pm.pdf": pm,
        "vfd.pdf": pdf_bytes(
            f"VFD Inspection Data\nSite: {south}\nInspection date: 13 Nov 2026\nCompleted: Inspected drive DEMO-02."
        ),
        "November_vendor.pdf": pdf_bytes(
            f"Service Report\nSite: {north}\nService date: 10/12/2026\nCompleted: Repaired valve DEMO-03."
        ),
        "foreign.pdf": pdf_bytes(
            "Service Report\nSite: Unrelated Synthetic Facility\nService date: 2026-11-13\nCompleted: Inspected boiler DEMO-04."
        ),
        "uncertain_scan.pdf": scan_pdf,
        "plant.png": photo("teal", "Synthetic plant photograph"),
        "progress.png": photo("purple", "Synthetic work progress photograph"),
    }
    selected = [(name, data) for name, data in originals.items()]
    selected.insert(3, ("broken.pdf", b"not a PDF"))
    selected.append(("pm-renamed.pdf", pm))
    checkpoint_sizes = []
    contents, messages, receipts = ingest_uploaded_selection(
        profile, [upload(name, data) for name, data in selected],
        on_checkpoint=lambda items: checkpoint_sizes.append(len(items)),
    )
    assert len(receipts) == len(selected) == 11
    assert {name: state for name, state, _ in receipts} == {
        **{name: "accepted" for name in originals},
        "broken.pdf": "rejected", "pm-renamed.pdf": "duplicate",
    }
    assert len(contents) == len(originals) == 9
    assert checkpoint_sizes == list(range(1, 10))
    by_name = {c.source.filename: c for c in contents}
    assert set(by_name) == set(originals)
    for name, raw in originals.items():
        assert sources.source_bytes(profile, by_name[name].source) == raw
        assert by_name[name].source.sha256 == sha256(raw).hexdigest()
    assert by_name["reference.docx"].source.classification == "Reference only"
    water = by_name["water.pdf"]
    assert water.source.classification == "Water treatment"
    assert water.source.facility == north and water.source.service_date == "2026-11-11"
    for name, site, service_date in (
        ("pm.pdf", north, "2026-11-12"),
        ("vfd.pdf", south, "2026-11-13"),
    ):
        content = by_name[name]
        assert content.source.classification == "Vendor service"
        assert content.source.facility == site
        assert content.source.service_date == service_date
        assert classify_page(content, 1).destinations == ("activity_summary",)
        assert "Inspected" in content.source.actions
    assert by_name["November_vendor.pdf"].source.service_date == "2026-10-12"
    assert by_name["uncertain_scan.pdf"].source.needs_vision == (1,)
    assert by_name["plant.png"].source.id != by_name["progress.png"].source.id
    assert all(by_name[n].source.needs_vision == (1,) for n in ("plant.png", "progress.png"))

    routes = {(d.filename, d.page): d for d in route_pages(contents, profile, period=period)}
    assert routes["water.pdf", 1].destination == "water_reports"
    assert routes["water.pdf", 2].action == "excluded"
    assert routes["pm.pdf", 1].destination == "improvements"
    assert routes["pm.pdf", 2].action in {"blocked", "excluded"}
    assert routes["vfd.pdf", 1].destination == "improvements"
    assert routes["November_vendor.pdf", 1].action == "blocked"
    assert routes["foreign.pdf", 1].action == "blocked"
    assert routes["uncertain_scan.pdf", 1].action != "ready"
    assert all(routes[n, 1].action != "ready" for n in ("plant.png", "progress.png"))

    # Even an attempted whole-file correction cannot make a foreign page's
    # actual site label eligible. No image or page approval is invented.
    foreign = by_name["foreign.pdf"]
    foreign = replace(foreign, source=replace(foreign.source, facility=north))
    assert route_pages((foreign,), profile, period=period)[0].action == "blocked"


def test_disposable_pdf_cache_refresh_does_not_redecode_original(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = pdf_bytes(
        f"VFD Inspection Data\nSite: {profile.facilities[0].title}\nInspection date: 13 Nov 2026\nCompleted: Inspected drive."
    )
    content, _ = sources.ingest(profile, "vfd.pdf", raw)
    cache = sources._path(profile, content.source.sha256, ".json")
    record = library._read(cache)
    record.pop("native_header_policy")
    record["source"]["classification"] = "Reference only"
    record["source"]["service_date"] = ""
    library._atomic_write(cache, library._store_json_bytes(record))
    monkeypatch.setattr(sources.fitz, "open", lambda *a, **k: pytest.fail("warm PDF decoded again"))
    restored, _ = sources.ingest(profile, "vfd.pdf", raw)
    assert restored.source.classification == "Vendor service"
    assert restored.source.service_date == "2026-11-13"
    assert sources.source_bytes(profile, restored.source) == raw


_JOB_FORM = "Job Summary\nFrom\nSynthetic Service Company\nJob No.\nS-119\nType\nPlanned Maintenance"
_USED_LABOR = "Parts, labor and items used\nQTY\nLabor\nService technician\n4"
_TERMS = "Warranty and force majeure apply. See quotation for the original scope."
_REMIT = "\nRemit payment by ACH\nABA Routing: 021000021\nAccount Number: 4400123456"


@pytest.mark.parametrize("pages,classification", [
    ((_JOB_FORM, _USED_LABOR, _TERMS), "Vendor service"),
    # A remittance block on the labor page is not a quote (#1780).
    ((_JOB_FORM, _USED_LABOR + _REMIT, _TERMS), "Vendor service"),
    ((_JOB_FORM, _USED_LABOR + _REMIT + "\nQuote Amount: $1,234.00", _TERMS), "Proposal / quote"),
    ((_JOB_FORM, _USED_LABOR + "\nTotal: $1,234.00 | ABA Routing: 021000021\nAccount Number: 4400123456", _TERMS),
     "Proposal / quote"),
    ((_JOB_FORM, "Planned labor to be estimated", _TERMS), "Proposal / quote"),
    ((_JOB_FORM + "\nQuotation for scheduled inspection", _USED_LABOR, _TERMS), "Proposal / quote"),
    ((_JOB_FORM + "\nQuote No: Q-123", _USED_LABOR, _TERMS), "Proposal / quote"),
    ((_JOB_FORM, _USED_LABOR + "\nQuote Amount: $1,234.00", _TERMS), "Proposal / quote"),
    ((_JOB_FORM.replace("S-119", ""), _USED_LABOR, _TERMS), "Proposal / quote"),
])
def test_bare_job_summary_requires_native_used_labor_and_no_commercial_fields(
        monkeypatch, tmp_path, pages, classification):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    content, _ = sources.ingest(synthetic_profiles()[0], "job-summary.pdf", pdf_bytes(*pages))
    assert content.source.classification == classification


def test_warm_job_summary_refresh_preserves_saved_source_and_original(monkeypatch, tmp_path):
    from app.monthly_report_source_recovery import restore_sources

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = pdf_bytes(_JOB_FORM, _USED_LABOR, _TERMS)
    fresh, _ = sources.ingest(profile, "job-summary.pdf", raw)
    assert fresh.source.classification == "Vendor service"
    cache = sources._path(profile, fresh.source.sha256, ".json")
    record = library._read(cache)
    record.pop("job_summary_policy")
    record["source"]["classification"] = "Proposal / quote"
    library._atomic_write(cache, library._store_json_bytes(record))
    old = cache.read_bytes()
    saved = replace(fresh.source, classification="Reference only", selected_pages=(1,),
                    captions=((1, "Manually reviewed"),))
    monkeypatch.setattr(sources.fitz, "open", lambda *a, **k: pytest.fail("warm PDF decoded again"))
    warm, _ = sources.ingest(profile, "job-summary.pdf", raw)
    assert warm.source.classification == "Vendor service"
    recovered, missing = restore_sources(profile, (saved,))
    assert not missing and recovered[0].source == saved
    assert cache.read_bytes() == old
    assert sources.source_bytes(profile, warm.source) == raw
