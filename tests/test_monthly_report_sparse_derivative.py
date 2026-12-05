"""Issue 1167: paired all-part/all-page comparison of the sparse derivative.

The read-only inventory (test_monthly_report_sparse_inventory.py) proves
what the source holds. This test proves the derivative keeps it: the
native package writer's output is compared against the synthetic sparse
source part by part — every source part is accounted for as retained
identical, retained with an enumerated safety transform, or removed with
an enumerated reason — and page by page through the office renderer, with
geometry/content changes distinguished from page-number-only changes.
Protected sparse controls (bookmark + REF, textbox narrative, unknown
drawing, divider artwork, intentional blank, landscape geometry, the
populated table) must survive; S5 MBCx is genuine content and nothing
here authorizes cutting or suppressing any region.
"""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile
import importlib.util

from docx import Document
from docx.oxml.ns import qn
from lxml import etree
import pymupdf
import pytest

from app.monthly_report_native_package import passive_docx
from tests.conftest import requires_libreoffice

spec = importlib.util.spec_from_file_location(
    'qa_native_sparse_inventory',
    Path(__file__).resolve().parents[1] / 'scripts' / 'qa_native_sparse_inventory.py')
packet = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packet)

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'

# Parts the passive writer drops by design: prior-package metadata and
# data stores that are not report content. Everything else must be
# retained and accounted for below.
REMOVED_PARTS = {
    'customXml/item1.xml', 'customXml/itemProps1.xml',
    'customXml/_rels/item1.xml.rels', 'docProps/core.xml',
    'docProps/thumbnail.jpeg', 'word/stylesWithEffects.xml',
}
# Retained parts whose payload must be byte-identical.
IDENTICAL_PARTS = {'word/media/image1.png'}
# Retained XML parts compared canonically (serializer differences aside).
CANONICAL_PARTS = {
    'word/document.xml', 'word/styles.xml', 'word/numbering.xml',
    'word/fontTable.xml', 'word/settings.xml', 'word/theme/theme1.xml',
    'word/webSettings.xml',
}


def _parts(raw):
    with ZipFile(BytesIO(raw)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _canonical(raw):
    return etree.tostring(etree.fromstring(raw), method='c14n')


def _normalized_document(raw, renamed):
    """Apply the enumerated bookmark-renaming transform to a document part."""
    root = etree.fromstring(raw)
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        if node.tag == '{' + W + '}bookmarkStart':
            original = node.get('{' + W + '}name')
            if original in renamed:
                node.set('{' + W + '}name', renamed[original])
        anchor = node.get('{' + W + '}anchor')
        if anchor in renamed:
            node.set('{' + W + '}anchor', renamed[anchor])
        if node.tag == '{' + W + '}fldSimple':
            instruction = node.get('{' + W + '}instr', '')
            for original, neutral in renamed.items():
                instruction = instruction.replace(original, neutral)
            node.set('{' + W + '}instr', instruction)
        if node.tag == '{' + W + '}instrText' and node.text:
            for original, neutral in renamed.items():
                node.text = node.text.replace(original, neutral)
    return etree.tostring(root, method='c14n')


def _compare_parts(source_raw, derivative_raw):
    """Return a list of unaccounted differences (empty means paired)."""
    source, derivative = _parts(source_raw), _parts(derivative_raw)
    problems = []
    for name in sorted(set(source) | set(derivative)):
        if name in REMOVED_PARTS:
            if name in derivative:
                problems.append(f'{name}: removed-by-design part survived')
            continue
        if name not in derivative:
            problems.append(f'{name}: source part missing from derivative')
            continue
        if name not in source:
            problems.append(f'{name}: derivative part has no source counterpart')
            continue
        if name in IDENTICAL_PARTS:
            if source[name] != derivative[name]:
                problems.append(f'{name}: retained bytes differ')
        elif name == 'word/document.xml':
            source_names = [node.get('{' + W + '}name') for node in
                            etree.fromstring(source[name]).iter('{' + W + '}bookmarkStart')]
            derivative_names = [node.get('{' + W + '}name') for node in
                                etree.fromstring(derivative[name]).iter('{' + W + '}bookmarkStart')]
            if len(source_names) != len(derivative_names):
                problems.append(f'{name}: bookmark count changed')
            elif _normalized_document(source[name], dict(zip(source_names, derivative_names))) != _canonical(derivative[name]):
                problems.append(f'{name}: retained XML differs beyond bookmark renaming')
        elif name in CANONICAL_PARTS:
            if _canonical(source[name]) != _canonical(derivative[name]):
                problems.append(f'{name}: retained XML differs beyond serialization')
        elif name == 'docProps/app.xml':
            root = etree.fromstring(derivative[name])
            kept = {etree.QName(child).localname for child in root}
            if kept != {'Application', 'AppVersion'}:
                problems.append(f'{name}: extended properties beyond app identity: {kept}')
        elif name == '_rels/.rels':
            targets = {rel.get('Target') for rel in etree.fromstring(derivative[name])}
            if targets != {'word/document.xml', 'docProps/app.xml'}:
                problems.append(f'{name}: package relationships not the closed set: {targets}')
        elif name == '[Content_Types].xml':
            declared = {node.get('PartName', '').lstrip('/')
                        for node in etree.fromstring(derivative[name])
                        if node.get('PartName')}
            if declared != set(derivative) - {'[Content_Types].xml', '_rels/.rels',
                                              'word/_rels/document.xml.rels'}:
                problems.append(f'{name}: content types do not cover exactly the derivative parts')
        elif name == 'word/_rels/document.xml.rels':
            source_ids = {rel.get('Id') for rel in etree.fromstring(source[name])}
            derivative_ids = {rel.get('Id') for rel in etree.fromstring(derivative[name])}
            if not derivative_ids <= source_ids:
                problems.append(f'{name}: derivative invented relationships')
            # The only relationships the writer may drop here are the
            # customXml data-store link and the stylesWithEffects link,
            # whose parts are removed by design.
            dropped = {rel.get('Type', '').rsplit('/', 1)[-1]
                       for rel in etree.fromstring(source[name])
                       if rel.get('Id') in source_ids - derivative_ids}
            if dropped - {'customXml', 'stylesWithEffects'}:
                problems.append(f'{name}: relationships dropped beyond removed parts: {dropped}')
        else:
            problems.append(f'{name}: no accounting rule for this part')
    return problems


def _protected_controls(raw):
    """The sparse regions' protected meaning, read from a package."""
    document = Document(BytesIO(raw))
    body = document.element.body
    bookmarks = {node.get(qn('w:name')) for node in body.iter(qn('w:bookmarkStart'))}
    fields = [node.get(qn('w:instr'), '') for node in body.iter(qn('w:fldSimple'))]
    text = ''.join(node.text or '' for node in body.iter(qn('w:t')))
    sections = list(body.iter(qn('w:sectPr')))
    landscape = [node for node in sections
                 if (size := node.find(qn('w:pgSz'))) is not None
                 and size.get(qn('w:orient')) == 'landscape']
    return {
        'bookmarks': bookmarks,
        'fields': fields,
        'textbox_narrative': 'genuine narrative inside a drawing' in text,
        'unknown_drawing': any(
            node.tag == '{urn:synthetic-sparse-inventory}unknownShape'
            for node in body.iter()),
        'custom_xml_element': bool(list(body.iter(qn('w:customXml')))),
        'section_count': len(sections),
        'landscape_sections': len(landscape),
        'tables': [[[cell.text for cell in row.cells] for row in table.rows]
                   for table in document.tables],
        'pictures': len(list(body.iter('{http://schemas.openxmlformats.org/drawingml/2006/main}blip'))),
    }


def _page_signature(page):
    return {
        'width': page.rect.width,
        'height': page.rect.height,
        'text': page.get_text(),
        'pixels': sha256(page.get_pixmap().samples).hexdigest(),
    }


def _classify_page(source_page, derivative_page):
    """Distinguish identical pages from page-number-only changes."""
    if (source_page['width'], source_page['height']) != (
            derivative_page['width'], derivative_page['height']):
        return 'geometry-changed'
    if source_page['text'] == derivative_page['text']:
        return 'identical' if source_page['pixels'] == derivative_page['pixels'] else 'pixels-changed'
    strip_numbers = lambda text: ' '.join(
        token for token in text.split() if not token.isdigit())
    if strip_numbers(source_page['text']) == strip_numbers(derivative_page['text']):
        return 'page-number-only'
    return 'content-changed'


@pytest.fixture
def sparse_source(tmp_path):
    path = tmp_path / 'synthetic.docx'
    packet.build_fixture(path)
    return path


def test_derivative_accounts_for_every_source_part(sparse_source):
    source_raw = sparse_source.read_bytes()
    derivative_raw = passive_docx(sparse_source)
    assert sparse_source.read_bytes() == source_raw
    assert _compare_parts(source_raw, derivative_raw) == []


def test_derivative_preserves_every_protected_sparse_control(sparse_source):
    source = _protected_controls(sparse_source.read_bytes())
    derivative = _protected_controls(passive_docx(sparse_source))
    # Bookmark identity is neutralized by design; the pair and its REF
    # must move together and stay live.
    assert len(source['bookmarks']) == len(derivative['bookmarks']) == 1
    source_name = next(iter(source['bookmarks']))
    derivative_name = next(iter(derivative['bookmarks']))
    assert source['fields'] == [f' REF {source_name} \\h ']
    assert derivative['fields'] == [f' REF {derivative_name} \\h ']
    for key in ('textbox_narrative', 'unknown_drawing', 'custom_xml_element',
                'section_count', 'landscape_sections', 'tables', 'pictures'):
        assert derivative[key] == source[key], key
    assert derivative['section_count'] == 10
    assert derivative['tables'] == [[['Vendor', 'Status', 'Scope'],
                                      ['Invented Vendor', 'Current', 'Synthetic only']]]


def test_comparison_detects_a_deleted_protected_control(sparse_source):
    """Negative control: the pairing must fail if a control is dropped."""
    derivative_raw = passive_docx(sparse_source)
    document = Document(BytesIO(derivative_raw))
    for node in list(document.element.body.iter(qn('w:bookmarkStart'))):
        node.getparent().remove(node)
    mutated = BytesIO()
    document.save(mutated)
    assert _compare_parts(sparse_source.read_bytes(), mutated.getvalue()) != []
    assert _protected_controls(mutated.getvalue())['bookmarks'] == set()


@requires_libreoffice
def test_derivative_accounts_for_every_rendered_page(sparse_source, tmp_path):
    from app import pdf_converter
    derivative_path = tmp_path / 'derivative.docx'
    derivative_path.write_bytes(passive_docx(sparse_source))
    source_pdf = pdf_converter.convert_to_pdf(sparse_source).read_bytes()
    derivative_pdf = pdf_converter.convert_to_pdf(derivative_path).read_bytes()
    with pymupdf.open(stream=source_pdf, filetype='pdf') as source_doc, \
            pymupdf.open(stream=derivative_pdf, filetype='pdf') as derivative_doc:
        assert len(source_doc) == len(derivative_doc)
        classifications = [
            _classify_page(_page_signature(source_doc[index]),
                           _page_signature(derivative_doc[index]))
            for index in range(len(source_doc))]
    # Every page is accounted for; only identical or page-number-only
    # differences are acceptable for a preservation derivative.
    assert set(classifications) <= {'identical', 'page-number-only'}, classifications
    assert 'identical' in classifications
