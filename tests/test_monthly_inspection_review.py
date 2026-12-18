"""Synthetic report-owned inspection decisions, without automatic publication."""
from dataclasses import asdict, replace
import json

import pytest

from app import monthly_report_library as library, monthly_report_sources as sources
from app import monthly_report_inspection_review as review
from app.monthly_report_inspection_measurements import prepare
from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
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
    with pytest.raises(ValueError, match="separate"):
        review.decide(draft, contents, value, group=review.unresolved_key(missing), choice=missing.key,
                      included=True, values=row_values(missing), confirmed=True)
    value = review.decide(draft, contents, value, group=review.unresolved_key(missing), choice=missing.key,
                          included=False, values=row_values(missing), confirmed=True)
    assert not any(value["decisions"][-1]["values"].values())
    table, = review.project(draft, contents, value)
    assert len(table.rows) == 1 and table.rows[0][1] == "DRIVE-1"


@pytest.mark.parametrize("field,value", [("date", "2026-12-01"), ("reading", "NaN"),
                                          ("unit", ""), ("equipment", ""),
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
