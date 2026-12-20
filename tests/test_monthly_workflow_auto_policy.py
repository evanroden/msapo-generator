"""Opt-in workflow updates stay bound to one contract and exact report."""
from hashlib import sha256
from io import BytesIO
from dataclasses import asdict, replace

from docx import Document
from docx.shared import Inches
from PIL import Image
import pytest

from app.monthly_report_asset_review import approve_asset, pending_asset_indexes
from app.monthly_report_import import inspect_docx, imported_draft
from app.monthly_report_model import Facility, ReportPeriod, ReportProfile, ReportDraft, ResolvedBlock, default_sections
from app.monthly_report_start_import import (analyze_starting_report, automatic_section_plans,
                                             automatic_workflow_selection, build_starting_import)
from app.monthly_report_workflow_auto_policy import load, set_enabled
from app.monthly_report_workflow_standards import (apply_defaults, load_standards, persist_reference_workflows,
                                                   publish_reviewed_workflows, save_standard)


PERIOD = ReportPeriod(2026, 9)


def test_automatic_workflow_recognition_cannot_hide_another_known_cover_site(monkeypatch, tmp_path):
    """A narrowed target or stale plan cannot make a mixed cover same-site."""
    from types import SimpleNamespace
    from app.monthly_report_start_import import _authorized_workflow_pictures

    north = Facility('north', 'North Synthetic Hospital')
    south = Facility('south', 'South Synthetic Hospital')
    profile = ReportProfile('Contract A', 'north', north.title, (north,))
    monkeypatch.setattr('app.monthly_report_site_catalog.site_options', lambda contract: (north, south))
    monkeypatch.setattr('app.monthly_report_library.list_profiles', lambda contract: ())
    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities', lambda profile: None)
    monkeypatch.setattr('app.monthly_report_workflow_auto_policy.load', lambda contract: SimpleNamespace(enabled=True))
    calls = []
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader.recognize',
                        lambda *args, **kwargs: calls.append(True) or {'picture-1': 'business_hours_workflow'})
    single = SimpleNamespace(cover_title_candidates=(north.title, 'Monthly Report September 2026'),
                             sha256='a' * 64)
    mixed = SimpleNamespace(cover_title_candidates=(north.title, south.title, 'Monthly Report September 2026'),
                            sha256='b' * 64)
    assert _authorized_workflow_pictures(tmp_path, single, profile) == {'picture-1': 'business_hours_workflow'}
    calls.clear()
    assert _authorized_workflow_pictures(tmp_path, mixed, profile) == {}
    assert calls == []  # No OCR can promote a cover that has another known site.
    plan = {'automatic': True, 'omit': False, 'source_sha256': mixed.sha256,
            'source_site_relation': 'same', 'automatic_workflow_pictures': {'picture-1': 'business_hours_workflow'},
            'selected': ('picture-1',), 'destinations': {'picture-1': 'business_hours_workflow'}}
    slots, source_period = automatic_workflow_selection(tmp_path, mixed, (plan,), profile, PERIOD)
    assert slots == {'business_hours_workflow'} and source_period == ''


def test_workflow_cover_scope_uses_saved_sites_and_frozen_private_catalog(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.monthly_report_start_import import _authorized_workflow_pictures

    north = Facility('north', 'North Synthetic Hospital')
    south = Facility('south', 'South Synthetic Hospital')
    profile = ReportProfile('Contract A', 'north', north.title, (north,))
    mixed = SimpleNamespace(cover_title_candidates=(north.title, south.title))
    single = SimpleNamespace(cover_title_candidates=(north.title,))
    monkeypatch.setattr('app.monthly_report_site_catalog.site_options', lambda contract: (north,))
    monkeypatch.setattr('app.monthly_report_library.list_profiles',
                        lambda contract: (SimpleNamespace(facilities=(south,)),))
    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities', lambda profile: None)
    monkeypatch.setattr('app.monthly_report_workflow_auto_policy.load', lambda contract: SimpleNamespace(enabled=True))
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader.recognize',
                        lambda *args, **kwargs: {'picture-1': 'business_hours_workflow'})
    assert _authorized_workflow_pictures(tmp_path, mixed, profile) == {}
    assert _authorized_workflow_pictures(tmp_path, single, profile)

    def no_shared_read(*args, **kwargs):
        raise AssertionError('A private job must not refresh the shared site catalog')

    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities',
                        lambda profile: (north, south))
    monkeypatch.setattr('app.monthly_report_site_catalog.site_options', no_shared_read)
    monkeypatch.setattr('app.monthly_report_library.list_profiles', no_shared_read)
    assert _authorized_workflow_pictures(tmp_path, mixed, profile) == {}
    assert _authorized_workflow_pictures(tmp_path, single, profile)


def test_workflow_cover_scope_accepts_all_selected_sites(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.monthly_report_start_import import _authorized_workflow_pictures

    sites = (Facility('north', 'North Synthetic Hospital'), Facility('south', 'South Synthetic Hospital'))
    profile = ReportProfile('Contract A', 'combined', 'Combined', sites, scope_type='multi_site')
    inspection = SimpleNamespace(cover_title_candidates=tuple(site.title for site in sites))
    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities', lambda profile: sites)
    monkeypatch.setattr('app.monthly_report_workflow_auto_policy.load', lambda contract: SimpleNamespace(enabled=True))
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader.recognize',
                        lambda *args, **kwargs: {'picture-1': 'business_hours_workflow'})
    assert _authorized_workflow_pictures(tmp_path, inspection, profile) == {'picture-1': 'business_hours_workflow'}


def test_mixed_site_starting_report_does_not_auto_approve_workflow_picture(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.monthly_report_start_import import source_sites

    north = Facility('north', 'North Synthetic Hospital')
    south = Facility('south', 'South Synthetic Hospital')
    profile = ReportProfile('Contract A', 'north', north.title, (north,))
    document = Document()
    document.add_heading(north.title, 0)
    document.add_paragraph(south.title)
    document.add_paragraph('Monthly Report September 2026')
    document.add_heading('1 Organizational Chart', 1)
    picture = BytesIO()
    Image.new('RGB', (1280, 720), 'red').save(picture, 'PNG')
    document.add_picture(BytesIO(picture.getvalue()), width=Inches(6))
    path = tmp_path / 'synthetic-mixed-cover.docx'
    document.save(path)
    inspection = inspect_docx(path)
    assert {site.key for site in source_sites(inspection, (north, south))} == {'north', 'south'}
    # A saved or manually narrowed selection must not overrule the cover.
    analysis = analyze_starting_report(inspection, profile, PERIOD, (north, south), confirmed_sites=(north,))
    assert analysis.site_relation == 'same'
    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities', lambda profile: (north, south))
    monkeypatch.setattr('app.monthly_report_workflow_auto_policy.load', lambda contract: SimpleNamespace(enabled=True))
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader.recognize',
                        lambda *args, **kwargs: pytest.fail('Mixed cover must not reach automatic OCR'))
    plans = automatic_section_plans(inspection, analysis, source_path=path, profile=profile, period=PERIOD)
    assert not plans['organization'].get('automatic_workflow_pictures')


def test_workflow_cover_scope_refuses_ambiguous_site_aliases(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.monthly_report_start_import import _authorized_workflow_pictures

    north = Facility('north', 'North Synthetic Hospital', ('Shared Alias',))
    south = Facility('south', 'South Synthetic Hospital', ('Shared Alias',))
    profile = ReportProfile('Contract A', 'north', north.title, (north,))
    inspection = SimpleNamespace(cover_title_candidates=(north.title, south.title))
    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities', lambda profile: (south,))
    monkeypatch.setattr('app.monthly_report_workflow_auto_policy.load', lambda contract: SimpleNamespace(enabled=True))
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader.recognize',
                        lambda *args, **kwargs: pytest.fail('Ambiguous source must not reach OCR'))
    assert _authorized_workflow_pictures(tmp_path, inspection, profile) == {}


def test_workflow_cover_scope_accepts_a_confirmed_name_as_an_alias(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.monthly_report_start_import import _authorized_workflow_pictures

    target = Facility('west', 'West Synthetic Hospital')
    same_site = Facility('west-other-key', 'West Specialty Hospital', (target.title,))
    profile = ReportProfile('Contract A', 'west', target.title, (target,))
    inspection = SimpleNamespace(cover_title_candidates=(same_site.title,))
    monkeypatch.setattr('app.monthly_report_private_build.private_contract_facilities', lambda profile: (same_site,))
    monkeypatch.setattr('app.monthly_report_workflow_auto_policy.load', lambda contract: SimpleNamespace(enabled=True))
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader.recognize',
                        lambda *args, **kwargs: {'picture-1': 'business_hours_workflow'})
    assert _authorized_workflow_pictures(tmp_path, inspection, profile)


def test_policy_is_contract_scoped_and_rejects_stale_changes(monkeypatch, tmp_path):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    first = set_enabled('Contract A', True, actor='Synthetic Operator', expected_revision=0, confirmed=True,
                        baseline_period='2026-08')
    assert first.enabled and first.revision == 1
    assert not load('Contract B').enabled
    with pytest.raises(ValueError, match='changed'):
        set_enabled('Contract A', False, actor='Synthetic Operator', expected_revision=0, confirmed=True)
    assert load('Contract A') == first
    assert not set_enabled('Contract A', False, actor='Synthetic Operator',
                           expected_revision=1, confirmed=True).enabled


def test_opted_in_same_site_import_publishes_only_recognized_pictures(monkeypatch, tmp_path):
    from app.monthly_report_workflow_picture_reader import _scan
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    profile = ReportProfile('Synthetic Contract', 'north', 'North Synthetic Hospital',
                            (Facility('north', 'North Synthetic Hospital'),))
    document = Document()
    document.add_heading('North Synthetic Hospital', 0)
    document.add_paragraph('Monthly Report September 2026')
    document.add_heading('1 Organizational Chart', 1)
    labels = {}
    for color, label in (('red', 'WORKFLOW 1 Repairs and Outages Business Hours'),
                         ('blue', 'WORKFLOW 2 Outages Non-Business Hours')):
        data = BytesIO(); Image.new('RGB', (1280, 720), color).save(data, 'PNG')
        labels[sha256(data.getvalue()).hexdigest()] = label
        document.add_picture(BytesIO(data.getvalue()), width=Inches(6))
    path = tmp_path / 'reference.docx'; document.save(path)
    inspection = inspect_docx(path)
    source_view = None
    analysis = analyze_starting_report(inspection, profile, PERIOD, ())
    assert analysis.site_relation == 'same'
    _scan.cache_clear()
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader._heading',
                        lambda raw: labels.get(sha256(raw).hexdigest(), ''))
    set_enabled(profile.contract, True, actor='Synthetic Operator', expected_revision=0, confirmed=True,
                baseline_period='2026-08')
    plans = automatic_section_plans(inspection, analysis, source_path=path, profile=profile, source_view=source_view)
    # Opening a review card for an unrelated issue must not erase recognition.
    from app.monthly_report_sections import section_reviews
    from streamlit.testing.v1 import AppTest
    organization = next(section for section in section_reviews(inspection) if section.key == 'organization')
    original_recognition = dict(plans['organization']['automatic_workflow_pictures'])
    card = AppTest.from_string('''
import streamlit as st
from app.monthly_report_section_ui import _section_card
from app.monthly_report_ui import _field
from app.monthly_report_model import ReportPeriod
_section_card(st.session_state['section'], st.session_state['path'], st.session_state['inspection'],
              ReportPeriod(2026,9), 'workflow_review', _field, st.session_state['plans'], True)
''', default_timeout=30)
    for key, value in {'plans': plans, 'section': organization, 'path': path, 'inspection': inspection}.items():
        card.session_state[key] = value
    card.run()
    assert not card.exception
    plans = card.session_state['plans']
    assert plans['organization']['automatic_workflow_pictures'] == original_recognition
    assert automatic_workflow_selection(path, inspection, plans.values(), profile, PERIOD, source_view, verify=True)[0] == {
        'business_hours_workflow', 'after_hours_workflow'}
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=PERIOD, source_view=source_view)
    draft = imported_draft(profile, PERIOD, 'Synthetic Operator', mapped)
    blocks = {block.key: block for block in draft.blocks}
    from app.monthly_report_library import block_from_dict
    for key in ('business_hours_workflow', 'after_hours_workflow'):
        assert blocks[key].automatic_workflow_reviews
        assert block_from_dict(asdict(blocks[key])).automatic_workflow_reviews == blocks[key].automatic_workflow_reviews
        from app.monthly_report_setup import merge_blocks
        merged = merge_blocks(ResolvedBlock(key, 'This month'), blocks[key])
        assert merged.automatic_workflow_reviews == blocks[key].automatic_workflow_reviews
    assert not pending_asset_indexes(blocks['business_hours_workflow'])
    assert not pending_asset_indexes(blocks['after_hours_workflow'])
    slots, source_period = automatic_workflow_selection(path, inspection, plans.values(), profile, PERIOD, source_view, verify=True)
    assert source_period == '2026-09'
    assert set(persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                           source_period=source_period, automatic_slots=slots)) == {
        'business_hours_workflow', 'after_hours_workflow'}
    standards = load_standards(profile.contract)
    assert len(standards.workflows) == 2
    assert all(item.source_period == '2026-09' for item in standards.workflows)
    # A previously approved automatic import cannot replace the same or newer
    # defaults, even if another browser saved those defaults after mapping.
    assert persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                       source_period=source_period, automatic_slots=slots) == ()
    assert load_standards(profile.contract) == standards
    other = ReportProfile(profile.contract, 'south', 'South', (Facility('south', 'South'),))
    older_report = ReportDraft(other, PERIOD, 'Synthetic Operator', default_sections(),
                               (ResolvedBlock('business_hours_workflow', 'This month'),
                                ResolvedBlock('after_hours_workflow', 'This month')))
    older_assets = {}
    older_report = apply_defaults(older_report, older_assets)
    # A different import may publish newer defaults while this draft remains
    # open. A later ordinary save cannot turn its automatic approval into a
    # manual decision, even after serialization.
    assert set(persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                           source_period='2026-10', automatic_slots=slots)) == slots
    standards = load_standards(profile.contract)
    reloaded = replace(draft, blocks=tuple(block_from_dict(asdict(block)) for block in draft.blocks))
    assert publish_reviewed_workflows(reloaded, dict(mapped.assets)) == ()
    assert publish_reviewed_workflows(older_report, older_assets) == ()
    assert load_standards(profile.contract) == standards
    assert persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                       source_period='2026-08', automatic_slots=slots) == ()
    assert load_standards(profile.contract) == standards
    future_slots, future_period = automatic_workflow_selection(
        path, inspection, plans.values(), profile, ReportPeriod(2026, 8), source_view, verify=True)
    assert future_slots == slots and future_period == ''
    assert persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                       source_period=future_period, automatic_slots=future_slots) == ()
    wrong_site = ReportProfile(profile.contract, 'south', 'South Synthetic Hospital',
                               (Facility('south', 'South Synthetic Hospital'),))
    assert automatic_workflow_selection(path, inspection, plans.values(), wrong_site, PERIOD, source_view, verify=True) == (slots, '')
    repeated, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=PERIOD, source_view=source_view)
    assert all(pending_asset_indexes(block) for block in repeated.blocks
               if block.key in slots)
    # A revoked opt-in between mapping and saving must not become a manual
    # publication merely because the automatic-policy flag changed.
    set_enabled(profile.contract, False, actor='Synthetic Operator', expected_revision=1, confirmed=True)
    revoked_slots, revoked_period = automatic_workflow_selection(path, inspection, plans.values(),
                                                                  profile, PERIOD, source_view, verify=True)
    assert revoked_slots == slots and revoked_period == source_period
    assert persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                       source_period=source_period, automatic_slots=revoked_slots) == ()
    assert publish_reviewed_workflows(reloaded, dict(mapped.assets)) == ()
    assert load_standards(profile.contract) == standards
    # A picture approval alone doesn't replace a newer default on report save.
    # The explicit contract-default action can intentionally replace it.
    manual = replace(reloaded, blocks=tuple(
        approve_asset(block, 0) if block.key in slots else block for block in reloaded.blocks))
    assert publish_reviewed_workflows(manual, dict(mapped.assets)) == ()
    for block in (block for block in manual.blocks if block.key in slots):
        state = load_standards(profile.contract)
        updated = save_standard(manual, block, dict(mapped.assets), expected_revision=state.revision,
                                expected_fingerprint=block.fingerprint, confirmed=True)
        assert updated.revision == state.revision + 1
    fresh = ReportDraft(other, PERIOD, 'Synthetic Operator', default_sections(),
                        (ResolvedBlock('business_hours_workflow', 'This month'),
                         ResolvedBlock('after_hours_workflow', 'This month')))
    copied_assets = {}
    filled = apply_defaults(fresh, copied_assets)
    assert all(block.asset_hashes for block in filled.blocks)
    assert publish_reviewed_workflows(filled, copied_assets) == ()
    assert not load_standards('Another contract').workflows
    # The approved source cannot be swapped after inspection.
    with path.open('ab') as changed:
        changed.write(b'changed')
    assert automatic_workflow_selection(path, inspection, plans.values(), profile, PERIOD, source_view, verify=True) == (slots, '')


def test_workflow_detection_uses_the_verified_native_source_view(monkeypatch, tmp_path):
    from app.monthly_report_compatibility_view import derive_compatibility_view
    from app.monthly_report_workflow_picture_reader import _scan
    from test_monthly_report_source_frame_logo_role import source
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path / 'data'))
    path = source(tmp_path, divergent=True, shared_outside=False)
    document = Document(path)
    document.add_heading('1 Organizational Chart', 1)
    labels = {}
    for color, label in (('red', 'WORKFLOW 1 Repairs and Outages Business Hours'),
                         ('blue', 'WORKFLOW 2 Outages Non-Business Hours')):
        data = BytesIO(); Image.new('RGB', (1280, 720), color).save(data, 'PNG')
        labels[sha256(data.getvalue()).hexdigest()] = label
        document.add_picture(BytesIO(data.getvalue()), width=Inches(6))
    document.save(path)
    view = derive_compatibility_view(path.read_bytes())
    inspection = view.original_inspection
    name = 'Synthetic Regional Community Health Hospital'
    profile = ReportProfile('Synthetic Contract', 'north', name, (Facility('north', name),))
    analysis = analyze_starting_report(inspection, profile, PERIOD, ())
    assert analysis.site_relation == 'same'
    set_enabled(profile.contract, True, actor='Synthetic Operator', expected_revision=0, confirmed=True,
                baseline_period='2026-08')
    _scan.cache_clear()
    monkeypatch.setattr('app.monthly_report_workflow_picture_reader._heading',
                        lambda raw: labels.get(sha256(raw).hexdigest(), ''))
    plans = automatic_section_plans(inspection, analysis, source_path=path, profile=profile, source_view=view)
    slots, source_period = automatic_workflow_selection(path, inspection, plans.values(), profile, PERIOD, view, verify=True)
    assert slots == {'business_hours_workflow', 'after_hours_workflow'}
    assert source_period == '2026-09'
    mapped, _ = build_starting_import(path, inspection, plans.values(), profile=profile, period=PERIOD, source_view=view)
    blocks = {block.key: block for block in mapped.blocks}
    assert all(blocks[key].asset_hashes and not pending_asset_indexes(blocks[key]) for key in slots)
    draft = imported_draft(profile, PERIOD, 'Synthetic Operator', mapped)
    assert set(persist_reference_workflows(draft, dict(mapped.assets), source_sha=inspection.sha256,
                                           source_period=source_period, automatic_slots=slots)) == slots
