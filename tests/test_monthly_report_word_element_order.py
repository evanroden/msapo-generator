"""Word paragraphs keep their properties first (#304).

A contents bookmark inserted ahead of a heading's paragraph properties is
outside the Office Open XML order for a paragraph. Word can treat that as
unreadable content and offer to repair the file. Synthetic data only.
"""
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from lxml import etree

from app.monthly_report_contents_pagination import mark_target
from app.monthly_report_docx import _build_docx
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _misplaced_properties(raw):
    with ZipFile(BytesIO(raw)) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    return [paragraph for paragraph in root.iter(W + "p")
            if any(child.tag == W + "pPr" and index for index, child in enumerate(paragraph))]


def test_contents_bookmark_follows_paragraph_properties():
    document = Document()
    styled = document.add_paragraph("Styled heading", style="Heading 1")
    plain = document.add_paragraph("Plain heading")
    mark_target(styled, "activity", 0)
    mark_target(plain, "capital", 1)
    for paragraph in (styled, plain):
        children = [child.tag for child in paragraph._p]
        assert children[0] == W + "pPr"
        assert children[1] == W + "bookmarkStart"
        assert children[-1] == W + "bookmarkEnd"
    assert styled.style.name == "Heading 1" and styled.text == "Styled heading"


def test_generated_report_keeps_every_paragraph_property_first(monkeypatch, tmp_path):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    raw = _build_docx(synthetic_draft(synthetic_profiles()[0], ReportPeriod(2026, 11)))
    assert _misplaced_properties(raw) == []
    with ZipFile(BytesIO(raw)) as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    assert any(node.get(W + "name", "").strip() for node in root.iter(W + "bookmarkStart"))
