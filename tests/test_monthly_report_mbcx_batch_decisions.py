"""#450: MBCx batch inclusion with explicit page decisions.

A mixed PDF (readable pages, a scanned page, a signature page, a priced
page) must not force page-by-page selection of every page: readable pages
include in order on the batch confirmation, decision pages join only after
an explicit visual review, and priced pages stay out by name with an
exclusion receipt. Synthetic-only fixtures.
"""
from dataclasses import asdict, replace
from io import BytesIO

import pymupdf
import pytest

from app import monthly_report_sources as sources
from app.monthly_report_content_policy import page_allowed, page_fingerprint
from app.monthly_report_mbcx_pdf import batch_pdf_plan, prepare_whole_pdf
from app.monthly_report_model import synthetic_profiles

TECHNICAL = ("Synthetic commissioning observation. The pump was inspected, "
             "the damper was tested, and the measured airflow matched the "
             "scheduled value for this operating mode during the visit.")


def mixed_pdf_bytes():
    from PIL import Image, ImageDraw
    raster = Image.new("RGB", (200, 200), "white")
    ImageDraw.Draw(raster).text((12, 16), "Synthetic scanned MBCx notes", fill="black")
    out = BytesIO()
    raster.save(out, format="PNG")
    with pymupdf.open() as pdf:
        pdf.new_page().insert_textbox(pymupdf.Rect(40, 40, 570, 200), TECHNICAL)
        scanned = pdf.new_page()
        scanned.insert_image(scanned.rect, stream=out.getvalue())
        pdf.new_page().insert_textbox(pymupdf.Rect(40, 40, 570, 200),
                                      "Signed by the commissioning agent.")
        pdf.new_page().insert_textbox(pymupdf.Rect(40, 40, 570, 200),
                                      TECHNICAL + " Total price $4,200.")
        pdf.new_page().insert_textbox(pymupdf.Rect(40, 40, 570, 200), TECHNICAL)
        return pdf.tobytes()


@pytest.fixture
def mixed(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-mixed-mbcx.pdf", mixed_pdf_bytes())
    assert content.source.needs_vision == (2,)
    return profile, content


def test_plan_divides_ready_decision_and_blocked_pages(mixed):
    profile, content = mixed
    plan = batch_pdf_plan(content, {}, profile=profile)
    assert plan.ready == (1, 5)
    assert [(item.number, item.kind) for item in plan.decisions] == [
        (2, "review"), (3, "signature")]
    assert [(item.number, item.kind) for item in plan.blocked] == [(4, "pricing")]
    assert not plan.already_included


def test_batch_without_visual_review_still_refuses_decision_pages(mixed):
    profile, content = mixed
    before = asdict(content)
    with pytest.raises(ValueError, match=r"page 2"):
        prepare_whole_pdf(profile, content, {})
    assert asdict(content) == before
    assert content.source.client_page_reviews == ()


def test_reviewed_batch_includes_in_order_with_exact_receipts(mixed):
    profile, content = mixed
    revised, additions = prepare_whole_pdf(
        profile, content, {}, reviewed_decisions=(2, 3))
    block = additions["mbcx_report"]
    assert revised.source.selected_pages == (1, 2, 3, 5)
    assert block.references == tuple(
        sources.source_reference(revised.source, n) for n in (1, 2, 3, 5))
    assert len(block.asset_hashes) == 4
    reviews = dict(revised.source.client_page_reviews)
    assert set(reviews) == {1, 2, 3, 5}
    for number in (1, 2, 3, 5):
        assert reviews[number] == page_fingerprint(revised.source, number)
        assert page_allowed(revised.source, number, profile=profile,
                            destination="mbcx_report")
    # The signature page joins only through its deliberate-include receipt.
    overrides = dict(revised.source.client_page_include_overrides)
    assert overrides == {3: page_fingerprint(revised.source, 3)}
    # The priced page stays out by recorded decision, never silently.
    exclusions = dict(revised.source.client_page_exclusions)
    assert exclusions == {4: page_fingerprint(revised.source, 4)}
    assert not page_allowed(revised.source, 4, profile=profile,
                            destination="mbcx_report")


def test_unknown_reviewed_decision_is_rejected(mixed):
    profile, content = mixed
    with pytest.raises(ValueError, match="reviewed page selection changed"):
        prepare_whole_pdf(profile, content, {}, reviewed_decisions=(2, 4))


def test_all_scanned_pdf_batches_after_one_visual_review(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    content, _ = sources.ingest(profile, "synthetic-scanned.pdf", mixed_pdf_bytes())
    content = replace(content, source=replace(
        content.source, needs_vision=(1, 2, 3, 4, 5),
        page_texts=("", "", "", "", "")))
    plan = batch_pdf_plan(content, {}, profile=profile)
    assert plan.ready == ()
    assert plan.decision_numbers == (1, 2, 3, 4, 5)
    revised, additions = prepare_whole_pdf(
        profile, content, {}, reviewed_decisions=(1, 2, 3, 4, 5))
    assert revised.source.selected_pages == (1, 2, 3, 4, 5)
    assert len(additions["mbcx_report"].asset_hashes) == 5


def test_pricing_only_pdf_names_the_block(mixed):
    profile, content = mixed
    content = replace(content, source=replace(
        content.source,
        page_texts=tuple(TECHNICAL + " Total price $9." for _ in range(5)),
        needs_vision=()))
    with pytest.raises(ValueError, match="No pages can be added"):
        prepare_whole_pdf(profile, content, {})


def test_batch_ui_shows_decision_pages_and_takes_one_attestation(monkeypatch, tmp_path):
    from io import BytesIO

    from streamlit.testing.v1 import AppTest

    from app import monthly_report_upload_ui as ui
    from test_monthly_report_mbcx_pdf import APP

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    stream = BytesIO(mixed_pdf_bytes())
    stream.name = "synthetic-mixed-mbcx.pdf"
    monkeypatch.setattr(ui.st, "file_uploader", lambda *args, **kwargs: [stream])
    app = AppTest.from_string(APP, default_timeout=60).run()
    assert not app.exception
    # Decision pages are shown for one visual check; the priced page is
    # named as staying out before anything is included.
    assert any("Page 4 stays out" in w.value for w in app.warning)
    # The button counts what it will add, also while the shown pages wait for a check.
    button = next(b for b in app.button if b.label == "Include 4 of 5 PDF pages")
    assert button.disabled  # Decision pages must be visually reviewed first.
    attestation = next(c for c in app.checkbox
                       if c.label.startswith("I reviewed the pages shown above"))
    attestation.set_value(True).run()
    assert not app.exception
    button = next(b for b in app.button if b.label == "Include 4 of 5 PDF pages")
    button.click().run()
    assert not app.exception
    block = app.session_state["blocks"]["mbcx_report"]
    assert len(block.asset_hashes) == 4
    source = app.session_state["sources"][0]
    assert set(dict(source.client_page_reviews)) == {1, 2, 3, 5}
    assert set(dict(source.client_page_exclusions)) == {4}
    app.run()
    assert len(app.session_state["blocks"]["mbcx_report"].asset_hashes) == 4
