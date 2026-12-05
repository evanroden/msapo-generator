"""Native output: reviewer text belongs to its own source heading, even if empty."""
from dataclasses import replace
from io import BytesIO

from docx import Document
import pymupdf
import pytest

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report
from app.monthly_report_model import OrgChartNode, ResolvedBlock, ReportPeriod
from tests.conftest import requires_libreoffice
from tests.test_monthly_auth01_auth02_auth03_output_roundtrip import _activity
from tests.test_monthly_report_start_import import report_file, save_start, start_app


ACTIVITY = "September 2026 synthetic pump inspection completed."
EQUIPMENT = "Synthetic QA reviewed equipment issue context for this invented facility."
TRAINING = "Synthetic QA reviewed training evidence for this invented facility."
HEADINGS = ("2 Monthly Activity Summary", "8 Equipment Performance Issues",
            "11 Training Summary")


@requires_libreoffice
@pytest.mark.parametrize("populated", [False, True], ids=["empty", "populated"])
def test_native_reviewer_text_stays_under_own_heading(monkeypatch, tmp_path, populated):
    path = report_file(tmp_path, activity=(ACTIVITY,), contact=True)
    source = Document(path)
    placeholder = "Synthetic unreviewed section placeholder."
    for heading in HEADINGS[1:]:
        source.add_heading(heading, level=1)
        if populated:
            source.add_paragraph(placeholder)
    for paragraph in source.paragraphs:
        if paragraph.style.name == "Heading 1":
            paragraph.paragraph_format.page_break_before = True
    source.save(path)
    original = path.read_bytes()

    imported = save_start(start_app(monkeypatch, tmp_path, path))
    assert imported.period == ReportPeriod(2026, 9)
    # Monthly activity prose starts fresh; the reviewer enters it below.
    assert _activity(imported) is None or _activity(imported).text != ACTIVITY
    contacts = next(b for b in imported.blocks if b.key == "contact_matrix")
    assert contacts.extra_tables[0].rows == (("Site lead", "Synthetic Contact"),)
    values = {
        "activity_summary": ACTIVITY,
        "org_chart": "Synthetic QA reviewed organization context for this invented facility.",
        "equipment_issues": EQUIPMENT,
        "training_summary": TRAINING,
    }
    blocks = list(imported.blocks)
    for key, value in values.items():
        index = next((i for i, b in enumerate(blocks) if b.key == key), None)
        block = blocks[index] if index is not None else ResolvedBlock(key, "This month")
        block = replace(block, text=value)
        if key == "org_chart":
            block = replace(block, org_nodes=(OrgChartNode("lead", "Synthetic Lead", "Lead"),))
        if index is None:
            blocks.append(block)
        else:
            blocks[index] = block
    ready = replace(imported, blocks=tuple(blocks), sections=tuple(
        replace(s, included=True) if s.key in ("activity", "issues", "training", "organization") else s
        for s in imported.sections))
    assert not [check for check in preflight(ready) if check.blocking]
    saved = library.save_snapshot(ready, expected_revision=0, entered_editor="Synthetic reviewer")
    reopened = library.load_snapshot(ready.profile.contract, ready.profile.key, ready.period)
    assert reopened == saved
    assert next(b for b in reopened.draft.blocks if b.key == "contact_matrix") == contacts
    package = generate_report(reopened.draft, acknowledged_fingerprint=reopened.draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error

    word = Document(BytesIO(package.docx))
    paragraphs = [p.text for p in word.paragraphs if p.text.strip()]
    expected = (ACTIVITY, EQUIPMENT, TRAINING)
    for heading, value in zip(HEADINGS, expected):
        assert paragraphs.count(heading) == 1
        assert paragraphs.count(value) == 1
    positions = [paragraphs.index(heading) for heading in HEADINGS]
    assert positions == sorted(positions)
    for i, value in enumerate(expected):
        region = paragraphs[positions[i] + 1:positions[i + 1] if i < 2 else len(paragraphs)]
        assert value in region, (HEADINGS[i], region)
        assert not any(other in region for other in expected if other != value)
    assert placeholder not in "\n".join(paragraphs)
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        pages = [" ".join(page.get_text().split()) for page in pdf]
        for heading, value in zip(HEADINGS, expected):
            matching = [page for page in pages if heading in page]
            assert len(matching) == 1, heading
            assert value in matching[0], (heading, matching[0])
            assert sum(page.count(value) for page in pages) == 1
            assert not any(other in matching[0] for other in expected if other != value)
        assert not any(placeholder in page for page in pages)
    assert library.imported_original(ready.profile.contract, ready.profile.key).read_bytes() == original
    assert path.read_bytes() == original
