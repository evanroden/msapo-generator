"""Prevent duplicate sample and Maintenance publications without deleting either.

A work-order sample and a Maintenance projection can share the same source
review, yet are independently published. Compare only exact published sample
rows against the exact reviewed projection; an unknown or stale binding is
never treated as evidence that the two outputs are disjoint.
"""
import json

from app.monthly_report_cross_source_conflicts import work_order_identity
from app.monthly_report_model import ReportTable

DETAIL_COLUMNS = ('Work order', 'Site', 'Work date', 'Completed date',
                  'Recorded status', 'PM / Non-PM', 'Trade')


def _table(value):
    return ReportTable(tuple(value['columns']), tuple(tuple(row) for row in value['rows']), value['reference'])


def _pairs(tables):
    """Return (source-table reference, site-scoped work order) for printed rows."""
    details = [table for table in tables if table.columns == DETAIL_COLUMNS]
    if tables and (not details or any(table.reference not in {item.reference for item in details}
                                      for table in tables)):
        raise ValueError('The included work-order sample no longer has its matching detailed rows. Review the source before adding other work.')
    output = set()
    for table in details:
        for row in table.rows:
            if len(row) != len(DETAIL_COLUMNS) or not row[0].strip() or not row[1].strip():
                raise ValueError('The included work-order sample has an unscoped row. Review it before adding other work.')
            output.add((table.reference, work_order_identity(row[1], row[0])))
    return output


def _compare(sample_tables, projection, withheld, active_destinations):
    sample = _pairs(sample_tables)
    candidate_ids = {work_order_identity(row.site, row.work_order)
                     for row in projection.candidates if row.site not in withheld
                     and ((row.disposition == 'onsite' and 'service_calls' in active_destinations)
                          or (row.disposition == 'vendor_activity' and 'work_orders' in active_destinations))}
    held = {work_order_identity(site, '')[0] for site in withheld}
    if any(reference == projection.source_reference and identity[0] in held
           for reference, identity in sample):
        raise ValueError('The work-order sample includes rows from a site this source table says is held for review. Compare the two publications before including them together.')
    if any(identity in candidate_ids for _, identity in sample):
        raise ValueError('The work-order sample and Maintenance or vendor work include the same site and work-order ID. Compare the two publications before including them together.')


def _active_samples(draft, *, projection_tables=()):
    from app import monthly_report_work_order_review_flow as flow
    from app.monthly_report_row_review_receipts import decoded
    from app.monthly_report_maintenance_workflow import _included_block_keys
    block = next((item for item in draft.blocks if item.key == 'work_orders'), None)
    if not block or block.source == 'Omit' or 'work_orders' not in _included_block_keys(draft):
        return ()
    result = []
    for raw in draft.source_row_reviews:
        try:
            peek = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            continue
        if not isinstance(peek, dict) or peek.get('kind') != 'workorders' or not peek.get('published'):
            continue
        value = decoded(raw)
        expected = tuple(_table(table) for table in value['published'])
        present = tuple(table for table in expected if table in block.extra_tables)
        # A changed sample is not authority to assume the remaining output is
        # unrelated. Preserve manual edits and ask for explicit reconciliation.
        references = {table.reference for table in expected}
        # A reviewer may have changed a heading or cell, or removed a summary.
        # Preserve those edits, but never infer disjointness while any table
        # still carries this sample's source reference, whatever its columns.
        same_reference_table = any(table.reference in references and table not in projection_tables
                                   for table in block.extra_tables)
        # A reference and heading may both have been edited. Exact retained
        # row values are evidence of a possible collision, not proof of that
        # table's origin. Do not silently publish over the ambiguity.
        reviewed_rows = {row for table in expected if table.columns == DETAIL_COLUMNS
                         for row in table.rows if len(row) == len(DETAIL_COLUMNS)
                         and row[0].strip() and row[1].strip()}
        same_row_values = any(row in reviewed_rows for table in block.extra_tables for row in table.rows)
        if not present and not same_reference_table and not same_row_values:
            continue
        flow._validate(draft, value)
        if len(present) != len(expected) or any(block.extra_tables.count(table) != 1 for table in expected):
            raise ValueError('Previously included work-order sample rows were edited or removed. Review them before including other work.')
        _pairs(expected)
        result.append(expected)
    return tuple(result)


def _active_projections(draft):
    from app import monthly_report_work_order_review_flow as flow
    from app.monthly_report_maintenance_workflow import (
        _included_block_keys, _incoming_tables, partial_withheld_sites, preview, validate_state,
    )
    from app.monthly_report_row_review_receipts import decoded
    blocks = {block.key: block for block in draft.blocks}
    included = _included_block_keys(draft)
    result = []
    for raw in draft.source_row_reviews:
        try:
            peek = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            continue
        state = peek.get('maintenance_projection') if isinstance(peek, dict) and peek.get('kind') == 'workorders' else None
        if not isinstance(state, dict) or state.get('publication') is None:
            continue
        value = decoded(raw)
        state = value['maintenance_projection']
        tables = validate_state(state)
        active = [(key, table) for key, table in tables if key in included
                  and key in blocks and blocks[key].source != 'Omit']
        if not active:
            continue
        flow._validate(draft, value)
        if any(blocks[key].extra_tables.count(table) != 1 for key, table in active):
            raise ValueError('The included Maintenance rows changed. Review them before including other work.')
        group = value['groups'][state['group_index']]
        review = flow.restored_group(value, group)
        publication = state['publication']
        if (group['omitted'] or review.revision != publication['review_revision']
                or flow.revision(state['corrections']) != publication['corrections_revision']):
            raise ValueError('The included Maintenance source changed. Review it before including other work.')
        projection = preview(draft, value, state['group_index'], state=state)
        withheld = frozenset(publication.get('withheld_sites', ()))
        subset = projection
        if withheld:
            current = partial_withheld_sites(draft, projection)
            if current != withheld:
                raise ValueError('The held Maintenance scope changed. Review it before including other work.')
            subset = preview(draft, value, state['group_index'], state=state, withheld_sites=withheld)
        if tuple(tables) != _incoming_tables(draft, subset, withheld):
            raise ValueError('The included Maintenance rows no longer match their reviewed source. Review them before including other work.')
        result.append((projection, withheld, {key for key, _ in active},
                       tuple(table for key, table in active if key == 'work_orders')))
    return tuple(result)


def ensure_projection_safe(draft, projection, withheld, active_destinations, *, projection_tables=()):
    for sample in _active_samples(draft, projection_tables=projection_tables):
        _compare(sample, projection, withheld, active_destinations)


def ensure_sample_safe(draft, sample_tables):
    for projection, withheld, active, _ in _active_projections(draft):
        _compare(sample_tables, projection, withheld, active)


def check_existing(draft):
    """Detect older coexisting outputs during preflight, without changing them."""
    try:
        # No overlap exists when no sample receipt is present. Avoid
        # introducing new validation requirements for unrelated legacy
        # Maintenance-only drafts.
        def has_sample(raw):
            try:
                value = json.loads(raw)
            except (TypeError, ValueError, RecursionError):
                return False
            return isinstance(value, dict) and value.get('kind') == 'workorders' and bool(value.get('published'))
        if not any(has_sample(raw) for raw in draft.source_row_reviews):
            return None
        projections = _active_projections(draft)
        if not projections:
            return None
        owned = tuple(table for _, _, _, tables in projections for table in tables)
        samples = _active_samples(draft, projection_tables=owned)
        for projection, withheld, active, _ in projections:
            for sample in samples:
                _compare(sample, projection, withheld, active)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        return str(exc) or 'Review the work-order sample and Maintenance source before generating.'
    return None
