"""Read-only, synthetic source inventory for issue1167. No pruning decisions.

Run from the repository root: PYTHONPATH=. python scripts/qa_native_sparse_inventory.py OUTPUT
The output Word file is invented test content, never a real report.
"""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION_START
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn
from docx.shared import Inches
from PIL import Image, ImageDraw

from app.monthly_report_import import inspect_docx
from app.monthly_report_native_art_scope import source_section_plan


REGIONS = (
    'cover', 'selected-empty-heading', 'divider-art-only',
    'intentional-blank', 'bookmark-only', 'bookmark-reference',
    'textbox-narrative', 'unknown-drawing', 'unknown-markup',
    'landscape-populated',
)


def build_fixture(path):
    """Build ten physical Word sections. All are intentionally included."""
    doc = Document()
    doc.add_heading('Synthetic sparse-region inventory', 0)
    doc.add_paragraph('TEST ONLY. All source regions selected. No omission requested.')

    def region(heading=None):
        section = doc.add_section(WD_SECTION_START.NEW_PAGE)
        if heading:
            doc.add_heading(heading, 1)
        return section

    region('Monthly Activity Summary')
    region()
    image = Image.new('RGB', (1000, 600), '#173655')
    ImageDraw.Draw(image).text((70, 250), 'TEST ONLY - ARTWORK IS CONTENT', fill='white')
    stream = BytesIO()
    image.save(stream, format='PNG')
    stream.seek(0)
    doc.add_picture(stream, width=Inches(6))
    region()
    doc.add_paragraph()
    region()
    paragraph = doc.add_paragraph()._p
    start = OxmlElement('w:bookmarkStart')
    start.set(qn('w:id'), '5')
    start.set(qn('w:name'), 'SyntheticProtected')
    end = OxmlElement('w:bookmarkEnd')
    end.set(qn('w:id'), '5')
    paragraph.extend((start, end))
    region()
    field = OxmlElement('w:fldSimple')
    field.set(qn('w:instr'), ' REF SyntheticProtected \\h ')
    run = OxmlElement('w:r')
    text = OxmlElement('w:t')
    text.text = 'TEST ONLY - bookmark reference'
    run.append(text)
    field.append(run)
    doc.add_paragraph()._p.append(field)
    region()
    doc.add_paragraph().add_run()._r.append(parse_xml('''<w:pict xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" xmlns:v="urn:schemas-microsoft-com:vml"><v:rect style="width:360pt;height:90pt"><v:textbox><w:txbxContent><w:p><w:r><w:t>TEST ONLY - genuine narrative inside a drawing.</w:t></w:r></w:p></w:txbxContent></v:textbox></v:rect></w:pict>'''))
    region()
    drawing = OxmlElement('w:drawing')
    drawing.append(parse_xml('<s:unknownShape xmlns:s="urn:synthetic-sparse-inventory"/>'))
    doc.add_paragraph().add_run()._r.append(drawing)
    region()
    doc.add_paragraph()._p.append(OxmlElement('w:customXml'))
    section = region('Sub-Contractor Status')
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Inches(11), Inches(8.5)
    table = doc.add_table(rows=1, cols=3)
    for cell, value in zip(table.rows[0].cells, ('Vendor', 'Status', 'Scope')):
        cell.text = value
    for cell, value in zip(table.add_row().cells, ('Invented Vendor', 'Current', 'Synthetic only')):
        cell.text = value
    doc.save(path)


def package_hashes(raw):
    with ZipFile(BytesIO(raw)) as archive:
        return {name: sha256(archive.read(name)).hexdigest()
                for name in sorted(archive.namelist())}


def inventory(path):
    """Describe immutable source nodes, without turning emptiness into permission.

    Logical owners come from the application's source planner. Physical Word
    boundaries are separate. Neither is an observed rendered-page assignment.
    """
    before = path.read_bytes()
    expected = BytesIO()
    build_fixture(expected)
    if package_hashes(before) != package_hashes(expected.getvalue()):
        raise ValueError('Inventory accepts only the unchanged synthetic fixture from this script')
    inspection = inspect_docx(path)
    doc = Document(BytesIO(before))
    original = tuple(doc.element.body)
    owners = dict(source_section_plan(original, inspection).section_by_position)
    rows, start = [], 0
    for position, node in enumerate(original, 1):
        boundary = node if node.tag == qn('w:sectPr') else node.find('.//' + qn('w:sectPr'))
        if boundary is None:
            continue
        nodes = original[start:position]
        def count(tag):
            return sum(len(list(root.iter(qn(tag)))) for root in nodes)
        text = ''.join(item.text or '' for root in nodes for item in root.iter(qn('w:t')))
        size = boundary.find(qn('w:pgSz'))
        geometry = {key.rsplit('}', 1)[-1]: value for key, value in size.attrib.items()} if size is not None else {}
        fields = [field.get(qn('w:instr'), '') for root in nodes for field in root.iter(qn('w:fldSimple'))]
        rows.append({
            'fixture_region': REGIONS[len(rows)],
            'word_section': len(rows) + 1,
            'source_body_range': [start + 1, position],
            'logical_owners': sorted({owners[p] for p in range(start + 1, position + 1)}),
            'include_intent': 'selected-by-synthetic-fixture',
            'text_characters_including_drawings': len(text),
            'pictures': count('a:blip'), 'drawings': count('w:drawing'),
            'textboxes': count('w:txbxContent'), 'bookmarks': count('w:bookmarkStart'),
            'field_instructions': fields, 'custom_xml': count('w:customXml'),
            'tables': count('w:tbl'), 'page_geometry_twips': geometry,
            'removal_authorized': False,
            'rendered_pages': None,
        })
        start = position
    if path.read_bytes() != before:
        raise AssertionError('Source changed during inventory')
    return {
        'kind': 'synthetic-read-only-source-inventory',
        'source_sha256': sha256(before).hexdigest(),
        'package_parts': package_hashes(before),
        'renderer': None,
        'warning': 'Word sections are not rendered pages. Sparse pixels or absent extracted text do not prove removability. Unknown markup and references remain protected.',
        'regions': rows,
    }


def observe_pdf(pdf, renderer_version):
    """Record rendered pages without assigning them to source Word sections."""
    import pymupdf
    with pymupdf.open(pdf) as document:
        pages = [{
            'page': number + 1,
            'width_points': page.rect.width,
            'height_points': page.rect.height,
            'extracted_text_characters': len(page.get_text().strip()),
            'pixel_sha256': sha256(page.get_pixmap().samples).hexdigest(),
            'removal_authorized': False,
        } for number, page in enumerate(document)]
    return {
        'kind': 'synthetic-rendered-observation',
        'renderer_version': renderer_version,
        'pdf_sha256': sha256(pdf.read_bytes()).hexdigest(),
        'pages': pages,
        'warning': 'No automatic source-section/page mapping. Textless pages can contain artwork, intentional whitespace, protected references or unknown content. No removal authorized.',
    }


def main(output):
    output.mkdir(parents=True, exist_ok=True)
    source = output / 'synthetic-sparse-regions.docx'
    if source.exists():
        raise FileExistsError('Refusing to overwrite an existing source; use a fresh output directory')
    build_fixture(source)
    result = inventory(source)
    (output / 'inventory.json').write_text(json.dumps(result, indent=2) + '\n')
    print(source)
    print(f"{len(result['regions'])} synthetic source regions; no removal authorized or performed")


if __name__ == '__main__':
    if len(sys.argv) == 4:
        pdf = Path(sys.argv[2])
        result = observe_pdf(pdf, sys.argv[3])
        (Path(sys.argv[1]) / 'pdf-observation.json').write_text(json.dumps(result, indent=2) + '\n')
    elif len(sys.argv) == 2:
        main(Path(sys.argv[1]))
    else:
        raise SystemExit('Usage: qa_native_sparse_inventory.py OUTPUT [PDF RENDERER_VERSION]')
