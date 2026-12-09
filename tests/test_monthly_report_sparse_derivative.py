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

The shared inventory fixture carries no content control, so a second
paired source appends a populated-controls section (a block control with
alias, tag, and a data-store binding, plus an inline control) to the
same fixture package. The derivative must keep both controls, their
identities, and their populated content; the only enumerated transform
is removal of the data-store binding, whose xpath/storeItemID must not
travel. The intentional blank is asserted region by region, not just
through whole-document equality.
"""
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile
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
    """Apply the enumerated safety transforms to a document part.

    Bookmark renaming (with REF/PAGEREF/anchor retargeting) and removal
    of content-control data-store bindings. A binding's xpath and
    storeItemID identify a data store that must not travel; removing it
    leaves the control, its alias/tag identity, and its populated
    content untouched, so the pair stays meaning-preserving.
    """
    root = etree.fromstring(raw)
    for node in root.iter('{' + W + '}dataBinding'):
        node.getparent().remove(node)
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
                problems.append(f'{name}: retained XML differs beyond bookmark renaming and data-binding removal')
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


def _is_empty_paragraph(paragraph):
    """A paragraph carrying nothing: no text, art, reference, or control.

    Section-break paragraphs are excluded: their sectPr is structure,
    not the intentional blank the inventory protects.
    """
    if paragraph.find(qn('w:pPr') + '/' + qn('w:sectPr')) is not None:
        return False
    if ''.join(node.text or '' for node in paragraph.iter(qn('w:t'))):
        return False
    return not any(paragraph.find('.//' + qn(tag)) is not None for tag in (
        'w:drawing', 'w:pict', 'w:bookmarkStart', 'w:fldSimple', 'w:sdt',
        'w:tbl', 'w:customXml'))


def _blank_regions(body):
    """Per Word section: does it still hold a truly empty paragraph?"""
    regions, current = [], []
    for child in body:
        current.append(child)
        if child.tag == qn('w:sectPr') or child.find('.//' + qn('w:sectPr')) is not None:
            regions.append(current)
            current = []
    if current:
        regions.append(current)
    return [any(_is_empty_paragraph(node) for root in region
                for node in root.iter(qn('w:p')))
            for region in regions]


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
    controls = []
    for control in body.iter(qn('w:sdt')):
        props = control.find(qn('w:sdtPr'))
        def prop(tag):
            node = props.find(qn(tag)) if props is not None else None
            return node.get(qn('w:val')) if node is not None else None
        controls.append((prop('w:alias'), prop('w:tag'),
                         ''.join(node.text or '' for node in control.iter(qn('w:t')))))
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
        'controls': controls,
        'data_bindings': len(list(body.iter(qn('w:dataBinding')))),
        'blank_regions': _blank_regions(body),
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


def _w(tag, **attrs):
    node = etree.Element('{' + W + '}' + tag)
    for key, value in attrs.items():
        node.set('{' + W + '}' + key, value)
    return node


def _run(text):
    run = _w('r')
    _w_text = _w('t')
    _w_text.text = text
    run.append(_w_text)
    return run


def _build_paired_source(path):
    """The inventory fixture plus a populated-controls Word section.

    Surgery touches only word/document.xml: the landscape section is
    ended by a paragraph-carried clone of its sectPr, then a block
    control (alias, tag, data-store binding, populated narrative) and a
    paragraph holding an inline populated control form an eleventh,
    portrait section. Every other package part stays byte-identical to
    the shared fixture, so the part accounting above applies unchanged.
    """
    packet.build_fixture(path)
    with ZipFile(path) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    root = etree.fromstring(parts['word/document.xml'])
    body = root.find('{' + W + '}body')
    final_sect = body.find('{' + W + '}sectPr')
    first_sect = next(root.iter('{' + W + '}sectPr'))
    break_p = _w('p')
    break_pr = _w('pPr')
    break_pr.append(deepcopy(final_sect))
    break_p.append(break_pr)
    body.insert(list(body).index(final_sect), break_p)
    final_sect.replace(final_sect.find('{' + W + '}pgSz'),
                       deepcopy(first_sect.find('{' + W + '}pgSz')))
    control = _w('sdt')
    props = _w('sdtPr')
    props.append(_w('alias', val='Synthetic Populated Control'))
    props.append(_w('tag', val='synthetic-populated-control'))
    props.append(_w('dataBinding', xpath='/synthetic[1]',
                    storeItemID='{11111111-2222-3333-4444-555555555555}'))
    control.append(props)
    content = _w('sdtContent')
    paragraph = _w('p')
    paragraph.append(_run('Populated control narrative preserved verbatim.'))
    content.append(paragraph)
    control.append(content)
    body.insert(list(body).index(final_sect), control)
    inline_p = _w('p')
    inline_p.append(_run('Inline populated control: '))
    inline = _w('sdt')
    inline_props = _w('sdtPr')
    inline_props.append(_w('alias', val='Synthetic Inline Control'))
    inline.append(inline_props)
    inline_content = _w('sdtContent')
    inline_content.append(_run('inline populated value'))
    inline.append(inline_content)
    inline_p.append(inline)
    body.insert(list(body).index(final_sect), inline_p)
    parts['word/document.xml'] = etree.tostring(
        root, xml_declaration=True, encoding='UTF-8', standalone=True)
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            archive.writestr(name, data)
    return path


@pytest.fixture
def paired_source(tmp_path):
    return _build_paired_source(tmp_path / 'paired-synthetic.docx')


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
                'section_count', 'landscape_sections', 'tables', 'pictures',
                'controls', 'data_bindings', 'blank_regions'):
        assert derivative[key] == source[key], key
    # The intentional blank (fourth fixture region) is still a blank
    # paragraph in the derivative, not deleted or filled.
    assert source['blank_regions'][packet.REGIONS.index('intentional-blank')] is True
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


def test_derivative_accounts_for_every_source_part_with_populated_controls(paired_source):
    source_raw = paired_source.read_bytes()
    derivative_raw = passive_docx(paired_source)
    assert paired_source.read_bytes() == source_raw
    assert _compare_parts(source_raw, derivative_raw) == []


def test_derivative_preserves_populated_controls_and_intentional_blank(paired_source):
    source = _protected_controls(paired_source.read_bytes())
    derivative = _protected_controls(passive_docx(paired_source))
    # Both populated controls survive with identity and content intact.
    assert source['controls'] == [
        ('Synthetic Populated Control', 'synthetic-populated-control',
         'Populated control narrative preserved verbatim.'),
        ('Synthetic Inline Control', None, 'inline populated value'),
    ]
    assert derivative['controls'] == source['controls']
    # The one enumerated transform: the data-store binding is removed;
    # the control it bound is not.
    assert source['data_bindings'] == 1
    assert derivative['data_bindings'] == 0
    # The bookmark/REF pair still moves together under renaming.
    assert len(source['bookmarks']) == len(derivative['bookmarks']) == 1
    source_name = next(iter(source['bookmarks']))
    derivative_name = next(iter(derivative['bookmarks']))
    assert source['fields'] == [f' REF {source_name} \\h ']
    assert derivative['fields'] == [f' REF {derivative_name} \\h ']
    for key in ('textbox_narrative', 'unknown_drawing', 'custom_xml_element',
                'section_count', 'landscape_sections', 'tables', 'pictures',
                'blank_regions'):
        assert derivative[key] == source[key], key
    assert derivative['section_count'] == 11
    assert derivative['landscape_sections'] == 1
    # The intentional blank region still holds its empty paragraph, and
    # the populated-controls section is not mistaken for a blank.
    blank_index = packet.REGIONS.index('intentional-blank')
    assert source['blank_regions'][blank_index] is True
    assert derivative['blank_regions'][blank_index] is True
    assert derivative['blank_regions'][-1] is False


def test_comparison_detects_a_deleted_populated_control(paired_source):
    """Negative control: dropping a populated control must fail pairing."""
    derivative_raw = passive_docx(paired_source)
    document = Document(BytesIO(derivative_raw))
    control = next(document.element.body.iter(qn('w:sdt')))
    control.getparent().remove(control)
    mutated = BytesIO()
    document.save(mutated)
    assert _compare_parts(paired_source.read_bytes(), mutated.getvalue()) != []
    assert _protected_controls(mutated.getvalue())['controls'] != \
        _protected_controls(paired_source.read_bytes())['controls']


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


@requires_libreoffice
def test_derivative_accounts_for_every_rendered_page_with_populated_controls(paired_source, tmp_path):
    from app import pdf_converter
    derivative_path = tmp_path / 'paired-derivative.docx'
    derivative_path.write_bytes(passive_docx(paired_source))
    source_pdf = pdf_converter.convert_to_pdf(paired_source).read_bytes()
    derivative_pdf = pdf_converter.convert_to_pdf(derivative_path).read_bytes()
    with pymupdf.open(stream=source_pdf, filetype='pdf') as source_doc, \
            pymupdf.open(stream=derivative_pdf, filetype='pdf') as derivative_doc:
        assert len(source_doc) == len(derivative_doc)
        classifications = [
            _classify_page(_page_signature(source_doc[index]),
                           _page_signature(derivative_doc[index]))
            for index in range(len(source_doc))]
        derivative_text = ''.join(page.get_text() for page in derivative_doc)
    assert set(classifications) <= {'identical', 'page-number-only'}, classifications
    assert 'identical' in classifications
    # The populated controls render their content, not just their XML.
    assert 'Populated control narrative preserved verbatim.' in derivative_text
    assert 'inline populated value' in derivative_text
