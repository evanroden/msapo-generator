"""Issue 296: a reused master must leak no prior-report residue into output.

One synthetic master is planted with a unique canary in every residue class
the issue names and every class the native package writer is documented to
strip — VML shape text/caches/labels, content controls (alias, tag,
dataBinding, content), customXml parts and elements, bookmark names in body
and header, custom style names (used and unused, with latent-style
exceptions), theme names/schemes/custom colors/extensions/theme family,
numbering names, schema declarations, settings payloads (docVars,
mailMerge, attached template, printer settings), document properties
(core and extended), embeddings, macros, comments, orphan footnotes,
unsafe field instructions, non-visible hyperlink targets, drawing/table
metadata, header/footer text, and priced/legal/signature body content.
Full Word, section Word, section-preview Word, and the rendered PDFs are
then scanned part by part: no canary may survive anywhere. The passive
package clone is scanned separately for the classes it strips itself, and
active-content classes (control/object/altChunk) must be rejected, never
carried.
"""
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile, ZIP_DEFLATED

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree
from PIL import Image
import pymupdf
import pytest

from app import monthly_report_designs as designs
from app.monthly_report_docx import assemble_docx
from app.monthly_report_import import ImportError
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
from app.monthly_report_native_package import passive_docx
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
    'CANARY-CHROME-296', 'CANARY-GFXDATA-296', 'CANARY-VMLTITLE-296',
    'CANARY-VMLALT-296', 'CANARY-DATABINDING-296', 'CANARY-HDRBOOKMARK-296',
    'CANARY-HDRALIAS-296', 'CANARY-THEME-FONT-296', 'CANARY-THEME-FMT-296',
    'CANARY-THEME-CUSTCLR-296', 'CANARY-THEME-FAMILY-296', 'CANARY-DOCVAR-296',
    'CANARY-MAILMERGE-296', 'CANARY-TEMPLATE-296', 'CANARY-PRINTER-296',
    'CANARY-FIELD-296', 'CANARY-HYPERLINK-296', 'CANARY-FOOTNOTE-296',
    'CANARY-DOCPR-296', 'CANARY-TBLCAPTION-296', 'CANARY-NUMBERING-296',
    'CANARY-COMPANY-296', 'CANARY-VBA-296', 'CANARY-CUSTOMXMLPROPS-296',
)

# Classes the passive package clone strips itself. The layout stage strips
# the rest (watermark strings, control aliases, drawing/table metadata,
# header/footer chrome, and prior body content), so those canaries are
# asserted only against generated output.
PASSIVE_CANARIES = (
    'CANARY-BOOKMARK-296', 'CANARY-HDRBOOKMARK-296', 'CANARY-CUSTOMXML-296',
    'CANARY-CUSTOMXMLPROPS-296', 'CANARY-EMBED-296', 'CANARY-COMMENT-296',
    'CANARY-STYLE-UNUSED-296', 'CANARY-STYLE-USED-296', 'CANARY-THEME-296',
    'CANARY-THEME-CLR-296', 'CANARY-THEME-FONT-296', 'CANARY-THEME-FMT-296',
    'CANARY-THEME-CUSTCLR-296', 'CANARY-THEME-EXT-296',
    'CANARY-THEME-FAMILY-296', 'CANARY-CORE-296', 'CANARY-SCHEMA-296',
    'CANARY-GFXDATA-296', 'CANARY-DATABINDING-296', 'CANARY-DOCVAR-296',
    'CANARY-MAILMERGE-296', 'CANARY-TEMPLATE-296', 'CANARY-PRINTER-296',
    'CANARY-FIELD-296', 'CANARY-HYPERLINK-296', 'CANARY-FOOTNOTE-296',
    'CANARY-NUMBERING-296', 'CANARY-COMPANY-296', 'CANARY-VBA-296',
)


def _plant(master):
    doc = Document(master)
    doc.sections[0].header.paragraphs[0].text = 'ENFRA | CANARY-CHROME-296'
    doc.sections[0].footer.paragraphs[0].text = 'ENFRA | CANARY-CHROME-296'
    pict = OxmlElement('w:pict')
    shape = etree.SubElement(pict, VM + 'shape', id='neutral-frame',
                              style='width:80pt;height:20pt')
    shape.set('title', 'CANARY-VMLTITLE-296')
    shape.set('alt', 'CANARY-VMLALT-296')
    shape.set('{urn:schemas-microsoft-com:office:office}gfxdata', 'CANARY-GFXDATA-296')
    etree.SubElement(shape, VM + 'textpath', string='CANARY-WATERMARK-296',
                     style='font-size:24pt')
    header_p = doc.sections[0].header.paragraphs[0]
    header_p.add_run()._r.append(pict)
    start = OxmlElement('w:bookmarkStart')
    start.set(qn('w:id'), '78')
    start.set(qn('w:name'), 'CANARY-HDRBOOKMARK-296')
    end = OxmlElement('w:bookmarkEnd')
    end.set(qn('w:id'), '78')
    header_p._p.extend((start, end))
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), ' REF CANARY-HDRBOOKMARK-296 \\h ')
    run = OxmlElement('w:r')
    etree.SubElement(run, '{' + W + '}t').text = 'header ref text'
    field.append(run)
    header_p._p.append(field)
    link = OxmlElement('w:hyperlink')
    link.set(qn('w:anchor'), 'CANARY-HDRBOOKMARK-296')
    run = OxmlElement('w:r')
    etree.SubElement(run, '{' + W + '}t').text = 'jump'
    link.append(run)
    header_p._p.append(link)
    control = OxmlElement('w:sdt')
    props = OxmlElement('w:sdtPr')
    for tag in ('w:alias', 'w:tag'):
        node = OxmlElement(tag)
        node.set(qn('w:val'), 'CANARY-HDRALIAS-296')
        props.append(node)
    control.append(props)
    content = OxmlElement('w:sdtContent')
    run = OxmlElement('w:r')
    etree.SubElement(run, '{' + W + '}t').text = 'header control words'
    content.append(run)
    control.append(content)
    header_p._p.append(control)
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
    binding = OxmlElement('w:dataBinding')
    binding.set(qn('w:prefixMappings'), "xmlns:zz='urn:zzcanary296'")
    binding.set(qn('w:xpath'), '/zz:root[1]/zz:CANARY-DATABINDING-296[1]')
    binding.set(qn('w:storeItemID'), '{CANARY-DATABINDING-296}')
    props.append(binding)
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
    shape.set('title', 'CANARY-VMLTITLE-296')
    shape.set('alt', 'CANARY-VMLALT-296')
    shape.set('{urn:schemas-microsoft-com:office:office}gfxdata', 'CANARY-GFXDATA-296')
    etree.SubElement(shape, VM + 'textpath', string='CANARY-VML-296',
                     style='font-size:24pt')
    doc.add_paragraph().add_run()._r.append(pict)
    doc.add_paragraph()._p.append(OxmlElement('w:customXml'))
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'),
              ' INCLUDETEXT "https://zzcanary296field.invalid/CANARY-FIELD-296" ')
    run = OxmlElement('w:r')
    etree.SubElement(run, '{' + W + '}t').text = 'Cached field result'
    field.append(run)
    doc.add_paragraph()._p.append(field)
    for tag in ('w:tblCaption', 'w:tblDescription'):
        node = OxmlElement(tag)
        node.set(qn('w:val'), 'CANARY-TBLCAPTION-296')
        table._tbl.tblPr.append(node)
    image = BytesIO()
    Image.new('RGB', (8, 8), 'green').save(image, format='PNG')
    doc.add_picture(BytesIO(image.getvalue()))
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
    latent = styles.find(qn('w:latentStyles'))
    if latent is not None:
        exception = OxmlElement('w:lsdException')
        exception.set(qn('w:name'), 'CANARY-STYLE-USED-296')
        latent.append(exception)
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
        b'ds:itemID="{CANARY-CUSTOMXMLPROPS-296}"/>')
    parts['word/embeddings/oleObject1.bin'] = b'CANARY-EMBED-296'
    parts['word/vbaProject.bin'] = b'CANARY-VBA-296'
    parts['word/printerSettings/printerSettings1.bin'] = b'CANARY-PRINTER-296'
    parts['word/comments.xml'] = (
        b'<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:comment w:id="1" w:author="CANARY-COMMENT-296"><w:p><w:r><w:t>CANARY-COMMENT-296</w:t></w:r></w:p></w:comment></w:comments>')
    parts['word/footnotes.xml'] = (
        b'<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        b'<w:footnote w:id="9"><w:p><w:r><w:t>CANARY-FOOTNOTE-296</w:t></w:r></w:p></w:footnote></w:footnotes>')
    rel = 'http://schemas.openxmlformats.org/package/2006/relationships'
    r_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
    doc_rels = etree.fromstring(parts['word/_rels/document.xml.rels'])
    for rid, kind, target, external in (
            ('rCanaryCustomXml', 'customXml', '../customXml/item1.xml', False),
            ('rCanaryComments', 'comments', 'comments.xml', False),
            ('rCanaryFootnotes', 'footnotes', 'footnotes.xml', False),
            ('rCanaryOle', 'oleObject', 'embeddings/oleObject1.bin', False),
            ('rCanaryVba', 'vbaProject', 'vbaProject.bin', False),
            ('rCanaryLink', 'hyperlink',
             'https://zzcanary296hyperlink.invalid/CANARY-HYPERLINK-296', True)):
        attrs = dict(Id=rid, Type=r_ns + '/' + kind, Target=target)
        if external:
            attrs['TargetMode'] = 'External'
        etree.SubElement(doc_rels, '{' + rel + '}Relationship', **attrs)
    parts['word/_rels/document.xml.rels'] = etree.tostring(doc_rels)
    settings = etree.fromstring(parts['word/settings.xml'])
    doc_vars = etree.SubElement(settings, '{' + W + '}docVars')
    var = etree.SubElement(doc_vars, '{' + W + '}docVar')
    var.set('{' + W + '}name', 'CANARY-DOCVAR-296')
    var.set('{' + W + '}val', 'CANARY-DOCVAR-296')
    merge = etree.SubElement(settings, '{' + W + '}mailMerge')
    etree.SubElement(merge, '{' + W + '}mainDocumentType').set('{' + W + '}val', 'formLetters')
    odso = etree.SubElement(merge, '{' + W + '}odso')
    etree.SubElement(odso, '{' + W + '}udl').text = 'CANARY-MAILMERGE-296'
    etree.SubElement(settings, '{' + W + '}attachedTemplate').set('{' + r_ns + '}id', 'rCanaryTemplate')
    etree.SubElement(settings, '{' + W + '}printerSettings').set('{' + r_ns + '}id', 'rCanaryPrinter')
    parts['word/settings.xml'] = etree.tostring(settings)
    settings_rels = etree.Element('{' + rel + '}Relationships', nsmap={None: rel})
    etree.SubElement(settings_rels, '{' + rel + '}Relationship', Id='rCanaryTemplate',
                     Type=r_ns + '/attachedTemplate',
                     Target='https://zzcanary296template.invalid/CANARY-TEMPLATE-296.dotx',
                     TargetMode='External')
    etree.SubElement(settings_rels, '{' + rel + '}Relationship', Id='rCanaryPrinter',
                     Type=r_ns + '/printerSettings', Target='printerSettings/printerSettings1.bin')
    parts['word/_rels/settings.xml.rels'] = etree.tostring(settings_rels)
    numbering = etree.fromstring(parts['word/numbering.xml'])
    abstract = numbering.find('{' + W + '}abstractNum')
    if abstract is not None:
        etree.SubElement(abstract, '{' + W + '}name').set('{' + W + '}val', 'CANARY-NUMBERING-296')
    parts['word/numbering.xml'] = etree.tostring(numbering)
    document = etree.fromstring(parts['word/document.xml'])
    for doc_pr in document.iter(
            '{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}docPr'):
        doc_pr.set('descr', 'CANARY-DOCPR-296')
        doc_pr.set('title', 'CANARY-DOCPR-296')
        doc_pr.set('name', 'CANARY-DOCPR-296')
    parts['word/document.xml'] = etree.tostring(document)
    app = etree.fromstring(parts['docProps/app.xml'])
    app_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties'
    etree.SubElement(app, '{' + app_ns + '}Company').text = 'CANARY-COMPANY-296'
    etree.SubElement(app, '{' + app_ns + '}Manager').text = 'CANARY-COMPANY-296'
    parts['docProps/app.xml'] = etree.tostring(app)
    theme = etree.fromstring(parts['word/theme/theme1.xml'])
    theme.set('name', 'CANARY-THEME-296')
    drawing = 'http://schemas.openxmlformats.org/drawingml/2006/main'
    for local, canary in (('clrScheme', 'CANARY-THEME-CLR-296'),
                          ('fontScheme', 'CANARY-THEME-FONT-296'),
                          ('fmtScheme', 'CANARY-THEME-FMT-296')):
        node = theme.find('.//{' + drawing + '}' + local)
        if node is not None:
            node.set('name', canary)
    elements = theme.find('{' + drawing + '}themeElements')
    custom = etree.SubElement(elements, '{' + drawing + '}custClrLst')
    colour = etree.SubElement(custom, '{' + drawing + '}custClr')
    colour.set('name', 'CANARY-THEME-CUSTCLR-296')
    etree.SubElement(colour, '{' + drawing + '}srgbClr').set('val', '112233')
    ext_list = etree.SubElement(theme, '{' + drawing + '}extLst')
    family_ext = etree.SubElement(ext_list, '{' + drawing + '}ext',
                                  uri='{D76CE94A-603C-4142-B9EB-6D13700156E4}')
    family = etree.SubElement(
        family_ext, '{http://schemas.microsoft.com/office/thememl/2012/main}themeFamily',
        nsmap={'thm15': 'http://schemas.microsoft.com/office/thememl/2012/main'})
    family.set('name', 'CANARY-THEME-FAMILY-296')
    family.set('id', '{11111111-2222-3333-4444-555555555555}')
    family.set('vid', '{11111111-2222-3333-4444-555555555555}')
    etree.SubElement(ext_list, '{' + drawing + '}ext',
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


def _assert_parts_absent(names):
    assert not any(name.startswith('customXml/') for name in names), names
    assert not any('embeddings/' in name for name in names), names
    assert not any('printerSettings/' in name for name in names), names
    assert not any(name.endswith('comments.xml') for name in names), names
    assert not any(name.endswith('footnotes.xml') for name in names), names
    assert not any('vbaProject' in name for name in names), names
    assert 'docProps/core.xml' not in names, names


def _assert_word_clean(raw):
    assert CURRENT_TEXT in [p.text for p in Document(BytesIO(raw)).paragraphs]
    with ZipFile(BytesIO(raw)) as archive:
        names = archive.namelist()
        _assert_parts_absent(names)
        for name in names:
            part = archive.read(name)
            for canary in CANARIES:
                assert canary.encode() not in part, (canary, name)
                assert canary.encode('utf-16-le') not in part, (canary, name)


def test_full_and_section_word_carry_no_master_residue(monkeypatch, tmp_path):
    draft = _draft(monkeypatch, tmp_path)
    _assert_word_clean(assemble_docx(draft))
    _assert_word_clean(section_preview_docx(draft, 'activity'))


def test_passive_clone_strips_writer_level_residue(tmp_path):
    master = _plant(master_reference(tmp_path))
    with ZipFile(BytesIO(passive_docx(master))) as archive:
        names = archive.namelist()
        _assert_parts_absent(names)
        joined = b'\n'.join(archive.read(name) for name in names)
        for canary in PASSIVE_CANARIES:
            assert canary.encode() not in joined, canary
        # Neutralization keeps the design working: bookmarks and styles
        # are renamed, not dropped, and the theme takes standard names.
        assert b'_native_bm_' in joined
        assert b'Native Style' in joined
        assert b'Office Theme' in joined


@pytest.mark.parametrize('name', ['control', 'object', 'altChunk'])
def test_active_content_classes_are_rejected_not_carried(monkeypatch, tmp_path, name):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'isolated'))
    master = master_reference(tmp_path)
    doc = Document(master)
    doc.add_paragraph()._p.append(OxmlElement('w:' + name))
    doc.save(master)
    with pytest.raises(ImportError, match='unsupported visible'):
        designs.install_master(master, actor='Synthetic Editor', expected_revision=0)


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
