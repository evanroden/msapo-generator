"""Accounts Receivable may show what ENFRA bills the client; no other section may (Refs #458).

Owner decision, 11 December 2026: the section's figures are ENFRA's own billing
amounts, already invoiced to the client. Bank details and vendor-invoice totals
stay out of it, and the price check of every other section is unchanged.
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
from app.monthly_report_guided import client_table_draft
from app.monthly_report_model import (
    BlockSpec, ColumnSpec, ReportDraft, ReportPeriod, ReportTable, ResolvedBlock,
    SectionSpec, optional_sections, synthetic_profiles,
)
from app.monthly_report_preview import preview_report, section_preview_docx

AR = optional_sections()[0]
AMOUNT = "98765.43"
CONTROL = "Pump 204 remained at 83 psi. Completed 4 of 5 items."
AR_STATUS = ("Balance check: 83 psi on the north header.\n"
             "Payments were received for 4 of 5 items.")


def _draft(*blocks, section=AR):
    profile = synthetic_profiles()[0]
    return ReportDraft(profile, ReportPeriod(2026, 9), "Synthetic Editor", (section,), blocks)


def _ar_notes(text):
    return ResolvedBlock("accounts_receivable_notes", "This month", text=text)


def _ar_tables(*tables):
    return _draft(ResolvedBlock("accounts_receivable", "This month", extra_tables=tables))


def _primary_schema_balance(kind="text"):
    schema = replace(AR.blocks[0], columns=(
        ColumnSpec("facility", "Facility"), ColumnSpec("balance", "Balance due", type=kind)))
    return _draft(ResolvedBlock("accounts_receivable", "This month",
                                rows=(("Synthetic North", AMOUNT),)),
                  section=replace(AR, blocks=(schema, AR.blocks[1])))


ROUTES = {
    "notes": lambda: _draft(_ar_notes(f"Balance due: ${AMOUNT}")),
    "notes_without_currency": lambda: _draft(_ar_notes(f"Balance: {AMOUNT}")),
    "primary_table": lambda: _draft(ResolvedBlock(
        "accounts_receivable", "This month",
        rows=(("Synthetic North", "Invoice INV-7", f"Open, ${AMOUNT} due"),))),
    "primary_schema": _primary_schema_balance,
    "currency_column": lambda: _primary_schema_balance("currency"),
    "extra_table": lambda: _ar_tables(
        ReportTable(("Invoice", "Invoice amount", "31-60 days"), (("INV-7", AMOUNT, AMOUNT),))),
    "total_row": lambda: _ar_tables(
        ReportTable(("Invoice", "Amount"), (("INV-7", AMOUNT), ("Total", AMOUNT)))),
    "folded_table": lambda: _ar_tables(
        ReportTable(("Facility", "Balance due"), (("Synthetic North", "TBD"),)),
        ReportTable((), (("Synthetic South", AMOUNT),))),
}


def _pricing(draft):
    return [c for c in preflight(draft) if c.code == "pricing" and c.blocking]


def _assert_all_routes_blocked(draft, message):
    loader = lambda ref: b""
    calls = (
        lambda: assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint,
                              asset_loader=loader),
        lambda: generate_report(draft, acknowledged_fingerprint=draft.fingerprint,
                                asset_loader=loader),
        lambda: preview_report(draft, asset_loader=loader),
        lambda: section_preview_docx(draft, draft.sections[0].key, asset_loader=loader),
    )
    for call in calls:
        # An unrelated validation error is not evidence of monetary protection.
        with pytest.raises(ValueError, match=message):
            call()


def _word_text(raw):
    with ZipFile(BytesIO(raw)) as archive:
        parts = []
        for name in archive.namelist():
            if name.startswith("word/") and name.endswith(".xml"):
                root = ElementTree.fromstring(archive.read(name))
                parts.extend("".join(t.text or "" for t in p.iter()
                                     if t.tag.endswith("}t"))
                             for p in root.iter() if p.tag.endswith("}p"))
    return " ".join(" ".join(parts).split())


def _pdf_text(raw):
    assert raw
    with pymupdf.open(stream=raw, filetype="pdf") as doc:
        assert len(doc) > 0
        for page in doc:
            # Force an actual render of every generated page as well as text
            # extraction. The existing artwork tests check marker pixels.
            assert page.get_pixmap().width > 0
        return " ".join(" ".join(p.get_text() for p in doc).split())


@pytest.mark.parametrize("route", ROUTES)
def test_billed_amounts_print_from_every_typed_route(route):
    draft = ROUTES[route]()
    assert not _pricing(draft)
    printed = _word_text(assemble_docx(draft, acknowledged_fingerprint=draft.fingerprint))
    assert printed.count(AMOUNT) == sum(
        value.count(AMOUNT) for block in draft.blocks for value in (
            block.text, *(cell for row in block.rows for cell in row),
            *(cell for table in block.extra_tables for row in table.rows for cell in row)))
    assert AMOUNT in _word_text(section_preview_docx(draft, AR.key))


@pytest.mark.parametrize("route", ROUTES)
def test_editing_a_saved_report_keeps_the_amount_columns(route):
    """Opening a report for editing removes price columns from every other section."""
    draft = ROUTES[route]()
    assert client_table_draft(draft) == (draft, ())


def test_the_page_keeps_typed_amounts_and_asks_for_no_correction(monkeypatch, tmp_path):
    from test_monthly_report_ui import monthly
    from test_monthly_report_upload_ui import current_draft

    app = monthly(monkeypatch, tmp_path)
    draft = current_draft(app)
    typed = (*ROUTES["extra_table"]().blocks, *ROUTES["notes"]().blocks)
    key = next(k for k, v in app.session_state.filtered_state.items()
               if k.startswith("report_guided_") and k.endswith("_draft") and v == draft)
    app.session_state[key] = replace(draft, sections=(*draft.sections, AR), blocks=(*draft.blocks, *typed))
    app.run()
    assert not app.exception
    kept = {block.key: block for block in current_draft(app).blocks}
    for block in typed:
        assert (kept[block.key].text, kept[block.key].extra_tables) == (block.text, block.extra_tables)
    messages = [item.value for item in (*app.error, *app.warning, *app.info, *app.caption)]
    assert any("type the amounts in this section" in message for message in messages)
    assert not any("pricing" in message.lower() or "price columns" in message.lower() for message in messages)


@pytest.mark.parametrize("block", [
    ResolvedBlock("activity_summary", "This month", text=f"Balance due: ${AMOUNT}"),
    ResolvedBlock("activity_summary", "This month", extra_tables=(
        ReportTable(("Invoice", "Balance due"), (("INV-7", AMOUNT),)),)),
    # A name that only resembles the section's own fields is no exception.
    ResolvedBlock("accounts_receivable_summary", "This month", text=f"Invoice total: ${AMOUNT}"),
], ids=("text", "table", "lookalike"))
def test_the_same_amounts_stay_out_of_every_other_section(block):
    section = SectionSpec("activity", "2", "Synthetic activity", (BlockSpec(block.key, "rich_text"),))
    draft = _draft(block, section=section)
    assert {c.block_key for c in _pricing(draft)} == {block.key}
    _assert_all_routes_blocked(draft, "(?i)remove pricing")
    working, removed = client_table_draft(draft)
    assert removed == (("Balance due",) if block.extra_tables else ())
    assert not any(AMOUNT in cell for b in working.blocks for t in b.extra_tables
                   for row in t.rows for cell in row)


BANK = "Remit to bank account number 000123456789."


@pytest.mark.parametrize("draft", [
    _draft(_ar_notes(BANK)),
    _ar_tables(ReportTable(("Invoice", "Bank account number"), (("INV-7", "000123456789"),))),
], ids=("notes", "table"))
def test_bank_details_stay_out_of_receivables(draft):
    assert _pricing(draft)
    _assert_all_routes_blocked(draft, "bank or remittance")


PLACES = ("notes", "caption", "row", "table")


def _picture():
    from hashlib import sha256
    raw = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 60, 40), False)
    raw.clear_with(200)
    raw = raw.tobytes("png")
    return sha256(raw).hexdigest() + ".png", raw


def _balances(currency="", vendor=None, wording=("Invoice INV-7", "Vendor invoice V-12")):
    """One balance in every typed place of the section; `vendor` names the place that shows a vendor's."""
    from app.monthly_report_asset_review import approve_all_assets

    invoice = {place: wording[place == vendor] for place in PLACES}
    amount = {place: f"{currency}{number}250.00" for number, place in enumerate(PLACES, 1)}
    picture = _picture()[0]
    return _draft(
        ResolvedBlock("accounts_receivable", "This month",
                      rows=(("Synthetic North", invoice["row"], "Balance " + amount["row"]),),
                      extra_tables=(ReportTable(("Item", "Balance"), ((invoice["table"], amount["table"]),)),)),
        approve_all_assets(replace(
            _ar_notes(f"{invoice['notes']} balance: {amount['notes']}"), asset_hashes=(picture,),
            asset_captions=(f"{invoice['caption']} balance: {amount['caption']}",)))), tuple(amount.values())


@requires_libreoffice
@pytest.mark.parametrize("currency,wording", (
    ("", ("Invoice INV-7", "Vendor invoice V-12")),
    ("$", ("ENFRA invoice INV-7 for subcontractor labor", "Vendor Synthetic Mechanical invoice V-12")),
), ids=("plain_number", "with_currency_and_named_vendor"))
def test_a_reopened_report_prints_every_client_balance_and_no_vendors(monkeypatch, tmp_path, currency, wording):
    from app import monthly_report_library as library

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    pictures = dict([_picture()])
    revision = 0

    def reopened(draft):
        nonlocal revision
        revision = library.save_snapshot(draft, expected_revision=revision, assets=tuple(pictures.items()),
                                         entered_editor="Synthetic reviewer").revision
        saved = library.load_snapshot(draft.profile.contract, draft.profile.key, draft.period).draft
        assert saved == draft
        return saved

    client, amounts = _balances(currency, wording=wording)
    client = reopened(client)
    assert not _pricing(client)
    package = generate_report(client, acknowledged_fingerprint=client.fingerprint, asset_loader=pictures.get)
    assert package.docx and package.pdf, package.pdf_error
    for text in (_word_text(package.docx), _pdf_text(package.pdf),
                 _pdf_text(preview_report(client, asset_loader=pictures.get, ticket_only=True).pdf),
                 _word_text(section_preview_docx(client, AR.key, asset_loader=pictures.get))):
        assert [text.count(amount) for amount in amounts] == [1] * len(PLACES)
    for place in PLACES:
        vendor = reopened(_balances(currency, vendor=place, wording=wording)[0])
        assert {c.block_key for c in _pricing(vendor)} == {
            "accounts_receivable" if place in ("row", "table") else "accounts_receivable_notes"}
        _assert_all_routes_blocked(vendor, "vendor invoice")


VENDOR_AMOUNTS = {
    "total": _ar_notes("Vendor invoice V-12 total: $1,250.00"),
    "total_without_currency": _ar_notes("Vendor invoice V-12 total 1250"),
    "paid": _ar_notes("Vendor invoice V-12, paid 1250.00 on 12/05/2026"),
    "bare_number": _ar_notes("Supplier bill V-12 (1,250.00) is open"),
    "curly_apostrophe": _ar_notes("Vendor\u2019s invoice V-12: 1,250.00"),
    "plural": _ar_notes("Subcontractors' invoices, balance due: $90"),
    "from_the_vendor": _ar_notes("The invoice from the vendor has a balance of 90"),
    "next_line": _ar_notes("Vendor invoices\nV-12: 1,250.00"),
    "named_vendor": _ar_notes("Vendor Synthetic Mechanical invoice V-12 total: $1,250.00"),
    "from_a_named_vendor": _ar_notes("Invoice V-12 from vendor Synthetic Mechanical: 1,250.00"),
    "labeled_lines": _ar_notes("Vendor: Synthetic Mechanical\nInvoice: V-12\nTotal: 1,250.00"),
    "row": ResolvedBlock("accounts_receivable", "This month",
                         rows=(("Synthetic North", "Supplier invoice V-12", "1250.00"),)),
    "named_row": ResolvedBlock("accounts_receivable", "This month",
                               rows=(("Synthetic North", "Vendor Synthetic Mechanical V-12", "1250.00"),)),
    **{name: ResolvedBlock("accounts_receivable", "This month", extra_tables=(ReportTable(columns, rows),))
       for name, columns, rows in (
           ("invoice_heading", ("Vendor invoice", "Amount"), (("V-12", "1250"),)),
           ("vendor_heading", ("Invoice", "Vendor", "Balance"), (("V-12", "Synthetic Mechanical", "1250"),)),
           ("aging_heading", ("Item", "31-60 days"), (("Vendor invoice V-12", "1250"),)),
           ("group_row", ("Item", "Amount"), (("Vendor invoices", ""), ("V-12", "1250.00"))),
           ("joined_heading", ("Invoice", "Vendor / Supplier", "Balance"), (("V-12", "Synthetic Mechanical", "1250"),)),
           ("heading_in_a_row", (), (("Invoice", "Vendor", "Balance"), ("V-12", "Synthetic Mechanical", "1,250.00"))),
           ("label_in_a_row", ("Item", "Detail"), (("Vendor", "Synthetic Mechanical"), ("Invoice", "V-12"),
                                                   ("Balance", "1,250.00"))),
       )},
}


@pytest.mark.parametrize("name", VENDOR_AMOUNTS)
def test_an_amount_beside_a_vendor_invoice_stays_out_of_receivables(name):
    draft = _draft(VENDOR_AMOUNTS[name])
    assert _pricing(draft)
    _assert_all_routes_blocked(draft, "vendor invoice")


@pytest.mark.parametrize("text", [
    "Balance check: 83 psi on the north header.",
    "Payments were received for 4 of 5 items.",
    "Vendor invoice V-12 is under review.",
    "Vendor invoice V-12, PO 123456, paid 12/05/2026; 3 of 4 lines approved.",
    "Vendor invoices 30-60 days: 2. Subcontractor invoice V-1250.00 is due 2027-01-15.",
    "Supplier invoice V-12 covers 1,250 hours and a pump at 2.50 gpm.",
])
def test_ar_status_and_technical_text_is_not_blocked(text):
    assert not _pricing(_draft(_ar_notes(text)))
    row = ResolvedBlock("accounts_receivable", "This month", rows=(("Synthetic North", "Status", text),))
    assert not _pricing(_draft(row))


def test_bare_balance_outside_ar_keeps_existing_behavior():
    section = SectionSpec("activity", "2", "Synthetic activity",
                          (BlockSpec("activity_summary", "rich_text"),))
    assert not _pricing(_draft(ResolvedBlock("activity_summary", "This month",
                                             text="Water balance: 98765.43 gallons"), section=section))


@pytest.mark.parametrize("mode", ("amounts", "status_only", "empty", "excluded", "omitted_block"))
@requires_libreoffice
def test_saved_receivable_amounts_print_until_they_are_taken_out(monkeypatch, tmp_path, mode):
    from app import monthly_report_library as library
    from app.monthly_report_section_control import report_only_sections

    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path / "data"))
    activity = SectionSpec("activity", "2", "Activity",
                           (BlockSpec("activity_summary", "rich_text"),))
    original = _draft(ResolvedBlock("activity_summary", "This month", text=CONTROL),
                      _ar_notes("Balance: " + AMOUNT))
    original = replace(original, sections=(activity, AR))
    identity = (original.profile.contract, original.profile.key, original.period)
    first = library.save_snapshot(original, expected_revision=0,
                                  entered_editor="Synthetic reviewer")
    restored = library.load_snapshot(*identity)
    assert restored.draft == original

    if mode == "amounts":
        revised = original
    elif mode == "excluded":
        revised = report_only_sections(restored.draft, {AR.key: False})
        assert revised.blocks == original.blocks
    elif mode == "omitted_block":
        revised = replace(restored.draft, blocks=(
            original.blocks[0], replace(original.blocks[1], source="Omit")))
        assert revised.blocks[1].text == original.blocks[1].text
    else:
        revised = replace(restored.draft, blocks=(
            original.blocks[0], _ar_notes(AR_STATUS if mode == "status_only" else "")))
    if mode != "amounts":
        second = library.save_snapshot(revised, expected_revision=first.revision,
                                       entered_editor="Synthetic reviewer")
        assert second.revision == 2
    reopened = library.load_snapshot(*identity)
    assert reopened.draft == revised
    assert library.load_snapshot_version(*identity, 1).draft == original
    draft = reopened.draft
    assert not _pricing(draft)

    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    texts = [_word_text(package.docx), _pdf_text(package.pdf)]
    # The reviewer-facing preview is the private ticket PDF, which keeps the
    # text layer; the downloadable preview is deliberately flattened (#1369).
    texts.append(_pdf_text(preview_report(draft, ticket_only=True).pdf))
    if mode == "excluded":
        with pytest.raises(ValueError, match="existing report section"):
            section_preview_docx(draft, AR.key)
        assert all(AR.title not in text for text in texts)
    else:
        texts.append(CONTROL + " " + _word_text(section_preview_docx(draft, AR.key)))
    for text in texts:
        assert "Pump 204 remained at 83 psi" in text and "4 of 5 items" in text
        assert (AMOUNT in text) == (mode == "amounts")
        for line in AR_STATUS.splitlines():
            assert (line in text) == (mode == "status_only")

    assert library.load_snapshot(*identity) == reopened


def test_generation_cleanup_cannot_unmask_bank_details():
    # #1378 cleans control characters before final generation, not before
    # saving. A number made contiguous by cleanup must still fail the gate.
    text = "Remit to bank account number 0001\x0e23456789."
    draft = _draft(_ar_notes(text))
    original = draft.fingerprint
    with pytest.raises(ValueError, match="bank or remittance"):
        generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert draft.fingerprint == original
    assert draft.blocks[0].text == text
