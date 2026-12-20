"""Synthetic report-owned inspection decisions, without automatic publication."""
from dataclasses import asdict, replace
from io import BytesIO
import json
from shutil import which

import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app import monthly_report_inspection_review as review
from app.monthly_report_inspection_measurements import prepare
from app.monthly_report_model import ReportPeriod, ResolvedBlock, default_sections, synthetic_draft, synthetic_profiles
from test_monthly_inspection_measurements import workbook, pdf_table


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile = synthetic_profiles()[0]
    period = ReportPeriod(2026, 11)
    row = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    xlsx, _ = sources.ingest(profile, "synthetic.xlsx", workbook((row,)))
    pdf, _ = sources.ingest(profile, "synthetic.pdf", pdf_table((row,)))
    draft = replace(synthetic_draft(profile, period), sources=(xlsx.source, pdf.source))
    return draft, (xlsx, pdf)


def row_values(row):
    return {key: getattr(row, key) for key in ("equipment", "date", "reading", "unit", "note")}


def test_existing_unlabelled_review_identities_are_unchanged():
    from app.monthly_report_inspection_measurements import InspectionCandidate, InspectionGroup, InspectionProposal
    row = InspectionCandidate("a" * 64, "b" * 64, "c" * 64, 1, "Sheet!A2:F2",
                              ("north", "asset", "date", "1", "V", "ok"),
                              "north", "asset", "2026-09-01", "1", "V", "ok")
    group = InspectionGroup(("north", "asset", "2026-09-01"), ((row,),))
    proposal = InspectionProposal("d" * 64, (group,), (), ())
    # Frozen against the preceding implementation, not the new encoder.
    assert proposal.fingerprint == "57e8bd56e1b52ee97555bd9450aa65f37e140cb1e1ef6499b7cfe936a99f8a19"
    assert review.group_key(group) == "86e9321963de049440ea146e942690d9a1c084b74ffe20b4d1ddc83c5c7a59e7"
    assert review.unresolved_key(row) == "efe8d1dd8ddeb6c9417fd41a6e819f778423c28d691b9e1dd76597322ca0c707"


def test_review_requires_explicit_decision_and_survives_reopen(evidence):
    draft, contents = evidence
    proposed = prepare(draft, contents)
    group, = proposed.groups
    assert len(group.options) == 1 and len(group.options[0]) == 2
    value = review.begin(draft, contents)
    assert value["decisions"] == [] and not draft.source_row_reviews
    with pytest.raises(ValueError, match="Decide each"):
        review.project(draft, contents, value)
    row = group.options[0][0]
    with pytest.raises(ValueError, match="Confirm"):
        review.decide(draft, contents, value, group=review.group_key(group), choice=row.key,
                      included=True, values=row_values(row), confirmed=False)
    selected = review.decide(draft, contents, value, group=review.group_key(group), choice=row.key,
                            included=True, values=row_values(row), confirmed=True)
    saved = review.save(draft, contents, selected)
    restored = library.draft_from_dict(asdict(saved))
    record = review.decoded(restored.source_row_reviews[0])
    assert record == selected
    assert len(review.validate(restored, contents, record).groups[0].options[0]) == 2
    table, = review.project(restored, contents, record)
    assert table.columns == review.COLUMNS
    assert table.rows == ((draft.profile.facilities[0].title, "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected"),)
    assert table.reference.startswith(row.source_id + ":")
    assert restored.blocks == draft.blocks  # Saving review never publishes a table.
    from app.monthly_report_compare_row_reviews import compare_row_reviews
    description = compare_row_reviews(restored, draft)
    assert description is not None and "DRIVE-1" not in str(description)
    with pytest.raises(ValueError, match="changed"):
        review.save(restored, contents, selected, expected_revision="")
    assert review.save(restored, contents, selected, expected_revision=review.revision(selected)) == restored


def test_accepted_inspection_workbook_row_has_current_location_coverage(evidence):
    from app.monthly_report_source_manifest import source_manifest

    draft, contents = evidence
    workbook_content = contents[0]
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(draft, sections=sections, blocks=(ResolvedBlock("activity_summary", "This month"),))
    group, = prepare(draft, contents).groups
    candidate = next(row for row in group.options[0] if row.source_id == workbook_content.source.id)
    value = review.begin(draft, contents)
    value = review.decide(draft, contents, value, group=review.group_key(group),
                          choice=candidate.key, included=True, values=row_values(candidate), confirmed=True)
    saved = review.save(draft, contents, value)
    published = review.publish(saved, contents, value, expected_revision=review.revision(value),
                               expected_block=saved.blocks[0].fingerprint, confirmed=True)
    record = next(item for item in source_manifest(published, workbook_content.source, workbook_content).items
                  if item.key == "table:1:row:1")
    assert record.status == "extracted" and record.section == "Monthly Activity Summary"
    assert record.location == "'Synthetic inspections'!A2:F2"
    restored = library.draft_from_dict(asdict(published))
    assert source_manifest(restored, workbook_content.source, workbook_content) == source_manifest(
        published, workbook_content.source, workbook_content)
    hidden_section = replace(published, sections=tuple(replace(section, included=False)
                                                       if section.key == "activity" else section
                                                       for section in published.sections))
    hidden_block = replace(published, blocks=(replace(published.blocks[0], source="Omit"),))
    omitted_section = replace(published, omitted_sections=("activity",))
    excluded_section = replace(published, profile=replace(published.profile, excluded_sections=("activity",)))
    for hidden in (hidden_section, hidden_block, omitted_section, excluded_section):
        assert next(item for item in source_manifest(hidden, workbook_content.source, workbook_content).items
                    if item.key == "table:1:row:1").status != "extracted"

    # Changed source cells and a changed published decision cannot reuse this
    # source-row credit, even when a stale extraction object remains in memory.
    table = workbook_content.tables[0]
    changed_row = (*table.rows[0][:3], "99", *table.rows[0][4:])
    changed_content = replace(workbook_content, tables=(replace(table, rows=(changed_row,)),))
    changed = source_manifest(published, changed_content.source, changed_content)
    assert next(item for item in changed.items if item.key == "table:1:row:1").status != "extracted"
    old_cache = replace(workbook_content, tables=(replace(table, worksheet_row_numbers=()),))
    assert next(item for item in source_manifest(published, old_cache.source, old_cache).items
                if item.key == "table:1:row:1").status != "extracted"
    published_value = review.saved(published)
    revised = review.decide(published, contents, published_value, group=review.group_key(group),
                            choice=candidate.key, included=True,
                            values={**row_values(candidate), "reading": "25"}, confirmed=True)
    changed_draft = review.save(published, contents, revised, expected_revision=review.revision(published_value))
    assert review.check_binding(changed_draft)
    assert next(item for item in source_manifest(changed_draft, workbook_content.source, workbook_content).items
                if item.key == "table:1:row:1").status != "extracted"
    updated = review.publish(changed_draft, contents, revised, expected_revision=review.revision(revised),
                             expected_block=changed_draft.blocks[0].fingerprint, confirmed=True)
    assert next(item for item in source_manifest(updated, workbook_content.source, workbook_content).items
                if item.key == "table:1:row:1").status == "extracted"
    assert updated.blocks[0].extra_tables[0].rows[0][3] == "25"


def test_conflicting_source_values_need_an_exact_choice(evidence):
    draft, contents = evidence
    profile = draft.profile
    changed = ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Inspected")
    pdf, _ = sources.ingest(profile, "other.pdf", pdf_table((changed,)))
    contents = (contents[0], pdf)
    draft = replace(draft, sources=tuple(item.source for item in contents))
    group, = prepare(draft, contents).groups
    assert group.conflict and len(group.options) == 2
    value = review.begin(draft, contents)
    with pytest.raises(ValueError, match="Choose a current"):
        review.decide(draft, contents, value, group=review.group_key(group), choice="0" * 64,
                      included=True, values=row_values(group.options[0][0]), confirmed=True)
    chosen = group.options[1][0]
    value = review.decide(draft, contents, value, group=review.group_key(group), choice=chosen.key,
                          included=True, values=row_values(chosen), confirmed=True)
    assert value["decisions"][0]["choice"] == chosen.key
    assert value["decisions"][0]["values"]["reading"] == chosen.reading


def test_explicit_separation_preserves_distinct_readings_and_prior_correction(evidence):
    draft, _ = evidence
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "First reading"),
            ("Demo North", "DRIVE-1", "2026-11-12", "25", "Hz", "Second reading"))
    content, _ = sources.ingest(draft.profile, "synthetic-separate.xlsx", workbook(rows))
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(draft, sources=(content.source,), sections=sections, synthetic=False,
                    blocks=(ResolvedBlock("activity_summary", "This month", text="Synthetic activity."),))
    contents = (content,)
    group, = prepare(draft, contents).groups
    assert group.conflict
    original_rows = tuple(row for option in group.options for row in option)
    first, second = sorted(original_rows, key=lambda row: row.reading)
    identity = review.group_key(group)
    initial = review.begin(draft, contents)
    with pytest.raises(ValueError, match="Confirm"):
        review.separate(draft, contents, initial, group=identity, confirmed=False)
    corrected = row_values(first)
    corrected["reading"] = "24.5"
    initial = review.decide(draft, contents, initial, group=identity, choice=first.key,
                            included=True, values=corrected, confirmed=True)
    separated = review.separate(draft, contents, initial, group=identity, confirmed=True)
    assert any(item["group"] == review.split_row_key(group, first) and item["values"]["reading"] == "24.5"
               for item in separated["decisions"])
    with pytest.raises(ValueError, match="each separate"):
        review.project(draft, contents, separated)
    separated = review.decide(draft, contents, separated, group=review.split_row_key(group, second),
                              choice=second.key, included=True, values=row_values(second), confirmed=True)
    table, = review.project(draft, contents, separated)
    assert {row[3] for row in table.rows} == {"24.5", "25"}
    with pytest.raises(ValueError, match="all but one"):
        review.combine(draft, contents, separated, group=identity, confirmed=True)
    saved = review.save(draft, contents, separated)
    published = review.publish(saved, contents, separated, expected_revision=review.revision(separated),
                               expected_block=saved.blocks[0].fingerprint, confirmed=True)
    assert review.check_binding(library.draft_from_dict(asdict(published))) is None
    assert {row[3] for row in published.blocks[0].extra_tables[0].rows} == {"24.5", "25"}
    from app.monthly_report_source_manifest import source_manifest
    ledger = {item.key: item for item in source_manifest(published, content.source, content).items}
    assert ledger["table:1:row:1"].status == ledger["table:1:row:2"].status == "extracted"
    assert ledger["table:1:row:1"].location != ledger["table:1:row:2"].location
    omitted = review.decide(draft, contents, separated, group=review.split_row_key(group, second),
                            choice=second.key, included=False, values=row_values(second), confirmed=True)
    combined = review.combine(draft, contents, omitted, group=identity, confirmed=True)
    assert len(combined["decisions"]) == 1
    assert combined["decisions"][0]["group"] == identity
    assert combined["decisions"][0]["values"]["reading"] == "24.5"


def test_separation_cannot_authorize_unrelated_or_nonconflicting_rows(evidence):
    draft, contents = evidence
    group, = prepare(draft, contents).groups
    value = review.begin(draft, contents)
    with pytest.raises(ValueError, match="conflicting"):
        review.separate(draft, contents, value, group=review.group_key(group), confirmed=True)
    marker = json.loads(json.dumps(value))
    marker["decisions"].append({"group": review.group_key(group), "choice": review.split_marker(group),
                                "included": False, "values": {field: "" for field in row_values(group.options[0][0])}})
    with pytest.raises(ValueError, match="separation"):
        review.validate(draft, contents, marker)
    forged = json.loads(json.dumps(value))
    forged["decisions"].append({"group": review.split_row_key(group, group.options[0][0]),
                                "choice": group.options[0][0].key,
                                "included": True, "values": row_values(group.options[0][0])})
    with pytest.raises(ValueError, match="original row"):
        review.validate(draft, contents, forged)


def _named_measurements_report(evidence):
    draft, _ = evidence
    columns = ("Site", "Equipment ID", "Inspection date", "Measurement type", "Reading", "Unit", "Note")
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "Voltage", "24", "V", "Inspected"),
            ("Demo North", "DRIVE-1", "2026-11-12", "Current", "2", "A", "Inspected"))
    content, _ = sources.ingest(draft.profile, "synthetic-named.xlsx", workbook(rows, columns=columns))
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(draft, sources=(content.source,), sections=sections, synthetic=False,
                    blocks=(ResolvedBlock("activity_summary", "This month", text="Synthetic activity."),))
    contents = (content,)
    proposal = prepare(draft, contents)
    assert len(proposal.groups) == 2 and not any(group.conflict for group in proposal.groups)
    value = review.accept_matching(draft, contents, review.begin(draft, contents),
                                   groups=tuple(review.group_key(group) for group in proposal.groups),
                                   confirmed=True)
    draft = review.save(draft, contents, value)
    return review.publish(draft, contents, value, expected_revision=review.revision(value),
                          expected_block=draft.blocks[0].fingerprint, confirmed=True), contents


def test_named_measurements_survive_review_and_reopen(evidence):
    published, _ = _named_measurements_report(evidence)
    restored = library.draft_from_dict(asdict(published))
    assert review.check_binding(restored) is None
    table, = restored.blocks[0].extra_tables
    assert table.columns == review.NAMED_COLUMNS
    assert {(row[3], row[4], row[5]) for row in table.rows} == {("Voltage", "24", "V"), ("Current", "2", "A")}


def test_changed_named_measurement_is_not_exported_without_new_review(evidence):
    published, _ = _named_measurements_report(evidence)
    block, = published.blocks
    table, = block.extra_tables
    modified = (table.rows[0][:3] + ("Different measurement",) + table.rows[0][4:], *table.rows[1:])
    changed = replace(published, blocks=(replace(block, extra_tables=(replace(table, rows=modified),)),))
    assert review.check_binding(changed)
    from app.monthly_report_checks import preflight
    assert any(check.blocking and "inspection" in check.message.casefold() for check in preflight(changed))


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_named_measurements_reach_actual_word_and_pdf(evidence):
    from docx import Document
    import pymupdf
    from app.monthly_report_docx import generate_report

    draft, _ = _named_measurements_report(evidence)
    package = generate_report(draft, acknowledged_fingerprint=draft.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    word = Document(BytesIO(package.docx))
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    assert all(value in cells for value in ("Voltage", "24", "Current", "2"))
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
    assert all(value in text for value in ("Voltage", "24", "Current", "2"))


def test_bulk_accept_is_explicit_bounded_and_never_overwrites_a_prior_choice(evidence):
    draft, contents = evidence
    group, = prepare(draft, contents).groups
    value = review.begin(draft, contents)
    key = review.group_key(group)
    with pytest.raises(ValueError, match="Confirm"):
        review.accept_matching(draft, contents, value, groups=(key,), confirmed=False)
    accepted = review.accept_matching(draft, contents, value, groups=(key,), confirmed=True)
    assert len(accepted["decisions"]) == 1 and accepted["decisions"][0]["included"]
    with pytest.raises(ValueError, match="individual review"):
        review.accept_matching(draft, contents, accepted, groups=(key,), confirmed=True)
    with pytest.raises(ValueError, match="Confirm"):
        review.accept_matching(draft, contents, value, groups=tuple(str(n) for n in range(51)), confirmed=True)


def test_unresolved_row_can_be_left_out_without_approving_or_losing_valid_row(evidence):
    draft, _ = evidence
    valid = ("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    incomplete = ("Demo North", "DRIVE-2", "2026-11-12", "7", "", "Unit missing")
    content, _ = sources.ingest(draft.profile, "synthetic.xlsx", workbook((valid, incomplete)))
    contents = (content,)
    draft = replace(draft, sources=(content.source,))
    proposal = prepare(draft, contents)
    group, = proposal.groups
    missing, = proposal.needs_review
    value = review.begin(draft, contents)
    valid_row = group.options[0][0]
    value = review.decide(draft, contents, value, group=review.group_key(group), choice=valid_row.key,
                          included=True, values=row_values(valid_row), confirmed=True)
    with pytest.raises(ValueError, match="need.*review"):
        review.project(draft, contents, value)
    with pytest.raises(ValueError, match="unit"):
        review.decide(draft, contents, value, group=review.unresolved_key(missing), choice=missing.key,
                      included=True, values=row_values(missing), confirmed=True)
    value = review.decide(draft, contents, value, group=review.unresolved_key(missing), choice=missing.key,
                          included=False, values=row_values(missing), confirmed=True)
    assert not any(value["decisions"][-1]["values"].values())
    table, = review.project(draft, contents, value)
    assert len(table.rows) == 1 and table.rows[0][1] == "DRIVE-1"


def test_missing_unit_can_be_explicitly_corrected_but_not_a_foreign_month(evidence):
    draft, _ = evidence
    missing = ("Demo North", "DRIVE-2", "2026-11-12", "7", "", "Unit missing")
    prior = ("Demo North", "DRIVE-3", "2026-10-12", "8", "Hz", "Previous month")
    content, _ = sources.ingest(draft.profile, "synthetic.xlsx", workbook((missing, prior)))
    contents = (content,)
    draft = replace(draft, sources=(content.source,))
    proposal = prepare(draft, contents)
    by_equipment = {row.equipment: row for row in proposal.needs_review}
    fixed = row_values(by_equipment["DRIVE-2"])
    fixed["unit"] = "Hz"
    value = review.decide(draft, contents, review.begin(draft, contents),
                          group=review.unresolved_key(by_equipment["DRIVE-2"]),
                          choice=by_equipment["DRIVE-2"].key, included=True,
                          values=fixed, confirmed=True)
    changed_date = row_values(by_equipment["DRIVE-3"])
    changed_date["date"] = "2026-11-12"
    with pytest.raises(ValueError, match="separate"):
        review.decide(draft, contents, value, group=review.unresolved_key(by_equipment["DRIVE-3"]),
                      choice=by_equipment["DRIVE-3"].key, included=True, values=changed_date, confirmed=True)
    value = review.decide(draft, contents, value, group=review.unresolved_key(by_equipment["DRIVE-3"]),
                          choice=by_equipment["DRIVE-3"].key, included=False, values=changed_date, confirmed=True)
    table, = review.project(draft, contents, value)
    assert table.rows[0][1:5] == ("DRIVE-2", "2026-11-12", "7", "Hz")


@pytest.mark.parametrize("field,value", [("date", "2026-12-01"), ("reading", "NaN"),
                                          ("date", "2026-11-13"),
                                          ("unit", ""), ("equipment", ""),
                                          ("note", "Unsafe\x01character"),
                                          ("note", "Remittance: bank account 12345678")])
def test_invalid_or_financial_corrections_cannot_be_accepted(evidence, field, value):
    draft, contents = evidence
    group, = prepare(draft, contents).groups
    row = group.options[0][0]
    fields = row_values(row)
    fields[field] = value
    with pytest.raises(ValueError):
        review.decide(draft, contents, review.begin(draft, contents), group=review.group_key(group),
                      choice=row.key, included=True, values=fields, confirmed=True)


def test_changed_source_or_period_never_reuses_saved_review(evidence):
    draft, contents = evidence
    value = review.begin(draft, contents)
    changed = replace(draft, period=ReportPeriod(2026, 12))
    with pytest.raises(ValueError, match="changed"):
        review.validate(changed, contents, value)
    revised = replace(draft.sources[0], facility="Other site")
    changed = replace(draft, sources=(revised, draft.sources[1]))
    with pytest.raises(ValueError, match="changed"):
        review.validate(changed, contents, value)


def test_damaged_or_duplicate_decisions_fail_closed(evidence):
    draft, contents = evidence
    group, = prepare(draft, contents).groups
    row = group.options[0][0]
    value = review.decide(draft, contents, review.begin(draft, contents), group=review.group_key(group),
                          choice=row.key, included=True, values=row_values(row), confirmed=True)
    value["decisions"].append(value["decisions"][0])
    with pytest.raises(ValueError, match="damaged"):
        review.decoded(json.dumps(value))


def _ready_report(evidence):
    draft, contents = evidence
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(draft, sections=sections, synthetic=False,
                    blocks=(ResolvedBlock("activity_summary", "This month", text="Synthetic activity."),))
    group, = prepare(draft, contents).groups
    row = group.options[0][0]
    value = review.decide(draft, contents, review.begin(draft, contents), group=review.group_key(group),
                          choice=row.key, included=True, values=row_values(row), confirmed=True)
    return review.save(draft, contents, value), contents, value, group, row


def test_explicit_publication_is_source_scoped_and_never_overwrites_manual_edits(evidence):
    draft, contents, value, group, row = _ready_report(evidence)
    block, = draft.blocks
    with pytest.raises(ValueError, match="confirm"):
        review.publish(draft, contents, value, expected_revision=review.revision(value),
                       expected_block=block.fingerprint, confirmed=False)
    with pytest.raises(ValueError, match="changed"):
        review.publish(draft, contents, value, expected_revision=review.revision(value),
                       expected_block="stale", confirmed=True)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=block.fingerprint, confirmed=True)
    block, = published.blocks
    assert block.text == "Synthetic activity." and len(block.extra_tables) == 1
    assert block.extra_tables[0].rows[0][1:] == ("DRIVE-1", "2026-11-12", "24", "Hz", "Inspected")
    saved = review.decoded(published.source_row_reviews[0])
    assert review.check_binding(published) is None
    assert review.publish(published, contents, saved, expected_revision=review.revision(saved),
                          expected_block=block.fingerprint, confirmed=True) == published
    from app.monthly_report_source_scope import source_uses, _covered_use
    owner = next(source for source in published.sources if source.id == row.source_id)
    uses = source_uses(published, owner.id)
    assert len(uses) == 1 and uses[0][0] == "rows"
    assert _covered_use(uses[0], owner, published.profile, published.period, sources=published.sources)
    edited = replace(block, extra_tables=(replace(block.extra_tables[0], rows=(("manual",) * 6,)),))
    changed = replace(published, blocks=(edited,))
    assert review.check_binding(changed)
    with pytest.raises(ValueError, match="edited or removed"):
        review.publish(changed, contents, saved, expected_revision=review.revision(saved),
                       expected_block=edited.fingerprint, confirmed=True)
    assert changed.blocks[0] == edited

    corrected_values = row_values(row)
    corrected_values["reading"] = "25"
    corrected = review.decide(published, contents, saved, group=review.group_key(group), choice=row.key,
                              included=True, values=corrected_values, confirmed=True)
    staged = review.save(published, contents, corrected, expected_revision=review.revision(saved))
    assert review.check_binding(staged), "Changed review decisions must not silently export the old table."
    from app.monthly_report_checks import preflight
    assert any(item.code == "inspection_source" and item.blocking for item in preflight(staged))
    replaced = review.publish(staged, contents, corrected, expected_revision=review.revision(corrected),
                              expected_block=block.fingerprint, confirmed=True)
    assert len(replaced.blocks[0].extra_tables) == 1
    assert replaced.blocks[0].extra_tables[0].rows[0][3] == "25"
    assert review.check_binding(replaced) is None
    assert review.check_binding(replace(replaced, source_row_reviews=()))
    unlinked = replace(replaced.blocks[0], references=tuple(
        ref for ref in replaced.blocks[0].references if not ref.startswith("inspection-review:v1:")))
    assert review.check_binding(replace(replaced, blocks=(unlinked,)))


def test_manual_reading_edit_can_be_explicitly_reviewed_without_losing_it(evidence, monkeypatch):
    draft, contents, value, _, _ = _ready_report(evidence)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    saved = review.saved(published)
    block = published.blocks[0]
    table, = block.extra_tables
    changed_row = (*table.rows[0][:-3], "25", "Hz", "Reviewed correction")
    edited_table = replace(table, rows=(changed_row,))
    edited = replace(block, extra_tables=(edited_table,))
    pending = replace(published, blocks=(edited,))
    before = asdict(pending)
    assert review.check_binding(pending)
    original_prepare = review.prepare
    calls = []
    def count_prepare(*args):
        calls.append(True)
        return original_prepare(*args)
    monkeypatch.setattr(review, "prepare", count_prepare)
    changes = review.edited_table_changes(pending, contents, saved,
        expected_revision=review.revision(saved), expected_block=edited.fingerprint)
    assert len(calls) == 1  # One bounded source projection for the comparison.
    assert len(changes) == 1 and changes[0]["Before reading"] == "24" and changes[0]["After reading"] == "25"
    assert asdict(pending) == before  # Previewing the comparison cannot approve it.
    with pytest.raises(ValueError, match="Confirm"):
        review.accept_edited_tables(pending, contents, saved, expected_revision=review.revision(saved),
                                   expected_block=edited.fingerprint, confirmed=False)
    result = review.accept_edited_tables(pending, contents, saved, expected_revision=review.revision(saved),
                                        expected_block=edited.fingerprint, confirmed=True)
    assert result.blocks[0].extra_tables == pending.blocks[0].extra_tables
    assert result.blocks[0].text == pending.blocks[0].text
    assert review.check_binding(result) is None
    assert review.saved(result)["decisions"][0]["values"]["reading"] == "25"
    assert library.draft_from_dict(asdict(result)) == result
    review.verify_output_sources(result)
    from docx import Document
    from app.monthly_report_docx import assemble_docx
    word = Document(BytesIO(assemble_docx(result, acknowledged_fingerprint=result.fingerprint)))
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    assert cells.count("25") == 1 and cells.count("Reviewed correction") == 1


def test_manual_recovery_preserves_other_source_tables_and_their_order(tmp_path, monkeypatch):
    from app.monthly_report_model import ReportTable
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    first, _ = sources.ingest(profile, "one.xlsx", workbook((("Demo North", "DRIVE-1", "2026-11-12", "24", "Hz", "First"),)))
    second, _ = sources.ingest(profile, "two.xlsx", workbook((("Demo North", "DRIVE-2", "2026-11-12", "30", "Hz", "Second"),)))
    contents = (first, second)
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    unrelated = ReportTable(("Other",), (("Keep this table",),), "manual:other")
    draft = replace(synthetic_draft(profile, period), sections=sections, sources=(first.source, second.source),
                    blocks=(ResolvedBlock("activity_summary", "This month", extra_tables=(unrelated,)),))
    value = review.begin(draft, contents)
    for group in prepare(draft, contents).groups:
        row = group.options[0][0]
        value = review.decide(draft, contents, value, group=review.group_key(group), choice=row.key,
                              included=True, values=row_values(row), confirmed=True)
    draft = review.save(draft, contents, value)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    saved = review.saved(published)
    block = published.blocks[0]
    assert len(block.extra_tables) == 3
    old = block.extra_tables[1]
    changed = replace(old, rows=((*old.rows[0][:-3], "26", old.rows[0][-2], old.rows[0][-1]),))
    # A manual table interleaved among source tables must stay in position.
    edited = replace(block, extra_tables=(changed, unrelated, block.extra_tables[2]))
    pending = replace(published, blocks=(edited,))
    result = review.accept_edited_tables(pending, contents, saved, expected_revision=review.revision(saved),
                                        expected_block=edited.fingerprint, confirmed=True)
    assert result.blocks[0].extra_tables == edited.extra_tables
    assert review.check_binding(result) is None


def test_manual_recovery_keeps_named_measurements_distinct(tmp_path, monkeypatch):
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    profile, period = synthetic_profiles()[0], ReportPeriod(2026, 11)
    columns = ("Site", "Equipment ID", "Inspection date", "Measurement type", "Reading", "Unit", "Note")
    rows = (("Demo North", "DRIVE-1", "2026-11-12", "Voltage", "24", "V", "First"),
            ("Demo North", "DRIVE-1", "2026-11-12", "Current", "2", "A", "Second"))
    content, _ = sources.ingest(profile, "named.xlsx", workbook(rows, columns=columns))
    sections = tuple(replace(section, included=section.key == "activity") for section in default_sections())
    draft = replace(synthetic_draft(profile, period), sections=sections, sources=(content.source,),
                    blocks=(ResolvedBlock("activity_summary", "This month"),))
    value = review.begin(draft, (content,))
    for group in prepare(draft, (content,)).groups:
        row = group.options[0][0]
        value = review.decide(draft, (content,), value, group=review.group_key(group), choice=row.key,
                              included=True, values=row_values(row), confirmed=True)
    draft = review.save(draft, (content,), value)
    published = review.publish(draft, (content,), value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    saved, block = review.saved(published), published.blocks[0]
    table, = block.extra_tables
    rows = list(table.rows)
    rows[0] = (*rows[0][:-3], "25", rows[0][-2], rows[0][-1])
    edited = replace(block, extra_tables=(replace(table, rows=tuple(rows)),))
    pending = replace(published, blocks=(edited,))
    result = review.accept_edited_tables(pending, (content,), saved, expected_revision=review.revision(saved),
                                        expected_block=edited.fingerprint, confirmed=True)
    assert result.blocks[0].extra_tables == edited.extra_tables and review.check_binding(result) is None
    changed_measurement = list(rows[0]); changed_measurement[3] = "Another measurement"
    unsafe = replace(block, extra_tables=(replace(table, rows=(tuple(changed_measurement), rows[1])),))
    with pytest.raises(ValueError, match="measurement"):
        review.accept_edited_tables(replace(published, blocks=(unsafe,)), (content,), saved,
            expected_revision=review.revision(saved), expected_block=unsafe.fingerprint, confirmed=True)


@pytest.mark.parametrize("change", ["site", "equipment", "date", "added", "removed", "duplicate", "nonnumeric", "payment"])
def test_manual_table_recovery_refuses_unbound_or_unsafe_edits(evidence, change):
    draft, contents, value, _, _ = _ready_report(evidence)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    saved = review.saved(published)
    block = published.blocks[0]
    table, = block.extra_tables
    row = list(table.rows[0])
    if change in ("site", "equipment", "date"):
        row[{"site": 0, "equipment": 1, "date": 2}[change]] = "changed"
    elif change == "nonnumeric":
        row[-3] = "not a number"
    elif change == "payment":
        row[-1] = "Bank account number 123456789"
    rows = () if change == "removed" else (tuple(row),)
    if change == "added":
        rows += (tuple(row),)
    changed_table = replace(table, rows=rows)
    tables = (changed_table, changed_table) if change == "duplicate" else (changed_table,)
    edited = replace(block, extra_tables=tables)
    pending = replace(published, blocks=(edited,))
    before = asdict(pending)
    with pytest.raises(ValueError):
        review.accept_edited_tables(pending, contents, saved, expected_revision=review.revision(saved),
                                   expected_block=edited.fingerprint, confirmed=True)
    assert asdict(pending) == before


def test_manual_table_recovery_refuses_stale_review_block_or_source(evidence):
    draft, contents, value, _, _ = _ready_report(evidence)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    saved, block = review.saved(published), published.blocks[0]
    table, = block.extra_tables
    edited = replace(block, extra_tables=(replace(table, rows=((*table.rows[0][:-3], "25", "Hz", "Checked"),)),))
    pending = replace(published, blocks=(edited,))
    for revision, fingerprint in (("stale", edited.fingerprint), (review.revision(saved), "stale")):
        with pytest.raises(ValueError, match="changed"):
            review.accept_edited_tables(pending, contents, saved, expected_revision=revision,
                                       expected_block=fingerprint, confirmed=True)
    changed_source = replace(pending.sources[0], sha256="f" * 64)
    stale = replace(pending, sources=(changed_source, *pending.sources[1:]))
    with pytest.raises(ValueError):
        review.accept_edited_tables(stale, contents, saved, expected_revision=review.revision(saved),
                                   expected_block=edited.fingerprint, confirmed=True)
    assert pending.blocks[0] == edited


def test_existing_broad_citations_do_not_get_attributed_to_new_rows(evidence):
    draft, contents, value, _, row = _ready_report(evidence)
    block, = draft.blocks
    other = next(source for source in draft.sources if source.id != row.source_id)
    cited = replace(block, references=(sources.source_reference(other, 1),))
    changed = replace(draft, blocks=(cited,))
    published = review.publish(changed, contents, value, expected_revision=review.revision(value),
                               expected_block=cited.fingerprint, confirmed=True)
    from app.monthly_report_source_scope import source_uses, _covered_use
    other_uses = source_uses(published, other.id)
    assert [use[0] for use in other_uses] == ["text"]
    # The old text remains independently subject to its existing source gate.
    assert not _covered_use(other_uses[0], other, published.profile, published.period, sources=published.sources)
    owner = next(source for source in draft.sources if source.id == row.source_id)
    assert [use[0] for use in source_uses(published, owner.id)] == ["rows"]
    current = published.blocks[0]
    modified = replace(current, extra_tables=(replace(current.extra_tables[0], rows=(("changed",) * 6,)),))
    stale = replace(published, blocks=(modified,))
    # A stale table receipt restores conservative broad attribution, rather
    # than exempting the changed output from the old source's checks.
    assert [use[0] for use in source_uses(stale, other.id)] == ["text", "rows"]


def test_replacing_review_after_source_revision_removes_only_unchanged_owned_table(evidence):
    draft, contents, value, _, row = _ready_report(evidence)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    old = review.saved(published)
    owner = next(source for source in published.sources if source.id == row.source_id)
    changed = replace(owner, vendor="Synthetic service team")
    current_contents = tuple(replace(content, source=changed) if content.source.id == owner.id else content
                             for content in contents)
    current = replace(published, sources=tuple(changed if source.id == owner.id else source
                                               for source in published.sources))
    assert review.check_binding(current)
    fresh = review.begin(current, current_contents)
    fresh["published"], fresh["published_decisions"] = old["published"], old["published_decisions"]
    current = review.save(current, current_contents, fresh, expected_revision=review.revision(old))
    proposal = review.validate(current, current_contents, fresh)
    ready = review.accept_matching(current, current_contents, fresh,
                                  groups=tuple(review.group_key(group) for group in proposal.groups), confirmed=True)
    current = review.save(current, current_contents, ready, expected_revision=review.revision(fresh))
    republished = review.publish(current, current_contents, ready, expected_revision=review.revision(ready),
                                 expected_block=current.blocks[0].fingerprint, confirmed=True)
    assert republished.blocks[0].text == "Synthetic activity."
    assert len(republished.blocks[0].extra_tables) == 1
    assert republished.blocks[0].extra_tables[0].reference.endswith(changed.fingerprint)
    assert review.check_binding(republished) is None


def test_removed_original_allows_explicit_removal_without_losing_other_content(evidence):
    draft, contents, value, _, _ = _ready_report(evidence)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    saved = review.saved(published)
    missing = replace(published, sources=())
    assert review.check_binding(missing)
    with pytest.raises(ValueError, match="changed"):
        review.remove_published(missing, saved, expected_revision="stale",
                                expected_block=missing.blocks[0].fingerprint, confirmed=True)
    modified = replace(missing.blocks[0], extra_tables=(replace(missing.blocks[0].extra_tables[0],
                                                               rows=(("manual",) * 6,)),))
    with pytest.raises(ValueError, match="edited or removed"):
        review.remove_published(replace(missing, blocks=(modified,)), saved,
                                expected_revision=review.revision(saved),
                                expected_block=modified.fingerprint, confirmed=True)
    removed = review.remove_published(missing, saved, expected_revision=review.revision(saved),
                                      expected_block=missing.blocks[0].fingerprint, confirmed=True)
    assert removed.blocks[0].text == "Synthetic activity." and not removed.blocks[0].extra_tables
    assert not review.saved(removed)["published"] and review.check_binding(removed) is None


def test_final_word_and_pdf_retry_require_the_original_bytes(evidence, monkeypatch):
    from app import monthly_report_docx as output
    draft, contents, value, _, row = _ready_report(evidence)
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    original = next(source for source in published.sources if source.id == row.source_id)
    path = sources._existing_original_path(published.profile, original.sha256, original.suffix)
    raw = path.read_bytes()
    def replace_original(data):
        # Originals are intentionally read-only and may share an object-pool
        # inode. Simulate a replaced path without modifying that backing file.
        path.unlink()
        path.write_bytes(data)
    word = output.assemble_docx(published, acknowledged_fingerprint=published.fingerprint)
    package = output.ReportPackage(word, b"%PDF-synthetic", "test.docx", "test.pdf", published.fingerprint)
    replace_original(b"damaged synthetic original")
    with pytest.raises(ValueError, match="inspection original changed or is unavailable"):
        output.assemble_docx(published, acknowledged_fingerprint=published.fingerprint)
    with pytest.raises(ValueError, match="inspection original changed or is unavailable"):
        output.retry_report_pdf(published, package)
    replace_original(raw)
    assert output.retry_report_pdf(published, package) is package

    build = output._build_docx
    def changed_during_assembly(*args, **kwargs):
        result = build(*args, **kwargs)
        replace_original(b"changed during assembly")
        return result
    monkeypatch.setattr(output, "_build_docx", changed_during_assembly)
    with pytest.raises(ValueError, match="inspection original changed or is unavailable"):
        output.assemble_docx(published, acknowledged_fingerprint=published.fingerprint)


def test_adding_inspection_tables_keeps_existing_picture_reviews(evidence):
    from app.monthly_report_asset_review import approve_all_assets, pending_asset_indexes
    draft, contents, value, _, _ = _ready_report(evidence)
    block = approve_all_assets(replace(draft.blocks[0], asset_hashes=("synthetic.png",),
                                       asset_captions=("Existing approved picture",)))
    draft = replace(draft, blocks=(block,))
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=block.fingerprint, confirmed=True)
    assert not pending_asset_indexes(published.blocks[0])
    assert published.blocks[0].asset_hashes == block.asset_hashes


def test_review_edits_cannot_replace_published_ownership(evidence):
    draft, contents, value, _, _ = _ready_report(evidence)
    value["published"] = [{"reference": "fake:1:fake", "columns": list(review.COLUMNS),
                           "rows": [["x"] * 6], "receipt": "fake"}]
    value["published_decisions"] = review.revision(value["decisions"])
    with pytest.raises(ValueError, match="only through"):
        review.save(draft, contents, value, expected_revision=review.revision(
            review.decoded(draft.source_row_reviews[0])))


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
def test_reviewed_inspection_values_reach_actual_word_and_pdf(evidence):
    from docx import Document
    import pymupdf
    from app.monthly_report_docx import generate_report

    draft, contents, value, _, row = _ready_report(evidence)
    from app.monthly_report_source_scope import contribution_receipt
    other = next(source for source in draft.sources if source.id != row.source_id)
    prior_reference = sources.source_reference(other, 1)
    prior_receipt = contribution_receipt(prior_reference, draft.profile, draft.period,
                                         "activity_summary", text=draft.blocks[0].text, source=other)
    cited = replace(draft.blocks[0], references=(prior_reference, prior_receipt))
    draft = replace(draft, blocks=(cited,))
    published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                               expected_block=draft.blocks[0].fingerprint, confirmed=True)
    package = generate_report(published, acknowledged_fingerprint=published.fingerprint)
    assert package.docx and package.pdf, package.pdf_error
    word = Document(BytesIO(package.docx))
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    assert all(value in cells for value in ("DRIVE-1", "2026-11-12", "24", "Hz", "Inspected"))
    assert cells.count("DRIVE-1") == 1
    with pymupdf.open(stream=package.pdf, filetype="pdf") as pdf:
        text = "\n".join(page.get_text() for page in pdf)
    assert "Synthetic activity." in text
    assert all(value in text for value in ("DRIVE-1", "2026-11-12", "24", "Hz", "Inspected"))
    assert text.count("DRIVE-1") == 1


@pytest.mark.skipif(which("libreoffice") is None, reason="real PDF renderer unavailable")
@pytest.mark.parametrize("named", [False, True])
def test_reviewed_inspection_values_reach_native_layout_word_and_pdf(evidence, tmp_path, monkeypatch, named):
    from docx import Document
    import pymupdf
    from app import pdf_converter
    from app.monthly_report_native_layout import NativeLayoutError, build_native_docx

    if named:
        published, _ = _named_measurements_report(evidence)
        expected, equipment_count = ("Voltage", "24", "Current", "2"), 2
    else:
        draft, contents, value, _, _ = _ready_report(evidence)
        published = review.publish(draft, contents, value, expected_revision=review.revision(value),
                                   expected_block=draft.blocks[0].fingerprint, confirmed=True)
        expected, equipment_count = ("24", "Hz", "Inspected"), 1
    design = Document()
    design.add_paragraph("Synthetic old site")
    design.add_heading("MONTHLY ACTIVITY SUMMARY", 1)
    design.add_paragraph("Old synthetic activity placeholder")
    design.add_heading("TRAINING SUMMARY", 1)
    design.add_paragraph("Old synthetic training placeholder")
    source = tmp_path / "synthetic-native-design.docx"
    design.save(source)
    original = source.read_bytes()
    unreviewed = replace(published.blocks[0], references=())
    with pytest.raises(NativeLayoutError, match="no native table geometry"):
        build_native_docx(replace(published, blocks=(unreviewed,)), source)
    raw = build_native_docx(published, source)
    word = Document(BytesIO(raw))
    cells = [cell.text for table in word.tables for row in table.rows for cell in row.cells]
    assert cells.count("DRIVE-1") == equipment_count and all(value in cells for value in expected)
    assert "Old synthetic activity placeholder" not in "\n".join(p.text for p in word.paragraphs)
    path = tmp_path / "synthetic-inspection-output.docx"
    path.write_bytes(raw)
    monkeypatch.setattr(pdf_converter, "OUTPUT_DIR", tmp_path)
    pdf = pdf_converter.convert_to_pdf(path).read_bytes()
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        text = "\n".join(page.get_text() for page in document)
    assert text.count("DRIVE-1") == equipment_count and all(value in text for value in expected)
    assert source.read_bytes() == original
