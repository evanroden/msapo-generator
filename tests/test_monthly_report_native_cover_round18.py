"""Round 18 native cover package controls and combined branded PDF geometry.

The package checks intentionally make no claim about physical baselines in a
wrapped textbox; the measured baseline regression lives in
test_monthly_report_cover_title_fit.py.
"""
from dataclasses import replace
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from docx.shared import Inches
from lxml import etree
from PIL import Image, ImageDraw
import pytest

from app.monthly_report_cover_metrics import NS, W
from app.monthly_report_import import ImportMapping, inspect_docx, map_items
from app.monthly_report_model import BlockSpec, SectionSpec
from app.monthly_report_native_layout import _cover, build_native_docx
from test_monthly_report_cover_metrics import source_root
from test_cover_unchanged_photo_geometry import source_photo
from test_cover_photo_occurrence_and_extent import geometry
from tests.conftest import requires_libreoffice


@pytest.mark.parametrize("line_rule", ["auto", "exact"])
@pytest.mark.parametrize("title", [
    "Synthetic Facility With An Unchanged Long Name",
    "Synthetic Extended Facility Name\nSecond title line\tAnnex",
])
def test_shared_cover_package_retains_following_text_and_explicit_controls(line_rule, title):
    root = parse_xml(etree.tostring(source_root()))
    anchor = root.find(".//wp:anchor", NS)
    box = anchor.find(".//w:txbxContent", NS)
    first, following = list(box)
    first.find(".//w:spacing", NS).set(W + "lineRule", line_rule)
    if "\n" not in title:
        first.find(".//w:t", NS).text = title
    before = etree.tostring(root)
    following_before = etree.tostring(following)
    spacing_before = etree.tostring(first.find("w:pPr", NS))
    extent_before = etree.tostring(anchor.find("wp:extent", NS))
    offset_before = etree.tostring(anchor.find(".//wp:posOffset", NS))
    draft = SimpleNamespace(profile=SimpleNamespace(title=title))
    _cover(root, draft)
    assert etree.tostring(following) == following_before
    assert etree.tostring(first.find("w:pPr", NS)) == spacing_before
    assert etree.tostring(anchor.find("wp:extent", NS)) == extent_before
    assert etree.tostring(anchor.find(".//wp:posOffset", NS)) == offset_before
    if "\n" not in title:
        assert etree.tostring(root) == before, "Unchanged long source title must not be resized"
    else:
        controls = {W + "br": "\n", W + "tab": "\t"}
        payload = "".join((n.text or "") if n.tag == W + "t" else controls.get(n.tag, "")
                          for n in first.iter())
        assert payload == title
        assert len(list(first.iter(W + "br"))) == 1
        assert len(list(first.iter(W + "tab"))) == 1


def _art(size, color, transparent=False):
    image = Image.new("RGBA" if transparent else "RGB", size,
                      (0, 0, 0, 0) if transparent else "#dedede")
    draw = ImageDraw.Draw(image)
    x, y = size[0] // 2, size[1] // 2
    draw.ellipse((x - 30, y - 30, x + 30, y + 30), fill=color)
    if transparent:
        draw.rectangle((10, 10, 20, 20), fill="white")
    stream = BytesIO()
    image.save(stream, "PNG")
    return stream.getvalue()


@requires_libreoffice
def test_combined_cover_photo_logo_and_body_art_keep_native_and_pdf_geometry(tmp_path, monkeypatch):
    import pymupdf
    from app import pdf_converter
    from app.monthly_report_render_compat import rendering_docx

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "store"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    path, draft, _, photo = source_photo(tmp_path, {})
    logo = _art((200, 100), "#217a39", transparent=True)
    body_art = _art((120, 120), "#6b268a")
    source = Document(path)
    source.add_picture(BytesIO(logo), width=Inches(3), height=Inches(1))
    source.add_heading("MONTHLY ACTIVITY SUMMARY", 1)
    source.add_picture(BytesIO(body_art), width=Inches(2), height=Inches(2))
    source.save(path)
    original = path.read_bytes()
    inspected = inspect_docx(path)
    images = [item for item in inspected.items if item.kind == "image"]
    assert len(images) == 3
    mapped = map_items(path, inspected, (
        ImportMapping(images[0].id, "cover_photo"),
        ImportMapping(images[1].id, "client_logo"),
        ImportMapping(images[2].id, "improvements"),
    ))
    sections = (SectionSpec("activity", "2", "Monthly Activity Summary",
                            (BlockSpec("improvements", "image_grid"),)),)
    draft = replace(draft, sections=sections, blocks=mapped.blocks)
    raw = build_native_docx(draft, path, asset_loader=dict(mapped.assets).__getitem__)
    output = Document(BytesIO(raw))
    before = list(Document(path).element.iter(qn("pic:pic")))
    after = list(output.element.iter(qn("pic:pic")))
    assert len(after) == 3
    crop, _, frame = geometry(after[0])
    assert (int(frame["cx"]), int(frame["cy"])) == (Inches(4), Inches(2))
    assert float(crop["t"]) / 100000 == pytest.approx(1 / 6, abs=.00001)
    assert float(crop["b"]) / 100000 == pytest.approx(1 / 6, abs=.00001)
    logo_crop, _, logo_frame = geometry(after[1])
    assert logo_crop is None
    assert (int(logo_frame["cx"]), int(logo_frame["cy"])) == (Inches(2), Inches(1))
    assert geometry(after[2]) == geometry(before[2])
    with ZipFile(BytesIO(raw)) as package:
        media = [package.read(name) for name in package.namelist() if name.startswith("word/media/")]
        assert all(art in media for art in (photo, logo, body_art)), "Exact source bytes, including logo alpha and white detail"
    assert path.read_bytes() == original
    render = tmp_path / "combined-cover.docx"
    render.write_bytes(rendering_docx(raw))
    pdf_path = pdf_converter.convert_to_pdf(render)
    colors = [(23, 63, 73), (33, 122, 57), (107, 38, 138)]
    hits = {color: [] for color in colors}
    with pymupdf.open(pdf_path) as pdf:
        for page in pdf:
            pix = page.get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            pixels = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            for color in colors:
                points = [(i % pix.width, i // pix.width)
                          for i, pixel in enumerate(pixels.getdata())
                          if all(abs(a - b) < 5 for a, b in zip(pixel, color))]
                if points:
                    width = max(x for x, _ in points) - min(x for x, _ in points) + 1
                    height = max(y for _, y in points) - min(y for _, y in points) + 1
                    hits[color].append((page.number, width, height))
    for color, bounds in hits.items():
        assert len(bounds) == 1, (color, bounds)
        _, width, height = bounds[0]
        assert min(width, height) > 15
        assert abs(width - height) <= 3, (color, bounds)
    assert hits[colors[0]][0][0] == hits[colors[1]][0][0] == 0
