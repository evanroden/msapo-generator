"""Package/pixel checks only. Inspect every PDF page separately. Synthetic data only."""
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO
import json,hashlib
from lxml import etree
from app.image_open import open_image
import pymupdf as fitz
from docx import Document
import argparse
parser=argparse.ArgumentParser()
parser.add_argument('sources',type=Path)
parser.add_argument('prior',type=Path)
parser.add_argument('fresh',type=Path)
parser.add_argument('--native-contacts',action='store_true')
args=parser.parse_args()
root,fresh=args.prior,args.fresh
first='A-native-contact.docx' if args.native_contacts else 'A-north.docx'
second='B-native-contact.docx' if args.native_contacts else 'B-north.docx'
with ZipFile(root/'ordinary-output.docx') as a,ZipFile(fresh/'ordinary-output.docx') as b:
 assert a.namelist()==b.namelist()
 assert all(a.read(n)==b.read(n) for n in a.namelist())
 parts=len(a.namelist());xml=etree.fromstring(a.read('word/document.xml'))
 ns={'a':'http://schemas.openxmlformats.org/drawingml/2006/main'}
 assert len(xml.findall('.//a:blip',ns))==4
 def pixels(raw):
  with open_image(BytesIO(raw), formats=("PNG",)) as source:
   im=source.convert('RGB');return im.size,hashlib.sha256(im.tobytes()).hexdigest()
 media=[pixels(a.read(n)) for n in a.namelist() if n.startswith('word/media/')]
 with ZipFile(args.sources/second) as z:
  wanted=[pixels(z.read(n)) for n in z.namelist() if n.startswith('word/media/')]
 with ZipFile(args.sources/first) as z:
  unwanted=[pixels(z.read(n)) for n in z.namelist() if n.startswith('word/media/')]
 assert len(media)==4 and set(media)==set(wanted) and not set(media)&set(unwanted)
 doc=Document(root/'ordinary-output.docx');tables=[tuple(tuple(c.text for c in r.cells) for r in t.rows) for t in doc.tables]
 if args.native_contacts:
  assert len(tables)==2 and tables[0][1]==('Demo North','TEST Engineer','Invented Contact','202-555-0199','test@example.invalid')
  assert tables[1][1]==('Demo North','TEST Engineer','Invented Contact','202-555-0100','test@example.invalid')
 manual='TEST ONLY - manually retained September inspection.'
 assert '\n'.join(p.text for p in doc.paragraphs).count(manual)==1
pa,pb=fitz.open(root/'ordinary-output.pdf'),fitz.open(fresh/'ordinary-output.pdf')
assert len(pa)==len(pb)==4
assert all(x.get_pixmap().samples==y.get_pixmap().samples for x,y in zip(pa,pb))
assert ''.join(p.get_text() for p in pa).count(manual)==1
result=dict(package_parts=parts,pdf_pages=4,all_package_parts_exact=True,all_pdf_pixels_exact=True,four_decoded_images_exact=True,four_drawing_occurrences=True,old_images_absent=True,edited_prior_row_exact=args.native_contacts,incoming_independent_row_retained=args.native_contacts,manual_activity_once=True,native_contact_geometry=args.native_contacts)
(root/'checks.json').write_text(json.dumps(result,indent=2));print(result)
