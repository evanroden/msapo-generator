"""F11: native logo transparency and intentional white detail in real PDF.

All art is invented. The green fiducial identifies the logo independently
of its position or filename; the background is real native paragraph shading.
"""
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image, ImageDraw
import pytest

from app.monthly_report_import import ImportMapping, inspect_docx, map_items
from app.monthly_report_native_layout import build_native_docx
from test_cover_unchanged_photo_geometry import source_photo
from test_cover_photo_occurrence_and_extent import geometry
from tests.conftest import requires_libreoffice


@requires_libreoffice
@pytest.mark.parametrize("background", ["174A80", "215C37", "161616", "FFFFFF"])
def test_native_logo_white_detail_and_clear_pixels_over_background(
        tmp_path, monkeypatch, background):
    import pymupdf
    from app import pdf_converter
    from app.monthly_report_render_compat import rendering_docx

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    path, draft, _, photo = source_photo(tmp_path, {})
    mark = Image.new("RGBA", (200, 100), (0, 0, 0, 0))
    draw = ImageDraw.Draw(mark)
    draw.ellipse((70, 20, 130, 80), fill="#D91D83")
    draw.rectangle((10, 10, 30, 30), fill="white")
    data = BytesIO()
    mark.save(data, "PNG")
    logo = data.getvalue()

    doc = Document(path)
    shape = doc.add_picture(BytesIO(logo), width=Inches(3), height=Inches(1))
    paragraph = shape._inline.getparent().getparent().getparent()
    shading = OxmlElement("w:shd")
    shading.set(qn("w:val"), "clear")
    shading.set(qn("w:color"), "auto")
    shading.set(qn("w:fill"), background)
    paragraph.get_or_add_pPr().append(shading)
    doc.save(path)
    original = path.read_bytes()

    inspected = inspect_docx(path)
    images = [item for item in inspected.items if item.kind == "image"]
    assert len(images) == 2
    mapped = map_items(path, inspected, (
        ImportMapping(images[0].id, "cover_photo"),
        ImportMapping(images[1].id, "client_logo"),
    ))
    raw = build_native_docx(replace(draft, blocks=mapped.blocks), path,
                            asset_loader=dict(mapped.assets).__getitem__)
    native = Document(BytesIO(raw))
    pictures = list(native.element.iter(qn("pic:pic")))
    assert len(pictures) == 2
    crop, _, frame = geometry(pictures[1])
    assert crop is None
    assert (int(frame["cx"]), int(frame["cy"])) == (Inches(2), Inches(1))
    assert any(node.get(qn("w:fill")) == background
               for node in native.element.iter(qn("w:shd")))
    with ZipFile(BytesIO(raw)) as package:
        media = [package.read(name) for name in package.namelist()
                 if name.startswith("word/media/")]
        assert photo in media and logo in media
    assert path.read_bytes() == original

    render = tmp_path / "alpha-cover.docx"
    render.write_bytes(rendering_docx(raw))
    pdf_path = pdf_converter.convert_to_pdf(render)
    with pymupdf.open(pdf_path) as pdf:
        pix = pdf[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
        pixels = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    fiducial = (217, 29, 131)
    def near(a, b):
        return all(abs(x - y) <= 8 for x, y in zip(a, b))

    points = [(i % pix.width, i // pix.width)
              for i, pixel in enumerate(pixels.getdata()) if near(pixel, fiducial)]
    assert points, "Rendered logo must be present, not merely in the package"
    left, right = min(x for x, _ in points), max(x for x, _ in points)
    top, bottom = min(y for _, y in points), max(y for _, y in points)
    assert abs((right - left) - (bottom - top)) <= 3
    # Two inches at 144 dpi, 60 pixels out of a 200-pixel source.
    assert right - left == pytest.approx(86, abs=4)
    cx, cy = (left + right) / 2, (top + bottom) / 2
    scale = 288 / 200

    def sample(source_x, source_y):
        x = round(cx + (source_x - 100) * scale)
        y = round(cy + (source_y - 50) * scale)
        patch = pixels.crop((x - 3, y - 3, x + 4, y + 4))
        return list(patch.getdata())

    expected_background = tuple(bytes.fromhex(background))
    assert all(near(pixel, expected_background) for pixel in sample(170, 20)), (
        "Transparent pixels must expose the native background, not an opaque matte"
    )
    assert all(near(pixel, (255, 255, 255)) for pixel in sample(20, 20)), (
        "Intentional opaque white logo detail must not be removed"
    )
