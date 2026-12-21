"""Synthetic fallback reports keep the two outage procedures on distinct pages."""
from dataclasses import replace
from io import BytesIO
import re

import numpy as np
import pymupdf
import pytest
from PIL import Image

from app import monthly_report_library as library, pdf_converter
from app.monthly_report_asset_review import approve_all_assets
from app.monthly_report_docx import generate_report
from app.monthly_report_model import BlockSpec, ResolvedBlock, SectionSpec
from app.monthly_report_preview import section_preview_docx
from tests.conftest import requires_libreoffice
from test_monthly_report_contract_workflows import report


def _diagram(key, color, size=(500, 200)):
    output = BytesIO()
    Image.new('RGB', size, color).save(output, 'PNG')
    raw = output.getvalue()
    ref = library.asset_reference(raw, 'png')
    return approve_all_assets(ResolvedBlock(key, 'This month', asset_hashes=(ref,))), (ref, raw)


def _pages_with_colors(raw, colors):
    with pymupdf.open(stream=raw, filetype='pdf') as document:
        result = []
        for page in document:
            pix = page.get_pixmap(alpha=False)
            samples = np.frombuffer(pix.samples, dtype=np.uint8).reshape(-1, 3)
            result.append(tuple(int(np.all(np.abs(samples.astype(np.int16) - color) < 20, axis=1).sum()) > 100
                                for color in colors))
        return result


@requires_libreoffice
@pytest.mark.parametrize('with_chart', [False, True])
def test_preview_and_final_put_each_workflow_on_its_own_page(with_chart, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    daytime, day_asset = _diagram('business_hours_workflow', 'blue')
    after, after_asset = _diagram('after_hours_workflow', 'red')
    blocks, assets = [daytime, after], dict((day_asset, after_asset))
    if with_chart:
        chart, chart_asset = _diagram('org_chart', 'lime')
        blocks.insert(0, chart)
        assets[chart_asset[0]] = chart_asset[1]
    organization = SectionSpec('organization', '1', 'Organizational Chart',
        tuple(BlockSpec(block.key, 'image_page') for block in blocks))
    current = replace(report(blocks=tuple(blocks)), sections=(organization,))
    final = generate_report(current, acknowledged_fingerprint=current.fingerprint,
                            asset_loader=assets.__getitem__)
    assert final.pdf, final.pdf_error
    preview_path = tmp_path / 'section.docx'
    preview_path.write_bytes(section_preview_docx(current, 'organization', asset_loader=assets.__getitem__))
    preview = pdf_converter.convert_to_pdf(preview_path).read_bytes()
    colors = ((0, 0, 255), (255, 0, 0))
    for pdf in (final.pdf, preview):
        pages = _pages_with_colors(pdf, colors)
        day = [index for index, page in enumerate(pages) if page[0]]
        night = [index for index, page in enumerate(pages) if page[1]]
        assert len(day) == len(night) == 1
        assert night[0] == day[0] + 1
        assert not pages[day[0]][1] and not pages[night[0]][0]
        with pymupdf.open(stream=pdf, filetype='pdf') as document:
            for index in (day[0], night[0]):
                page = document[index]
                assert page.rect.width > page.rect.height
                # The synthetic image is wide; it should use most of the
                # printable width and remain horizontally centered.
                images = [rect for image in page.get_images() for rect in page.get_image_rects(image[0])]
                image = max(images, key=lambda rect: rect.width * rect.height)
                assert image.width > page.rect.width * 0.8
                assert abs((image.x0 + image.x1) / 2 - page.rect.width / 2) < 2


@requires_libreoffice
@pytest.mark.parametrize('size', [(500, 200), (200, 500)])
def test_workflows_restore_portrait_for_contacts_and_following_sections(size, tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    chart, chart_asset = _diagram('org_chart', 'lime')
    day, day_asset = _diagram('business_hours_workflow', 'blue', size)
    night, night_asset = _diagram('after_hours_workflow', 'red', size)
    matrix, matrix_asset = _diagram('contact_matrix', 'orange')
    # Text and captions still get centered horizontally, without suppressing
    # the separate portrait contacts page.
    day = approve_all_assets(replace(day, text='Reviewed synthetic daytime procedure.',
                                     asset_captions=('Synthetic daytime diagram',)))
    organization = SectionSpec('organization', '1', 'Organizational Chart', (
        BlockSpec('org_chart', 'image_page'), BlockSpec('business_hours_workflow', 'image_page'),
        BlockSpec('after_hours_workflow', 'image_page'), BlockSpec('contact_matrix', 'image_page')))
    activity = SectionSpec('activity', '2', 'Monthly Activity', (BlockSpec('activity_summary', 'rich_text'),))
    blocks = (chart, day, night, matrix,
              ResolvedBlock('activity_summary', 'This month', text='Synthetic activity continues here.'))
    assets = dict((chart_asset, day_asset, night_asset, matrix_asset))
    draft = replace(report(blocks=blocks), sections=(organization, activity))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=assets.__getitem__)
    assert package.pdf, package.pdf_error
    preview_path = tmp_path / 'organization.docx'
    preview_path.write_bytes(section_preview_docx(draft, 'organization', asset_loader=assets.__getitem__))
    preview = pdf_converter.convert_to_pdf(preview_path).read_bytes()
    colors = ((0, 255, 0), (0, 0, 255), (255, 0, 0), (255, 165, 0))
    for raw in (package.pdf, preview):
        pages = _pages_with_colors(raw, colors)
        positions = [[i for i, found in enumerate(pages) if found[k]] for k in range(4)]
        assert all(len(indices) == 1 for indices in positions)
        chart_page, day_page, night_page, matrix_page = (indices[0] for indices in positions)
        assert [day_page, night_page, matrix_page] == [chart_page + 1, chart_page + 2, chart_page + 3]
        with pymupdf.open(stream=raw, filetype='pdf') as pdf:
            assert pdf[chart_page].rect.height > pdf[chart_page].rect.width
            assert pdf[matrix_page].rect.height > pdf[matrix_page].rect.width
            for index in (day_page, night_page):
                page = pdf[index]
                assert page.rect.width > page.rect.height
                images = [rect for image in page.get_images() for rect in page.get_image_rects(image[0])]
                picture = max(images, key=lambda rect: rect.width * rect.height)
                assert picture.x0 >= 53 and picture.x1 <= page.rect.width - 53
                assert picture.y0 >= 53 and picture.y1 <= page.rect.height - 53
                assert abs((picture.x0 + picture.x1) / 2 - page.rect.width / 2) < 2
                if index == night_page:
                    assert abs((picture.y0 + picture.y1) / 2 - page.rect.height / 2) < 15
            for page in pdf:
                text = re.sub(r'ENFRA\s*\|\s*Operations and Maintenance|Page\s+\d+', '', page.get_text()).strip()
                assert text or page.get_image_info(), 'Unexpected empty page'
            if raw == package.pdf:
                activity_page = next(page for page in pdf if 'Synthetic activity continues here.' in page.get_text())
                assert activity_page.rect.height > activity_page.rect.width
                outline = {entry[1]: entry[2] - 1 for entry in pdf.get_toc()}
                target = outline['2. Monthly Activity']
                assert 'Synthetic activity continues here.' in pdf[target].get_text()
                assert any(link.get('page') == target for link in pdf[1].get_links())
    activity_preview = tmp_path / 'activity.docx'
    activity_preview.write_bytes(section_preview_docx(draft, 'activity', asset_loader=assets.__getitem__))
    with pymupdf.open(str(pdf_converter.convert_to_pdf(activity_preview))) as pdf:
        assert all(page.rect.height > page.rect.width for page in pdf)
        assert 'Synthetic activity continues here.' in ''.join(page.get_text() for page in pdf)
        assert not any(page.get_image_info() for page in pdf)


@requires_libreoffice
def test_editable_contacts_follow_landscape_without_a_blank_page(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    day, day_asset = _diagram('business_hours_workflow', 'blue')
    contact = ResolvedBlock('contact_matrix', 'This month',
                            rows=(('Synthetic North', 'Engineer', 'Synthetic Person', '', ''),))
    from app.monthly_report_model import CONTACT_COLUMNS
    organization = SectionSpec('organization', '1', 'Organizational Chart', (
        BlockSpec('business_hours_workflow', 'image_page'),
        BlockSpec('contact_matrix', 'image_page', columns=CONTACT_COLUMNS)))
    draft = replace(report(blocks=(day, contact)), sections=(organization,))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=dict((day_asset,)).__getitem__)
    assert package.pdf, package.pdf_error
    pages = _pages_with_colors(package.pdf, ((0, 0, 255),))
    day_page, = (i for i, color in enumerate(pages) if color[0])
    with pymupdf.open(stream=package.pdf, filetype='pdf') as pdf:
        assert pdf[day_page].rect.width > pdf[day_page].rect.height
        contacts = pdf[day_page + 1]
        assert contacts.rect.height > contacts.rect.width
        assert 'Facility contacts' in contacts.get_text()
        assert 'Synthetic Person' in contacts.get_text()


@requires_libreoffice
def test_multiple_pages_of_one_workflow_remain_in_landscape_and_in_order(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    first, first_asset = _diagram('business_hours_workflow', 'blue')
    _, second_asset = _diagram('business_hours_workflow', 'red')
    block = approve_all_assets(replace(first, asset_hashes=(first_asset[0], second_asset[0])))
    section = SectionSpec('organization', '1', 'Organizational Chart',
                          (BlockSpec('business_hours_workflow', 'image_page'),))
    draft = replace(report(blocks=(block,)), sections=(section,))
    assets = dict((first_asset, second_asset))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=assets.__getitem__)
    assert package.pdf, package.pdf_error
    preview_path = tmp_path / 'workflow.docx'
    preview_path.write_bytes(section_preview_docx(draft, 'organization', asset_loader=assets.__getitem__))
    preview = pdf_converter.convert_to_pdf(preview_path).read_bytes()
    for raw in (package.pdf, preview):
        pages = _pages_with_colors(raw, ((0, 0, 255), (255, 0, 0)))
        first_page, = (i for i, values in enumerate(pages) if values[0])
        second_page, = (i for i, values in enumerate(pages) if values[1])
        assert second_page == first_page + 1
        with pymupdf.open(stream=raw, filetype='pdf') as pdf:
            assert all(pdf[i].rect.width > pdf[i].rect.height for i in (first_page, second_page))


@requires_libreoffice
def test_empty_contact_table_does_not_add_a_page_after_a_workflow(tmp_path, monkeypatch):
    from app.monthly_report_model import ReportTable

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    day, day_asset = _diagram('business_hours_workflow', 'blue')
    empty = ResolvedBlock('contact_matrix', 'This month',
                          extra_tables=(ReportTable(('Role', 'Name'), ()),))
    section = SectionSpec('organization', '1', 'Organizational Chart', (
        BlockSpec('business_hours_workflow', 'image_page'), BlockSpec('contact_matrix', 'image_page')))
    draft = replace(report(blocks=(day, empty)), sections=(section,))
    assets = dict((day_asset,))
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint, asset_loader=assets.__getitem__)
    assert package.pdf, package.pdf_error
    preview_path = tmp_path / 'workflow-empty-contacts.docx'
    preview_path.write_bytes(section_preview_docx(draft, 'organization', asset_loader=assets.__getitem__))
    preview = pdf_converter.convert_to_pdf(preview_path).read_bytes()
    for raw in (package.pdf, preview):
        pages = _pages_with_colors(raw, ((0, 0, 255),))
        page, = (i for i, values in enumerate(pages) if values[0])
        assert page == len(pages) - 1
