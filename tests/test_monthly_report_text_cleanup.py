"""Template leftovers and bad characters clean themselves; real wording is never dropped."""
from dataclasses import replace
from io import BytesIO

from docx import Document

from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx
from app.monthly_report_model import BlockSpec, ReportDraft, ReportPeriod, ResolvedBlock, SectionSpec, synthetic_profiles
from app.monthly_report_text_cleanup import clean_characters, clean_draft

NOV = ReportPeriod(2026, 11)


def draft(text, **kw):
    section = SectionSpec("activity", "2", "Activity", (BlockSpec("activity_summary", "rich_text"),))
    block = ResolvedBlock("activity_summary", kw.pop("source", "This month"), text=text, **kw)
    return ReportDraft(synthetic_profiles()[0], NOV, "Synthetic reviewer", (section,), (block,))


def codes(d):
    return {c.code for c in preflight(d)}


def test_unfilled_template_lines_are_removed_and_no_check_fires():
    d = draft("Insert image here\nPumps inspected.\nMonth Year summary")
    out, summary = clean_draft(d)
    assert out.blocks[0].text == "Pumps inspected.\n"
    assert "placeholder" not in codes(d) and "cleaned" in summary.note.lower()


def test_generic_phrases_that_could_be_real_wording_still_block():
    assert "placeholder" in codes(draft("The vendor should include a filter plan."))
    assert "placeholder" in codes(draft("Lunch/Learn on boilers."))


def test_unsupported_characters_are_removed_and_valid_text_is_untouched():
    assert clean_characters("Pump\x01 ok\x1f") == "Pump ok"
    assert clean_characters("Tab\there\nnew line, caf\u00e9") == "Tab\there\nnew line, caf\u00e9"
    d = draft("Pump\x01 inspected.")
    assert "text_character" not in codes(d)
    assert clean_draft(d)[0].blocks[0].text == "Pump inspected."


def test_ai_and_omitted_blocks_are_not_edited():
    ai = draft("Insert image here", ai_written=True)
    assert clean_draft(ai)[0] is ai
    omitted = draft("Insert image here", source="Omit")
    assert clean_draft(omitted)[0] is omitted


def test_generated_document_never_carries_the_leftovers():
    d = draft("Insert image here\nPumps inspected\x01 today.")
    document = Document(BytesIO(assemble_docx(d, acknowledged_fingerprint=d.fingerprint)))
    text = "\n".join(p.text for p in document.paragraphs)
    assert "Pumps inspected today." in text and "Insert image" not in text and "\x01" not in text


def test_template_cleanup_keeps_mixed_lines_and_user_identifiers():
    lines = (
        "Example: AHU-TEST-04 was inspected.\n"
        "Author: Name field is verified by the technician.\n"
        "Insert image of pump seal after repair.\n"
        "Month Year column was checked.\n"
        "Technician confirmed X Hours was the meter label.\n"
        "Team Pics folder ID TEST-002 was verified.\n"
        "Café — 漢字 😀\n"
    )
    original = "Insert image here\n" + lines + "Month Year summary"
    d = draft(original)
    cleaned, summary = clean_draft(d)
    assert cleaned.blocks[0].text == lines
    assert d.blocks[0].text == original
    assert summary.blocks == 1
    assert clean_draft(cleaned)[0] is cleaned
    # The existing explicit correction route still sees ambiguous wording.
    assert "placeholder" in codes(d)


def test_template_like_prefix_cannot_erase_a_financial_decision():
    d = draft("Example: vendor invoice total $8,765.43")
    assert clean_draft(d)[0] is d
    assert "pricing" in codes(d)


def test_cleanup_preserves_separators_in_table_cells_and_captions():
    from app.monthly_report_model import ReportTable
    raw = "AHU-01\x0bAHU-02\x1cCafé — 漢字 😀\x07"
    expected = "AHU-01\nAHU-02\nCafé — 漢字 😀"
    d = draft("Equipment checked.", rows=((raw,),), asset_captions=(raw,),
              extra_tables=(ReportTable(columns=("Equipment",), rows=((raw,),)),))
    out, summary = clean_draft(d)
    assert out.blocks[0].rows == ((expected,),)
    assert out.blocks[0].asset_captions == (expected,)
    assert out.blocks[0].extra_tables[0].rows == ((expected,),)
    assert d.blocks[0].rows == ((raw,),)
    assert d.blocks[0].asset_captions == (raw,)
    assert d.blocks[0].extra_tables[0].rows == ((raw,),)
    assert summary.blocks == 1
    assert clean_characters(expected) == expected
    # Exercise the actual Word XML boundary used by table/caption writers.
    word = Document()
    word.add_table(rows=1, cols=1).cell(0, 0).text = out.blocks[0].rows[0][0]
    word.add_paragraph(out.blocks[0].asset_captions[0])
    payload = BytesIO()
    word.save(payload)
    reread = Document(BytesIO(payload.getvalue()))
    assert reread.tables[0].cell(0, 0).text == expected
    assert reread.paragraphs[0].text == expected
