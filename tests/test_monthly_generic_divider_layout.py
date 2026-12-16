"""The generic shell only gives an explicitly chosen divider its own page."""
from dataclasses import replace
from io import BytesIO

from docx import Document
from PIL import Image
import pymupdf as fitz
import pytest

from app import monthly_report_docx as renderer, monthly_report_preview as preview
from tests.conftest import requires_libreoffice
from tests.test_monthly_report_contents_pagination import cached_pages, current_report
from app.monthly_report_contents_pagination import anchor_for


def art():
    output = BytesIO()
    Image.new('RGB', (360, 480), (80, 110, 95)).save(output, 'PNG')
    return output.getvalue()


def test_native_design_estimate_keeps_its_existing_divider_allowance(monkeypatch):
    from app import monthly_report_designs as designs
    monkeypatch.setattr(designs, '_digest', lambda _profile: 'a' * 64)
    assert renderer.outline(current_report())[0][2] == 2


@requires_libreoffice
@pytest.mark.parametrize('divider', [False, True])
def test_generic_contents_targets_content_and_keeps_only_chosen_divider(tmp_path, monkeypatch, divider):
    from app import monthly_report_designs as designs, pdf_converter
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    monkeypatch.setattr(designs, 'source_for', lambda _profile: None)
    draft = current_report()
    if divider:
        draft = replace(draft, sections=(replace(draft.sections[0], divider_asset='synthetic-divider.png'),
                                        *draft.sections[1:]))
    before = draft.fingerprint
    package = renderer.generate_report(draft, acknowledged_fingerprint=before, asset_loader=lambda _: art())
    assert package.pdf and not package.contents_notice
    assert draft.fingerprint == before
    document = Document(BytesIO(package.docx))
    assert len(document.sections) == (5 if divider else 4)
    assert ('Section 1' in [paragraph.text for paragraph in document.paragraphs]) == divider
    section = preview.preview_section(draft, 'activity', asset_loader=lambda _: art())
    with fitz.open(stream=package.pdf, filetype='pdf') as pdf, fitz.open(stream=section.pdf, filetype='pdf') as section_pdf:
        outlines = pdf.get_toc()
        assert [item[1] for item in outlines] == ['1. Monthly Activity Summary', '2. Training Summary']
        assert len(pdf) == (5 if divider else 4)
        for title, content, outline in (
                ('Monthly Activity Summary', 'Current activity detail.', outlines[0]),
                ('Training Summary', 'Current training detail.', outlines[1])):
            page = pdf[outline[2] - 1]
            assert title in page.get_text() and content in page.get_text()
        assert all(page.get_text().strip() or page.get_image_info() for page in pdf)
        if divider:
            divider_page = pdf[outlines[0][2] - 2]
            assert 'Section 1' in divider_page.get_text() and divider_page.get_image_info()
        assert len(section_pdf) == (2 if divider else 1)
        preview_body = section_pdf[-1]
        final_body = pdf[outlines[0][2] - 1]
        for phrase in ('1. Monthly Activity Summary', 'Current activity detail.'):
            assert tuple(preview_body.search_for(phrase)[0]) == pytest.approx(
                tuple(final_body.search_for(phrase)[0]), abs=1)
        fields = cached_pages(package.docx)
        assert fields[f'PAGEREF {anchor_for("activity")} \\h'] == str(outlines[0][2])
        assert fields[f'PAGEREF {anchor_for("training")} \\h'] == str(outlines[1][2])
    assert renderer.outline(draft)[0][2] == (2 if divider else 1)
