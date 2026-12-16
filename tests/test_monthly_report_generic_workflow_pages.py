"""Synthetic fallback reports keep the two outage procedures on distinct pages."""
from dataclasses import replace
from io import BytesIO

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


def _diagram(key, color):
    output = BytesIO()
    Image.new('RGB', (500, 200), color).save(output, 'PNG')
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
