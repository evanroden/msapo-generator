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
    draft = replace(draft, blocks=tuple(
        replace(b, source="This month", text="No synthetic issues.")
        if b.key == "equipment_issues" else b for b in draft.blocks))
    output = assemble_docx(
        draft, acknowledged_fingerprint=draft.fingerprint,
        asset_loader=lambda ref: library.read_asset(CONTRACT, t1_profile().key, ref))
    text = "\n".join(p.text for p in Document(BytesIO(output)).paragraphs)

    assert text.casefold().count("water treatment reports") == 1
    assert text.count("7 UTILITY CHEMISTRY REVIEW") == 1
    assert text.count("7 OTHER OPERATING NOTES") == 1
    assert text.count("Synthetic water treatment results are within range.") == 1
    assert text.count("Synthetic operating details for this month.") == 1


def test_edited_away_unknown_headings_do_not_return_in_native_output(monkeypatch, tmp_path):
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
    next(c for c in app.text_area if c.label == "Additional report text").set_value(
        "Synthetic water treatment and operating checks were completed.").run()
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
    assert text.count("Synthetic water treatment and operating checks were completed.") == 1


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
