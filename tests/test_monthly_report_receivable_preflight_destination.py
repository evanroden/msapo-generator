"""Bare AR amounts are blocked by the preflight every output route uses (Refs #458).

#1248 taught `table_has_pricing` and the text gate that bare financial
headings ("Balance", "Payments") are money inside the Accounts Receivable
destination. Preflight must pass that destination, or a currency-free AR
balance reaches Word, PDF and previews.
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
        rows=(("Synthetic North", "Unit 4", "Balance 98765.43"),))),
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


def _assert_all_routes_blocked(draft, block_key):
    assert any(c.block_key == block_key for c in _pricing(draft))
    loader = lambda ref: b""
    calls = (
        lambda: assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=loader),
        lambda: generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                                asset_loader=loader),
        lambda: preview_report(draft, asset_loader=loader),
        lambda: section_preview_docx(draft, AR.key, asset_loader=loader),
    )
    for call in calls:
        # An unrelated validation error is not evidence of monetary protection.
        with pytest.raises(ValueError, match="(?i)pricing|non.financial"):
            call()


@pytest.mark.parametrize("route", ROUTES)
def test_bare_ar_amount_blocks_preflight_and_output(route):
    draft = ROUTES[route]()
    _assert_all_routes_blocked(draft, draft.blocks[0].key)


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


def _word_text(raw):
    with ZipFile(BytesIO(raw)) as archive:
        assert all(CANARY.encode() not in archive.read(n) for n in archive.namelist())
        parts = []
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                root = ElementTree.fromstring(archive.read(name))
                parts.extend("".join(t.text or "" for t in p.iter()
                                     if t.tag.endswith("}t"))
                             for p in root.iter() if p.tag.endswith("}p"))
    text = " ".join(" ".join(parts).split())
    assert CANARY not in text
    return text


def _pdf_text(raw):
    assert raw
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        assert len(doc) > 0
        for page in doc:
            # Force an actual render of every generated page as well as text
            # extraction. The existing artwork tests check marker pixels.
            assert page.get_pixmap().width > 0
        text = " ".join(" ".join(p.get_text() for p in doc).split())
    assert CANARY not in text
    return text


@pytest.mark.parametrize("mode", ("status_only", "empty", "excluded", "omitted_block"))
@requires_libreoffice
def test_same_month_saved_ar_refusal_and_permitted_output(monkeypatch, tmp_path, mode):
    """Do not turn a saved price into output, even after a report-only exclusion."""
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
    _assert_all_routes_blocked(restored.draft, "accounts_receivable_notes")

    if mode == "excluded":
        revised = report_only_sections(restored.draft, {AR.key: False})
        assert revised.blocks == original.blocks
    elif mode == "omitted_block":
        revised = replace(restored.draft, blocks=(
            original.blocks[0], replace(original.blocks[1], source="Omit")))
        assert revised.blocks[1].text == original.blocks[1].text
    else:
        revised = replace(restored.draft, blocks=(
            original.blocks[0], _ar_notes(AR_STATUS if mode == "status_only" else "")))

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
    texts = [_word_text(package.docx), _pdf_text(package.pdf)]
    # The reviewer-facing preview is the private ticket PDF, which keeps the
    # text layer; the downloadable preview is deliberately flattened (#1369).
    preview = preview_report(draft, ticket_only=True)
    texts.append(_pdf_text(preview.pdf))
    for text in texts:
        assert "83 psi" in text and "4 of 5 items" in text
        if mode == "status_only":
            assert "Balance check: 83 psi" in text
            assert "Payments were received for 4 of 5 items" in text
        else:
            assert "Payments were received" not in text
        if mode == "excluded":
            assert AR.title not in text

    if mode == "status_only":
        section = _word_text(section_preview_docx(draft, AR.key))
        assert "Balance check: 83 psi" in section
        assert "Payments were received for 4 of 5 items" in section
    elif mode == "excluded":
        with pytest.raises(ValueError, match="existing report section"):
            section_preview_docx(draft, AR.key)
    else:
        section = _word_text(section_preview_docx(draft, AR.key))
        assert "Payments were received" not in section

    assert library.load_snapshot(*identity) == reopened
    assert library.load_snapshot_version(*identity, 1).draft == original


def test_generation_cleanup_cannot_unmask_a_bare_ar_amount():
    # #1378 cleans control characters before final generation, not before
    # saving. A price made contiguous by cleanup must still fail the gate.
    draft = _draft(_ar_notes("Balance: 98765.\x0e43"))
    original = draft.fingerprint
    with pytest.raises(ValueError, match="(?i)pricing|non.financial"):
        generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert draft.fingerprint == original
    assert draft.blocks[0].text == "Balance: 98765.\x0e43"

