"""Cross-process deterministic source construction without live application writes."""
from io import BytesIO
from pathlib import Path
import hashlib
import json
import subprocess
import sys

from docx import Document
import pymupdf
from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.qa_monthly_host_deterministic import (
    canonical_docx, canonical_pdf, deterministic_noise, stable_pdf_bytes,
)


def _sample():
    doc = Document()
    doc.add_paragraph('Synthetic report. No customer data.')
    image = deterministic_noise((220, 130), 24, ordinal=0).convert('RGB')
    jpeg = BytesIO()
    image.save(jpeg, format='JPEG')
    doc.add_picture(BytesIO(jpeg.getvalue()))
    out = BytesIO()
    doc.save(out)
    word = canonical_docx(out.getvalue())
    pdf = pymupdf.open()
    pdf.new_page().insert_text((40, 50), 'Invented data')
    raw = canonical_pdf(stable_pdf_bytes(pdf.tobytes))
    with pymupdf.open(stream=raw, filetype='pdf') as reopened:
        assert len(reopened) == 1 and 'Invented data' in reopened[0].get_text()
    assert Document(BytesIO(word)).paragraphs[0].text == 'Synthetic report. No customer data.'
    return {'docx': hashlib.sha256(word).hexdigest(), 'pdf': hashlib.sha256(raw).hexdigest()}


def test_synthetic_docx_pdf_repeatable_and_still_reopen():
    assert _sample() == _sample()


def test_seed_distinguishes_images_without_random_process_state():
    one = deterministic_noise((40, 30), 24, ordinal=0).tobytes()
    assert one == deterministic_noise((40, 30), 24, ordinal=0).tobytes()
    assert one != deterministic_noise((40, 30), 24, ordinal=1).tobytes()


def test_process_independence_and_no_customer_files():
    path = str(Path(__file__).resolve().parents[1])
    code = '''
import hashlib,io,json,sys
sys.path.insert(0,sys.argv[1])
from docx import Document
import pymupdf
from scripts.qa_monthly_host_deterministic import canonical_docx,canonical_pdf,deterministic_noise,stable_pdf_bytes
a=Document(); a.add_paragraph('synthetic'); b=io.BytesIO();a.save(b)
p=pymupdf.open();p.new_page().insert_text((40,50),'invented')
print(json.dumps({'word':hashlib.sha256(canonical_docx(b.getvalue())).hexdigest(),'pdf':hashlib.sha256(canonical_pdf(stable_pdf_bytes(p.tobytes))).hexdigest(),'noise':hashlib.sha256(deterministic_noise((100,80),24,ordinal=0).tobytes()).hexdigest()}))
'''
    results = [subprocess.check_output([sys.executable, '-c', code, path], text=True) for _ in range(2)]
    assert json.loads(results[0]) == json.loads(results[1])


@pytest.mark.parametrize('first_id', [
    b'(abcdefghijklmnop)',
    br'(abcdefghijklmno\))',
    br'(aC`aN!}\027u\)\302\251\047l\302\233)',
])
def test_literal_first_id_is_accepted_and_canonicalized(first_id):
    """A first ID may stay literal across every save of the same document."""
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40, 50), 'Invented data')
        pdf.xref_set_key(-1, 'ID', '[<00000000000000000000000000000000><FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF>]')
        hex_pdf = pdf.tobytes(no_new_id=True)
    original = b'/ID[<00000000000000000000000000000000><FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF>]'
    literal = b'/ID[' + first_id + b'<FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF>]'
    assert hex_pdf.count(original) == 1
    # This is a classic PDF trailer, after all xref offsets. Its only changed
    # length is in the trailer; MuPDF must still be able to open it unrepaired.
    literal_pdf = hex_pdf.replace(original, literal)
    with pymupdf.open(stream=literal_pdf, filetype='pdf') as reopened:
        assert not reopened.is_repaired and 'Invented data' in reopened[0].get_text()
    saves = []
    def literal_save():
        saves.append(True)
        return literal_pdf
    assert stable_pdf_bytes(literal_save) == literal_pdf and len(saves) == 1
    normalized = canonical_pdf(literal_pdf)
    assert normalized == canonical_pdf(hex_pdf)
    with pymupdf.open(stream=normalized, filetype='pdf') as reopened:
        assert not reopened.is_repaired and 'Invented data' in reopened[0].get_text()


def test_invalid_or_absent_trailer_id_is_still_rejected():
    with pymupdf.open() as pdf:
        pdf.new_page()
        absent = pdf.tobytes(no_new_id=True)
        pdf.xref_set_key(-1, 'ID', '[(short)<FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF>]')
        short = pdf.tobytes(no_new_id=True)
    for invalid in (b'not a pdf', absent, short):
        with pytest.raises(ValueError, match='exactly one trailer ID pair'):
            canonical_pdf(invalid)
        with pytest.raises(ValueError, match='exactly one trailer ID pair'):
            stable_pdf_bytes(lambda: invalid, attempts=2)


def test_many_real_saves_all_canonicalize():
    pdf = pymupdf.open()
    pdf.new_page().insert_text((40, 50), "Invented data")
    first = canonical_pdf(stable_pdf_bytes(pdf.tobytes))
    assert all(canonical_pdf(stable_pdf_bytes(pdf.tobytes)) == first for _ in range(400))
