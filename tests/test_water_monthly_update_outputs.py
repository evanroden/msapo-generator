"""Actual synthetic Water exports; schema order alone is not output proof."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pymupdf
import pytest

from app.monthly_report_docx import assemble_docx, generate_report
from app.monthly_report_model import ReportDraft, ReportPeriod, ResolvedBlock, default_sections, synthetic_profiles
from tests.conftest import requires_libreoffice

UPDATE = 'Synthetic September water update.'
CAPTION = 'Synthetic vendor water page.'


def water_case(update, pages, legacy=False):
    water = next(s for s in default_sections() if s.key == 'water')
    document = pymupdf.open()
    page = document.new_page(width=400, height=500)
    page.insert_text((30, 60), 'SYNTHETIC WATER VENDOR PAGE')
    raw = page.get_pixmap().tobytes('png')
    document.close()
    blocks = (
        ResolvedBlock('water_monthly_update', 'This month', text=UPDATE if update else ''),
        ResolvedBlock('water_reports', 'This month', asset_hashes=('synthetic-water.png',) if pages else (),
                      asset_captions=(CAPTION,) if pages else ()),
    )
    # Explicitly approve this known synthetic page through the existing per-asset contract.
    if pages:
        from app.monthly_report_asset_review import asset_fingerprint
        blocks = (blocks[0], replace(blocks[1], client_asset_reviews=(asset_fingerprint(blocks[1], 0),)))
    draft = ReportDraft(synthetic_profiles()[0], ReportPeriod(2026, 9), 'Synthetic Editor', (water,), blocks)
    if legacy:
        from app.monthly_report_guided import complete_guided_sections
        older = replace(draft, sections=(replace(water, blocks=water.blocks[1:]),))
        completed = complete_guided_sections(older)
        draft = replace(completed, sections=tuple(s for s in completed.sections if s.key == "water"))
    return draft, lambda _: raw


@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('update,pages', [(True,False),(False,True),(True,True),(False,False)])
def test_water_word_update_exactly_once_before_vendor_pages(update, pages, legacy):
    draft, loader = water_case(update, pages, legacy)
    raw = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
    word = Document(BytesIO(raw))
    text = '\n'.join(p.text for p in word.paragraphs)
    assert text.count(UPDATE) == int(update)
    assert text.count(CAPTION) == int(pages)
    assert len(word.inline_shapes) == int(pages)
    if update and pages:
        assert text.index(UPDATE) < text.index(CAPTION)


@requires_libreoffice
@pytest.mark.parametrize('legacy', [False, True])
@pytest.mark.parametrize('update,pages', [(True,False),(False,True),(True,True),(False,False)])
def test_water_actual_pdf_output_and_empty_update_has_no_extra_page(update, pages, legacy, tmp_path):
    draft, loader = water_case(update, pages, legacy)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
    assert package.pdf, package.pdf_error
    (tmp_path / 'water.docx').write_bytes(package.docx)
    (tmp_path / 'water.pdf').write_bytes(package.pdf)
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        text = '\n'.join(p.get_text() for p in pdf)
        assert text.count(UPDATE) == int(update)
        assert text.count(CAPTION) == int(pages)
        if update and pages:
            assert text.index(UPDATE) < text.index(CAPTION)
        count = len(pdf)
    # Compare against the same existing Water section without the optional slot.
    if not update:
        baseline = replace(draft, sections=(replace(draft.sections[0], blocks=draft.sections[0].blocks[1:]),), blocks=draft.blocks[1:])
        previous = generate_report(baseline, acknowledged_fingerprint=baseline.fingerprint, asset_loader=loader)
        assert previous.pdf, previous.pdf_error
        with pymupdf.open(stream=previous.pdf, filetype='pdf') as pdf:
            assert len(pdf) == count


@requires_libreoffice
def test_water_draft_scopes_mixed_evidence_and_applied_wording_exports():
    from app.monthly_report_model import ReportSource
    from app.monthly_report_source_scope import correct_scope, included_scope_valid
    from app.monthly_report_water_update import apply_water_draft, propose_water_update

    initial, loader = water_case(False, False)
    allowed_site = initial.profile.facilities[0].key
    good = "Selected loop remained stable."
    bad = "Other hospital had a fault."
    wrong_month = "Earlier month fault."
    def source(token, site, finding, **kwargs):
        return ReportSource(token * 64, f"water-{token}.pdf", token * 64, ".pdf",
                            "Water treatment", facility=site, service_month=initial.period.key,
                            findings=finding, page_texts=(finding,), selected_pages=(1,), **kwargs)

    selected = correct_scope(source("f", allowed_site, good), initial.profile, (allowed_site,))
    foreign = source("b", "unselected-site", bad)
    conflict = source("c", allowed_site, wrong_month, service_date="2026-08-18")
    with_sources = replace(initial, sources=(foreign, selected, conflict))
    proposal = propose_water_update(with_sources)
    assert proposal is not None and good in proposal.text
    assert bad not in proposal.text and wrong_month not in proposal.text
    assert included_scope_valid(with_sources, selected)
    filled = apply_water_draft(with_sources, proposal.text, proposal.references)
    # Unreviewed drafting alone never reaches output: the pre-use draft
    # (with_sources) exports without the proposed wording.
    withdrawn = replace(with_sources, sources=(foreign, conflict))

    for draft, want in ((filled, True), (withdrawn, False), (with_sources, False)):
        bundle = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=loader)
        assert bundle.pdf, bundle.pdf_error
        word = "\n".join(p.text for p in Document(BytesIO(bundle.docx)).paragraphs)
        with pymupdf.open(stream=bundle.pdf, filetype="pdf") as pdf:
            exported_pdf = "\n".join(p.get_text() for p in pdf)
        for text in (word, exported_pdf):
            assert (good in text) is want
            assert bad not in text and wrong_month not in text


@requires_libreoffice
def test_legacy_water_never_prints_new_findings_before_explicit_review():
    from app.monthly_report_water_update import (
        apply_water_draft, auto_water_update, propose_water_update,
    )
    from tests.test_monthly_report_water_update import _draft, _legacy_fill, _water_source

    base, loader = water_case(False, False)
    first = _water_source()
    finding = "Synthetic second visit confirmed stable flow."
    second = _water_source(id="b" * 64, vendor="Synthetic Water Co Two",
                           findings=finding, page_texts=(finding,))
    original = _legacy_fill(replace(_draft(sources=(first,)), sections=base.sections))
    captioned = replace(first, captions=((1, "Synthetic vendor-page caption"),))
    changed = replace(original, sources=(captioned, second))
    still_legacy = auto_water_update(changed)
    assert still_legacy.blocks == original.blocks
    proposal = propose_water_update(still_legacy)
    assert proposal is not None and finding in proposal.text
    approved = apply_water_draft(still_legacy, proposal.text, proposal.references)

    original_only = "Glycol within range."
    withdrawn = auto_water_update(replace(original, sources=(second,)))
    for draft, expected_original, expected_new in (
        (still_legacy, 1, 0), (approved, 1, 1), (withdrawn, 0, 0),
    ):
        package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                                  asset_loader=loader)
        assert package.pdf, package.pdf_error
        word = "\n".join(p.text for p in Document(BytesIO(package.docx)).paragraphs)
        with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
            printed = "\n".join(p.get_text() for p in pdf)
        assert word.count(original_only) == printed.count(original_only) == expected_original
        assert word.count(finding) == printed.count(finding) == expected_new
    assert finding not in original.blocks[0].text
