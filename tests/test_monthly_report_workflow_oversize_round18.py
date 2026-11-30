"""Combined workflow acceptance for lawful repair of an oversized report."""
from dataclasses import replace
from io import BytesIO
import re

import pymupdf as fitz
import pytest
from docx import Document

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_followups import output_followups
from app.monthly_report_issues import issue_visibility
from test_monthly_report_followup_integrity import fixture, render
from tests.conftest import requires_libreoffice


@requires_libreoffice
def test_oversize_edit_reopen_and_lawful_reduction_exports_every_included_row(
    monkeypatch, tmp_path,
):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    original = fixture(count=205)
    original = replace(original, sections=tuple(
        replace(section, included=section.key in {"activity", "issues"})
        for section in original.sections
    ))
    activity = "Synthetic inspection completed with all intake filters checked."
    working = replace(original, blocks=tuple(
        replace(block, text=activity) if block.key == "activity_summary" else block
        for block in original.blocks
    ))
    scope = (working.profile.contract, working.profile.key, working.period)
    app = render(working)
    assert not app.exception
    first = "EF-000 isolation confirmed."
    last = "EF-204 obstruction inspected."
    fields = [w for w in app.text_area if w.label == "Issue description"]
    assert 1 <= len(fields) <= 25
    fields[0].set_value(first)
    next(w for w in app.selectbox if w.label == "Issue page").set_value(9).run()
    assert not app.exception
    next(w for w in app.text_area
         if w.label == "Issue description" and "EF-204" in w.value).set_value(last).run()
    assert not app.exception
    working = app.session_state["draft"]
    assert len(working.follow_ups) == 205
    assert working.follow_ups[0].text == first
    assert working.follow_ups[-1].text == last
    original_keys = tuple(item.key for item in working.follow_ups)
    assert len(set(original_keys)) == 205
    assert len(output_followups(working)) == 205
    limits = [c for c in preflight(working) if c.code == "follow_up_limit" and c.blocking]
    assert [c.block_key for c in limits] == ["equipment_issues"]
    with pytest.raises(ValueError, match="200"):
        generate_report(working, acknowledged_fingerprint=working.fingerprint)

    saved = library.save_snapshot(working, expected_revision=0)
    reopened = library.load_snapshot(*scope)
    assert reopened.revision == saved.revision == 1
    assert reopened.draft == working
    assert not render(reopened.draft).exception

    # Explicit, reversible report-only omissions; do not delete original cards
    # or discard the first/last edits to force generation below the limit.
    repaired = reopened.draft
    omitted = original_keys[100:105]
    for key in omitted:
        repaired = issue_visibility(repaired, key, False)
    assert tuple(item.key for item in repaired.follow_ups) == original_keys
    assert len(output_followups(repaired)) == 200
    assert tuple(item.key for item in repaired.follow_ups if not item.included) == omitted
    assert not [c for c in preflight(repaired) if c.blocking]
    second = library.save_snapshot(repaired, expected_revision=saved.revision)
    final = library.load_snapshot(*scope)
    assert final.revision == second.revision == 2
    assert final.draft == repaired
    assert len(final.draft.follow_ups) == 205
    assert next(b for b in final.draft.blocks if b.key == "activity_summary").text == activity
    assert final.draft.follow_ups[0].text == first
    assert final.draft.follow_ups[-1].text == last

    package = generate_report(final.draft, acknowledged_fingerprint=final.draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    doc = Document(BytesIO(package.docx))
    word_text = " ".join("".join(p.xpath(".//w:t/text()"))
                         for p in doc.element.body.xpath(".//w:p"))
    with fitz.open(stream=package.pdf, filetype="pdf") as pdf:
        pdf_text = " ".join(page.get_text() for page in pdf)
    for raw_text in (word_text, pdf_text):
        normalized = " ".join(raw_text.split())
        # Independent, exact row marker counts, not merely a 200-row total.
        assert normalized.count(activity) == 1
        assert normalized.count(first) == normalized.count(last) == 1
        for n in range(205):
            marker = f"EF-{n:03}"
            expected = 0 if 100 <= n < 105 else 1
            assert len(re.findall(r"(?<!\w)" + marker + r"(?!\w)", normalized)) == expected, marker
    assert library.load_snapshot(*scope) == final
