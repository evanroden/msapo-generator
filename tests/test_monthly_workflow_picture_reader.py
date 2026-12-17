"""Local, bounded detection of clearly titled outage workflow pictures."""
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile
import shutil
import tempfile
import unittest

from PIL import Image, ImageDraw, ImageFont

from app.monthly_report_workflow_picture_reader import _heading, recognize, slot_from_heading


def item(identity, part):
    return SimpleNamespace(id=identity, kind='image', part='word/document.xml', section='organization',
                           image_role='', suggested_slot='org_chart', image_part=part,
                           image_width=1280, image_height=720)


class WorkflowPictureReaderTests(unittest.TestCase):
    def test_workflow_ocr_rejects_unapproved_image_decoders(self):
        raw = BytesIO()
        Image.new('RGB', (400, 200), 'white').save(raw, format='EPS')
        Image.init()
        _, accept = Image.OPEN['EPS']
        def forbidden(*args, **kwargs):
            raise AssertionError('The EPS decoder must not be selected')
        with patch('app.monthly_report_workflow_picture_reader.shutil.which', return_value='tesseract'):
            with patch.dict(Image.OPEN, {'EPS': (forbidden, accept)}):
                self.assertEqual(_heading(raw.getvalue()), '')

    def test_explicit_day_and_non_business_headings_do_not_collide(self):
        self.assertEqual(slot_from_heading('WORKFLOW 1 | Repairs + Outages During Business Hours'),
                         'business_hours_workflow')
        self.assertEqual(slot_from_heading('WORKFLOW 2 | Outages During Non-Business Hours'),
                         'after_hours_workflow')
        for heading in ('WORKFLOW 1 Outages Business Hours and After Hours',
                        'WORKFLOW 1 Outages Non-Business Hours',
                        'A note about WORKFLOW 1 Outages Business Hours',
                        'WORKFLOW 2 Business Hours', 'Organization chart'):
            self.assertEqual(slot_from_heading(heading), '')

    def test_unique_headings_bind_to_the_exact_source_and_ambiguous_ones_do_not(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'source.docx'
            with ZipFile(path, 'w') as doc:
                doc.writestr('word/media/day.png', b'day')
                doc.writestr('word/media/night.png', b'night')
            inspection = SimpleNamespace(sha256=sha256(path.read_bytes()).hexdigest(),
                items=(item('d', 'word/media/day.png'), item('n', 'word/media/night.png')))
            labels = {b'day': 'WORKFLOW 1 Repairs Business Hours',
                      b'night': 'WORKFLOW 2 Outages Non-Business Hours'}
            with patch('app.monthly_report_workflow_picture_reader._heading', side_effect=labels.get):
                self.assertEqual(recognize(path, inspection, verify=True),
                                 {'d': 'business_hours_workflow', 'n': 'after_hours_workflow'})
                inspection.sha256 = '0' * 64
                self.assertEqual(recognize(path, inspection, verify=True), {})

            inspection.sha256 = sha256(path.read_bytes()).hexdigest()
            labels[b'night'] = 'WORKFLOW 1 Outages Business Hours'
            from app.monthly_report_workflow_picture_reader import _scan
            _scan.cache_clear()
            with patch('app.monthly_report_workflow_picture_reader._heading', side_effect=labels.get):
                self.assertEqual(recognize(path, inspection, verify=True), {})

    @unittest.skipUnless(shutil.which('tesseract') and
                         Path('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf').exists(),
                         'Local OCR or its test font is unavailable')
    def test_local_ocr_reads_headings_from_pixels(self):
        font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf', 30)
        for title, expected in (
                ('WORKFLOW 1 | Repairs and Outages During Business Hours', 'business_hours_workflow'),
                ('WORKFLOW 2 | Outages During Non-Business Hours', 'after_hours_workflow')):
            image = Image.new('RGB', (1280, 720), 'white')
            ImageDraw.Draw(image).text((30, 30), title, font=font, fill='black')
            data = BytesIO(); image.save(data, format='PNG')
            self.assertEqual(slot_from_heading(_heading(data.getvalue())), expected)


if __name__ == '__main__':
    unittest.main()
