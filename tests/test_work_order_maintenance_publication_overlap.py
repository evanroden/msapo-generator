"""Cross-publication guards preserve separately approved synthetic reports."""
from dataclasses import replace

import pytest

from app import monthly_report_work_order_review_flow as flow, monthly_report_sources as sources
from app.monthly_report_maintenance_workflow import publish as publish_maintenance, check_binding, classify_unknown
from app.monthly_report_source_scope import correct_scope
from app.monthly_report_work_order_publication_overlap import check_existing
from test_monthly_report_maintenance_workflow import prepared, expected_blocks
from test_monthly_report_work_order_review_flow import publish as publish_sample


def prepared_current(tmp_path, monkeypatch):
    draft, content, _, raw, manual = prepared(tmp_path, monkeypatch)
    content = replace(content, source=correct_scope(content.source, draft.profile, ('north', 'south')))
    draft = replace(draft, sources=(content.source,), source_row_reviews=())
    bundle = flow.prepare_bundle(draft, content)
    draft = flow.store_bundle(draft, bundle)
    review = flow.restored_group(bundle, bundle['groups'][0])
    # The old August receipt is deliberately excluded from the sample path.
    row = next(row for row in review.rows if row.work_order == 'N-1')
    changed = flow.change_row(bundle, 0, row.key, {}, excluded=True)
    draft = flow.store_bundle(draft, changed, expected_revision=flow.revision(bundle))
    return draft, content, changed, raw, manual


def partial(draft, bundle):
    return publish_maintenance(draft, bundle, expected_revision=flow.revision(bundle),
        expected_blocks=expected_blocks(draft), index=0, confirmed=True, partial_confirmed=True)


def test_partial_then_sample_is_blocked_without_changing_accepted_tables(tmp_path, monkeypatch):
    draft, content, bundle, raw, _ = prepared_current(tmp_path, monkeypatch)
    included = partial(draft, bundle)
    saved = flow.saved_bundle(included, content.source.id, 'workorders')
    before = included.fingerprint
    with pytest.raises(ValueError, match='held for review'):
        publish_sample(included, saved)
    assert included.fingerprint == before
    assert sources.source_bytes(profile=included.profile, source=content.source) == raw
    assert check_binding(included) is None


def test_sample_then_partial_is_blocked_without_replacing_sample(tmp_path, monkeypatch):
    draft, content, bundle, raw, _ = prepared_current(tmp_path, monkeypatch)
    sample = publish_sample(draft, bundle)
    saved = flow.saved_bundle(sample, content.source.id, 'workorders')
    before = sample.fingerprint
    with pytest.raises(ValueError, match='held for review'):
        partial(sample, saved)
    assert sample.fingerprint == before
    assert sources.source_bytes(profile=sample.profile, source=content.source) == raw


@pytest.mark.parametrize('sample_first', [True, False])
def test_duplicate_without_held_site_is_blocked_in_either_order(tmp_path, monkeypatch, sample_first):
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    classified = classify_unknown(draft, bundle, index=0, site='north', performer='ENFRA onsite', confirmed=True)
    draft = flow.store_bundle(draft, classified, expected_revision=flow.revision(bundle))
    if sample_first:
        included = publish_sample(draft, classified)
        saved = flow.saved_bundle(included, content.source.id, 'workorders')
        with pytest.raises(ValueError, match='same site and work-order ID'):
            partial(included, saved)
    else:
        included = partial(draft, classified)
        saved = flow.saved_bundle(included, content.source.id, 'workorders')
        with pytest.raises(ValueError, match='same site and work-order ID'):
            publish_sample(included, saved)


def test_older_conflicting_draft_is_blocked_at_preflight_without_mutation(tmp_path, monkeypatch):
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    included = partial(draft, bundle)
    saved = flow.saved_bundle(included, content.source.id, 'workorders')
    # Construct the historical already-coexisting state, then restore the
    # current guard before checking it. No real source or report is involved.
    with monkeypatch.context() as simulated_older:
        simulated_older.setattr('app.monthly_report_work_order_publication_overlap.ensure_sample_safe',
                                lambda *args, **kwargs: None)
        old = publish_sample(included, saved)
    before = old.fingerprint
    assert 'held for review' in check_existing(old)
    assert 'held for review' in check_binding(old)
    from app.monthly_report_checks import preflight
    assert any(item.code == 'maintenance_source' and item.blocking for item in preflight(old))
    assert old.fingerprint == before


def _edit_sample_heading_and_remove_summary(draft):
    block = next(block for block in draft.blocks if block.key == 'work_orders')
    detail = next(table for table in block.extra_tables if table.columns[:3] == ('Work order', 'Site', 'Work date'))
    edited = replace(detail, columns=('Ticket', *detail.columns[1:]))
    retained = tuple(table for table in block.extra_tables
                     if table is not detail and table.columns[0] != 'Uploaded row sample')
    block = replace(block, extra_tables=(*retained, edited))
    return replace(draft, blocks=tuple(block if item.key == 'work_orders' else item for item in draft.blocks))


def _edit_sample_reference_and_heading(draft):
    edited = _edit_sample_heading_and_remove_summary(draft)
    block = next(block for block in edited.blocks if block.key == 'work_orders')
    tables = tuple(replace(table, reference='Manual reference') if table.columns[0] == 'Ticket' else table
                   for table in block.extra_tables)
    block = replace(block, extra_tables=tables)
    return replace(edited, blocks=tuple(block if item.key == 'work_orders' else item for item in edited.blocks))


def _onsite_sample(draft, bundle, content):
    review = flow.restored_group(bundle, bundle['groups'][0])
    south = next(row for row in review.rows if row.work_order == 'S-1')
    changed = flow.change_row(bundle, 0, south.key, {}, excluded=True)
    draft = flow.store_bundle(draft, changed, expected_revision=flow.revision(bundle))
    classified = classify_unknown(draft, changed, index=0, site='north', performer='ENFRA onsite', confirmed=True)
    draft = flow.store_bundle(draft, classified, expected_revision=flow.revision(changed))
    sample = _edit_sample_reference_and_heading(publish_sample(draft, classified))
    return sample, flow.saved_bundle(sample, content.source.id, 'workorders')


def test_exact_retained_sample_row_requires_review_even_if_header_and_reference_changed(tmp_path, monkeypatch):
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    sample, saved = _onsite_sample(draft, bundle, content)
    before = sample.fingerprint
    with pytest.raises(ValueError, match='sample rows were edited or removed'):
        partial(sample, saved)
    assert sample.fingerprint == before
    assert any(table.reference == 'Manual reference' for block in sample.blocks for table in block.extra_tables)


def test_legacy_onsite_overlap_with_edited_reference_blocks_preflight(tmp_path, monkeypatch):
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    sample, saved = _onsite_sample(draft, bundle, content)
    with monkeypatch.context() as simulated_older:
        simulated_older.setattr('app.monthly_report_work_order_publication_overlap.ensure_projection_safe',
                                lambda *args, **kwargs: None)
        old = partial(sample, saved)
    before = old.fingerprint
    assert 'sample rows were edited or removed' in check_binding(old)
    from app.monthly_report_checks import preflight
    assert any(item.code == 'maintenance_source' and item.blocking for item in preflight(old))
    assert old.fingerprint == before


def test_removed_sample_and_unrelated_manual_table_are_not_blocked(tmp_path, monkeypatch):
    from app.monthly_report_model import ReportTable
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    sample = publish_sample(draft, bundle)
    block = next(block for block in sample.blocks if block.key == 'work_orders')
    unrelated = ReportTable(('A', 'B'), (('Unrelated manual note', 'For review'),), 'manual')
    block = replace(block, extra_tables=(unrelated,))
    sample = replace(sample, blocks=tuple(block if item.key == 'work_orders' else item for item in sample.blocks))
    saved = flow.saved_bundle(sample, content.source.id, 'workorders')
    result = partial(sample, saved)
    assert check_binding(result) is None
    assert unrelated in next(item for item in result.blocks if item.key == 'work_orders').extra_tables


def test_edited_source_bound_sample_is_not_assumed_absent(tmp_path, monkeypatch):
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    sample = _edit_sample_heading_and_remove_summary(publish_sample(draft, bundle))
    saved = flow.saved_bundle(sample, content.source.id, 'workorders')
    before = sample.fingerprint
    with pytest.raises(ValueError, match='sample rows were edited or removed'):
        partial(sample, saved)
    assert sample.fingerprint == before
    assert any(table.columns[0] == 'Ticket' for block in sample.blocks for table in block.extra_tables)


def test_preflight_blocks_edited_sample_against_existing_partial(tmp_path, monkeypatch):
    draft, content, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    included = partial(draft, bundle)
    saved = flow.saved_bundle(included, content.source.id, 'workorders')
    with monkeypatch.context() as simulated_older:
        simulated_older.setattr('app.monthly_report_work_order_publication_overlap.ensure_sample_safe',
                                lambda *args, **kwargs: None)
        old = publish_sample(included, saved)
    edited = _edit_sample_heading_and_remove_summary(old)
    before = edited.fingerprint
    assert 'sample rows were edited or removed' in check_binding(edited)
    from app.monthly_report_checks import preflight
    assert any(item.code == 'maintenance_source' and item.blocking for item in preflight(edited))
    assert edited.fingerprint == before


def test_separate_nonoverlapping_source_can_still_publish_sample(tmp_path, monkeypatch):
    draft, _, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    included = partial(draft, bundle)
    raw = (b'Work Order,Site,Received Date,Closed Date,Status,Type,Area,Description,Asset Tag,Performed By\n'
           b'S-99,South,2026-09-07,2026-09-08,Closed,Repair,Plant,Check fixture,X-9,ENFRA\n')
    content, _ = sources.ingest(draft.profile, 'other-synthetic.csv', raw)
    content = replace(content, source=correct_scope(content.source, draft.profile, ('south',)))
    included = replace(included, sources=(*included.sources, content.source))
    other = flow.prepare_bundle(included, content)
    included = flow.store_bundle(included, other)
    both = publish_sample(included, other)
    assert check_binding(both) is None
    tables = next(block for block in both.blocks if block.key == 'work_orders').extra_tables
    assert any(any(row[0] == 'S-99' for row in table.rows) for table in tables)
    assert any(any(row[0] == 'S-1' for row in table.rows) for table in tables)


def test_separate_source_with_same_site_and_id_is_blocked(tmp_path, monkeypatch):
    draft, _, bundle, _, _ = prepared_current(tmp_path, monkeypatch)
    included = partial(draft, bundle)
    raw = (b'Work Order,Site,Received Date,Closed Date,Status,Type,Area,Description,Asset Tag,Performed By\n'
           b'S-1,South,2026-09-03,2026-09-04,Closed,Repair,Roof,Repair valve,V-1,Leased staff\n')
    content, _ = sources.ingest(draft.profile, 'duplicate-synthetic.csv', raw)
    content = replace(content, source=correct_scope(content.source, draft.profile, ('south',)))
    included = replace(included, sources=(*included.sources, content.source))
    other = flow.prepare_bundle(included, content)
    included = flow.store_bundle(included, other)
    with pytest.raises(ValueError, match='same site and work-order ID'):
        publish_sample(included, other)
