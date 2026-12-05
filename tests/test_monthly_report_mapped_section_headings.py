"""Synthetic coverage for adjacent unfamiliar source headings."""
from dataclasses import replace
from io import BytesIO

from docx import Document

from app import monthly_report_library as library
from app.monthly_report_docx import assemble_docx
from scripts.qa_reference_report_fixture import CONTRACT
from tests.test_monthly_report_1241_codex_findings import (
    _output_ready_next_month, _save, _start_unrecognized_water,
    _unrecognized_water_reference, t1_profile,
)


def test_two_mapped_unknown_headings_produce_one_canonical_section(monkeypatch, tmp_path):
    source = _unrecognized_water_reference(tmp_path)
    document = Document(source)
    anchor = next(p for p in document.paragraphs if p.text == "8 Equipment Performance Issues")
    anchor.insert_paragraph_before("7 OTHER OPERATING NOTES", style="Heading 1")
    anchor.insert_paragraph_before("Synthetic operating details for this month.")
    document.save(source)

    app = _start_unrecognized_water(monkeypatch, tmp_path, source)
    next(c for c in app.selectbox if c.label == "Where should this content appear?").set_value("water").run()
    draft = _output_ready_next_month(_save(app))
    # Water treatment is monthly work: mapping the unknown headings there
    # keeps one canonical section, included fresh — neither source heading
    # nor source monthly text populates the new report.
    assert next(section for section in draft.sections if section.key == "water").included
    water = next(b for b in draft.blocks if b.key == "water_monthly_update")
    assert not water.text
    draft = replace(draft, blocks=tuple(
        replace(b, source="This month", text="No synthetic issues.")
        if b.key == "equipment_issues" else b for b in draft.blocks))
    output = assemble_docx(
        draft, acknowledged_fingerprint=draft.fingerprint,
        asset_loader=lambda ref: library.read_asset(CONTRACT, t1_profile().key, ref))
    text = "\n".join(p.text for p in Document(BytesIO(output)).paragraphs)

    assert text.casefold().count("water treatment reports") == 1
    assert "UTILITY CHEMISTRY REVIEW" not in text
    assert "OTHER OPERATING NOTES" not in text
    assert "Synthetic water treatment results are within range." not in text
    assert "Synthetic operating details for this month." not in text


def test_mapped_monthly_content_offers_no_editor_and_never_returns(monkeypatch, tmp_path):
    source = _unrecognized_water_reference(tmp_path)
    document = Document(source)
    anchor = next(p for p in document.paragraphs if p.text == "8 Equipment Performance Issues")
    anchor.insert_paragraph_before("7 OTHER OPERATING NOTES", style="Heading 1")
    anchor.insert_paragraph_before("Synthetic operating details for this month.")
    document.save(source)

    app = _start_unrecognized_water(monkeypatch, tmp_path, source)
    next(c for c in app.selectbox if c.label == "Where should this content appear?").set_value("water").run()
    next(c for c in app.radio if c.key and c.key.endswith("_section_other_action")).set_value(
        "Edit text or change pictures").run()
    # Monthly work starts fresh: content routed to a monthly section has
    # no populate editor to resurrect it through — the card explains the
    # fresh start instead, and saving still succeeds.
    assert not [c for c in app.text_area if c.label == "Additional report text"]
    assert any("Monthly work starts fresh" in c.value for c in app.caption)
    assert not app.exception
    assert not app.error
    draft = _output_ready_next_month(_save(app))
    draft = replace(draft, blocks=tuple(
        replace(b, source="This month", text="No synthetic issues.")
        if b.key == "equipment_issues" else b for b in draft.blocks))
    output = assemble_docx(
        draft, acknowledged_fingerprint=draft.fingerprint,
        asset_loader=lambda ref: library.read_asset(CONTRACT, t1_profile().key, ref))
    text = "\n".join(p.text for p in Document(BytesIO(output)).paragraphs)

    assert text.casefold().count("water treatment reports") == 1
    assert "UTILITY CHEMISTRY REVIEW" not in text
    assert "OTHER OPERATING NOTES" not in text
    assert "Synthetic water treatment results are within range." not in text
    assert "Synthetic operating details for this month." not in text


def test_mapping_a_partial_source_does_not_infer_other_sections_were_omitted(monkeypatch, tmp_path):
    source = _unrecognized_water_reference(tmp_path)
    document = Document(source)
    for paragraph in tuple(document.paragraphs):
        if paragraph.text in {"4 MBCx Reports", "Synthetic commissioning status is retained for layout coverage."}:
            paragraph._element.getparent().remove(paragraph._element)
    document.save(source)

    app = _start_unrecognized_water(monkeypatch, tmp_path, source)
    next(c for c in app.selectbox if c.label == "Where should this content appear?").set_value("water").run()
    draft = _save(app)

    assert next(section for section in draft.sections if section.key == "water").included
    assert next(section for section in draft.sections if section.key == "mbcx").included
    assert "mbcx" not in draft.omitted_sections
