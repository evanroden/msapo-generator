"""Wrong-site page evidence keeps its gate through Include, Add and generation.

A page whose own text names a site outside the report's selected sites must
stay blocked even after the whole file's source facility is corrected to an
in-scope site. The file-level correction establishes scope for pages without
conflicting evidence; it never launders a page's explicit site label.
"""
from dataclasses import replace
from datetime import date
from io import BytesIO

import pymupdf as fitz
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app import monthly_report_sources as sources
from app import monthly_report_upload_ui as upload_ui
from app.monthly_report_auto_page_routing import route_pages
from app.monthly_report_checks import preflight
from app.monthly_report_content_policy import page_allowed, page_fingerprint
from app.monthly_report_docx import assemble_docx
from app.monthly_report_guided import generation_block_reason
from app.monthly_report_model import (
    BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec,
    synthetic_profiles,
)
from app.monthly_report_source_details import correct_source_details
from app.monthly_report_sources import ingest, prepare_pages, source_reference
from test_monthly_report_mbcx_pdf import APP

PERIOD = ReportPeriod(2026, 9)
NORTH_PAGE = ("MBCx Reports\nSite: Demo North\nService date: 2026-09-20\n"
              "AHU performance verified. Damper stroke test passed and filter "
              "pressure drop stayed within limits during the visit.")
SOUTH_PAGE = ("MBCx Reports\nSite: Demo South\nService date: 2026-09-20\n"
              "AHU performance verified. Damper stroke test passed and filter "
              "pressure drop stayed within limits during the visit.")
UNLABELED_PAGE = ("MBCx Reports\nService date: 2026-09-20\n"
                  "AHU performance verified. Damper stroke test passed and filter "
                  "pressure drop stayed within limits during the visit.")


def pdf_bytes(*texts):
    with fitz.open() as pdf:
        for text in texts:
            page = pdf.new_page()
            page.insert_textbox(fitz.Rect(40, 40, 550, 760), text, fontsize=11)
        return pdf.tobytes()


@pytest.fixture
def mixed(monkeypatch, tmp_path):
    """North-only report; file corrected to Demo North; all pages reviewed."""
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    raw = pdf_bytes(NORTH_PAGE, SOUTH_PAGE, UNLABELED_PAGE)
    content, _ = ingest(profile, "mixed-sites.pdf", raw)
    source = correct_source_details(content.source, profile, date(2026, 9, 20), "north")
    source = replace(source, selected_pages=(1, 2, 3), client_page_reviews=tuple(
        (n, page_fingerprint(source, n)) for n in (1, 2, 3)))
    return profile, replace(content, source=source), raw


def site_blockers(draft):
    return tuple(c for c in preflight(draft) if c.code == "source_facility" and c.blocking)


def test_page_allowed_refuses_conflicting_site_label_despite_file_correction(mixed):
    profile, content, _ = mixed
    source = content.source
    assert source.facility == "north" and source.scope_review
    assert page_allowed(source, 1, profile=profile, destination="mbcx_report")
    assert not page_allowed(source, 2, profile=profile, destination="mbcx_report")
    assert page_allowed(source, 3, profile=profile, destination="mbcx_report")
    # The same page is legitimate in a report that selects Demo South.
    assert page_allowed(source, 2, profile=synthetic_profiles()[1], destination="mbcx_report")
    # Batch routing keeps its existing block after the file correction.
    routes = {route.page: route for route in route_pages((content,), profile, period=PERIOD)}
    assert routes[2].action == "blocked" and "site" in routes[2].reason
    assert routes[1].action == "ready" and routes[3].action == "ready"


def test_prepare_pages_refuses_wrong_site_page_after_file_correction(mixed):
    profile, content, _ = mixed
    source = content.source
    with pytest.raises(ValueError, match="Check page 2"):
        prepare_pages(profile, (content,), ((source.id, "mbcx_report", 2),))
    from app.monthly_report_section_uploads import prepare_section_pages
    with pytest.raises(ValueError, match="Check page 2"):
        prepare_section_pages(profile, (content,), "mbcx_report", {},
                              only_pages=frozenset({(source.id, 2)}))
    # Matching-site and unlabeled pages still prepare normally.
    blocks = prepare_pages(profile, (content,),
                           ((source.id, "mbcx_report", 1), (source.id, "mbcx_report", 3)))
    assert len(blocks) == 1 and len(blocks[0].asset_hashes) == 2
    assert blocks[0].references == (source_reference(source, 1), source_reference(source, 3))


def included_block(profile, content, page):
    """A block holding one genuinely prepared page image, as Add produces."""
    from app.monthly_report_asset_instances import new_asset_instance, with_asset_instances
    from app.monthly_report_asset_review import approve_all_assets, refresh_asset_source_context
    source = content.source
    image = sources.page_image(profile, content, page)
    ref = library.asset_reference(image.data, image.extension)
    library._atomic_write(library._profile_path(profile.contract, profile.key) / "assets" / ref,
                          image.data)
    caption = f"{source.filename} · page/item {page}"
    block = with_asset_instances(
        ResolvedBlock("mbcx_report", "This month", asset_hashes=(ref,),
                      asset_captions=(caption,), references=(source_reference(source, page),)),
        (new_asset_instance(ref, (source_reference(source, page),), source_caption=caption),))
    return approve_all_assets(refresh_asset_source_context(block, (source,)))


def draft_with(profile, source, block):
    section = SectionSpec("mbcx", "7", "MBCx reports", (BlockSpec("mbcx_report", "pdf_pages"),))
    return ReportDraft(profile, PERIOD, "Synthetic Editor", (section,), (block,),
                       synthetic=True, sources=(source,))


def test_generation_blocks_included_wrong_site_page_despite_scope_receipt(mixed):
    profile, content, _ = mixed
    source = content.source
    draft = draft_with(profile, source, included_block(profile, content, 2))
    blockers = site_blockers(draft)
    assert len(blockers) == 1 and "Page 2" in blockers[0].message
    assert generation_block_reason(conflict=None, checks=preflight(draft), warnings_ok=True)
    with pytest.raises(ValueError, match="selected sites"):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                      asset_loader=lambda name: library.read_asset(profile.contract, profile.key, name))
    # Excluding the wrong-site page clears the gate; the matching page prints.
    kept = replace(source, selected_pages=(1,), client_page_reviews=(
        (1, page_fingerprint(source, 1)),),
        client_page_exclusions=((2, page_fingerprint(source, 2)),))
    clean = draft_with(profile, kept, included_block(profile, replace(content, source=kept), 1))
    assert not site_blockers(clean)
    word = assemble_docx(clean, acknowledged_fingerprint=clean.fingerprint,
                         asset_loader=lambda name: library.read_asset(profile.contract, profile.key, name))
    from docx import Document
    assert len(Document(BytesIO(word)).inline_shapes) == 1


def test_wrong_site_page_retained_in_omitted_section_does_not_block(mixed):
    profile, content, _ = mixed
    source = content.source
    retained = replace(included_block(profile, content, 2), source="Omit")
    draft = draft_with(profile, source, retained)
    assert not site_blockers(draft)


def test_revise_included_page_review_refuses_wrong_site_page(mixed):
    profile, content, _ = mixed
    source = content.source
    block = included_block(profile, content, 2)
    from app.monthly_report_page_controls import revise_included_page
    with pytest.raises(ValueError, match="cannot be included"):
        revise_included_page(block, source, 2, "review",
                             all_sources=(source,), profile=profile)
    north_block = included_block(profile, content, 1)
    _, reviewed = revise_included_page(north_block, source, 1, "review",
                                       all_sources=(source,), profile=profile)
    assert dict(reviewed.client_page_reviews)[1] == page_fingerprint(reviewed, 1)


def launch(monkeypatch, tmp_path, raw):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    stream = BytesIO(raw)
    stream.name = "mixed-sites.pdf"
    monkeypatch.setattr(upload_ui.st, "file_uploader", lambda *args, **kwargs: [stream])
    app = AppTest.from_string(APP, default_timeout=20).run()
    assert not app.exception
    next(widget for widget in app.toggle
         if widget.label == "Review individual pages").set_value(True).run()
    assert not app.exception
    return app


def button(app, label):
    return next(widget for widget in app.button if widget.label == label)


def test_wrong_site_page_include_is_disabled_in_page_review(monkeypatch, tmp_path):
    app = launch(monkeypatch, tmp_path, pdf_bytes(NORTH_PAGE, SOUTH_PAGE))
    assert not button(app, "Include page").disabled
    button(app, "Include page").click().run()
    assert not app.exception
    assert next(widget for widget in app.selectbox
                if widget.label == "Page to review").value == 2
    assert button(app, "Include page").disabled
    assert any("site" in widget.value.casefold() for widget in app.warning)
    button(app, "Exclude page").click().run()
    assert not app.exception
    block = app.session_state["blocks"]["mbcx_report"]
    source = app.session_state["sources"][0]
    assert len(block.asset_hashes) == 1
    assert block.references == (source_reference(source, 1),)
    assert source.selected_pages == (1,)
    assert not source.client_page_reviews or dict(source.client_page_reviews).keys() == {1}
