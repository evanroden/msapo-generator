"""Issue 296: a reused master must leak no prior-report residue into output.

One synthetic master is planted with a unique canary in every residue class
the issue names — VML shape text, content controls, customXml parts and
elements, bookmark names, custom style names (used and unused), theme
names/extensions, schema declarations, document properties, embeddings,
comments, header/footer text, and priced/legal/signature body content.
Full Word, section Word, section-preview Word, and the rendered PDFs are
then scanned part by part: no canary may survive anywhere.
"""
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree
import pymupdf
import pytest

from app import monthly_report_designs as designs
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_preview import section_preview_docx
from tests.conftest import requires_libreoffice
from test_monthly_report_designs import master_reference

W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
VM = '{urn:schemas-microsoft-com:vml}'
SL = 'http://schemas.openxmlformats.org/schemaLibrary/2006/main'
CURRENT_TEXT = 'Current Activity reviewed for the receiving contract.'

CANARIES = (
    'CANARY-PRICE-296', '8,765.43', 'CANARY-LEGAL-296', 'CANARY-SIGN-296',
    'CANARY-BOOKMARK-296', 'CANARY-CONTROL-296', 'CANARY-CONTROL-TEXT-296',
    'CANARY-VML-296', 'CANARY-WATERMARK-296', 'CANARY-CUSTOMXML-296',
    'CANARY-EMBED-296', 'CANARY-COMMENT-296', 'CANARY-STYLE-UNUSED-296',
    'CANARY-STYLE-USED-296', 'CANARY-THEME-296', 'CANARY-THEME-CLR-296',
    'CANARY-THEME-EXT-296', 'CANARY-CORE-296', 'CANARY-SCHEMA-296',
    'CANARY-CHROME-296',
)


def _plant(master):
    doc = Document(master)
    doc.sections[0].header.paragraphs[0].text = 'ENFRA | CANARY-CHROME-296'
    doc.sections[0].footer.paragraphs[0].text = 'ENFRA | CANARY-CHROME-296'
    pict = OxmlElement('w:pict')
    shape = etree.SubElement(pict, VM + 'shape', id='neutral-frame',
                              style='width:80pt;height:20pt')
    etree.SubElement(shape, VM + 'textpath', string='CANARY-WATERMARK-296',
                     style='font-size:24pt')
    doc.sections[0].header.paragraphs[0].add_run()._r.append(pict)
    doc.add_paragraph('Old price $8,765.43 CANARY-PRICE-296')
    table = doc.add_table(rows=1, cols=1)
    table.cell(0, 0).text = 'CANARY-PRICE-296'
    doc.add_paragraph('Terms and liability CANARY-LEGAL-296')
    doc.add_paragraph('Signed CANARY-SIGN-296')
    marked = doc.add_paragraph()._p
    start = OxmlElement('w:bookmarkStart')
    start.set(qn('w:id'), '77')
    start.set(qn('w:name'), 'CANARY-BOOKMARK-296')
    end = OxmlElement('w:bookmarkEnd')
    end.set(qn('w:id'), '77')
    marked.extend((start, end))
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), ' REF CANARY-BOOKMARK-296 \\h ')
    run = OxmlElement('w:r')
    etree.SubElement(run, '{' + W + '}t').text = 'ref text'
    field.append(run)
    doc.add_paragraph()._p.append(field)
    control = OxmlElement('w:sdt')
    props = OxmlElement('w:sdtPr')
    for tag in ('w:alias', 'w:tag'):
        node = OxmlElement(tag)
        node.set(qn('w:val'), 'CANARY-CONTROL-296')
        props.append(node)
    control.append(props)
    content = OxmlElement('w:sdtContent')
    run = OxmlElement('w:r')
    etree.SubElement(run, '{' + W + '}t').text = 'CANARY-CONTROL-TEXT-296'
    content.append(run)
    control.append(content)
    doc.add_paragraph()._p.append(control)
    pict = OxmlElement('w:pict')
    shape = etree.SubElement(pict, VM + 'shape', id='canary-frame',
                              style='width:80pt;height:20pt')
    etree.SubElement(shape, VM + 'textpath', string='CANARY-VML-296',
                     style='font-size:24pt')
    doc.add_paragraph().add_run()._r.append(pict)
    doc.add_paragraph()._p.append(OxmlElement('w:customXml'))
    styles = doc.styles.element
    for style_id, name in [('CanaryUnusedStyle', 'CANARY-STYLE-UNUSED-296'),
                           ('CanaryUsedStyle', 'CANARY-STYLE-USED-296')]:
        style = OxmlElement('w:style')
        style.set(qn('w:type'), 'paragraph')
        style.set(qn('w:styleId'), style_id)
        style.set(qn('w:customStyle'), '1')
        name_node = OxmlElement('w:name')
        name_node.set(qn('w:val'), name)
        style.append(name_node)
        styles.append(style)
    styled = doc.add_paragraph('old styled text')
    styled._p.get_or_add_pPr().append(OxmlElement('w:pStyle'))
    styled._p.pPr.find(qn('w:pStyle')).set(qn('w:val'), 'CanaryUsedStyle')
    settings = doc.settings.element
    attached = etree.Element('{' + W + '}attachedSchema')
    attached.set('{' + W + '}val', 'urn:synthetic:CANARY-SCHEMA-296')
    settings.insert_element_before(attached, 'w:themeFontLang')
    library = etree.Element('{' + SL + '}schemaLibrary', nsmap={'sl': SL})
    schema = etree.SubElement(library, '{' + SL + '}schema')
    schema.set('{' + SL + '}uri', 'urn:synthetic:CANARY-SCHEMA-296')
    schema.set('{' + SL + '}schemaLocation', 'file:///synthetic/CANARY-SCHEMA-296.xsd')
    settings.insert_element_before(library, 'w:shapeDefaults')
    doc.save(master)
    with ZipFile(master) as archive:
        parts = {name: archive.read(name) for name in archive.namelist()}
    parts['customXml/item1.xml'] = b'<root>CANARY-CUSTOMXML-296</root>'
    parts['customXml/itemProps1.xml'] = (
        b'<ds:datastoreItem xmlns:ds="http://schemas.openxmlformats.org/officeDocument/2006/customXml" '
        b'ds:itemID="{12345678-1234-1234-1234-1234567890AB}"/>')
    parts['word/embeddings/oleObject1.bin'] = b'CANARY-EMBED-296'
    parts['word/comments.xml'] = (
        b'<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:comment w:id="1"><w:p><w:r><w:t>CANARY-COMMENT-296</w:t></w:r></w:p></w:comment></w:comments>')
    theme = etree.fromstring(parts['word/theme/theme1.xml'])
    theme.set('name', 'CANARY-THEME-296')
    scheme = theme.find('.//{http://schemas.openxmlformats.org/drawingml/2006/main}clrScheme')
    scheme.set('name', 'CANARY-THEME-CLR-296')
    ext_list = etree.SubElement(theme, '{http://schemas.openxmlformats.org/drawingml/2006/main}extLst')
    etree.SubElement(ext_list, '{http://schemas.openxmlformats.org/drawingml/2006/main}ext',
                     uri='urn:canary').text = 'CANARY-THEME-EXT-296'
    parts['word/theme/theme1.xml'] = etree.tostring(theme)
    core = etree.fromstring(parts['docProps/core.xml'])
    for node in core.iter():
        if node.tag.endswith(('}title', '}creator')):
            node.text = 'CANARY-CORE-296'
    parts['docProps/core.xml'] = etree.tostring(core)
    with ZipFile(master, 'w', ZIP_DEFLATED) as archive:
        for name, raw in parts.items():
            archive.writestr(name, raw)
    return master


def _draft(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'isolated'))
    master = _plant(master_reference(tmp_path))
    planted = master.read_bytes()
    with ZipFile(BytesIO(planted)) as archive:
        inventory = b'\n'.join(archive.read(name) for name in archive.namelist())
    for canary in CANARIES:  # negative control: the scan can see every plant
        assert canary.encode() in inventory, canary
    designs.install_master(master, actor='Synthetic Editor', expected_revision=0)
    profile = designs.pin(replace(synthetic_profiles()[0],
                                   contract='Synthetic Receiving Contract'))
    draft = synthetic_draft(profile, ReportPeriod(2026, 9))
    activity = next(s for s in draft.sections if s.key == 'activity').blocks[0].key
    return replace(draft, blocks=tuple(
        replace(b, text=CURRENT_TEXT) if b.key == activity else b
        for b in draft.blocks))


def _assert_word_clean(raw):
    assert CURRENT_TEXT in [p.text for p in Document(BytesIO(raw)).paragraphs]
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        assert not any(name.startswith('customXml/') for name in names), names
        assert not any('embeddings/' in name for name in names), names
        assert not any(name.endswith('comments.xml') for name in names), names
        for name in names:
            part = archive.read(name)
            for canary in CANARIES:
                assert canary.encode() not in part, (canary, name)


def test_full_and_section_word_carry_no_master_residue(monkeypatch, tmp_path):
    draft = _draft(monkeypatch, tmp_path)
    _assert_word_clean(assemble_docx(draft))
    _assert_word_clean(section_preview_docx(draft, 'activity'))


@requires_libreoffice
def test_rendered_pdfs_carry_no_master_residue(monkeypatch, tmp_path):
    from app import pdf_converter
    draft = _draft(monkeypatch, tmp_path)
    for label, raw in [('full', assemble_docx(draft)),
                       ('section', section_preview_docx(draft, 'activity'))]:
        path = tmp_path / f'{label}.docx'
        path.write_bytes(raw)
        pdf = pdf_converter.convert_to_pdf(path).read_bytes()
        with pymupdf.open(stream=pdf, filetype='pdf') as document:
            text = '\n'.join(page.get_text() for page in document)
            metadata = ' '.join(str(value) for value in document.metadata.values())
        assert CURRENT_TEXT in text, label
        for canary in CANARIES:
            assert canary not in text, (label, canary)
            assert canary not in metadata, (label, canary)
