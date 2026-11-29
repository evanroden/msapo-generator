"""Issue1167 inventory controls. These do not test renderer pruning."""
from hashlib import sha256
import importlib.util
from pathlib import Path
from zipfile import ZipFile

from docx import Document
from docx.oxml.ns import qn
import pytest

spec = importlib.util.spec_from_file_location(
    'qa_native_sparse_inventory',
    Path(__file__).resolve().parents[1] / 'scripts' / 'qa_native_sparse_inventory.py')
packet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packet)


@pytest.fixture
def source(tmp_path):
    path = tmp_path / 'synthetic.docx'
    packet.build_fixture(path)
    return path


def test_inventory_is_read_only_and_cannot_authorize_removal(source, monkeypatch):
    before = source.read_bytes()
    from docx.document import Document as DocumentType
    from io import BytesIO
    original_save = DocumentType.save
    def reject_save(self, destination):
        if not isinstance(destination, BytesIO):
            raise AssertionError('Inventory must never save a document to disk')
        return original_save(self, destination)
    monkeypatch.setattr(DocumentType, 'save', reject_save)
    result = packet.inventory(source)
    assert source.read_bytes() == before
    assert result['source_sha256'] == sha256(before).hexdigest()
    assert result['package_parts'] == packet.package_hashes(before)
    assert result['renderer'] is None
    assert len(result['regions']) == 10
    assert [row['fixture_region'] for row in result['regions']] == list(packet.REGIONS)
    assert all(row['include_intent'] == 'selected-by-synthetic-fixture' for row in result['regions'])
    assert all(row['removal_authorized'] is False for row in result['regions'])
    assert all(row['rendered_pages'] is None for row in result['regions'])


def test_blank_looking_controls_have_different_protected_meanings(source):
    rows = {row['fixture_region']: row for row in packet.inventory(source)['regions']}
    for name in ('intentional-blank', 'bookmark-only', 'unknown-drawing', 'unknown-markup'):
        assert rows[name]['text_characters_including_drawings'] == 0
    assert rows['bookmark-only']['bookmarks'] == 1
    assert rows['unknown-drawing']['drawings'] == 1
    assert rows['unknown-markup']['custom_xml'] == 1
    assert rows['intentional-blank']['drawings'] == rows['intentional-blank']['bookmarks'] == 0
    assert rows['bookmark-reference']['field_instructions'] == [' REF SyntheticProtected \\h ']
    assert rows['textbox-narrative']['textboxes'] == 1
    assert rows['textbox-narrative']['text_characters_including_drawings'] > 0
    assert rows['divider-art-only']['pictures'] == 1
    assert rows['divider-art-only']['text_characters_including_drawings'] == 0


def test_source_ownership_is_separate_from_physical_sections(source):
    result = packet.inventory(source)
    rows = result['regions']
    assert [row['word_section'] for row in rows] == list(range(1, 11))
    assert rows[0]['source_body_range'][0] == 1
    assert rows[-1]['source_body_range'][1] == len(Document(source).element.body)
    for previous, current in zip(rows, rows[1:]):
        assert current['source_body_range'][0] == previous['source_body_range'][1] + 1
    assert rows[0]['logical_owners'] == ['cover']
    assert rows[1]['logical_owners'] == ['activity']
    assert rows[-1]['logical_owners'] == ['subcontractors']
    assert len({tuple(row['logical_owners']) for row in rows}) < len(rows)
    assert rows[-1]['page_geometry_twips'] == {'w': '15840', 'h': '12240', 'orient': 'landscape'}
    assert rows[-1]['tables'] == 1
    assert rows[-1]['text_characters_including_drawings'] > 0


def test_inventory_does_not_rewrite_source_xml_or_relationships(source):
    before = source.read_bytes()
    with ZipFile(source) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    body_xml = Document(source).element.body.xml
    packet.inventory(source)
    with ZipFile(source) as archive:
        assert {name: archive.read(name) for name in archive.namelist()} == parts
    assert Document(source).element.body.xml == body_xml
    assert source.read_bytes() == before
    assert len(list(Document(source).element.body.iter(qn('w:sectPr')))) == 10


def test_console_packet_keeps_unknown_renderer_and_no_page_guess(tmp_path):
    packet.main(tmp_path)
    import json
    result = json.loads((tmp_path / 'inventory.json').read_text())
    assert result['renderer'] is None
    assert all(row['rendered_pages'] is None for row in result['regions'])
    assert all(row['removal_authorized'] is False for row in result['regions'])
    assert result['package_parts']


def test_pdf_observation_never_assigns_source_ownership_or_removability(tmp_path):
    import pymupdf
    pdf = tmp_path / 'control.pdf'
    with pymupdf.open() as document:
        document.new_page()
        page = document.new_page(width=792, height=612)
        page.insert_text((30, 40), 'TEST ONLY - populated landscape')
        document.save(pdf)
    before = pdf.read_bytes()
    result = packet.observe_pdf(pdf, 'synthetic-test-renderer')
    assert pdf.read_bytes() == before
    assert result['renderer_version'] == 'synthetic-test-renderer'
    assert result['pdf_sha256'] == sha256(before).hexdigest()
    assert len(result['pages']) == 2
    blank, populated = result['pages']
    assert blank['extracted_text_characters'] == 0
    assert populated['extracted_text_characters'] > 0
    assert populated['width_points'] == 792
    assert populated['height_points'] == 612
    assert blank['pixel_sha256'] != populated['pixel_sha256']
    assert all(row['removal_authorized'] is False for row in result['pages'])
    assert all('word_section' not in row and 'logical_owners' not in row for row in result['pages'])


def test_inventory_rejects_unrelated_or_modified_source_without_writing(source, tmp_path):
    other = tmp_path / 'unrelated.docx'
    Document().save(other)
    for path in (other, source):
        if path == source:
            doc = Document(path)
            doc.add_paragraph('New manual content')
            doc.save(path)
        before = path.read_bytes()
        with pytest.raises(ValueError, match='unchanged synthetic fixture'):
            packet.inventory(path)
        assert path.read_bytes() == before


def test_console_packet_refuses_to_overwrite_existing_source(tmp_path):
    packet.main(tmp_path)
    source = tmp_path / 'synthetic-sparse-regions.docx'
    before = source.read_bytes()
    with pytest.raises(FileExistsError, match='Refusing to overwrite'):
        packet.main(tmp_path)
    assert source.read_bytes() == before
