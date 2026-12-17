"""Real page-boundary shapes for an isolated current landscape chart."""
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import shutil
import subprocess
import tempfile
import unittest

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.text.paragraph import Paragraph
from lxml import etree
from PIL import Image

from app.monthly_report_native_organization_balance import balance_organization


def example():
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Inches(11), Inches(8.5)
    section.left_margin, section.right_margin = Pt(73), Pt(54)
    section.top_margin, section.bottom_margin = Pt(19), Pt(0)
    section.header_distance, section.footer_distance = Pt(21.6), Pt(21.6)
    preceding = document.add_paragraph('Previous section')
    preceding._p.get_or_add_pPr().append(OxmlElement('w:sectPr'))
    picture = BytesIO()
    Image.new('RGB', (1280, 720), 'blue').save(picture, format='PNG')
    paragraph = document.add_paragraph()
    paragraph.paragraph_format.line_spacing = 1
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.add_run().add_picture(BytesIO(picture.getvalue()), width=Pt(665))
    following = document.add_paragraph()
    following.paragraph_format.page_break_before = True
    plan = SimpleNamespace(owner={paragraph._p: 0}, regions=(object(),))
    return document, paragraph._p, following._p, plan, picture.getvalue()


class LandscapeChartTests(unittest.TestCase):
    def test_isolated_current_chart_is_enlarged_and_centered_without_changing_pixels(self):
        document, root, following, plan, source = example()
        frame = next(root.iter(qn('wp:inline')))
        before = int(frame.find(qn('wp:extent')).get('cx'))
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        extent = frame.find(qn('wp:extent'))
        self.assertGreater(int(extent.get('cx')), before)
        self.assertAlmostEqual(int(extent.get('cx')) / 12700, 700, places=1)
        self.assertAlmostEqual(int(extent.get('cx')) / int(extent.get('cy')), 1280 / 720, places=3)
        self.assertEqual(root.getprevious().tag, qn('w:p'))
        spacing = root.getprevious().find(qn('w:pPr')).find(qn('w:spacing'))
        self.assertEqual(spacing.get(qn('w:lineRule')), 'exact')
        self.assertGreater(int(spacing.get(qn('w:line'))), 0)
        self.assertIs(root.getnext(), following)
        blip = next(root.iter(qn('a:blip')))
        self.assertEqual(document.part.rels[blip.get(qn('r:embed'))].target_part.blob, source)

    def test_only_explicit_current_chart_nodes_are_changed(self):
        document, root, _, plan, _ = example()
        before = etree.tostring(root)
        balance_organization(document, plan, (root,), ())
        self.assertEqual(etree.tostring(root), before)

    def test_next_page_can_contain_a_procedure(self):
        document, root, following, plan, _ = example()
        following.addnext(OxmlElement('w:p'))
        run = OxmlElement('w:r')
        text = OxmlElement('w:t'); text.text = 'Next page procedure'
        run.append(text); following.append(run)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        self.assertAlmostEqual(int(next(root.iter(qn('wp:extent'))).get('cx')) / 12700, 700, places=1)
        self.assertEqual(text.text, 'Next page procedure')

    def test_inherited_header_keeps_its_extra_vertical_allowance(self):
        bare, bare_root, _, bare_plan, _ = example()
        with_header, root, _, plan, _ = example()
        with_header.sections[-1].header.paragraphs[0].text = 'Synthetic header'
        balance_organization(bare, bare_plan, (bare_root,), (), landscape_charts=(bare_root,))
        balance_organization(with_header, plan, (root,), (), landscape_charts=(root,))
        def spacer(node):
            return int(node.getprevious().find(qn('w:pPr')).find(qn('w:spacing')).get(qn('w:line')))
        self.assertGreater(spacer(bare_root), spacer(root))

    def test_unequal_margins_leave_equal_physical_page_edges(self):
        document, root, _, plan, _ = example()
        document.sections[-1].left_margin, document.sections[-1].right_margin = Pt(144), Pt(36)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        paragraph = Paragraph(root, document._body)
        self.assertAlmostEqual(paragraph.paragraph_format.left_indent.pt + 144, 36)
        self.assertAlmostEqual(paragraph.paragraph_format.right_indent.pt + 36, 36)

    def test_authored_or_inherited_page_break_is_not_separated_from_chart(self):
        for inherited in (False, True):
            with self.subTest(inherited=inherited):
                document, root, _, plan, _ = example()
                paragraph = Paragraph(root, document._body)
                if inherited:
                    style = document.styles.add_style('Break chart', WD_STYLE_TYPE.PARAGRAPH)
                    style.paragraph_format.page_break_before = True
                    paragraph.style = style
                else:
                    paragraph.paragraph_format.page_break_before = True
                before = etree.tostring(root)
                previous = root.getprevious()
                balance_organization(document, plan, (root,), (), landscape_charts=(root,))
                self.assertEqual(etree.tostring(root), before)
                self.assertIs(root.getprevious(), previous)

    def test_portrait_chart_with_break_keeps_existing_centering(self):
        document, root, _, plan, _ = example()
        section = document.sections[-1]
        section.page_width, section.page_height = Inches(8.5), Inches(11)
        paragraph = Paragraph(root, document._body)
        paragraph.paragraph_format.page_break_before = True
        frame = next(root.iter(qn('wp:inline')))
        extent = frame.find(qn('wp:extent'))
        inner = frame.find('.//' + qn('pic:spPr') + '/' + qn('a:xfrm') + '/' + qn('a:ext'))
        for item in (extent, inner):
            item.set('cx', str(400 * 12700))
            item.set('cy', str(225 * 12700))
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        self.assertEqual(paragraph.alignment, WD_ALIGN_PARAGRAPH.CENTER)
        self.assertGreater(paragraph.paragraph_format.space_before.pt, 0)

    @unittest.skipUnless(shutil.which('libreoffice') and importlib.util.find_spec('pymupdf'),
                         'PDF renderer is unavailable')
    def test_real_pdf_centers_the_picture_on_its_page(self):
        import pymupdf as fitz
        document, root, _, plan, _ = example()
        document.add_paragraph('Following page')
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        with tempfile.TemporaryDirectory(prefix='landscape-chart-') as directory:
            folder = Path(directory)
            path = folder / 'chart.docx'
            document.save(path)
            command = ['libreoffice', '-env:UserInstallation=' + (folder / 'office').as_uri(),
                       '--headless', '--convert-to', 'pdf', '--outdir', str(folder), str(path)]
            completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
            self.assertEqual(completed.returncode, 0)
            with fitz.open(folder / 'chart.pdf') as pdf:
                self.assertGreaterEqual(len(pdf), 2)
                page = pdf[1]
                pictures = [item for item in page.get_text('dict')['blocks'] if item['type'] == 1]
                self.assertEqual(len(pictures), 1)
                left, top, right, bottom = pictures[0]['bbox']
                self.assertGreater(right - left, page.rect.width * .85)
                self.assertLess(abs(left - (page.rect.width - right)), 3)
                self.assertLess(abs(top - (page.rect.height - bottom)), 25)

    @unittest.skipUnless(shutil.which('libreoffice') and importlib.util.find_spec('pymupdf'),
                         'PDF renderer is unavailable')
    def test_real_pdf_keeps_wide_chart_inside_page_with_unequal_margins(self):
        import pymupdf as fitz
        document, root, _, plan, _ = example()
        document.sections[-1].left_margin, document.sections[-1].right_margin = Pt(144), Pt(36)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        with tempfile.TemporaryDirectory(prefix='unequal-chart-') as directory:
            folder = Path(directory)
            path = folder / 'chart.docx'
            document.save(path)
            completed = subprocess.run(
                ['libreoffice', '-env:UserInstallation=' + (folder / 'office').as_uri(),
                 '--headless', '--convert-to', 'pdf', '--outdir', str(folder), str(path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
            self.assertEqual(completed.returncode, 0)
            with fitz.open(folder / 'chart.pdf') as pdf:
                page = pdf[1]
                pictures = [item for item in page.get_text('dict')['blocks'] if item['type'] == 1]
                self.assertEqual(len(pictures), 1)
                left, _, right, _ = pictures[0]['bbox']
                self.assertGreater(left, 20)
                self.assertLess(right, page.rect.width - 20)
                self.assertLess(abs(left - (page.rect.width - right)), 3)

    def test_continuous_section_is_not_moved(self):
        document, root, _, plan, _ = example()
        kind = OxmlElement('w:type')
        kind.set(qn('w:val'), 'continuous')
        document.element.body.find(qn('w:sectPr')).insert(0, kind)
        before = etree.tostring(root)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        self.assertEqual(etree.tostring(root), before)

    def test_unrelated_following_content_is_not_moved(self):
        document, root, following, plan, _ = example()
        following.pPr.remove(following.pPr.find(qn('w:pageBreakBefore')))
        before = etree.tostring(root)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        self.assertEqual(etree.tostring(root), before)

    def test_cropped_picture_is_not_resized(self):
        document, root, _, plan, _ = example()
        fill = next(root.iter(qn('pic:blipFill')))
        fill.append(OxmlElement('a:srcRect'))
        before = etree.tostring(root)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        self.assertEqual(etree.tostring(root), before)

    def test_authored_text_is_not_moved(self):
        document, root, _, plan, _ = example()
        run = OxmlElement('w:r')
        text = OxmlElement('w:t'); text.text = 'Caption'
        run.append(text); root.append(run)
        before = etree.tostring(root)
        balance_organization(document, plan, (root,), (), landscape_charts=(root,))
        self.assertEqual(etree.tostring(root), before)


if __name__ == '__main__':
    unittest.main()
