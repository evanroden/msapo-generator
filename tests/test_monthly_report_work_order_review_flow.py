from dataclasses import asdict, replace
from io import BytesIO
import json

from docx import Document
import pytest

from app import monthly_report_sources as sources, monthly_report_library as library
from app import monthly_report_work_order_review_flow as flow
from app.monthly_report_work_order_review_ui import apply_request
from app.monthly_report_model import Facility, ReportProfile, ReportPeriod, ReportDraft, ResolvedBlock, default_sections

PROFILE = ReportProfile("Synthetic reviewed records", "review-flow", "Two campuses", (
    Facility("north", "Synthetic North", ("North",)), Facility("south", "Synthetic South", ("South",))), scope_type="multi_site")
PERIOD = ReportPeriod(2026, 9)
CSV = b"Work Order,Site,Date,Status,Type,Trade\n0001,North,2026-09-03,Open,PM,HVAC\n0002,South,2026-09-04,Closed,Repair,Electrical\n"


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    return tmp_path


def draft_source(raw=CSV, name="rows.csv", profile=PROFILE):
    content, _ = sources.ingest(profile, name, raw)
    draft = ReportDraft(profile, PERIOD, "Synthetic Editor", default_sections(), (
        ResolvedBlock("work_orders", "This month"), ResolvedBlock("service_calls", "This month"),
        ResolvedBlock("activity_summary", "This month", text="Keep my authored wording.")),
        synthetic=True, sources=(content.source,))
    return draft, content


def stored(draft, content, kind="workorders"):
    bundle = flow.prepare_bundle(draft, content, kind=kind)
    return flow.store_bundle(draft, bundle), bundle


def publish(draft, bundle, **options):
    key = "work_orders" if bundle["kind"] == "workorders" else "service_calls"
    block = next(b for b in draft.blocks if b.key == key)
    return flow.publish_bundle(draft, bundle, expected_revision=flow.revision(bundle),
        expected_block=block.fingerprint, **options)


def test_corrections_survive_snapshot_active_recovery_and_exact_reimport(storage):
    from app import monthly_report_active_work as active
    draft, content = draft_source()
    draft, initial = stored(draft, content)
    row = flow.restored_group(initial, initial["groups"][0]).rows[0]
    revised = flow.change_row(initial, 0, row.key, {"status": "Completed", "trade": "Plumbing"})
    draft = flow.store_bundle(draft, revised, expected_revision=flow.revision(initial))
    library.save_profile(PROFILE, expected_revision=0, actor="Synthetic Editor", confirmed=True)
    library.save_snapshot(draft, expected_revision=0)
    reopened = library.load_snapshot(PROFILE.contract, PROFILE.key, PERIOD).draft
    assert flow.saved_bundle(reopened, content.source.id, "workorders") == revised
    token = "1" * 32
    active.save(token, reopened, expected_revision=0, base_snapshot_revision=1)
    restored = active.load(token, PROFILE.contract, PROFILE.key, PERIOD).draft
    assert restored == reopened
    again, _ = sources.ingest(PROFILE, "rows.csv", CSV)
    assert flow.saved_bundle(restored, again.source.id, "workorders") == revised
    assert sources.source_bytes(PROFILE, content.source) == CSV
    with pytest.raises(library.RevisionConflict):
        library.save_snapshot(replace(restored, prepared_by="Stale editor"), expected_revision=0)


def test_maintenance_review_decisions_are_reversible_and_rebind_receipt(storage):
    raw = b"WO #,Finish Date,Area,Task,Tag,Site,Status,Cost\n00041,2026-09-15,Plant,Check pump,P-41,North,Completed,12\n,,,Additional handwritten note,,,,\n"
    draft, content = draft_source(raw, "reversible-maintenance.csv")
    draft, bundle = stored(draft, content, "maintenance")
    accepted = flow.group_decisions(bundle, 0, omitted=False, omit_unmatched=True, financial=True, layout=True)
    record = flow.restored_group(accepted, accepted["groups"][0])
    assert record.ready_for_inclusion and record.unmatched[0].excluded
    draft = flow.store_bundle(draft, accepted, expected_revision=flow.revision(bundle))
    reversed_decisions = flow.group_decisions(accepted, 0, omitted=False, omit_unmatched=False, financial=False, layout=False)
    record = flow.restored_group(reversed_decisions, reversed_decisions["groups"][0])
    assert not record.unmatched[0].excluded
    assert not record.financial_exclusion_confirmed and not record.native_layout_confirmed
    assert not record.ready_for_inclusion
    assert flow.revision(reversed_decisions) != flow.revision(accepted)
    draft = flow.store_bundle(draft, reversed_decisions, expected_revision=flow.revision(accepted))
    with pytest.raises(ValueError):
        publish(draft, reversed_decisions)

def test_explicit_publication_is_repeat_safe_preserves_manual_content_and_recomputes(storage):
    draft, content = draft_source()
    draft, original = stored(draft, content)
    accepted = publish(draft, original, include_trades=True)
    saved = flow.saved_bundle(accepted, content.source.id, "workorders")
    block = next(b for b in accepted.blocks if b.key == "work_orders")
    assert len(block.extra_tables) == 3
    assert block.extra_tables[1].rows[0][-3:] == ("2", "1", "1")
    assert publish(accepted, saved, include_trades=True) == accepted
    row = flow.restored_group(saved, saved["groups"][0]).rows[0]
    revised = flow.change_row(saved, 0, row.key, {"status": "Completed"})
    corrected = flow.store_bundle(accepted, revised, expected_revision=flow.revision(saved))
    updated = publish(corrected, revised, include_trades=True)
    changed = next(b for b in updated.blocks if b.key == "work_orders")
    assert len(changed.extra_tables) == 3 and changed.extra_tables[1].rows[0][-3:] == ("2", "2", "0")
    assert next(b for b in updated.blocks if b.key == "activity_summary").text == "Keep my authored wording."
    assert accepted.blocks != updated.blocks and draft.blocks != accepted.blocks


def test_manual_table_edits_or_omissions_cannot_be_overwritten(storage):
    draft, content = draft_source()
    draft, initial = stored(draft, content)
    accepted = publish(draft, initial)
    saved = flow.saved_bundle(accepted, content.source.id, "workorders")
    work = next(b for b in accepted.blocks if b.key == "work_orders")
    edited = replace(work, extra_tables=(replace(work.extra_tables[0], rows=(("Manual table",),)), *work.extra_tables[1:]))
    newer = replace(accepted, blocks=tuple(edited if b.key == work.key else b for b in accepted.blocks))
    with pytest.raises(ValueError, match="edited or removed"):
        publish(newer, saved)
    with pytest.raises(ValueError, match="table changed"):
        flow.publish_bundle(newer, saved, expected_revision=flow.revision(saved), expected_block=work.fingerprint)
    omitted = replace(draft, blocks=tuple(replace(b, source="Omit") if b.key == work.key else b for b in draft.blocks))
    with pytest.raises(ValueError, match="deliberately omitted"):
        publish(omitted, initial)


def test_mapping_numeric_dates_and_unresolved_rows_require_explicit_review(storage):
    draft, content = draft_source(b"Ticket,Building,Reported,State,Type\n0003,North,09/04/2026,Done,PM\n", "ambiguous.csv")
    draft, original = stored(draft, content)
    with pytest.raises(ValueError):
        publish(draft, original)
    mapped = flow.remap_group(draft, content, original, 0,
        {"work_order": 0, "site": 1, "work_date": 2, "status": 3, "work_type": 4,
         "completed_date": None, "trade": None}, "MDY")
    fixed = flow.store_bundle(draft, mapped, expected_revision=flow.revision(original))
    result = publish(fixed, mapped)
    table = next(b for b in result.blocks if b.key == "work_orders").extra_tables[0]
    assert table.rows[0][:3] == ("0003", "north", "2026-09-04")
    assert flow.restored_group(mapped, mapped["groups"][0]).original_rows[0][2] == "09/04/2026"


def test_stale_scope_source_and_row_requests_preserve_current_values(storage):
    draft, content = draft_source()
    draft, original = stored(draft, content)
    request = {"scope": flow.scope(draft), "source": content.source.fingerprint,
        "kind": "workorders", "expected": flow.revision(original), "action": "start"}
    assert apply_request(draft, content, request) == draft
    with pytest.raises(ValueError, match="report or source changed"):
        apply_request(replace(draft, period=ReportPeriod(2026, 10)), content, request)
    with pytest.raises(ValueError, match="row review changed"):
        apply_request(draft, content, {**request, "expected": "older"})
    newer_content = replace(content, source=replace(content.source, vendor="Edited source metadata"))
    updated = replace(draft, sources=(newer_content.source,))
    assert flow.saved_bundle(updated, content.source.id, "workorders") is None
    next_review = flow.prepare_bundle(updated, newer_content)
    retained = flow.store_bundle(updated, next_review)
    assert len(retained.source_row_reviews) == 2
    assert json.loads(retained.source_row_reviews[0]) == original


def test_new_month_drops_active_review_receipts_without_changing_history(storage):
    from app.monthly_report_setup import new_month_draft
    draft, content = draft_source()
    draft, bundle = stored(draft, content)
    after = new_month_draft(draft, ReportPeriod(2026, 10))
    assert not after.source_row_reviews and draft.source_row_reviews
    legacy = asdict(replace(draft, source_row_reviews=()))
    legacy.pop("source_row_reviews")
    assert library.draft_from_dict(legacy).fingerprint == replace(draft, source_row_reviews=()).fingerprint


def test_pdf_pages_persist_corrected_rows_and_scans_need_explicit_omission(storage):
    from test_monthly_report_work_order_pdf_review import _mixed_pdf
    draft, content = draft_source(_mixed_pdf(scanned=True), "native.pdf")
    draft, bundle = stored(draft, content)
    assert len(bundle["groups"]) == 3
    with pytest.raises(ValueError, match="unsupported"):
        publish(draft, bundle)
    accepted = flow.group_decisions(bundle, 2, omitted=True)
    draft = flow.store_bundle(draft, accepted, expected_revision=flow.revision(bundle))
    ready = publish(draft, accepted)
    assert sum(len(t.rows) for t in next(b for b in ready.blocks if b.key == "work_orders").extra_tables
               if t.columns[0] == "Work order") == 7
    assert library.draft_from_dict(asdict(ready)) == ready


def test_native_word_rows_retain_original_provenance_through_actual_word_output(storage):
    from test_monthly_report_work_order_docx_review import _normal_document
    stream = BytesIO()
    _normal_document().save(stream)
    raw = stream.getvalue()
    draft, content = draft_source(raw, "native.docx")
    from app.monthly_report_source_scope import correct_scope
    content = replace(content, source=correct_scope(content.source, PROFILE, ("north", "south")))
    draft = replace(draft, sources=(content.source,),
                    sections=tuple(s for s in draft.sections if s.key == "activity"))
    draft, bundle = stored(draft, content)
    result = publish(draft, bundle)
    from app.monthly_report_docx import assemble_docx
    output = assemble_docx(result, acknowledged_fingerprint=result.fingerprint)
    document = Document(BytesIO(output))
    text = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    assert "000071" in text and "000072" in text
    assert text.count("000071") == 1
    assert sources.source_bytes(PROFILE, content.source) == raw


def test_maintenance_rows_are_visible_correctable_and_inserted_without_overwriting_existing_rows(storage):
    raw = b"Work Order Number,Actual Finish,Area,Work Performed,Equipment Tag,Site,State\n000061,2026-09-09,Mechanical,Inspected AHU,AHU-61,South,Closed\n"
    draft, content = draft_source(raw, "maintenance.csv")
    manual = ResolvedBlock("service_calls", "This month", rows=(("MANUAL", "2026-09-01", "Room", "Preserve", ""),))
    draft = replace(draft, blocks=tuple(manual if b.key == manual.key else b for b in draft.blocks))
    draft, bundle = stored(draft, content, "maintenance")
    accepted = publish(draft, bundle)
    block = next(b for b in accepted.blocks if b.key == "service_calls")
    assert block.rows == manual.rows
    assert block.extra_tables[0].rows[0][:3] == ("000061", "2026-09-09", "Synthetic South — Mechanical")
    assert library.draft_from_dict(asdict(accepted)) == accepted


def test_actual_workbook_review_keeps_leading_zeros_and_locale_decisions(storage):
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(("Work Order", "Site", "Date", "Status"))
    wb.active.append(("0007", "North", "09/03/2026", "Open"))
    stream = BytesIO()
    wb.save(stream)
    draft, content = draft_source(stream.getvalue(), "orders.xlsx")
    draft, bundle = stored(draft, content)
    mapped = flow.remap_group(draft, content, bundle, 0,
        {"work_order": 0, "site": 1, "work_date": 2, "status": 3}, "MDY")
    draft = flow.store_bundle(draft, mapped, expected_revision=flow.revision(bundle))
    result = publish(draft, mapped)
    assert next(b for b in result.blocks if b.key == "work_orders").extra_tables[0].rows[0][0] == "0007"


def test_changed_source_details_replace_only_exact_prior_publication(storage):
    draft, content = draft_source()
    draft, first = stored(draft, content)
    accepted = publish(draft, first)
    updated_content = replace(content, source=replace(content.source, vendor="Corrected descriptive metadata"))
    updated = replace(accepted, sources=(updated_content.source,))
    updated, current = stored(updated, updated_content)
    result = publish(updated, current)
    assert len(next(b for b in result.blocks if b.key=="work_orders").extra_tables) == 2


def test_different_overlapping_exports_cannot_double_count_accepted_source_rows(storage):
    draft, content = draft_source()
    draft, first = stored(draft, content)
    accepted = publish(draft, first)
    other, _ = sources.ingest(PROFILE, "second.csv", CSV+b"\n")
    combined = replace(accepted, sources=(*accepted.sources, other.source))
    combined, review = stored(combined, other)
    reconciled = publish(combined, review)
    assert next(b for b in reconciled.blocks if b.key == "work_orders") == next(
        b for b in accepted.blocks if b.key == "work_orders")
    receipt = flow.saved_bundle(reconciled, other.source.id, "workorders")
    assert receipt["published"] == []
    assert {entry["kind"] for entry in receipt["cross_source_receipts"]} == {"duplicate"}
    # All original source rows and both immutable uploads remain intact.
    assert flow.restored_group(receipt, receipt["groups"][0]).rows
    assert sources.source_bytes(PROFILE, content.source) == CSV
    assert sources.source_bytes(PROFILE, other.source) == CSV + b"\n"


def test_native_maintenance_layout_and_incomplete_rows_need_review(storage):
    from test_monthly_report_service_call_mapping import word_fixture, PROFILE as CALL_PROFILE
    raw = BytesIO()
    word_fixture().save(raw)
    draft, content = draft_source(raw.getvalue(), "calls.docx", CALL_PROFILE)
    draft, bundle = stored(draft, content, "maintenance")
    record = flow.restored_group(bundle, bundle["groups"][0])
    assert record.rows and not record.native_layout_confirmed
    with pytest.raises(ValueError):
        publish(draft, bundle)
    revised = flow.change_row(bundle, 0, record.rows[1].key, {}, excluded=True)
    revised = flow.group_decisions(revised, 0, omitted=False, layout=True)
    draft = flow.store_bundle(draft, revised, expected_revision=flow.revision(bundle))
    accepted = publish(draft, revised)
    assert next(b for b in accepted.blocks if b.key=="service_calls").extra_tables[0].rows[0][0] == "0009"


from conftest import requires_libreoffice


@requires_libreoffice
def test_reviewed_source_rows_and_totals_survive_actual_word_pdf_export(storage, monkeypatch):
    import pymupdf
    from app import pdf_converter
    from app.monthly_report_docx import generate_report
    from app.monthly_report_source_scope import correct_scope
    draft, content = draft_source()
    content = replace(content, source=correct_scope(content.source, PROFILE, ("north", "south")))
    draft = replace(draft, sources=(content.source,),
                    sections=tuple(s for s in draft.sections if s.key == "activity"))
    draft, bundle = stored(draft, content)
    accepted = publish(draft, bundle, include_trades=True)
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", storage)
    monkeypatch.setattr(pdf_converter, "PDF_BACKEND", "libreoffice")
    output = generate_report(accepted, acknowledged_fingerprint=accepted.fingerprint)
    assert output.docx and output.pdf and not output.pdf_error
    with pymupdf.open(stream=output.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
        assert "0001" in text and "0002" in text
        assert "Recorded" in text and "Unclassified" in text
        assert text.count("0001") == 1 and text.count("0002") == 1
    assert sources.source_bytes(PROFILE, content.source) == CSV


@requires_libreoffice
def test_case_variant_csv_review_publishes_only_approved_site_date_rows_and_separate_aggregate(storage, monkeypatch):
    import pymupdf
    from app import pdf_converter
    from app.monthly_report_docx import generate_report
    from app.monthly_report_model import ReportTable
    from app.monthly_report_source_scope import correct_scope
    from app.monthly_report_work_order_counts import count_reviewed_work_orders

    raw = (
        b"Work Order,Site,Date,Status,Type,Trade\n"
        b"CASE-A,North,2026-09-03,Closed,PM,HVAC\n"
        b"case-a,North,2026-09-03,Open,PM,HVAC\n"
        b"case-a,North,2026-09-05,Open,Repair,HVAC / Electrical\n"
        b"CASE-A,South,2026-09-03,Closed,PM,\n"
        b"OUTSIDE-OCT,South,2026-10-01,Open,PM,HVAC\n"
        b"CASE-B,South,2026-09-07,Deferred,Repair,Plumbing\n"
    )
    draft, content = draft_source(raw, "case-variant-cohort.csv")
    content = replace(content, source=correct_scope(content.source, PROFILE, ("north", "south")))
    manual = ReportTable(("Manual aggregate", "Total"), (("Separate supplied total", "17"),))
    draft = replace(draft, sources=(content.source,), blocks=tuple(
        replace(b, extra_tables=(manual,)) if b.key == "work_orders" else b
        for b in draft.blocks))
    draft, initial = stored(draft, content)
    before = flow.restored_group(initial, initial["groups"][0])
    assert len(before.rows) == 6
    assert all("duplicate work-order identity" in row.issues for row in before.rows[:3])
    assert not before.rows[3].issues
    assert "source date is outside this report period" in before.rows[4].issues
    assert "status needs review" in before.rows[5].issues

    def tally(review):
        return count_reviewed_work_orders(
            review, approved_revision=review.revision, period=PERIOD,
            selected_sites=("north", "south"), include_trades=True)

    initial_counts = tally(before)
    assert initial_counts.overall.row_keys == (before.rows[3].key,)
    assert [d.disposition for d in initial_counts.dispositions] == [
        "needs_review", "needs_review", "needs_review", "counted", "needs_review", "needs_review"]
    with pytest.raises(ValueError):
        publish(draft, initial)

    # Omitting disputed observations does not silently approve the remaining
    # duplicate. A separate, verified correction is needed before publication.
    revised = initial
    for index in (0, 1, 4):
        revised = flow.change_row(revised, 0, before.rows[index].key, {}, excluded=True)
    revised = flow.change_row(revised, 0, before.rows[5].key, {"status": "Completed"})
    unresolved = flow.restored_group(revised, revised["groups"][0])
    assert "duplicate work-order identity" in unresolved.rows[2].issues
    assert tally(unresolved).overall.row_keys == tuple(before.rows[i].key for i in (3, 5))
    with pytest.raises(ValueError):
        publish(draft, revised)
    # The reviewer independently verifies that this row was a different WO.
    revised = flow.change_row(revised, 0, before.rows[2].key, {"work_order": "CASE-C"})
    review = flow.restored_group(revised, revised["groups"][0])
    assert review.original_rows == before.original_rows
    assert tuple(r.origin for r in review.rows) == tuple(r.origin for r in before.rows)
    assert review.rows[5].origin.cells[3] == "Deferred"
    assert (review.rows[5].status, review.rows[5].corrections) == (
        "Completed", (("status", "Completed"),))
    counts = tally(review)
    assert counts.overall.row_keys == tuple(before.rows[i].key for i in (2, 3, 5))
    assert (counts.overall.total, counts.overall.completed, counts.overall.open) == (3, 2, 1)
    assert [(g.key, g.total) for g in counts.sites] == [("north", 1), ("south", 2)]
    assert [(g.key, g.total) for g in counts.work_types] == [("PM", 1), ("Non-PM", 2), ("unknown", 0)]
    assert {g.key: g.total for g in counts.trades} == {
        "multiple": 1, "unknown": 1, "named:Plumbing": 1}
    assert [d.disposition for d in counts.dispositions] == [
        "excluded", "excluded", "counted", "counted", "excluded", "counted"]
    assert any("complete CMMS coverage is not established" in n for n in counts.notices)

    draft = flow.store_bundle(draft, revised, expected_revision=flow.revision(initial))
    accepted = publish(draft, revised, include_trades=True)
    work = next(b for b in accepted.blocks if b.key == "work_orders")
    assert work.extra_tables[0] == manual
    detail, summary, trade = work.extra_tables[1:]
    assert [(r[0], r[1], r[2], r[4]) for r in detail.rows] == [
        ("CASE-C", "north", "2026-09-05", "Open"),
        ("CASE-A", "south", "2026-09-03", "Completed"),
        ("CASE-B", "south", "2026-09-07", "Completed")]
    assert detail.reference == summary.reference == trade.reference == review.source_reference
    assert summary.columns[0] == "Uploaded row sample"
    assert summary.rows[0] == ("All reviewed rows in scope", "3", "2", "1")
    assert trade.columns[0] == "Uploaded sample trade"
    assert {r[0]: r[1:] for r in trade.rows} == {
        "Multiple or unresolved trades": ("1", "0", "1"),
        "Unclassified trade": ("1", "1", "0"),
        "Plumbing": ("1", "1", "0")}

    library.save_profile(PROFILE, expected_revision=0, actor="Synthetic Editor", confirmed=True)
    library.save_snapshot(accepted, expected_revision=0)
    reopened = library.load_snapshot(PROFILE.contract, PROFILE.key, PERIOD).draft
    receipt = flow.saved_bundle(reopened, content.source.id, "workorders")
    assert flow.restored_group(receipt, receipt["groups"][0]) == review
    assert publish(reopened, receipt, include_trades=True) == reopened
    assert sources.source_bytes(PROFILE, content.source) == raw

    # Check actual exported content, not native Microsoft Word visual layout.
    reopened = replace(reopened, sections=tuple(s for s in reopened.sections if s.key == "activity"))
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", storage)
    monkeypatch.setattr(pdf_converter, "PDF_BACKEND", "libreoffice")
    output = generate_report(reopened, acknowledged_fingerprint=reopened.fingerprint)
    assert output.docx and output.pdf and not output.pdf_error
    document = Document(BytesIO(output.docx))
    word_text = "\n".join(cell.text for table in document.tables for row in table.rows for cell in row.cells)
    with pymupdf.open(stream=output.pdf, filetype="pdf") as pdf:
        pdf_text = "\n".join(page.get_text() for page in pdf)
    for text in (word_text, pdf_text):
        assert text.count("CASE-A") == text.count("CASE-C") == text.count("CASE-B") == 1
        assert "OUTSIDE-OCT" not in text and "Deferred" not in text
        assert "Uploaded row sample" in " ".join(text.split())
        assert "Manual aggregate" in " ".join(text.split())
        assert "Separate supplied total" in " ".join(text.split())


def test_changed_csv_reimport_keeps_explicitly_corrected_claim_and_new_rows_after_reopen(storage):
    draft, first_content = draft_source()
    draft, first = stored(draft, first_content)
    original_row = flow.restored_group(first, first["groups"][0]).rows[0]
    corrected = flow.change_row(first, 0, original_row.key, {"status": "Completed"})
    draft = flow.store_bundle(draft, corrected, expected_revision=flow.revision(first))
    accepted = publish(draft, corrected, include_trades=True)
    original_receipt = flow.saved_bundle(accepted, first_content.source.id, "workorders")
    original_block = next(b for b in accepted.blocks if b.key == "work_orders")

    # A revised export still contains the uncorrected original claim and an
    # exact duplicate, but also supplies one genuinely new event.
    refreshed_bytes = CSV + b"0003,South,2026-09-05,Open,Repair,Plumbing\n"
    refreshed_content, _ = sources.ingest(PROFILE, "rows.csv", refreshed_bytes)
    assert refreshed_content.source.id != first_content.source.id
    combined = replace(accepted, sources=(*accepted.sources, refreshed_content.source))
    combined, refreshed = stored(combined, refreshed_content)
    candidates = flow.cross_source_candidates(combined, refreshed)
    conflicts = [c for c in candidates if c.kind == "conflict"]
    assert len(conflicts) == 1
    assert conflicts[0].existing.status == "Completed"
    assert conflicts[0].incoming.status == "Open"
    assert sum(c.kind == "duplicate" for c in candidates) == 1
    with pytest.raises(ValueError, match="Two sources disagree"):
        publish(combined, refreshed, include_trades=True)
    assert flow.saved_bundle(combined, first_content.source.id, "workorders") == original_receipt
    assert next(b for b in combined.blocks if b.key == "work_orders") == original_block

    chosen = flow.record_cross_source_decision(
        combined, refreshed, conflicts[0].binding, "existing",
        expected_revision=flow.revision(refreshed))
    decision = flow.saved_bundle(chosen, refreshed_content.source.id, "workorders")
    result = publish(chosen, decision, include_trades=True)
    assert flow.saved_bundle(result, first_content.source.id, "workorders") == original_receipt
    tables = next(b for b in result.blocks if b.key == "work_orders").extra_tables
    assert tables[:len(original_block.extra_tables)] == original_block.extra_tables
    details = [r for t in tables if t.columns[:2] == ("Work order", "Site") for r in t.rows]
    assert [(r[0], r[4]) for r in details] == [
        ("0001", "Completed"), ("0002", "Completed"), ("0003", "Open")]
    incoming_receipt = flow.saved_bundle(result, refreshed_content.source.id, "workorders")
    assert {(r["kind"], r["winner"]) for r in incoming_receipt["cross_source_receipts"]} == {
        ("conflict", "existing"), ("duplicate", "existing")}
    assert flow.restored_group(incoming_receipt, incoming_receipt["groups"][0]).original_rows[0][3] == "Open"

    library.save_profile(PROFILE, expected_revision=0, actor="Synthetic Editor", confirmed=True)
    library.save_snapshot(result, expected_revision=0)
    reopened = library.load_snapshot(PROFILE.contract, PROFILE.key, PERIOD).draft
    assert reopened == result
    assert publish(reopened, flow.saved_bundle(reopened, refreshed_content.source.id, "workorders"),
                   include_trades=True) == reopened
    assert sources.source_bytes(PROFILE, first_content.source) == CSV
    assert sources.source_bytes(PROFILE, refreshed_content.source) == refreshed_bytes
