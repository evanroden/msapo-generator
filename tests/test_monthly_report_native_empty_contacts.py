"""Source-empty contact grids must not repeat a populated current contact grid."""
from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
import pytest

from app.monthly_report_import import inspect_docx
from app.monthly_report_model import (
    Facility, ReportDraft, ReportPeriod, ReportProfile, ReportTable,
    ResolvedBlock, default_sections,
)
from app.monthly_report_native_layout import build_native_docx

HEADERS = ('Facility', 'Role', 'Name', 'Phone', 'Email')
PERSON = ('Invented North', 'Engineer', 'Synthetic Person', '555-0100', '')


def scenario(tmp_path, *, populated=True, marker=None, headers=HEADERS):
    doc = Document()
    doc.add_heading('Organizational Chart', 1)
    grid = doc.add_table(rows=1, cols=5)
    for cell, title in zip(grid.rows[0].cells, headers):
        cell.text = title
    if marker:
        node = OxmlElement('w:' + marker)
        if marker == 'bookmarkStart':
            node.set(qn('w:id'), '42')
            node.set(qn('w:name'), 'SyntheticPreserved')
        grid.cell(0, 0).paragraphs[0]._p.append(node)
    path = tmp_path / 'synthetic-empty-contact-source.docx'
    doc.save(path)
    view = inspect_docx(path)
    item = next(item for item in view.items if item.kind == 'table')
    ref = f'docx:{view.sha256}:{item.id}'
    old = 'docx:' + 'a' * 64 + ':item-0007'
    contacts = ResolvedBlock('contact_matrix', 'Library', rows=(PERSON,) if populated else (),
        extra_tables=(ReportTable(headers, (), old), ReportTable(headers, (), ref)),
        references=(old, ref))
    profile = ReportProfile('Synthetic contract', 'north', 'Invented North',
        (Facility('north', 'Invented North'),))
    draft = ReportDraft(profile, ReportPeriod(2026, 9), 'Synthetic Reviewer',
        default_sections(), (contacts,), synthetic=True)
    return path, draft, ref


def tables(raw):
    return [tuple(tuple(c.text for c in row.cells) for row in t.rows)
            for t in Document(BytesIO(raw)).tables]


def test_source_empty_headers_do_not_repeat_populated_contacts(tmp_path):
    path, draft, _ = scenario(tmp_path)
    before = path.read_bytes()
    raw = build_native_docx(draft, path)
    assert tables(raw) == [(HEADERS, PERSON)]
    assert path.read_bytes() == before
    assert len(draft.blocks[0].extra_tables) == 2


@pytest.mark.parametrize('preview', [None, 'organization'])
def test_source_empty_header_suppression_retains_package_and_saved_state(tmp_path, preview):
    path, draft, _ = scenario(tmp_path)
    baseline = draft.fingerprint
    raw = build_native_docx(draft, path, section_key=preview)
    assert tables(raw) == [(HEADERS, PERSON)]
    assert draft.fingerprint == baseline
    with ZipFile(BytesIO(raw)) as z:
        assert 'word/document.xml' in z.namelist()


@pytest.mark.parametrize('marker', ['bookmarkStart', 'fldSimple', 'drawing', 'customXml'])
def test_unknown_or_referenced_source_grid_is_not_suppressed(tmp_path, marker):
    path, draft, _ = scenario(tmp_path, marker=marker)
    assert len(tables(build_native_docx(draft, path))) == 3


@pytest.mark.parametrize('change', ['manual-reference', 'missing-reference', 'nonempty', 'different-columns', 'subclass'])
def test_intentional_or_unproved_extra_tables_remain(tmp_path, change):
    path, draft, ref = scenario(tmp_path)
    contact = draft.blocks[0]
    extra = contact.extra_tables[0]
    if change == 'manual-reference': extra = replace(extra, reference='synthetic:deliberate-empty-grid')
    elif change == 'missing-reference': contact = replace(contact, references=(ref,))
    elif change == 'nonempty': extra = replace(extra, rows=(PERSON,))
    elif change == 'different-columns': extra = replace(extra, columns=('Site', *HEADERS[1:]))
    elif change == 'subclass':
        from app.monthly_report_model import AnchoredTable
        extra = AnchoredTable(extra.columns, (), extra.reference, anchor='Deliberate caption')
    contact = replace(contact, extra_tables=(extra,))
    draft = replace(draft, blocks=(contact,))
    result = tables(build_native_docx(draft, path))
    assert len(result) >= 2
    if change == 'nonempty': assert result.count((HEADERS, PERSON)) == 2


def test_header_only_contact_block_keeps_existing_empty_behavior(tmp_path):
    path, draft, _ = scenario(tmp_path, populated=False)
    assert len(tables(build_native_docx(draft, path))) == 2


def test_unrelated_block_empty_tables_are_not_suppressed(tmp_path):
    path, draft, ref = scenario(tmp_path)
    document = Document(path)
    document.paragraphs[0].text = 'Sub-Contractor Status'
    document.save(path)
    block = replace(draft.blocks[0], key='subcontractor_matrix')
    draft = replace(draft, blocks=(block,))
    assert len(tables(build_native_docx(draft, path))) == 3


@pytest.mark.parametrize('kind', ['missing-current-proof', 'wrong-current-role', 'source-data-row', 'source-merged', 'source-repeat'])
def test_current_source_proof_is_required(tmp_path, kind):
    path, draft, ref = scenario(tmp_path)
    if kind == 'missing-current-proof':
        contact = replace(draft.blocks[0], extra_tables=(draft.blocks[0].extra_tables[0],))
        draft = replace(draft, blocks=(contact,))
    else:
        doc = Document(path)
        if kind == 'wrong-current-role': doc.paragraphs[0].text = 'Sub-Contractor Status'
        elif kind == 'source-data-row':
            for cell, value in zip(doc.tables[0].add_row().cells, PERSON): cell.text = value
        elif kind == 'source-merged':
            doc.tables[0].cell(0, 0)._tc.get_or_add_tcPr().append(OxmlElement('w:gridSpan'))
        elif kind == 'source-repeat':
            props = OxmlElement('w:trPr'); props.append(OxmlElement('w:tblHeader'))
            doc.tables[0].rows[0]._tr.insert(0, props)
        doc.save(path)
    if kind == 'wrong-current-role':
        from app.monthly_report_native_layout import NativeLayoutError
        with pytest.raises(NativeLayoutError):
            build_native_docx(draft, path)
    else:
        assert len(tables(build_native_docx(draft, path))) >= 2


@pytest.mark.parametrize('count', [1, 4, 40])
def test_real_pdf_keeps_people_once_without_extra_source_headers(tmp_path, monkeypatch, count):
    import shutil
    if not shutil.which('libreoffice') and not shutil.which('soffice'):
        pytest.skip('LibreOffice is not installed')
    import pymupdf
    from app import pdf_converter
    path, draft, _ = scenario(tmp_path)
    people = tuple((PERSON[0], PERSON[1], f'Synthetic Person {n:02d}', f'555-{1000+n}', '')
                   for n in range(count))
    draft = replace(draft, blocks=(replace(draft.blocks[0], rows=people),))
    source_before = path.read_bytes()
    output = build_native_docx(draft, path)
    assert tables(output) == [(HEADERS, *people)]
    target = tmp_path / 'populated-contact-report.docx'; target.write_bytes(output)
    monkeypatch.setattr(pdf_converter, 'OUTPUT_DIR', tmp_path)
    pdf = pymupdf.open(pdf_converter.convert_to_pdf(target))
    text = ' '.join(' '.join(page.get_text().split()) for page in pdf)
    for row in people:
        assert text.count(row[2]) == 1
    # Every page containing a repeated header must contain a real person.
    for page in pdf:
        value = ' '.join(page.get_text().split())
        if all(label in value for label in HEADERS):
            assert 'Synthetic Person' in value
        for b in page.get_text('blocks'):
            if b[6] == 0 and b[4].strip():
                assert -1 <= b[0] <= b[2] <= page.rect.width + 1
                assert -1 <= b[1] <= b[3] <= page.rect.height + 1
    assert path.read_bytes() == source_before


@pytest.mark.parametrize('mutation', ['bookmark', 'field', 'drawing', 'custom', 'merged', 'repeat', 'styled', 'data', 'attribute'])
def test_live_source_structure_control_with_refreshed_exact_binding(tmp_path, mutation):
    path, draft, oldref = scenario(tmp_path)
    doc = Document(path); grid = doc.tables[0]
    if mutation == 'data': grid.add_row().cells[0].text = 'Intentional source content'
    elif mutation == 'styled': grid.style = 'Light Shading Accent 1'
    elif mutation in ('merged', 'repeat'):
        tag = 'gridSpan' if mutation == 'merged' else 'tblHeader'
        props = grid.cell(0, 0)._tc.get_or_add_tcPr() if mutation == 'merged' else grid.rows[0]._tr.get_or_add_trPr()
        node = OxmlElement('w:' + tag)
        if mutation == 'merged': node.set(qn('w:val'), '1')
        props.append(node)
    elif mutation == 'attribute': grid._tbl.set('{urn:synthetic:unknown}semantic', 'keep')
    else:
        tag = {'bookmark':'bookmarkStart','field':'fldSimple','drawing':'drawing','custom':'customXml'}[mutation]
        node = OxmlElement('w:' + tag)
        if tag == 'bookmarkStart':
            node.set(qn('w:id'),'7');node.set(qn('w:name'),'Preserved')
        grid.cell(0, 0).paragraphs[0]._p.append(node)
    doc.save(path)
    inspection = inspect_docx(path)
    item = next(i for i in inspection.items if i.kind == 'table')
    ref = f'docx:{inspection.sha256}:{item.id}'
    contact = draft.blocks[0]
    contact = replace(contact, extra_tables=tuple(replace(t, reference=ref) if t.reference==oldref else t for t in contact.extra_tables),
                      references=tuple(ref if t==oldref else t for t in contact.references))
    draft = replace(draft, blocks=(contact,))
    raw = build_native_docx(draft, path)
    assert len(tables(raw)) == 3


@pytest.mark.parametrize('mutation', ['bookmark', 'field', 'drawing', 'custom', 'merged', 'repeat', 'styled', 'data', 'attribute'])
def test_mixed_current_plain_header_cannot_authorize_protected_current_grid(tmp_path, mutation):
    path, draft, _ = scenario(tmp_path)
    doc = Document(path)
    grid = doc.add_table(rows=1, cols=5)
    for cell, title in zip(grid.rows[0].cells, HEADERS):
        cell.text = title
    if mutation == 'data': grid.add_row().cells[0].text = 'Intentional source content'
    elif mutation == 'styled': grid.style = 'Light Shading Accent 1'
    elif mutation in ('merged', 'repeat'):
        tag = 'gridSpan' if mutation == 'merged' else 'tblHeader'
        props = grid.cell(0, 0)._tc.get_or_add_tcPr() if mutation == 'merged' else grid.rows[0]._tr.get_or_add_trPr()
        node = OxmlElement('w:' + tag)
        if mutation == 'merged': node.set(qn('w:val'), '1')
        props.append(node)
    elif mutation == 'attribute': grid._tbl.set('{urn:synthetic:unknown}semantic', 'keep')
    else:
        tag = {'bookmark':'bookmarkStart','field':'fldSimple','drawing':'drawing','custom':'customXml'}[mutation]
        node = OxmlElement('w:' + tag)
        if tag == 'bookmarkStart':
            node.set(qn('w:id'), '7'); node.set(qn('w:name'), 'Preserved')
        grid.cell(0, 0).paragraphs[0]._p.append(node)
    doc.save(path)
    before = path.read_bytes()
    inspection = inspect_docx(path)
    items = [item for item in inspection.items if item.kind == 'table']
    refs = tuple(f'docx:{inspection.sha256}:{item.id}' for item in items)
    assert len(refs) == 2
    old = draft.blocks[0].extra_tables[0].reference
    contact = replace(draft.blocks[0],
        extra_tables=(ReportTable(HEADERS, (), old), *(ReportTable(HEADERS, item.rows[1:], ref)
                     for ref, item in zip(refs, items))),
        references=(old, *refs))
    draft = replace(draft, blocks=(contact,))
    from app.monthly_report_native_empty_contacts import redundant_contact_headers
    native = dict(zip(refs, items))
    suppressed, roots = redundant_contact_headers(
        draft, native, list(Document(path).element.body), path, source_digest=inspection.sha256,
        operative_styles=Document(path).styles.element)
    assert suppressed == frozenset((old, refs[0]))
    assert len(roots) == 1
    raw = build_native_docx(draft, path)
    output = tables(raw)
    from lxml import etree
    from app.monthly_report_native_package import passive_docx
    source_grid = Document(BytesIO(passive_docx(path))).tables[1]._tbl
    protected_xml = etree.tostring(source_grid, method='c14n')
    if mutation == 'data':
        # Existing populated-table layout formatting is outside this repair.
        assert tuple(tuple(c.text for c in r.cells)
                     for r in Document(BytesIO(passive_docx(path))).tables[1].rows) in output
    else:
        assert any(etree.tostring(table._tbl, method='c14n') == protected_xml
                   for table in Document(BytesIO(raw)).tables)
    assert len(output) >= 2
    assert output.count((HEADERS, PERSON)) == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize('style_change', ['default-grid', 'grid-border', 'grid-base', 'normal-base', 'grid-unknown', 'normal-unknown'])
def test_default_table_grid_requires_exact_shipped_style_closure(tmp_path, style_change):
    path, draft, oldref = scenario(tmp_path)
    doc = Document(path)
    doc.tables[0].style = 'Table Grid'
    grid = doc.styles['Table Grid'].element
    normal = doc.styles['Normal Table'].element
    if style_change == 'grid-border':
        grid.find('.//' + qn('w:top')).set(qn('w:sz'), '99')
    elif style_change == 'grid-base':
        grid.find(qn('w:basedOn')).set(qn('w:val'), 'CustomTable')
    elif style_change == 'normal-base':
        extra = OxmlElement('w:basedOn'); extra.set(qn('w:val'), 'CustomBase'); normal.append(extra)
    elif style_change.endswith('unknown'):
        (grid if style_change.startswith('grid') else normal).append(OxmlElement('w:customXml'))
    doc.save(path)
    inspection = inspect_docx(path)
    item = next(i for i in inspection.items if i.kind == 'table')
    ref = f'docx:{inspection.sha256}:{item.id}'
    contact = draft.blocks[0]
    contact = replace(contact,
        extra_tables=tuple(replace(t, reference=ref) if t.reference == oldref else t for t in contact.extra_tables),
        references=tuple(ref if t == oldref else t for t in contact.references))
    draft = replace(draft, blocks=(contact,))
    before = path.read_bytes()
    raw = build_native_docx(draft, path)
    assert len(tables(raw)) == (1 if style_change == 'default-grid' else 3)
    assert path.read_bytes() == before


@pytest.mark.parametrize('side', ['raw', 'operative'])
@pytest.mark.parametrize('style_id', ['TableGrid', 'TableNormal'])
@pytest.mark.parametrize('mutation', ['definition', 'duplicate', 'missing'])
def test_default_grid_style_proof_checks_both_roots_and_unique_base(side, style_id, mutation):
    from copy import deepcopy
    from app.monthly_report_native_empty_contacts import _default_grid_styles
    raw = deepcopy(Document().styles.element)
    operative = deepcopy(raw)
    target = raw if side == 'raw' else operative
    style = next(n for n in target.findall(qn('w:style')) if n.get(qn('w:styleId')) == style_id)
    if mutation == 'definition': style.set(qn('w:customStyle'), '1')
    elif mutation == 'duplicate': target.append(deepcopy(style))
    else: target.remove(style)
    assert not _default_grid_styles(raw, operative)


@pytest.mark.parametrize('explicit', [False, True])
@pytest.mark.parametrize('mutation', ['normal-customized', 'foreign-default', 'duplicate-default'])
def test_implicit_and_explicit_normal_style_must_have_proved_default(tmp_path, explicit, mutation):
    path, draft, oldref = scenario(tmp_path)
    doc = Document(path)
    if explicit:
        style = OxmlElement('w:tblStyle'); style.set(qn('w:val'), 'TableNormal')
        doc.tables[0]._tbl.tblPr.insert(0, style)
    normal = doc.styles['Normal Table'].element
    if mutation == 'normal-customized': normal.set(qn('w:customStyle'), '1')
    else:
        foreign = doc.styles['Table Grid'].element
        foreign.set(qn('w:default'), '1')
        if mutation == 'foreign-default': normal.attrib.pop(qn('w:default'), None)
    doc.save(path)
    inspection = inspect_docx(path); item = next(i for i in inspection.items if i.kind == 'table')
    ref = f'docx:{inspection.sha256}:{item.id}'
    contact = draft.blocks[0]
    draft = replace(draft, blocks=(replace(contact,
        extra_tables=tuple(replace(t, reference=ref) if t.reference == oldref else t for t in contact.extra_tables),
        references=tuple(ref if t == oldref else t for t in contact.references)),))
    assert len(tables(build_native_docx(draft, path))) == 3


@pytest.mark.parametrize('extra', [False, True])
def test_missing_optional_styles_preserves_export_without_suppression(tmp_path, extra):
    from zipfile import ZIP_DEFLATED
    from lxml import etree
    path, draft, oldref = scenario(tmp_path)
    with ZipFile(path) as z: parts = {n: z.read(n) for n in z.namelist() if n != 'word/styles.xml'}
    rels = etree.fromstring(parts['word/_rels/document.xml.rels'])
    for node in list(rels):
        if node.get('Type', '').endswith('/styles'): rels.remove(node)
    parts['word/_rels/document.xml.rels'] = etree.tostring(rels)
    content = etree.fromstring(parts['[Content_Types].xml'])
    for node in list(content):
        if node.get('PartName') == '/word/styles.xml': content.remove(node)
    parts['[Content_Types].xml'] = etree.tostring(content)
    with ZipFile(path, 'w', ZIP_DEFLATED) as z:
        for name, data in parts.items(): z.writestr(name, data)
    inspection = inspect_docx(path); item = next(i for i in inspection.items if i.kind == 'table')
    ref = f'docx:{inspection.sha256}:{item.id}'
    contact = draft.blocks[0]
    draft = replace(draft, blocks=(replace(contact,
        extra_tables=tuple(replace(t, reference=ref) if t.reference == oldref else t for t in contact.extra_tables) if extra else (),
        references=tuple(ref if t == oldref else t for t in contact.references) if extra else ()),))
    before = path.read_bytes()
    raw = build_native_docx(draft, path)
    assert len(tables(raw)) == (3 if extra else 1)
    assert path.read_bytes() == before


@pytest.mark.parametrize('side', ['raw', 'operative'])
@pytest.mark.parametrize('mutation', ['custom-normal', 'foreign-default', 'duplicate-default', 'no-default'])
def test_effective_table_default_proof_checks_both_style_parts(side, mutation):
    from copy import deepcopy
    from app.monthly_report_native_empty_contacts import _default_table_styles
    raw = deepcopy(Document().styles.element); operative = deepcopy(raw)
    target = raw if side == 'raw' else operative
    normal = next(n for n in target.findall(qn('w:style')) if n.get(qn('w:styleId')) == 'TableNormal')
    foreign = next(n for n in target.findall(qn('w:style')) if n.get(qn('w:styleId')) == 'TableGrid')
    if mutation == 'custom-normal': normal.set(qn('w:customStyle'), '1')
    elif mutation == 'duplicate-default': foreign.set(qn('w:default'), '1')
    else:
        normal.attrib.pop(qn('w:default'), None)
        if mutation == 'foreign-default': foreign.set(qn('w:default'), '1')
    assert not _default_table_styles(raw, operative)
