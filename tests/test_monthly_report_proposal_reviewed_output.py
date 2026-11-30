"""F15b: reviewed decisions survive storage and price-free real exports."""
from dataclasses import replace
from datetime import date
from io import BytesIO
from zipfile import ZipFile

from docx import Document
import pymupdf as fitz
import pytest
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library, pdf_converter
from app.monthly_report_docx import assemble_docx
from app.monthly_report_followups import confirmation, problems, report_text
from app.monthly_report_model import ReportPeriod
from app.monthly_report_setup import new_month_draft
from app.monthly_report_source_details import correct_source_details
from app.monthly_report_sources import source_bytes
from app.monthly_report_structured_uploads import native_update
from test_proposal_import_decision_evidence import _content, _draft, FOLLOWUP_APP
from tests.conftest import requires_libreoffice


SCOPE = "Inspect 17 valves at 83 psi; reference SYN-Q714; submitted 2026-09-15"
PRICE = "87,654.32"


@requires_libreoffice
@pytest.mark.parametrize("source_status,source_decision,reviewed_status", [
    ("Pending", "Declined", "not_confirmed"),
    ("", "", "not_confirmed"),
    ("Pending", "Declined", "declined"),
])
def test_reviewed_quote_decision_survives_reopen_and_price_free_word_pdf(
        tmp_path, monkeypatch, source_status, source_decision, reviewed_status):
    profile, original, content = _content(
        tmp_path, monkeypatch, ("Scope", "Status", "Decision", "Cost"),
        ((SCOPE, source_status, source_decision, "$" + PRICE),))
    corrected = correct_source_details(
        content.source, profile, date(2026, 9, 15), profile.facilities[0].key)
    content = replace(content, source=corrected)
    block = native_update((content,), "proposals")
    prior = _draft(profile, block, corrected)
    library.save_snapshot(prior, expected_revision=0)
    prior = library.load_snapshot(profile.contract, profile.key, prior.period).draft
    current = new_month_draft(prior, ReportPeriod(2026, 10))
    item, = current.follow_ups
    assert item.status == "not_confirmed"
    assert not item.reviewed_fingerprint
    assert problems(item, current)
    assert SCOPE in item.text and PRICE not in item.text

    review = AppTest.from_string(FOLLOWUP_APP, default_timeout=20)
    review.session_state["draft"] = current
    review.run()
    assert not review.exception
    if reviewed_status == "declined":
        next(b for b in review.button if b.label == "Update proposal").click().run()
        next(w for w in review.radio if w.label == "Proposal decision").set_value("declined").run()
        next(b for b in review.button if b.label == "Confirm update").click().run()
    else:
        next(b for b in review.button if b.label == "Confirm unchanged").click().run()
    assert not review.exception
    confirmed = review.session_state["draft"]
    chosen, = confirmed.follow_ups
    assert chosen.status == reviewed_status
    assert (chosen.key, chosen.text, chosen.references) == (item.key, item.text, item.references)
    assert chosen.reviewed_fingerprint == confirmation(chosen, confirmed.period)
    assert not problems(chosen, confirmed)
    library.save_snapshot(confirmed, expected_revision=0)
    reopened = library.load_snapshot(profile.contract, profile.key, confirmed.period).draft
    assert reopened.follow_ups == (chosen,)

    # The decision persists, but each new reporting month requires its own review.
    following = new_month_draft(reopened, ReportPeriod(2026, 11))
    final, = following.follow_ups
    assert (final.key, final.text, final.status, final.references) == (
        chosen.key, chosen.text, reviewed_status, chosen.references)
    assert not final.reviewed_fingerprint
    final = replace(final, reviewed_fingerprint=confirmation(final, following.period))
    following = replace(following, follow_ups=(final,))
    raw = assemble_docx(following, acknowledged_fingerprint=following.fingerprint)
    expected = report_text(final)
    assert expected.startswith("Declined —" if reviewed_status == "declined" else "Not confirmed —")
    word = "\n".join(p.text for p in Document(BytesIO(raw)).paragraphs)
    assert word.count(expected) == 1
    assert SCOPE in word
    with ZipFile(BytesIO(raw)) as package:
        for name in package.namelist():
            if name.endswith((".xml", ".rels")):
                part = package.read(name)
                assert PRICE.encode() not in part, name
                assert b"87654.32" not in part, name
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    docx_path = tmp_path / "f15b-reviewed.docx"
    docx_path.write_bytes(raw)
    pdf_path = pdf_converter.convert_to_pdf(docx_path)
    with fitz.open(pdf_path) as pdf:
        assert len(pdf) > 0
        text = " ".join(" ".join(page.get_text().split()) for page in pdf)
        assert text.count(" ".join(expected.split())) == 1
        assert SCOPE in text
        for page in pdf:
            assert PRICE not in page.get_text()
            assert "87654.32" not in page.get_text()
    assert source_bytes(profile, corrected) == original
    assert library.load_snapshot(profile.contract, profile.key, prior.period).draft == prior
