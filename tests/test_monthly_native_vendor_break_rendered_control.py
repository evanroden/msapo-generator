"""MSAPO 12: exact public native-builder before/after print proof.

Synthetic roster and next-page water section only. No customer source,
renderer behavior change, or approval to prune arbitrary sparse pages.
"""
from dataclasses import replace
from io import BytesIO
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_SECTION_START
from docx.oxml.ns import qn
from lxml import etree
from PIL import Image
import pymupdf

from conftest import requires_libreoffice
from app import pdf_converter
from app.monthly_report_docx import _convert_report_pdf
from app.monthly_report_import import inspect_docx
from app.monthly_report_model import ResolvedBlock, default_sections
from app.monthly_report_native_layout import build_native_docx
from app.monthly_report_sections import table_without_prices
from test_monthly_native_roster_contact_pagination import COLUMNS, ROWS, fixture


def _source(tmp_path):
    path, draft = fixture(tmp_path)
    doc = Document(path)
    first = doc.sections[0]
    first.header.paragraphs[0].text = "Synthetic roster header"
    first.footer.paragraphs[0].text = "Synthetic roster footer"
    old = doc.add_paragraph("Synthetic old vendor page")
    old.paragraph_format.page_break_before = True
    image = BytesIO()
    Image.new("RGB", (40, 40), "navy").save(image, format="PNG")
    old.add_run().add_picture(BytesIO(image.getvalue()))
    next_section = doc.add_section(WD_SECTION_START.NEW_PAGE)
    next_section.header.is_linked_to_previous = False
    next_section.footer.is_linked_to_previous = False
    next_section.header.paragraphs[0].text = "Synthetic water header"
    next_section.footer.paragraphs[0].text = "Synthetic water footer"
    doc.add_heading("WATER TREATMENT REPORTS", 1)
    doc.add_paragraph("Synthetic old water summary")
    doc.save(path)

    inspection = inspect_docx(path)
    item = next(i for i in inspection.items if i.kind == "table")
    supplied, _ = table_without_prices(item)
    supplied = replace(supplied, reference=f"docx:{inspection.sha256}:{item.id}")
    water = next(s for s in default_sections() if s.key == "water")
    return path, replace(
        draft,
        sections=(*draft.sections, water),
        blocks=(replace(draft.blocks[0], extra_tables=(supplied,)),
                ResolvedBlock("water_monthly_update", "This month",
                              text="Synthetic current water treatment check.")),
    )


def _canonical(root):
    return etree.tostring(root, method="c14n")


def _only_one_break_removed(before, after):
    """Compare the actual same-source control, never strip every break."""
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    root = etree.fromstring(before)
    expected = _canonical(etree.fromstring(after))
    candidates = root.xpath("//w:pPr/w:pageBreakBefore", namespaces=ns)
    matches = []
    for n, candidate in enumerate(candidates):
        if candidate.get(qn("w:val"), "true").lower() in {"0", "false", "off"}:
            continue
        trial = etree.fromstring(before)
        node = trial.xpath("//w:pPr/w:pageBreakBefore", namespaces=ns)[n]
        properties = node.getparent()
        properties.remove(node)
        # The emptied line joins the page above and takes no room there.
        etree.SubElement(properties, qn("w:spacing"), {
            qn("w:before"): "0", qn("w:after"): "0", qn("w:line"): "20", qn("w:lineRule"): "exact"})
        if _canonical(trial) == expected:
            matches.append(n)
    assert len(matches) == 1, matches


def _rows(raw):
    return [tuple(cell.text for cell in row.cells)
            for table in Document(BytesIO(raw)).tables for row in table.rows]


def _package_proof(control, fixed):
    with ZipFile(BytesIO(control)) as a, ZipFile(BytesIO(fixed)) as b:
        _only_one_break_removed(a.read("word/document.xml"), b.read("word/document.xml"))
        parts = lambda z: {name for name in z.namelist()
                           if name.startswith(("word/header", "word/footer"))
                           or name == "word/_rels/document.xml.rels"}
        assert parts(a) == parts(b)
        for name in sorted(parts(a)):
            assert a.read(name) == b.read(name), name
    assert _rows(control) == _rows(fixed) == [tuple(COLUMNS), *map(tuple, ROWS)]
    assert len(Document(BytesIO(control)).sections) == len(Document(BytesIO(fixed)).sections) == 2


def _raster(page):
    pix = page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False)
    return pix.width, pix.height, pix.samples


def _evidence_folder(tmp_path):
    root = Path(os.environ.get("INDEPENDENT_OUTPUT", str(tmp_path / "evidence")))
    folder = root / "msapo12-vendor-break-rendered-control"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _record_pdf(folder, label, raw):
    if not raw:
        return []
    (folder / f"{label}.pdf").write_bytes(raw)
    result = []
    with pymupdf.open(stream=raw, filetype="pdf") as pdf:
        for number, page in enumerate(pdf, 1):
            pix = page.get_pixmap(dpi=110, alpha=False)
            pix.save(folder / f"{label}-page-{number}.png")
            result.append({
                "page": number,
                "geometry_pt": [page.rect.width, page.rect.height],
                "raster_sha256": sha256(pix.samples).hexdigest(),
                "text": page.get_text(),
            })
    return result


@requires_libreoffice
def test_same_source_interior_break_rendered_control(tmp_path, monkeypatch):
    import app.monthly_report_native_interior_tail as cleanup
    from app.monthly_report_native_pages import NativePages

    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    monkeypatch.setattr(pdf_converter, "PDF_BACKEND", "libreoffice")
    path, draft = _source(tmp_path)
    original = path.read_bytes()
    folder = _evidence_folder(tmp_path)
    (folder / "source.docx").write_bytes(original)
    fixed = build_native_docx(draft, path)
    with monkeypatch.context() as patch:
        patch.setattr(cleanup, "interior_picture_tails", lambda *args, **kwargs: [])
        # The last look at the finished pages would take the same break out.
        patch.setattr(NativePages, "close_gaps", lambda *args, **kwargs: None)
        control = build_native_docx(draft, path)
    (folder / "control.docx").write_bytes(control)
    (folder / "fixed.docx").write_bytes(fixed)
    assert path.read_bytes() == original

    before, before_error = _convert_report_pdf(draft, control)
    after, after_error = _convert_report_pdf(draft, fixed)
    receipt = {
        "synthetic_only": True,
        "sha": os.environ.get("MSAPO_SHA", ""),
        "renderer": subprocess.check_output(["libreoffice", "--version"],
                                              text=True, timeout=30).strip(),
        "source_sha256": sha256(original).hexdigest(),
        "control_pages": _record_pdf(folder, "control", before),
        "fixed_pages": _record_pdf(folder, "fixed", after),
        "conversion_errors": [before_error, after_error],
    }
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps(receipt, indent=2) + "\n")
    assert before and after, (before_error, after_error)
    _package_proof(control, fixed)
    with pymupdf.open(stream=before, filetype="pdf") as a, pymupdf.open(stream=after, filetype="pdf") as b:
        assert len(a) == len(b) + 1, (len(a), len(b))
        # No page-number fields in this fixture. All retained pixels must
        # match; the deliberate next-page section must still be present.
        before_frames = [_raster(page) for page in a]
        after_frames = [_raster(page) for page in b]
        dropped = [n for n in range(1, len(a) - 1)
                   if before_frames[:n] + before_frames[n+1:] == after_frames]
        assert len(dropped) == 1, dropped
        n = dropped[0]
        receipt["removed_physical_page"] = n + 1
        manifest.write_text(json.dumps(receipt, indent=2) + "\n")
        assert "Synthetic Vendor" in a[n-1].get_text()
        assert "Synthetic current water treatment check." in a[n+1].get_text()
        # The removed interior page carried only the old vendor picture; its
        # header text stays out of report output (content-only sources), so
        # header ownership is proved structurally in _package_proof instead.
        assert not a[n].get_text().strip()
        assert "Synthetic Vendor" not in a[n].get_text()
        assert "Synthetic current water treatment check." not in a[n].get_text()
        print(f"Rendered before={len(a)}, after={len(b)}, removed physical page={n+1}")
    assert path.read_bytes() == original
