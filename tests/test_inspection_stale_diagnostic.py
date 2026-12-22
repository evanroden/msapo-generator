"""The synthetic observer emits only scoped aliases and binding comparisons."""
import json

import pytest

from scripts.inspection_stale_diagnostic import Aliases, comparison, record


def test_three_binding_causes_are_separate_and_no_input_is_emitted():
    canary = 'UNIQUE_SYNTHETIC_SOURCE_SECRET'
    sources = [[canary, 'source-sha', 'source-fingerprint']]
    value = {'scope': canary, 'sources': sources, 'source_fingerprint': canary}
    good = comparison(value, canary, sources, canary)
    assert good == {'scope_equal': True, 'source_triples_equal': True, 'proposal_fingerprint_equal': True,
                    'saved_sources': 1, 'current_sources': 1, 'counts_capped': False}
    assert comparison(value, 'other', sources, canary)['scope_equal'] is False
    assert comparison(value, canary, [['other', 'source-sha', 'source-fingerprint']], canary)['source_triples_equal'] is False
    assert comparison(value, canary, sources, 'other')['proposal_fingerprint_equal'] is False
    assert canary not in json.dumps(good)
    assert comparison({}, canary, sources, canary) == {}


def test_aliases_are_per_instance_bounded_and_never_return_input():
    aliases = Aliases()
    assert aliases.get('sensitive-a') == 'r1'
    assert aliases.get('sensitive-a') == 'r1'
    assert aliases.get('sensitive-b') == 'r2'
    assert Aliases().get('sensitive-b') == 'r1'
    assert aliases.get('x' * 129) is None
    for index in range(126):
        aliases.get(f'v{index}')
    assert aliases.get('overflow') is None
    assert aliases.get('sensitive-a') == 'r1'


def test_observation_schema_rejects_unknown_fields_and_raw_strings():
    safe = record('validate_exit', session=1, seq=1, revision='r1', ok=False,
                  scope_equal=True, source_triples_equal=False, proposal_fingerprint_equal=True,
                  saved_sources=1, current_sources=0, counts_capped=False, comparison_available=True)
    assert safe['source_triples_equal'] is False
    assert comparison({'sources': [1] * 129}, 'scope', [], 'fingerprint')['counts_capped'] is True
    for invalid in (
        lambda: record('unknown', seq=1),
        lambda: record('validate_exit', source_name='secret'),
        lambda: record('validate_exit', revision='a' * 64),
        lambda: record('validate_exit', seq=129),
        lambda: record('validate_exit', scope_equal='true'),
    ):
        with pytest.raises(ValueError):
            invalid()


def test_redacted_comparisons_follow_real_guard_for_independent_mismatches(tmp_path, monkeypatch):
    from dataclasses import replace
    from copy import deepcopy
    from app import monthly_report_inspection_review as review, monthly_report_sources as sources
    from app.monthly_report_model import ReportPeriod, synthetic_draft, synthetic_profiles
    from test_monthly_inspection_measurements import workbook

    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    profile = synthetic_profiles()[0]
    row = ('Demo North', 'SYNTHETIC-1', '2026-11-12', '24', 'Hz', 'Inspected')
    content, _ = sources.ingest(profile, 'synthetic.xlsx', workbook((row,)))
    draft = replace(synthetic_draft(profile, ReportPeriod(2026, 11)), sources=(content.source,))
    current = (content,)
    bundle = review.begin(draft, current)
    proposal, triples = review._current(draft, current)
    original_scope = review.scope(draft)
    assert all(comparison(bundle, original_scope, triples, proposal.fingerprint)[key]
               for key in ('scope_equal', 'source_triples_equal', 'proposal_fingerprint_equal'))
    review.validate(draft, current, bundle)

    for changed_key, flag in (('scope', 'scope_equal'), ('sources', 'source_triples_equal'),
                              ('source_fingerprint', 'proposal_fingerprint_equal')):
        altered = deepcopy(bundle)
        if changed_key == 'sources':
            altered['sources'][0][0] = 'f' * 64 if altered['sources'][0][0] != 'f' * 64 else 'e' * 64
        else:
            altered[changed_key] = 'f' * 64 if altered[changed_key] != 'f' * 64 else 'e' * 64
        observed = comparison(altered, original_scope, triples, proposal.fingerprint)
        assert observed[flag] is False
        assert all(observed[other] is True for other in ('scope_equal', 'source_triples_equal',
                                                         'proposal_fingerprint_equal') if other != flag)
        with pytest.raises(ValueError, match='sources changed'):
            review.validate(draft, current, altered)


def test_stale_observer_requires_disposable_root_marker_and_own_opt_in(tmp_path, monkeypatch):
    import tempfile
    from scripts.inspection_stale_diagnostic import require_stale_root

    root = tmp_path / 'inspection-diagnostic-fixture'
    root.mkdir()
    monkeypatch.setattr(tempfile, 'gettempdir', lambda: str(tmp_path))
    monkeypatch.setenv('EPC_DATA_DIR', str(root))
    monkeypatch.setenv('EPC_MONTHLY_DOM_FIXTURE', '1')
    monkeypatch.setenv('EPC_INSPECTION_REVIEW_FIXTURE', '1')
    monkeypatch.setenv('EPC_INSPECTION_DIAGNOSTIC', '1')
    monkeypatch.setenv('EPC_INSPECTION_STALE_DIAGNOSTIC', '1')
    with pytest.raises(ValueError):
        require_stale_root(root)
    (root / 'monthly-dom-synthetic-only.marker').write_text('synthetic-monthly-dom-v1', encoding='ascii')
    require_stale_root(root)
    monkeypatch.delenv('EPC_INSPECTION_STALE_DIAGNOSTIC')
    with pytest.raises(ValueError):
        require_stale_root(root)


def test_browser_observations_reject_raw_or_unbounded_fields():
    from scripts.inspection_stale_diagnostic import validate_browser_events

    safe = {'type':'pointerdown', 'phase':'capture', 'kind':'review', 'trusted':True,
            'disabled':False, 'stale':False, 'run':'notRunning'}
    assert validate_browser_events([safe]) == [safe]
    with pytest.raises(ValueError):
        validate_browser_events([{**safe, 'raw_text':'private'}])
    with pytest.raises(ValueError):
        validate_browser_events([{**safe, 'kind':'private source'}])
    with pytest.raises(ValueError):
        validate_browser_events([safe] * 65)


def test_render_guard_comparison_excludes_proposal_validation():
    from scripts.inspection_stale_diagnostic import guard_comparison

    canary = 'SYNTHETIC_PRIVATE_CANARY'
    bundle = {'scope': canary, 'sources': [[canary, canary, canary]]}
    sources = [[canary, canary, canary]]
    good = guard_comparison(bundle, canary, sources)
    assert good['scope_equal'] and good['source_triples_equal']
    assert 'proposal_fingerprint_equal' not in good
    assert canary not in json.dumps(good)
    assert not guard_comparison(bundle, 'different', sources)['scope_equal']
    assert not guard_comparison(bundle, canary, [])['source_triples_equal']
    assert guard_comparison({}, canary, sources) == {}
