"""AR amounts are permitted output; the same money elsewhere stays blocked (Refs #458).

Owner decision 2026-12-11: Accounts Receivable figures are money ENFRA bills
the client, so bare financial headings ("Balance", "Payments") and amounts
are permitted inside the Accounts Receivable destination on every output
route, while every other section keeps the monetary exclusion.
"""
from dataclasses import replace
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf
import pytest

from tests.conftest import requires_libreoffice
from app.monthly_report_checks import preflight
from app.monthly_report_docx import assemble_docx, generate_report
from app.monthly_report_model import (
    BlockSpec, ColumnSpec, ReportDraft, ReportPeriod, ReportTable, ResolvedBlock,
    SectionSpec, optional_sections, synthetic_profiles,
)
from app.monthly_report_preview import preview_report, section_preview_docx

AR = optional_sections()[0]
CANARY = "98765.43"
CONTROL = "Pump 204 remained at 83 psi. Completed 4 of 5 items."
AR_STATUS = ("Balance check: 83 psi on the north header.\n"
             "Payments were received for 4 of 5 items.")


def _draft(*blocks):
    profile = synthetic_profiles()[0]
    return ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", (AR,), blocks)


def _ar_notes(text):
    return ResolvedBlock("accounts_receivable_notes", "This month", text=text)


def _primary_schema_balance():
    schema = replace(AR.blocks[0], columns=(
        ColumnSpec("facility", "Facility"), ColumnSpec("balance", "Balance")))
    section = replace(AR, blocks=(schema, AR.blocks[1]))
    draft = _draft(ResolvedBlock("accounts_receivable", "This month",
                                rows=(("Synthetic North", CANARY),)))
    return replace(draft, sections=(section,))


ROUTES = {
    "notes": lambda: _draft(_ar_notes("Balance: 98765.43")),
    "primary_table": lambda: _draft(ResolvedBlock(
        "accounts_receivable", "This month",
        rows=(("Synthetic North", "Unit 4", "Open", "INV-9", "98765.43"),))),
    "extra_table": lambda: _draft(ResolvedBlock(
        "accounts_receivable", "This month",
        extra_tables=(ReportTable(("Facility", "Balance"), (("Synthetic North", "98765.43"),)),))),
    "primary_schema": _primary_schema_balance,
    "folded_table": lambda: _draft(ResolvedBlock(
        "accounts_receivable", "This month", extra_tables=(
            ReportTable(("Facility", "Balance"), (("Synthetic North", "TBD"),)),
            ReportTable((), (("Synthetic South", CANARY),)),
        ))),
}


def _pricing(draft):
    return [c for c in preflight(draft) if c.code == "pricing" and c.blocking]


@pytest.mark.parametrize("route", ROUTES)
def test_ar_amount_passes_preflight_and_output(route):
    draft = ROUTES[route]()
    assert not _pricing(draft)
    raw = assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                        asset_loader=lambda ref: b"")
    with ZipFile(BytesIO(raw)) as archive:
        text = " ".join(
            node.text or ""
            for name in archive.namelist()
            if name.startswith("word/") and name.endswith(".xml")
            for node in ElementTree.fromstring(archive.read(name)).iter()
            if node.tag.endswith("}t"))
    assert CANARY in " ".join(text.split())


@pytest.mark.parametrize("text", [
    "Balance check: 83 psi on the north header.",
    "Status only: invoice pending.",
    "Payments were received for 4 of 5 items.",
])
def test_ar_status_and_technical_text_is_not_blocked(text):
    assert not _pricing(_draft(_ar_notes(text)))


def test_bare_balance_outside_ar_keeps_existing_behavior():
    section = SectionSpec("activity", "2", "Synthetic activity",
                          (BlockSpec("activity_summary", "rich_text"),))
    profile = synthetic_profiles()[0]
    draft = ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", (section,),
                        (ResolvedBlock("activity_summary", "This month",
                                       text="Water balance: 98765.43 gallons"),))
    assert not _pricing(draft)


def test_monetary_amount_outside_ar_still_blocks_all_routes():
    section = SectionSpec("activity", "2", "Synthetic activity",
                          (BlockSpec("activity_summary", "rich_text"),))
    profile = synthetic_profiles()[0]
    draft = ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", (section,),
                        (ResolvedBlock("activity_summary", "This month",
                                       text="Invoice balance: $98,765.43"),))
    assert _pricing(draft)
    with pytest.raises(ValueError, match="(?i)pricing|non.financial"):
        assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                      asset_loader=lambda ref: b"")


def _word_text(raw, *, canary=True):
    with ZipFile(BytesIO(raw)) as archive:
        parts = []
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                root = ElementTree.fromstring(archive.read(name))
                parts.extend("".join(t.text or "" for t in p.iter()
                                     if t.tag.endswith("}t"))
                             for p in root.iter() if p.tag.endswith("}p"))
    text = " ".join(" ".join(parts).split())
    assert (CANARY in text) is canary
    return text


def _pdf_text(raw, *, canary=True):
    assert raw
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        assert len(doc) > 0
        for page in doc:
            assert page.get_pixmap().width > 0
        text = " ".join(" ".join(p.get_text() for p in doc).split())
    assert (CANARY in text) is canary
    return text


@pytest.mark.parametrize("mode", ("amount", "empty", "excluded", "omitted_block"))
@requires_libreoffice
def test_same_month_saved_ar_amount_and_permitted_output(monkeypatch, tmp_path, mode):
    """A saved AR amount reaches output; exclusions/omissions still hide it."""
    from app import monthly_report_library as library
    from app.monthly_report_section_control import report_only_sections

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    activity = SectionSpec("activity", "2", "Activity",
                           (BlockSpec("activity_summary", "rich_text"),))
    original = _draft(ResolvedBlock("activity_summary", "This month", text=CONTROL),
                      _ar_notes("Balance: " + CANARY))
    original = replace(original, sections=(activity, AR))
    identity = (original.profile.contract, original.profile.key, original.period)
    first = library.save_snapshot(original, expected_revision=0,
                                  entered_editor="Synthetic reviewer")
    restored = library.load_snapshot(*identity)
    assert restored.draft == original
    assert not _pricing(restored.draft)

    if mode == "excluded":
        revised = report_only_sections(restored.draft, {AR.key: False})
        assert revised.blocks == original.blocks
    elif mode == "omitted_block":
        revised = replace(restored.draft, blocks=(
            original.blocks[0], replace(original.blocks[1], source="Omit")))
        assert revised.blocks[1].text == original.blocks[1].text
    else:
        revised = replace(restored.draft, blocks=(
            original.blocks[0], _ar_notes(
                "Balance: " + CANARY + "\n" + AR_STATUS if mode == "amount" else "")))

    second = library.save_snapshot(revised, expected_revision=first.revision,
                                   entered_editor="Synthetic reviewer")
    reopened = library.load_snapshot(*identity)
    assert reopened.revision == second.revision == 2
    assert reopened.draft == revised
    assert library.load_snapshot_version(*identity, 1).draft == original
    assert not _pricing(reopened.draft)

    draft = reopened.draft
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    show = mode == "amount"
    texts = [_word_text(package.docx, canary=show), _pdf_text(package.pdf, canary=show)]
    preview = preview_report(draft, ticket_only=True)
    texts.append(_pdf_text(preview.pdf, canary=show))
    for text in texts:
        assert "83 psi" in text and "4 of 5 items" in text
        if mode == "amount":
            assert "Balance check: 83 psi" in text
            assert "Payments were received for 4 of 5 items" in text
        else:
            assert "Payments were received" not in text
        if mode == "excluded":
            assert AR.title not in text

    if mode == "amount":
        section = _word_text(section_preview_docx(draft, AR.key))
        assert "Balance check: 83 psi" in section
        assert "Payments were received for 4 of 5 items" in section
    elif mode == "excluded":
        with pytest.raises(ValueError, match="existing report section"):
            section_preview_docx(draft, AR.key)
    else:
        section = _word_text(section_preview_docx(draft, AR.key), canary=False)
        assert "Payments were received" not in section

    assert library.load_snapshot(*identity) == reopened
    assert library.load_snapshot_version(*identity, 1).draft == original


def test_generation_cleanup_keeps_ar_amount_permitted():
    # Cleanup removes control characters before generation; the cleaned AR
    # amount is permitted output, and the saved draft is not mutated.
    draft = _draft(_ar_notes("Balance: 98765.\x0e43"))
    original = draft.fingerprint
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.docx
    assert draft.fingerprint == original
    assert draft.blocks[0].text == "Balance: 98765.\x0e43"
