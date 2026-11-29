"""Invented picture-only four-slot sources. No real report or network access."""
from io import BytesIO
from pathlib import Path
import sys

from docx import Document
from docx.shared import Inches
from PIL import Image, ImageDraw

from app.monthly_report_model import default_sections

SLOTS = ('org_chart', 'business_hours_workflow', 'after_hours_workflow', 'contact_matrix')
LABELS = ('organization chart', 'daytime outage procedure',
          'after-hours outage procedure', 'facility contact page')


def build_sources(output):
    """Create fresh sources, refusing any preexisting destination files.

    Picture labels are pixels, not paragraph captions: mixed text/image
    blocks are intentionally ineligible for finite picture-only recovery.
    Incoming B has no Activity, to isolate preservation of manual Activity.
    Roles must be deliberately assigned in the ordinary import UI.
    """
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    destinations = tuple(output / (revision + '-north.docx') for revision in ('A', 'B'))
    if any(path.exists() for path in destinations):
        raise FileExistsError('Use a fresh output directory; sources are never overwritten')
    for revision, color, path in zip(('A', 'B'), ('navy', 'maroon'), destinations):
        doc = Document()
        doc.add_heading('Demo North', 0)
        doc.add_paragraph('September 2026')
        doc.add_paragraph('TEST ONLY - all content invented.')
        for section in default_sections():
            doc.add_heading(section.title, 1)
            if section.key == 'organization':
                for index, label in enumerate(LABELS):
                    image = Image.new('RGB', (1000, 500), 'white')
                    draw = ImageDraw.Draw(image)
                    draw.rectangle((8, 8, 992, 492), outline=color, width=10)
                    draw.text((40, 70), 'TEST ONLY - ' + label, fill=color, font_size=30)
                    draw.text((40, 150), 'Revision ' + revision + ' / slot ' + str(index + 1),
                              fill=color, font_size=30)
                    draw.rectangle((80 + index * 140, 260, 180 + index * 140, 380), fill=color)
                    stream = BytesIO()
                    image.save(stream, format='PNG')
                    stream.seek(0)
                    doc.add_picture(stream, width=Inches(6))
            elif section.key == 'activity' and revision == 'A':
                doc.add_paragraph('September 2026: TEST ONLY invented source inspection.')
        doc.save(path)
    return destinations


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: qa_four_slot_recovery_fixture.py OUTPUT')
    for path in build_sources(sys.argv[1]):
        print(path)
