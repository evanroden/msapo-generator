"""Contract-wide approved organization picture defaults; never migrate on read.

Owner decision 2026-12-29: an approved org chart or contact-matrix picture
is saved for the entire contract, all sites and reports going forward.
Reports contain copies, not live pointers, so saved reports stay pinned.
A new month takes the current version in place of an unchanged copy; what a
report added or changed itself stays.
Legacy single-site chart entries remain readable until a contract chart
is published, which then wins for every site.
"""
from dataclasses import asdict, dataclass, replace
from functools import partial
from io import BytesIO
import hashlib
import re

from PIL import Image

from app.image_open import open_image
from app import monthly_report_library as library
from app.monthly_report_asset_review import approve_all_assets, asset_context, pending_asset_indexes, refresh_asset_source_context
from app.monthly_report_model import ResolvedBlock
from app.monthly_report_page_reference import page_identity

# Bounded PNG decode; the encoded 30 MiB byte cap alone is not a pixel cap.
MAX_STANDING_PICTURE_PIXELS = 40_000_000

@dataclass(frozen=True)
class ChartDefault:
    site_key: str
    block: ResolvedBlock
    origin_profile: str
    origin_fingerprint: str
    saved_at: str
    source_period: str = ''

@dataclass(frozen=True)
class ChartDefaults:
    revision: int = 0
    charts: tuple[ChartDefault, ...] = ()


def _contract(contract):
    from app.monthly_report_directory import canonical_contract
    value = canonical_contract(contract).casefold()
    library._contract_directory(value)
    return value


_STORES = {'org_chart': 'org_chart_defaults', 'contact_matrix': 'contact_picture_defaults'}
_REFERENCES = {'org_chart': 'contract-org-chart:v1:', 'contact_matrix': 'contract-contact-picture:v1:'}


def _path(contract, key='org_chart'):
    return library._root() / _STORES[key] / library._contract_directory(_contract(contract))


def _site(profile, scope):
    if scope == 'contract':
        return ''
    if scope != 'site' or len(profile.facilities) != 1:
        raise library.LibraryError('A site chart requires exactly one selected site.')
    return library._valid_key(profile.facilities[0].key)


def eligible(block, key='org_chart'):
    from app.monthly_report_visuals import org_chart_problem, validate_org
    if block and block.org_nodes:
        try:
            validate_org(block.org_nodes)
        except ValueError:
            return False
    if key == 'contact_matrix':
        return bool(block and block.key == key and block.source != 'Omit'
            and not block.ai_written and not block.ai_paragraphs
            and bool(block.asset_hashes) and not block.org_nodes
            and not pending_asset_indexes(block))
    return bool(block and block.key == 'org_chart' and block.source != 'Omit'
        and not block.ai_written and not block.ai_paragraphs
        and bool(block.asset_hashes) != bool(block.org_nodes)
        and not pending_asset_indexes(block)
        and (not block.org_nodes or not org_chart_problem(block.org_nodes)))


def load_defaults(contract, key='org_chart'):
    path = _path(contract, key) / 'manifest.json'
    return _read(path, contract, key) if path.exists() else ChartDefaults()


def _read(path, contract, key):
    try:
        data = library._read(path)
        if data.get('schema') != 1 or data.get('contract') != _contract(contract):
            raise ValueError('Scope mismatch')
        items = tuple(ChartDefault(v['site_key'],library.block_from_dict(v['block']),
                    v['origin_profile'],v['origin_fingerprint'],v['saved_at'],
                    v.get('source_period','')) for v in data['charts'])
        if type(data['revision']) is not int or data['revision'] < 1 or len({v.site_key for v in items}) != len(items):
            raise ValueError('Invalid revision or duplicate scope')
        for item in items:
            if not isinstance(item.site_key,str):
                raise ValueError('Invalid chart scope')
            if item.site_key:
                library._valid_key(item.site_key)
            if (not eligible(item.block, key) or not isinstance(item.source_period, str)
                    or any(not isinstance(value, str) or not value
                    for value in (item.origin_profile, item.origin_fingerprint, item.saved_at))):
                raise ValueError('Invalid chart')
        return ChartDefaults(data['revision'],items)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise library.LibraryError('Saved chart defaults could not be read. Originals were retained.') from exc


def _contract_copy(contract, block, key):
    """Whether this is still the contract's own picture or chart, in its current or an earlier version."""
    copied = {ref for ref in (*block.references, *(ref for index in range(len(block.asset_hashes))
                                                   for ref in asset_context(block, index)))
              if ref.startswith(_REFERENCES[key])}
    if not copied:
        return False
    versions = [item.block for path in sorted((_path(contract, key) / 'history').glob('*.json'))
                for item in _read(path, contract, key).charts if copied & set(item.block.references)]
    return not versions or any((version.asset_hashes, version.org_nodes) == (block.asset_hashes, block.org_nodes)
                               for version in versions)


def selected_default(profile, state):
    # The contract picture represents every site; a legacy site entry is
    # only a fallback until a contract picture is published.
    site = profile.facilities[0].key if len(profile.facilities) == 1 else None
    return next((v for v in state.charts if not v.site_key),None) or next(
        (v for v in state.charts if site is not None and v.site_key == site),None)


def _verify(reference, raw):
    if (not library._ASSET.fullmatch(reference) or len(raw) > library.MAX_ASSET_BYTES
            or library.asset_reference(raw,reference.rsplit('.',1)[-1]) != reference):
        raise library.LibraryError('Chart picture failed its size or integrity check.')
    # A filename that hashes correctly is not necessarily a decodable picture.
    # Inspect only the bounded copy, including on saved-default readback.
    expected = 'PNG' if reference.endswith('.png') else 'JPEG'
    try:
        with open_image(BytesIO(raw), formats=(expected,)) as picture:
            if picture.format != expected:
                raise ValueError('The chart image does not match its saved file type.')
            if picture.width * picture.height > MAX_STANDING_PICTURE_PIXELS:
                raise ValueError('Chart picture exceeds the safe decoded-pixel budget.')
            picture.verify()
        if expected == 'PNG':
            # PNG verify() checks chunk CRCs, not complete pixel raster data.
            # Decode only after checking the pixel budget; do not expand bombs.
            with open_image(BytesIO(raw), formats=(expected,)) as picture:
                picture.load()
        if expected == 'JPEG':
            # JPEG verify() accepts some truncated scans; a draft-resolution
            # decode checks the complete stream without full-size expansion.
            with open_image(BytesIO(raw), formats=(expected,)) as picture:
                picture.draft('RGB', (1024, 1024))
                picture.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise library.LibraryError('A chart picture is not a readable PNG or JPEG.') from exc
    return raw


def read_asset(contract, reference, key='org_chart'):
    if not library._ASSET.fullmatch(reference):
        raise library.LibraryError('Invalid chart picture reference.')
    try:
        with (_path(contract, key) / 'assets' / reference).open('rb') as source:
            return _verify(reference, source.read(library.MAX_ASSET_BYTES + 1))
    except OSError as exc:
        raise library.LibraryError('A saved chart picture is unavailable.') from exc


def source_pages_allowed(block, sources, profile):
    from app.monthly_report_content_policy import page_allowed
    index = {s.id:s for s in sources}
    from app.monthly_report_source_scope import visual_source_scope_valid
    references = {r for i in range(len(block.asset_hashes)) for r in asset_context(block,i)}
    if block.org_nodes:
        references.update(block.references)
    for ref in references:
        if ref.startswith(('docx:','contract-org-chart:v1:','contract-contact-picture:v1:','asset-source-context:v1:')):
            continue
        parts = ref.split(':')
        identity = page_identity(ref)
        if identity is None or not re.fullmatch(r'[a-f0-9]{64}',parts[2]):
            return False
        source, page = index.get(identity[0]), identity[1]
        if source is None or page not in source.selected_pages or not 1 <= page <= len(source.page_texts) or not page_allowed(source,page) or not visual_source_scope_valid(source,profile,artwork_keys=(block.key,)):
            return False
    return True


def save_default(draft, block, assets, *, scope, expected_revision, expected_fingerprint, confirmed, key='org_chart', source_period=None):
    actor = library._confirmation(draft.prepared_by,confirmed)
    if draft.synthetic:
        raise library.LibraryError('Demonstration reports cannot publish chart defaults.')
    if type(expected_revision) is not int or expected_revision < 0:
        raise library.LibraryError('Review the saved chart version first.')
    if block.fingerprint != expected_fingerprint or next((b for b in draft.blocks if b.key==key),None) != block:
        raise library.RevisionConflict('This chart changed. Review it before publishing.')
    site = _site(draft.profile,scope)
    checked = refresh_asset_source_context(block,draft.sources)
    if not eligible(checked, key) or not source_pages_allowed(checked,draft.sources,draft.profile):
        raise library.LibraryError('Include and review the chart, its source pages and their selected-site scope before publishing.')
    prepared = {ref:_verify(ref,assets[ref] if ref in assets else library.read_asset(draft.profile.contract,draft.profile.key,ref)) for ref in block.asset_hashes}
    identity = hashlib.sha256(library._json((_contract(draft.profile.contract),site,key,asdict(checked)))).hexdigest()
    reference = _REFERENCES[key] + identity
    # Share chart content only, not neighboring contacts, notes or tables.
    pinned = approve_all_assets(ResolvedBlock(key,'Library',asset_hashes=checked.asset_hashes,
                org_nodes=checked.org_nodes,references=(reference,),
                asset_provenance=tuple((ref,(reference,)) for ref in checked.asset_hashes)))
    path = _path(draft.profile.contract, key)
    with library._locked(path):
        current = load_defaults(draft.profile.contract, key)
        if current.revision != expected_revision:
            raise library.RevisionConflict('Saved charts changed. Review the latest version before publishing.')
        item = ChartDefault(site,pinned,draft.profile.key,checked.fingerprint,library._now(),
                            draft.period.key if source_period is None else source_period)
        entries = {v.site_key:v for v in current.charts}; entries[site] = item
        state = ChartDefaults(current.revision+1,tuple(entries[k] for k in sorted(entries)))
        for ref,raw in prepared.items():
            target=path/'assets'/ref
            if target.exists():
                with target.open('rb') as source:
                    _verify(ref,source.read(library.MAX_ASSET_BYTES + 1))
            else:
                library._atomic_write(target,raw)
        raw=library._json({'schema':1,'contract':_contract(draft.profile.contract),'actor':actor,**asdict(state)})
        library._atomic_write(path/'history'/f'{state.revision:08d}.json',raw)
        library._atomic_write(path/'manifest.json',raw)
    return state


def use_default(draft, block, assets, *, expected_revision, expected_fingerprint, key='org_chart'):
    if block.fingerprint != expected_fingerprint or next((b for b in draft.blocks if b.key==key),None) != block:
        raise library.RevisionConflict('This chart changed. Review before replacing it.')
    state=load_defaults(draft.profile.contract, key)
    if state.revision != expected_revision:
        raise library.RevisionConflict('Saved charts changed. Review the latest version first.')
    item=selected_default(draft.profile,state)
    if item is None:
        raise library.LibraryError('No approved chart is saved for this scope.')
    prepared={ref:read_asset(draft.profile.contract,ref,key) for ref in item.block.asset_hashes}
    references=block.references
    if not block.text.strip() and not block.rows and not block.extra_tables and not block.ai_paragraphs:
        # No surrounding authored content relies on the replaced chart's provenance.
        references=()
    result=replace(block,source='This month',org_nodes=item.block.org_nodes,asset_hashes=item.block.asset_hashes,
        asset_captions=(),asset_instances=(),asset_provenance=item.block.asset_provenance,
        references=tuple(dict.fromkeys((*references,*item.block.references))),
        reviewed_fingerprint='',client_reviewed_fingerprint='',client_asset_reviews=(), client_asset_deferrals=())
    assets.update(prepared)
    return approve_all_assets(result)


def apply_defaults(draft, assets, *, initial_profile_state=None, key='org_chart', undecided=()):
    """Only called for fresh reports; populated, omitted and excluded copies win.

    undecided names the optional parts nobody has chosen for this site yet. A
    new report leaves those out by itself, which is not a person's choice.
    An uploaded report has no entry at all for a part it never mentioned.
    """
    block=next((b for b in draft.blocks if b.key==key),None)
    target=draft
    if block is None:
        block=ResolvedBlock(key,'This month')
        target=replace(draft,blocks=(*draft.blocks,block))
    elif block.source=='Omit' and (key not in undecided or block.references):
        return draft
    if key=='contact_matrix' and (block.rows or block.extra_tables):
        # The site's own contact table is not printed beside the contract's picture.
        return draft
    # Only _initial_draft supplies this proof: a just-copied profile library
    # chart is a fallback, not an explicit site override. Never use this path
    # for imported, resumed, carried or manually authored report copies.
    initial_seed = (initial_profile_state is not None
        and initial_profile_state.profile == draft.profile
        and initial_profile_state.block(key) == block)
    if not initial_seed and (block.text.strip() or block.rows or block.extra_tables or block.asset_hashes or block.org_nodes or block.ai_paragraphs):
        return draft
    if not any(s.included and s.key not in draft.profile.excluded_sections and any(b.key==key for b in s.blocks) for s in draft.sections):
        return draft
    state=load_defaults(draft.profile.contract, key)
    if selected_default(draft.profile,state) is None:
        return draft
    updated=use_default(target,block,assets,expected_revision=state.revision,expected_fingerprint=block.fingerprint,key=key)
    return replace(target,blocks=tuple(updated if b.key==key else b for b in target.blocks))


def follow_contract(draft, assets, *, key='org_chart'):
    """Give a new month the contract's current version of what last month copied from the contract.

    A picture or chart this report added or changed itself stays, and a part it left out stays left out.
    """
    from app.monthly_report_reference_visuals import with_own_captions
    block = next((b for b in draft.blocks if b.key == key), None)
    if block is None or block.source == 'Omit' or not _contract_copy(draft.profile.contract, block, key):
        return draft
    state = load_defaults(draft.profile.contract, key)
    item = selected_default(draft.profile, state)
    if item is None or (item.block.asset_hashes, item.block.org_nodes) == (block.asset_hashes, block.org_nodes):
        return draft
    updated = with_own_captions(use_default(draft, block, assets, expected_revision=state.revision,
                                            expected_fingerprint=block.fingerprint, key=key), block)
    return replace(draft, blocks=tuple(updated if b.key == key else b for b in draft.blocks))


def _approved(draft, block, *, key):
    """Whether saving this report shares this part: printed, reviewed, and only from approved source pages."""
    if (block.source == 'Omit' or not block.asset_hashes and not block.org_nodes
            or not any(s.included and s.key not in draft.omitted_sections
                       and s.key not in draft.profile.excluded_sections
                       and any(b.key == key for b in s.blocks) for s in draft.sections)):
        return False
    checked = refresh_asset_source_context(block, draft.sources)
    return eligible(checked, key) and source_pages_allowed(checked, draft.sources, draft.profile)


def publish_reviewed_picture(draft, assets, *, key, before=None):
    """Save an approved picture contract-wide after a successful report save.

    before is the report this save builds on; contract_month has the rule for
    what replaces the current version. Unchanged copies of a contract picture,
    unreviewed pictures and pictures whose source pages are not approved for
    this report are skipped. Returns True when the contract default changed.
    """
    from app.monthly_report_reference_visuals import contract_month
    if draft.synthetic or key not in _STORES:
        return False
    approved = partial(_approved, key=key)
    block = next((b for b in draft.blocks if b.key == key), None)
    if block is None or not approved(draft, block) or _contract_copy(draft.profile.contract, block, key):
        return False
    current = load_defaults(draft.profile.contract, key)
    # The contract's own entry sorts first. A legacy site entry was somebody's
    # decision too, so an old picture does not take its place unasked either.
    month = contract_month(draft, block, before, next(iter(current.charts), None), approved)
    if month is None:
        return False
    state = save_default(draft, block, assets, scope='contract',
                         expected_revision=current.revision,
                         expected_fingerprint=block.fingerprint, confirmed=True, key=key, source_period=month)
    return state.revision != current.revision
