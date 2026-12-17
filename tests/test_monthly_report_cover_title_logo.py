"""Exercise the two-representation native cover without private documents."""
import unittest
from copy import deepcopy

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

from app.monthly_report_cover_title_logo import reserve_title_for_client_logo

NS = '''xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
 xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
 xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
 xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"
 xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"
 xmlns:v="urn:schemas-microsoft-com:vml"'''
TITLE = 'Synthetic Hospital With A Long Facility Name'


def alternate(*, text='', x=797357, y=2077517, cx=5991149, cy=1610074,
              h='page', v='page', picture=False):
    h_vml = 'page' if h == 'page' else 'text'
    v_vml = 'page' if v == 'page' else 'text'
    text_content = f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>' if text else ''
    img = '<w:p><w:r><w:drawing><a:blip/><a:srcRect l="0"/></w:drawing></w:r></w:p>' if picture else ''
    return parse_xml(f'''<mc:AlternateContent {NS}>
      <mc:Choice Requires="wps"><w:drawing><wp:anchor simplePos="0">
        <wp:positionH relativeFrom="{h}"><wp:posOffset>{x}</wp:posOffset></wp:positionH>
        <wp:positionV relativeFrom="{v}"><wp:posOffset>{y}</wp:posOffset></wp:positionV>
        <wp:extent cx="{cx}" cy="{cy}"/><wps:wsp><wps:txbx><w:txbxContent>
        {text_content}{img}</w:txbxContent></wps:txbx><wps:bodyPr lIns="91440"/>
        </wps:wsp></wp:anchor></w:drawing></mc:Choice>
      <mc:Fallback><w:pict><v:shape style="position:absolute;margin-left:{x/12700:.2f}pt;
        margin-top:{y/12700:.2f}pt;width:{cx/12700:.2f}pt;height:{cy/12700:.2f}pt;
        mso-position-horizontal-relative:{h_vml};mso-position-vertical-relative:{v_vml}">
        <v:textbox><w:txbxContent>{text_content}{img}</w:txbxContent></v:textbox>
      </v:shape></w:pict></mc:Fallback></mc:AlternateContent>''')


def example():
    document = Document()
    root = document.add_paragraph()._p
    title = alternate(text=TITLE)
    logo = alternate(x=4176321, y=1104937, cx=2859741, cy=923365,
                     h='column', v='paragraph', picture=True)
    root.append(title)
    root.append(logo)
    nodes = tuple(logo.iter(qn('a:blip')))
    return document, root, title, logo, nodes


class CoverLogoTitleTests(unittest.TestCase):
    def apply(self, root, nodes, *, fit_allowed=True):
        fitted = []
        changed = reserve_title_for_client_logo(
            (root,), nodes, TITLE, widths=lambda p: (450, 450),
            can_fit=lambda p, title, available: fit_allowed and available > 200,
            fit=lambda p, title: fitted.append(p))
        return changed, fitted

    def test_both_word_representations_reserve_logo_space(self):
        _, root, title, logo, nodes = example()
        original_logo = etree.tostring(logo)
        changed, fitted = self.apply(root, nodes)
        self.assertTrue(changed)
        self.assertEqual(len(fitted), 2)
        self.assertEqual(etree.tostring(logo), original_logo)
        offsets = [int(p.find(qn('w:pPr')).find(qn('w:ind')).get(qn('w:right')))
                   for p in fitted]
        self.assertEqual(offsets[0], offsets[1])
        self.assertGreater(offsets[0], 0)
        self.assertEqual(len([p for p in title.iter(qn('w:t')) if p.text == TITLE]), 2)

    def test_unselected_or_unmeasurable_text_is_not_changed(self):
        _, root, _, _, nodes = example()
        original = etree.tostring(root)
        self.assertFalse(self.apply(root, ())[0])
        self.assertFalse(self.apply(root, nodes, fit_allowed=False)[0])
        self.assertEqual(etree.tostring(root), original)

    def test_different_fallback_geometry_is_not_changed(self):
        _, root, _, logo, nodes = example()
        shape = next(logo.iter('{urn:schemas-microsoft-com:vml}shape'))
        shape.set('style', shape.get('style').replace('margin-left:328.84pt', 'margin-left:100.00pt'))
        original = etree.tostring(root)
        self.assertFalse(self.apply(root, nodes)[0])
        self.assertEqual(etree.tostring(root), original)

    def test_identical_duplicate_word_defaults_are_accepted(self):
        _, root, title, _, nodes = example()
        shape = next(title.iter('{urn:schemas-microsoft-com:vml}shape'))
        shape.set('style', shape.get('style') + ';mso-width-percent:0;mso-width-percent:0')
        self.assertTrue(self.apply(root, nodes)[0])

    def test_conflicting_duplicate_geometry_is_not_changed(self):
        _, root, title, _, nodes = example()
        shape = next(title.iter('{urn:schemas-microsoft-com:vml}shape'))
        shape.set('style', shape.get('style') + ';margin-left:1pt')
        original = etree.tostring(root)
        self.assertFalse(self.apply(root, nodes)[0])
        self.assertEqual(etree.tostring(root), original)

    def test_fallback_title_must_match_the_choice(self):
        _, root, title, _, nodes = example()
        fallback_text = list(title.iter(qn('w:t')))[1]
        fallback_text.text = 'Another facility'
        original = etree.tostring(root)
        self.assertFalse(self.apply(root, nodes)[0])
        self.assertEqual(etree.tostring(root), original)

    def test_duplicate_client_logo_is_not_guessed(self):
        _, root, _, logo, nodes = example()
        duplicate = deepcopy(logo)
        root.append(duplicate)
        selected = nodes + tuple(duplicate.iter(qn('a:blip')))
        original = etree.tostring(root)
        self.assertFalse(self.apply(root, selected)[0])
        self.assertEqual(etree.tostring(root), original)

    def test_non_single_column_is_not_guessed(self):
        document, root, _, _, nodes = example()
        section = document.element.body.find(qn('w:sectPr'))
        columns = section.find(qn('w:cols'))
        columns.set(qn('w:num'), '2')
        self.assertFalse(self.apply(root, nodes)[0])


if __name__ == '__main__':
    unittest.main()
