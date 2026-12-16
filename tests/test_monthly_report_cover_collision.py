"""Synthetic cover artwork never hides an identified facility title."""
from docx.oxml import parse_xml
from docx.oxml.ns import qn
import pytest

from app.monthly_report_cover_collision import avoid_cover_logo_collision

NS = '''xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
 xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"'''
EMU = 914400


def title_box(text='Synthetic Facility', *, width=3.25 * EMU):
    return parse_xml(f'''<w:p {NS}><w:r><w:drawing><wp:anchor simplePos="0">
      <wp:positionH relativeFrom="page"><wp:posOffset>{EMU}</wp:posOffset></wp:positionH>
      <wp:positionV relativeFrom="page"><wp:posOffset>{EMU}</wp:posOffset></wp:positionV>
      <wp:extent cx="{int(width)}" cy="{2 * EMU}"/>
      <w:txbxContent><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:txbxContent>
    </wp:anchor></w:drawing></w:r></w:p>''')


def logo_box(*, x=4 * EMU, y=EMU, width=2 * EMU, height=EMU, crop=False, relative='page'):
    root = parse_xml(f'''<w:p {NS}><w:r><w:drawing><wp:anchor simplePos="0">
      <wp:positionH relativeFrom="{relative}"><wp:posOffset>{int(x)}</wp:posOffset></wp:positionH>
      <wp:positionV relativeFrom="page"><wp:posOffset>{int(y)}</wp:posOffset></wp:positionV>
      <wp:extent cx="{int(width)}" cy="{int(height)}"/>
      <pic:pic><pic:blipFill><a:blip/>{'<a:srcRect l="10000"/>' if crop else ''}</pic:blipFill>
      <pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{int(width)}" cy="{int(height)}"/></a:xfrm></pic:spPr>
      </pic:pic></wp:anchor></w:drawing></w:r></w:p>''')
    return root, next(root.iter(qn('a:blip')))


def bounds(root):
    frame = next(root.iter(qn('wp:anchor')))
    x = int(frame.find(qn('wp:positionH')).find(qn('wp:posOffset')).text)
    y = int(frame.find(qn('wp:positionV')).find(qn('wp:posOffset')).text)
    extent = frame.find(qn('wp:extent'))
    return x, y, x + int(extent.get('cx')), y + int(extent.get('cy'))


def test_selected_client_logo_moves_inside_its_original_box_without_hiding_title():
    title = title_box()
    logo, node = logo_box()
    before = bounds(logo)
    assert avoid_cover_logo_collision((title,), (node,), 'Synthetic Facility')
    after = bounds(logo)
    assert before[0] <= after[0] < after[2] <= before[2]
    assert before[1] <= after[1] < after[3] <= before[3]
    assert after[0] > bounds(title)[2]
    assert (after[2] - after[0]) / (after[3] - after[1]) == pytest.approx(2, abs=.0001)
    assert ''.join(title.itertext()).endswith('Synthetic Facility')
    assert len(list(logo.iter(qn('a:blip')))) == 1


@pytest.mark.parametrize('kind', ['unselected', 'other_title', 'crop', 'relative', 'no_room', 'no_overlap'])
def test_unproved_or_noncolliding_cover_art_is_not_changed(kind):
    title = title_box(width=5 * EMU if kind == 'no_room' else 3.25 * EMU)
    logo, node = logo_box(crop=kind == 'crop', relative='margin' if kind == 'relative' else 'page',
                          x=6 * EMU if kind == 'no_overlap' else 4 * EMU)
    before = bytes(logo.xml, 'utf8')
    selected = () if kind == 'unselected' else (node,)
    name = 'Another Facility' if kind == 'other_title' else 'Synthetic Facility'
    assert not avoid_cover_logo_collision((title,), selected, name)
    assert bytes(logo.xml, 'utf8') == before


def test_native_assembly_repairs_only_the_bound_current_client_logo(tmp_path):
    from dataclasses import replace
    from hashlib import sha256
    from io import BytesIO
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.shared import Inches
    from PIL import Image
    from app.monthly_report_import import inspect_docx, read_import_image
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_native_layout import build_native_docx
    from test_monthly_report_cover_title_fit import textbox_cover_source

    path, draft = textbox_cover_source(tmp_path, 'Synthetic Facility')
    doc = Document(path)
    data = BytesIO()
    Image.new('RGB', (400, 200), 'blue').save(data, format='PNG')
    paragraph = doc.add_paragraph()
    shape = paragraph.add_run().add_picture(BytesIO(data.getvalue()), width=Inches(2))
    frame = shape._inline
    frame.tag = qn('wp:anchor')
    frame.set('simplePos', '0')
    for position, offset in (('H', 4.5 * EMU), ('V', EMU)):
        item = OxmlElement('wp:position' + position)
        item.set('relativeFrom', 'page')
        value = OxmlElement('wp:posOffset')
        value.text = str(int(offset))
        item.append(value)
        frame.insert(0 if position == 'H' else 1, item)
    doc.element.body.remove(paragraph._p)
    doc.element.body.insert(1, paragraph._p)
    doc.save(path)
    inspection = inspect_docx(path)
    item = next(item for item in inspection.items if item.kind == 'image')
    image = read_import_image(path, item)
    reference = sha256(image.data).hexdigest() + '.' + image.extension
    logo = ResolvedBlock('client_logo', 'This month', asset_hashes=(reference,),
                         references=(f'docx:{inspection.sha256}:{item.id}',))
    draft = replace(draft, blocks=(*draft.blocks, logo))
    original = path.read_bytes()
    output = build_native_docx(draft, path, master=True, asset_loader={reference: image.data}.__getitem__)
    result = Document(BytesIO(output))
    output_title = next(p._p for p in result.paragraphs if 'Synthetic Facility' in ''.join(p._p.itertext()))
    output_logo = next(p._p for p in result.paragraphs if list(p._p.iter(qn('a:blip'))))
    assert bounds(output_logo)[0] > bounds(output_title)[2]
    assert path.read_bytes() == original
