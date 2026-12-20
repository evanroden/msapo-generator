"""Measured cover-title fit (#1161): size from glyph widths, not character count.

The legacy shrink scaled a changed cover title by ``22 / len(title)``. That
over-shrinks narrow-glyph titles (moving following baselines up), under-shrinks
wide-glyph titles (wrapping them and pushing following baselines down), and
ignores the actual available width. These tests pin the measured repair:
the largest size whose measured wrapped line count does not exceed the source
title's, with line-height compensation so physical baselines stay put.
"""
from dataclasses import replace
from io import BytesIO

import pytest
from docx import Document
from docx.shared import Inches, Pt

from app.monthly_report_import import inspect_docx
from app.monthly_report_model import (
    BlockSpec, Facility, ReportDraft, ReportPeriod, ReportProfile, ResolvedBlock, SectionSpec,
)
from app.monthly_report_native_layout import build_native_docx
from tests.conftest import requires_libreoffice

SOURCE_TITLE = 'Riverside General'
NARROW_LONG = 'Illinois Lilies Illinois Lilies'          # 32 narrow chars
LONG_TITLE = 'Synthetic Hospital With A Long Facility Name'  # 44 chars
WIDE_SHORT = 'WWWW MMMM WWWW MMMM'                      # 19 wide chars
# Exercise the deployed face's baseline metrics without letting LibreOffice
# choose a different Arial Narrow substitute on hosts with extra fonts.
BASELINE_FONT = 'TeX Gyre Heros Cn'


def cover_source(tmp_path, new_title, *, size=27, font='Arial Narrow', bold=True,
                 margin=None, style_size=False, source_title=SOURCE_TITLE):
    document = Document()
    if margin is not None:
        section = document.sections[0]
        section.left_margin = Inches(margin)
        section.right_margin = Inches(margin)
    paragraph = document.add_paragraph(source_title)
    run = paragraph.runs[0]
    if style_size:
        style = document.styles['Normal']
        style.font.size = Pt(size)
        style.font.name = font
        style.font.bold = bold
    else:
        run.font.size = Pt(size)
        run.font.name = font
        run.bold = bold
    document.add_paragraph('September 2026')
    document.add_paragraph('Prepared by: Source Editor')
    document.add_heading('MONTHLY ACTIVITY SUMMARY', 1)
    document.add_paragraph('Completed technical inspection.')
    path = tmp_path / 'cover.docx'
    document.save(path)
    inspection = inspect_docx(path)
    item = next(item for item in inspection.items
                if item.kind == 'text' and item.text == 'Completed technical inspection.')
    block = ResolvedBlock('activity_summary', 'This month', text=item.text,
                          references=(f'docx:{inspection.sha256}:{item.id}',))
    draft = ReportDraft(ReportProfile('Synthetic contract', 'site', new_title,
                                      (Facility('site', new_title),)),
                        ReportPeriod(2026, 9), 'Source Editor',
                        (SectionSpec('activity', '2', 'Monthly Activity Summary',
                                     (BlockSpec('activity_summary', 'rich_text'),)),), (block,))
    return path, draft


def built_title_size(tmp_path, new_title, **kwargs):
    path, draft = cover_source(tmp_path, new_title, **kwargs)
    actual = Document(BytesIO(build_native_docx(draft, path)))
    assert actual.paragraphs[0].text == new_title
    size = actual.paragraphs[0].runs[0].font.size
    return None if size is None else size.pt


def test_narrow_long_title_keeps_full_size(tmp_path):
    # 32 characters, but measured width at 27pt is well inside the text width:
    # the character-count shrink dropped this to 19pt.
    assert built_title_size(tmp_path, NARROW_LONG) == 27


def test_long_title_shrinks_only_as_much_as_measured(tmp_path):
    # Measured width at 27pt is ~479pt against a 468pt text width, so a
    # half-point step or two suffices; character count dropped this to 13.5pt.
    size = built_title_size(tmp_path, LONG_TITLE)
    assert 24 <= size < 27


def test_wide_short_title_shrinks_to_fit_narrow_measure(tmp_path):
    # 19 characters: character count never shrinks it, but at 27pt it is
    # ~333pt wide against a 252pt text width and would wrap.
    size = built_title_size(tmp_path, WIDE_SHORT, margin=2.5)
    assert size is not None and size < 27


def test_unchanged_wide_title_is_not_resized(tmp_path):
    assert built_title_size(tmp_path, WIDE_SHORT, margin=2.5,
                            source_title=WIDE_SHORT) == 27


def test_two_line_source_title_keeps_two_line_budget(tmp_path):
    # Source title wraps to two lines in the narrow measure; a new title that
    # also fits two lines at full size must not shrink.
    two_line_source = 'Synthetic Hospital With A Long Facility Name'
    size = built_title_size(tmp_path, 'Synthetic Hospital With A Long Facility',
                            margin=2.5, source_title=two_line_source)
    assert size == 27


def test_style_sized_title_is_fitted(tmp_path):
    # Size inherited from the paragraph style (no direct run size): the legacy
    # shrink only touched runs carrying w:sz and left this title to wrap.
    size = built_title_size(tmp_path, WIDE_SHORT, margin=2.5, style_size=True)
    assert size is not None and size < 27


def test_unmeasurable_font_falls_back_to_character_count(tmp_path):
    # No metric-compatible font is available for this family, so the legacy
    # character-count result is retained: 27 * 22 / 44 = 13.5pt.
    size = built_title_size(tmp_path, LONG_TITLE, font='Nonexistent Font XYZ')
    assert size == 13.5


def rendered_lines(tmp_path, monkeypatch, raw, name):
    import pymupdf
    from app import pdf_converter
    from app.monthly_report_render_compat import rendering_docx

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'store'))
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    path = tmp_path / (name + '.docx')
    path.write_bytes(rendering_docx(raw))
    pdf_path = pdf_converter.convert_to_pdf(path)
    lines = []
    with pymupdf.open(pdf_path) as pdf:
        for block in pdf[0].get_text('dict')['blocks']:
            for line in block.get('lines', []):
                text = ''.join(span['text'] for span in line['spans']).strip()
                if text:
                    lines.append((line['spans'][0]['origin'][1], text))
    return lines


def baseline_of(lines, text):
    matches = [y for y, value in lines if value == text]
    assert len(matches) == 1, f'{text!r} rendered {len(matches)} times: {lines}'
    return matches[0]


@requires_libreoffice
@pytest.mark.parametrize('new_title,margin', [
    (NARROW_LONG, None),
    (LONG_TITLE, None),
    (WIDE_SHORT, 2.5),
])
def test_rendered_title_and_following_baselines_match_source(tmp_path, monkeypatch,
                                                             new_title, margin):
    path, draft = cover_source(tmp_path, new_title, margin=margin, font=BASELINE_FONT)
    source_lines = rendered_lines(tmp_path, monkeypatch, path.read_bytes(), 'source')
    output_lines = rendered_lines(tmp_path, monkeypatch,
                                  build_native_docx(draft, path), 'output')
    # The changed title occupies exactly one rendered line...
    assert baseline_of(output_lines, new_title)
    # ...its first baseline stays where the source title's was...
    assert abs(baseline_of(output_lines, new_title)
               - baseline_of(source_lines, SOURCE_TITLE)) <= 0.5
    # ...and the following cover text does not move.
    assert abs(baseline_of(output_lines, 'September 2026')
               - baseline_of(source_lines, 'September 2026')) <= 0.5
    assert abs(baseline_of(output_lines, 'Prepared by: Source Editor')
               - baseline_of(source_lines, 'Prepared by: Source Editor')) <= 0.5


@requires_libreoffice
def test_rendered_two_line_source_budget_is_preserved(tmp_path, monkeypatch):
    # The source title wraps to two lines in the narrow measure. A changed
    # title that also fits two lines at full size keeps its size, both lines,
    # and the following baselines.
    two_line_source = 'Synthetic Hospital With A Long Facility Name'
    new_title = 'Synthetic Hospital With A Long Facility'
    path, draft = cover_source(tmp_path, new_title, margin=2.5,
                               source_title=two_line_source)
    source_lines = rendered_lines(tmp_path, monkeypatch, path.read_bytes(), 'source')
    output_lines = rendered_lines(tmp_path, monkeypatch,
                                  build_native_docx(draft, path), 'output')
    assert sum(1 for _, text in source_lines if 'Synthetic' in text or 'Facility' in text) == 2
    assert sum(1 for _, text in output_lines if 'Synthetic' in text or 'Facility' in text) == 2
    assert abs(baseline_of(output_lines, 'September 2026')
               - baseline_of(source_lines, 'September 2026')) <= 0.5


def textbox_cover_source(tmp_path, new_title, *, font='Arial Narrow'):
    from docx.oxml import parse_xml

    document = Document()
    paragraph = document.add_paragraph()
    drawing = parse_xml(
        '<w:r xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape" '
        'xmlns:wp14="http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing">'
        '<w:drawing><wp:anchor wp14:anchorId="B1234567" simplePos="0" relativeHeight="1" '
        'behindDoc="0" locked="0" layoutInCell="1" allowOverlap="1">'
        '<wp:simplePos x="0" y="0"/>'
        '<wp:positionH relativeFrom="page"><wp:posOffset>914400</wp:posOffset></wp:positionH>'
        '<wp:positionV relativeFrom="page"><wp:posOffset>914400</wp:posOffset></wp:positionV>'
        '<wp:extent cx="3657600" cy="1600200"/>'
        '<wp:wrapNone/>'
        '<a:graphic><a:graphicData uri="http://schemas.microsoft.com/office/word/2010/wordprocessingShape">'
        '<wps:wsp><wps:cNvSpPr/><wps:spPr><a:xfrm><a:off x="914400" y="914400"/>'
        '<a:ext cx="3657600" cy="1600200"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></wps:spPr>'
        '<wps:txbx><w:txbxContent>'
        f'<w:p><w:r><w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}"/>'
        '<w:b/><w:sz w:val="54"/></w:rPr><w:t>Riverside General</w:t></w:r></w:p>'
        f'<w:p><w:r><w:rPr><w:rFonts w:ascii="{font}" w:hAnsi="{font}"/>'
        '<w:sz w:val="24"/></w:rPr><w:t>September 2026</w:t></w:r></w:p>'
        '</w:txbxContent></wps:txbx>'
        '<wps:bodyPr lIns="0" tIns="0" rIns="0" bIns="0" anchor="t"><a:noAutofit/></wps:bodyPr>'
        '</wps:wsp></a:graphicData></a:graphic></wp:anchor></w:drawing></w:r>')
    paragraph._p.append(drawing)
    document.add_heading('MONTHLY ACTIVITY SUMMARY', 1)
    document.add_paragraph('Completed technical inspection.')
    path = tmp_path / 'textbox-cover.docx'
    document.save(path)
    inspection = inspect_docx(path)
    item = next(item for item in inspection.items
                if item.kind == 'text' and item.text == 'Completed technical inspection.')
    block = ResolvedBlock('activity_summary', 'This month', text=item.text,
                          references=(f'docx:{inspection.sha256}:{item.id}',))
    draft = ReportDraft(ReportProfile('Synthetic contract', 'site', new_title,
                                      (Facility('site', new_title),)),
                        ReportPeriod(2026, 9), 'Source Editor',
                        (SectionSpec('activity', '2', 'Monthly Activity Summary',
                                     (BlockSpec('activity_summary', 'rich_text'),)),), (block,))
    return path, draft


@requires_libreoffice
def test_rendered_textbox_title_fit_preserves_baselines(tmp_path, monkeypatch):
    # The wide 19-character title is ~333pt at 27pt against the 288pt box:
    # character count leaves it to wrap inside the anchored cover box.
    path, draft = textbox_cover_source(tmp_path, WIDE_SHORT, font=BASELINE_FONT)
    source_lines = rendered_lines(tmp_path, monkeypatch, path.read_bytes(), 'source')
    output_lines = rendered_lines(tmp_path, monkeypatch,
                                  build_native_docx(draft, path), 'output')
    assert baseline_of(output_lines, WIDE_SHORT)
    assert abs(baseline_of(output_lines, WIDE_SHORT)
               - baseline_of(source_lines, SOURCE_TITLE)) <= 0.5
    assert abs(baseline_of(output_lines, 'September 2026')
               - baseline_of(source_lines, 'September 2026')) <= 0.5


def test_text_measure_resolution_and_widths():
    from app.monthly_report_text_measure import resolve_font_file, text_width_pt

    assert resolve_font_file('Arial Narrow', True, False) is not None
    assert resolve_font_file('Nonexistent Font XYZ', False, False) is None
    wide = text_width_pt('WWWW', 'Arial Narrow', 27, True, False)
    narrow = text_width_pt('iiii', 'Arial Narrow', 27, True, False)
    assert wide > narrow > 0
    assert text_width_pt('WWWW', 'Nonexistent Font XYZ', 27, True, False) is None


@requires_libreoffice
def test_rendered_wide_title_wraps_under_character_count(tmp_path, monkeypatch):
    # Negative control: forcing the legacy size (no shrink for 19 characters)
    # wraps the wide title in the narrow measure, proving the fixture really
    # exercises the failure the measured fit repairs.
    path, draft = cover_source(tmp_path, WIDE_SHORT, margin=2.5)
    raw = build_native_docx(draft, path)
    document = Document(BytesIO(raw))
    document.paragraphs[0].runs[0].font.size = Pt(27)
    legacy = BytesIO()
    document.save(legacy)
    lines = rendered_lines(tmp_path, monkeypatch, legacy.getvalue(), 'legacy')
    wrapped = [text for _, text in lines if 'WWWW' in text]
    assert len(wrapped) == 2 and WIDE_SHORT not in wrapped
