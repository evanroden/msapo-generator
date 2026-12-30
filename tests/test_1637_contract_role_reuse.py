"""#1637 owner decision 2026-12-29: approved org picture roles are saved
for the entire contract, all sites and reports going forward."""
from dataclasses import replace
from io import BytesIO

import pytest
from PIL import Image
from streamlit.testing.v1 import AppTest

from app import monthly_report_library as library
from app import monthly_report_org_chart_defaults as charts
from app import monthly_report_workflow_standards as standards
from app.monthly_report_asset_review import (
    approve_all_assets, pending_asset_indexes, refresh_asset_source_context,
)
from app.monthly_report_content_policy import page_fingerprint
from app.monthly_report_model import (
    Facility, OrgChartNode, ReportPeriod, ReportSource, ReportTable, ResolvedBlock, synthetic_profiles,
)
from app import monthly_report_guided as guided
from app.monthly_report_guided import _initial_draft
from app.monthly_report_setup import start_report_month
from app.monthly_report_source_scope import correct_scope


@pytest.fixture
def scopes(tmp_path, monkeypatch):
    monkeypatch.setenv('EPC_DATA_DIR', str(tmp_path))
    base = synthetic_profiles()[0]
    a1 = replace(base, contract='Synthetic A', key='a1', facilities=(Facility('a1', 'A1'),))
    a2 = replace(a1, key='a2', facilities=(Facility('a2', 'A2'),))
    b1 = replace(a1, contract='Synthetic B', key='b1')
    for p in (a1, a2, b1):
        library.save_profile(p, expected_revision=0, actor='Synthetic Tester', confirmed=True)
    return a1, a2, b1


def fresh(p, month=10):
    return replace(_initial_draft(library.load_profile(p.contract, p.key),
                                  ReportPeriod(2026, month), 'Synthetic Tester'),
                   synthetic=False)


def block_of(d, key):
    return next(b for b in d.blocks if b.key == key)


def with_block(d, b):
    return replace(d, blocks=tuple(b if v.key == b.key else v for v in d.blocks))


def picture(key, color):
    out = BytesIO()
    Image.new('RGB', (12, 12), color).save(out, 'PNG')
    raw = out.getvalue()
    ref = library.asset_reference(raw, 'png')
    return approve_all_assets(ResolvedBlock(key, 'This month', asset_hashes=(ref,))), {ref: raw}


def test_workflow_contract_default_fills_fresh_other_site_report(scopes):
    a1, a2, b1 = scopes
    block, assets = picture('business_hours_workflow', 'navy')
    draft = with_block(fresh(a1), block)
    standards.save_standard(draft, block, assets, expected_revision=0,
                            expected_fingerprint=block.fingerprint, confirmed=True)
    # Fresh report at another site starts with the slot omitted by default;
    # the approved contract diagram must still appear without reupload.
    target = fresh(a2, month=11)
    assert block_of(target, 'business_hours_workflow').source == 'Omit'
    filled_assets = {}
    undecided = ('business_hours_workflow',)
    filled = standards.apply_defaults(target, filled_assets, undecided=undecided)
    assert block_of(filled, 'business_hours_workflow').asset_hashes == block.asset_hashes
    assert set(filled_assets) == set(block.asset_hashes)
    # A saved/explicit omission is never refilled.
    assert standards.apply_defaults(target, {}) == target
    # No cross-contract leak.
    other = fresh(b1, month=11)
    assert standards.apply_defaults(other, {}, undecided=undecided) == other


def test_workflow_report_save_advances_contract_default_but_old_report_does_not(scopes):
    a1, a2, _ = scopes
    first, first_assets = picture('business_hours_workflow', 'navy')
    draft = with_block(fresh(a1), first)
    standards.save_standard(draft, first, first_assets, expected_revision=0,
                            expected_fingerprint=first.fingerprint, confirmed=True)
    # Approved replacement saved in a later report at another site advances
    # the contract default for future reports.
    second, second_assets = picture('business_hours_workflow', 'green')
    later = with_block(fresh(a2, month=11), second)
    assert standards.publish_reviewed_workflows(later, second_assets) == ('business_hours_workflow',)
    item = standards.load_standards(a1.contract).workflows[0]
    assert item.block.asset_hashes == second.asset_hashes
    # Saving an older report afterwards must not roll the default back.
    third, third_assets = picture('business_hours_workflow', 'red')
    older = with_block(fresh(a1, month=10), third)
    assert standards.publish_reviewed_workflows(older, third_assets) == ()
    item = standards.load_standards(a1.contract).workflows[0]
    assert item.block.asset_hashes == second.asset_hashes


def test_chart_report_save_publishes_contract_wide_and_contract_wins(scopes):
    a1, a2, b1 = scopes
    site_block, site_assets = picture('org_chart', 'blue')
    site_draft = with_block(fresh(a1), site_block)
    charts.save_default(site_draft, site_block, site_assets, scope='site',
                        expected_revision=0, expected_fingerprint=site_block.fingerprint,
                        confirmed=True)
    # Approved chart saved in an ordinary report becomes the contract chart.
    block, assets = picture('org_chart', 'red')
    draft = with_block(fresh(a2), block)
    assert charts.publish_reviewed_picture(draft, assets, key='org_chart') is True
    for profile in (a1, a2):
        filled_assets = {}
        filled = charts.apply_defaults(fresh(profile, month=11), filled_assets)
        assert block_of(filled, 'org_chart').asset_hashes == block.asset_hashes
    assert charts.apply_defaults(fresh(b1, month=11), {}) == fresh(b1, month=11)
    # Re-saving the contract copy itself does not churn the default.
    filled = charts.apply_defaults(fresh(a1, month=11), {})
    assert charts.publish_reviewed_picture(filled, assets, key='org_chart') is False


def test_contact_picture_saved_contract_wide_for_other_sites_and_months(scopes):
    a1, a2, b1 = scopes
    block, assets = picture('contact_matrix', 'purple')
    draft = with_block(fresh(a1), block)
    assert charts.publish_reviewed_picture(draft, assets, key='contact_matrix') is True
    filled_assets = {}
    undecided = ('contact_matrix',)
    filled = charts.apply_defaults(fresh(a2, month=11), filled_assets, key='contact_matrix', undecided=undecided)
    assert block_of(filled, 'contact_matrix').asset_hashes == block.asset_hashes
    assert set(filled_assets) == set(block.asset_hashes)
    # Populated report copy stays pinned; no cross-contract leak.
    own, _ = picture('contact_matrix', 'orange')
    pinned = with_block(fresh(a2, month=11), own)
    assert charts.apply_defaults(pinned, {}, key='contact_matrix', undecided=undecided) == pinned
    assert charts.apply_defaults(
        fresh(b1, month=11), {}, key='contact_matrix', undecided=undecided) == fresh(b1, month=11)


ROLES = ('org_chart', 'contact_matrix', 'business_hours_workflow', 'after_hours_workflow')


def share(draft, assets, before=None):
    """What a shared save does for every page of the organization section."""
    guided._retain_approved_pictures(draft, assets, before)


def shared(contract, key):
    if key in standards.WORKFLOW_KEYS:
        items = [item for item in standards.load_standards(contract).workflows if item.key == key]
    else:
        items = charts.load_defaults(contract, key).charts
    return items[0].block if items else None


def started(p, month=10):
    """A new report at this site, with everything the contract has approved."""
    assets, undecided = {}, guided._undecided_pictures(library.load_profile(p.contract, p.key))
    draft = standards.apply_defaults(fresh(p, month), assets, undecided=undecided)
    for key in ('org_chart', 'contact_matrix'):
        draft = charts.apply_defaults(draft, assets, key=key, undecided=undecided)
    return draft, assets


@pytest.mark.parametrize('key', ROLES)
@pytest.mark.parametrize('month', (10, 11), ids=('same_month', 'later_month'))
def test_saving_an_unchanged_report_again_keeps_what_another_site_approved_since(scopes, key, month):
    a1, a2, b1 = scopes
    first, first_assets = picture(key, 'navy')
    north = with_block(fresh(a1, month), first)
    share(north, first_assets)
    second, second_assets = picture(key, 'green')
    if month == 11:  # An older month never replaces a newer one.
        share(with_block(fresh(a2), second), second_assets)
        assert shared(a1.contract, key).asset_hashes == first.asset_hashes
    share(with_block(fresh(a2, month), second), second_assets)
    assert shared(a1.contract, key).asset_hashes == second.asset_hashes
    # North saves its report once more, with a change somewhere else: no new decision on this page.
    share(replace(north, prepared_by='Synthetic Colleague'), first_assets, before=north)
    assert shared(a1.contract, key).asset_hashes == second.asset_hashes
    # A new picture is one.
    third, third_assets = picture(key, 'orange')
    share(with_block(north, third), third_assets, before=north)
    assert shared(a1.contract, key).asset_hashes == third.asset_hashes
    assert shared(b1.contract, key) is None


@pytest.mark.parametrize('key', ROLES)
def test_approving_the_same_picture_for_a_later_month_counts_for_that_month(scopes, key):
    a1, a2, _ = scopes
    first, first_assets = picture(key, 'navy')
    share(with_block(fresh(a1), first), first_assets)
    share(with_block(fresh(a1, 11), first), first_assets)
    second, second_assets = picture(key, 'green')
    share(with_block(fresh(a2), second), second_assets)
    assert shared(a1.contract, key).asset_hashes == first.asset_hashes


@pytest.mark.parametrize('key', ROLES)
def test_approving_what_the_contract_already_has_makes_no_new_version(scopes, key):
    a1, a2, _ = scopes
    block, assets = picture(key, 'navy')
    share(with_block(fresh(a1), block), assets)

    def stored():
        return {path: path.read_bytes() for path in library._root().rglob('*') if path.is_file()}
    before = stored()
    share(with_block(fresh(a2), block), assets)
    assert stored() == before


@pytest.mark.parametrize('key', ROLES)
def test_a_picture_is_shared_once_its_source_page_is_approved(scopes, key):
    """It was reviewed before, but the page it came from was not approved for this site then."""
    a1, a2, _ = scopes
    current, assets = picture(key, 'green')
    share(with_block(fresh(a2), current), assets)
    source = ReportSource('a' * 64, 'synthetic-pages.pdf', 'b' * 64, '.pdf', page_texts=('Synthetic page.',),
                          selected_pages=(1,))
    source = replace(source, client_page_reviews=((1, page_fingerprint(source, 1)),))
    page, assets = picture(key, 'navy')
    reference = f'{source.id}:1:{source.fingerprint}'
    page = replace(page, references=(reference,), asset_provenance=((page.asset_hashes[0], (reference,)),))

    def report(origin):
        block = approve_all_assets(refresh_asset_source_context(page, (origin,)))
        assert not pending_asset_indexes(block)
        return replace(with_block(fresh(a1), block), sources=(origin,))

    held = report(replace(source, facility='Foreign Site'))
    share(held, assets)
    assert shared(a1.contract, key).asset_hashes == current.asset_hashes
    share(report(correct_scope(source, a1, ('a1',))), assets, before=held)
    assert shared(a1.contract, key).asset_hashes == page.asset_hashes


def test_one_picture_that_cannot_be_shared_is_named_and_does_not_stop_the_others(scopes, monkeypatch):
    a1, _, _ = scopes
    draft, assets, said = fresh(a1), {}, []
    for key in ROLES:
        block, raw = picture(key, 'navy')
        draft, assets = with_block(draft, block), {**assets, **raw}
    real = charts.save_default

    def save(*args, key, **options):
        if key == 'org_chart':
            raise OSError('Synthetic full disk')
        return real(*args, key=key, **options)

    with monkeypatch.context() as broken:
        broken.setattr(charts, 'save_default', save)
        broken.setattr(guided.st, 'warning', said.append)
        share(draft, assets)
    assert len(said) == 1 and said[0].endswith('Synthetic full disk')
    assert [key for key in ROLES if shared(a1.contract, key) is None] == ['org_chart']


PANEL = """
from dataclasses import replace
import streamlit as st
from app.monthly_report_org_chart_defaults_ui import render_chart_defaults
draft = st.session_state['draft']
for key in ('org_chart', 'contact_matrix'):
    block = next(b for b in draft.blocks if b.key == key)
    block, chosen = render_chart_defaults(draft, block, st.session_state['assets'], 'test')
    draft = replace(draft, blocks=tuple(block if b.key == key else b for b in draft.blocks))
st.session_state['draft'] = draft
"""


@pytest.mark.parametrize('key,name', [('org_chart', 'chart'), ('contact_matrix', 'contact page')])
def test_the_panel_publishes_and_reuses_exactly_its_own_part(scopes, key, name):
    a1, a2, _ = scopes
    page, assets = picture(key, 'navy')

    def press(app, label):
        next(b for b in app.button if b.label == label).click().run()
        assert not app.exception and not app.warning

    def panel(draft, assets):
        app = AppTest.from_string(PANEL, default_timeout=20)
        app.session_state['draft'], app.session_state['assets'] = draft, assets
        return app.run()

    pending = replace(page, client_asset_reviews=(), reviewed_fingerprint='')
    app = panel(with_block(fresh(a1), pending), assets)
    publish, agree = f'Publish {name} default', f'Make this reviewed {name} available'
    assert next(b for b in app.button if b.label == publish).disabled
    assert f'Review every {name} picture first (1 still need review).' in [c.value for c in app.caption]
    app = panel(with_block(fresh(a1), page), assets)
    next(c for c in app.checkbox if c.label.startswith(agree)).check().run()
    press(app, publish)
    assert [role for role in ROLES if shared(a1.contract, role)] == [key]
    # The other site has a page of its own and takes the contract's with one press.
    own, own_assets = picture(key, 'orange')
    south = with_block(fresh(a2), replace(own, text='Synthetic note'))
    app = panel(south, own_assets)
    press(app, f'Use saved {name} in this report')
    taken = app.session_state['draft']
    assert (block_of(taken, key).asset_hashes, block_of(taken, key).text) == (page.asset_hashes, 'Synthetic note')
    assert not pending_asset_indexes(block_of(taken, key))
    assert with_block(taken, block_of(south, key)) == south
    assert shared(a1.contract, key).asset_hashes == page.asset_hashes


def boxes(title):
    return approve_all_assets(ResolvedBlock('org_chart', 'This month', org_nodes=(
        OrgChartNode('lead', 'Synthetic Lead', title), OrgChartNode('tech', 'Synthetic Tech', 'Technician', 'lead'))))


def test_an_unchanged_copy_of_a_chart_made_of_boxes_is_not_published_again(scopes):
    """Boxes have no picture that names the contract as their source."""
    a1, a2, _ = scopes
    share(with_block(fresh(a1), boxes('Site lead')), {})
    copy, _ = started(a2)
    assert block_of(copy, 'org_chart').org_nodes == boxes('Site lead').org_nodes
    share(with_block(fresh(a1), boxes('Regional lead')), {})
    share(copy, {})
    assert shared(a1.contract, 'org_chart').org_nodes == boxes('Regional lead').org_nodes
    # The same copy with one changed box is this site's decision.
    changed = with_block(copy, replace(block_of(copy, 'org_chart'), org_nodes=boxes('Site director').org_nodes))
    share(changed, {}, before=copy)
    assert shared(a1.contract, 'org_chart').org_nodes == boxes('Site director').org_nodes


@pytest.mark.parametrize('key', ROLES)
@pytest.mark.parametrize('kind', ('left_out', 'left_out_with_its_picture', 'never_mentioned'))
def test_only_a_part_that_nobody_left_out_is_filled(scopes, key, kind):
    a1, a2, _ = scopes
    approved, assets = picture(key, 'navy')
    share(with_block(fresh(a1), approved), assets)
    draft = fresh(a2, 11)
    if kind == 'never_mentioned':  # An uploaded report has no entry for such a part.
        draft = replace(draft, blocks=tuple(b for b in draft.blocks if b.key != key))
    else:
        references = ('docx:' + 'a' * 64 + ':image1',) if kind == 'left_out_with_its_picture' else ()
        draft = with_block(draft, ResolvedBlock(key, 'Omit', references=references))
    undecided = (key,) if kind == 'left_out_with_its_picture' else ()
    if key in standards.WORKFLOW_KEYS:
        got = standards.apply_defaults(draft, {}, undecided=undecided)
    else:
        got = charts.apply_defaults(draft, {}, key=key, undecided=undecided)
    if kind == 'never_mentioned':
        assert block_of(got, key).asset_hashes == approved.asset_hashes
    else:
        assert got == draft


@pytest.mark.parametrize('field', ('rows', 'extra_tables'))
def test_a_sites_contact_table_is_never_printed_beside_the_contracts_picture(scopes, field):
    a1, a2, _ = scopes
    approved, assets = picture('contact_matrix', 'navy')
    share(with_block(fresh(a1), approved), assets)
    rows = (('A2', 'Site lead', 'Synthetic Contact'),)
    table = rows if field == 'rows' else (ReportTable(('Facility', 'Role', 'Name'), rows),)
    draft = with_block(fresh(a2), ResolvedBlock('contact_matrix', 'This month', **{field: table}))
    assert charts.apply_defaults(draft, {}, key='contact_matrix', undecided=('contact_matrix',)) == draft


def next_month(draft, profile):
    """The page's next month: last month's work, with the contract's current pictures."""
    assets = {}
    following = start_report_month(draft, ReportPeriod(2026, 11), profile=profile)
    return guided._follow_contract_pictures(following, assets), assets, following


@pytest.mark.parametrize('key', ROLES)
def test_a_new_month_takes_the_current_version_in_place_of_an_unchanged_copy(scopes, key):
    a1, a2, _ = scopes
    first, first_assets = picture(key, 'navy')
    share(with_block(fresh(a1), first), first_assets)
    october, _ = started(a2)
    assert block_of(october, key).asset_hashes == first.asset_hashes
    library.save_snapshot(october, expected_revision=0, assets=tuple(first_assets.items()))
    second, second_assets = picture(key, 'green')
    share(with_block(fresh(a1, 11), second), second_assets)
    november, assets, _ = next_month(october, a2)
    assert block_of(november, key).asset_hashes == second.asset_hashes
    assert assets == second_assets
    assert not pending_asset_indexes(block_of(november, key))
    assert library.load_snapshot(a2.contract, a2.key, october.period).draft == october


@pytest.mark.parametrize('key', ROLES)
@pytest.mark.parametrize('kind', ('own_picture', 'left_out', 'page_added'))
def test_a_new_month_keeps_what_the_site_decided_itself(scopes, key, kind):
    a1, a2, _ = scopes
    first, first_assets = picture(key, 'navy')
    share(with_block(fresh(a1), first), first_assets)
    october, _ = started(a2)
    own, _ = picture(key, 'orange')
    copy = block_of(october, key)
    mine = {'own_picture': own, 'left_out': replace(copy, source='Omit'),
            'page_added': approve_all_assets(replace(copy, asset_hashes=(*copy.asset_hashes, *own.asset_hashes)))}[kind]
    october = with_block(october, mine)
    second, second_assets = picture(key, 'green')
    share(with_block(fresh(a1, 11), second), second_assets)
    november, assets, following = next_month(october, a2)
    assert november == following and assets == {}
    assert block_of(november, key).asset_hashes == mine.asset_hashes


def test_a_note_beside_the_contracts_picture_stays_when_the_picture_changes(scopes):
    a1, a2, _ = scopes
    first, first_assets = picture('org_chart', 'navy')
    share(with_block(fresh(a1), first), first_assets)
    october, _ = started(a2)
    october = with_block(october, replace(block_of(october, 'org_chart'), text='Reviewed with the site lead.'))
    second, second_assets = picture('org_chart', 'green')
    share(with_block(fresh(a1, 11), second), second_assets)
    chart = block_of(next_month(october, a2)[0], 'org_chart')
    assert (chart.asset_hashes, chart.text) == (second.asset_hashes, 'Reviewed with the site lead.')


@pytest.mark.parametrize('key', ROLES)
def test_a_sites_own_caption_stays_and_is_checked_against_the_new_picture(scopes, key):
    a1, a2, _ = scopes
    first, first_assets = picture(key, 'navy')
    share(with_block(fresh(a1), first), first_assets)
    october, _ = started(a2)
    october = with_block(october, approve_all_assets(
        replace(block_of(october, key), asset_captions=('Synthetic caption',))))
    second, second_assets = picture(key, 'green')
    share(with_block(fresh(a1, 11), second), second_assets)
    page = block_of(next_month(october, a2)[0], key)
    assert (page.asset_hashes, page.asset_captions) == (second.asset_hashes, ('Synthetic caption',))
    assert list(pending_asset_indexes(page)) == [0]


def test_an_unreadable_contract_picture_leaves_last_months_pages_as_they_were(scopes, monkeypatch):
    a1, a2, _ = scopes
    old, new = {}, {}
    for key in ROLES:
        block, assets = picture(key, 'navy')
        old[key] = block
        share(with_block(fresh(a1), block), assets)
    october, _ = started(a2)
    for key in ROLES:
        block, assets = picture(key, 'green')
        new[key] = block
        share(with_block(fresh(a1, 11), block), assets)
    path = charts._path(a1.contract, 'contact_matrix') / 'assets' / new['contact_matrix'].asset_hashes[0]
    path.unlink()  # The app keeps its pictures write-protected.
    path.write_bytes(b'not the saved picture')
    said = []
    monkeypatch.setattr(guided.st, 'warning', said.append)
    november, assets, following = next_month(october, a2)
    assert november == following and assets == {}
    assert {key: block_of(november, key).asset_hashes for key in ROLES} == {
        key: block.asset_hashes for key, block in old.items()}
    assert len(said) == 1 and "This report keeps last month's pictures" in said[0]
