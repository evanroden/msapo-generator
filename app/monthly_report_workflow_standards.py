"""Explicit, versioned outage-procedure defaults for one contract.

The old global store is read-only migration input. Opening a report never seeds
standing data, discovers other contracts, or adopts legacy procedures.
"""
from dataclasses import asdict, dataclass, replace
from io import BytesIO
import hashlib
import re

from PIL import Image

from app.image_open import open_image
from app import monthly_report_library as library
from app.monthly_report_asset_review import approve_all_assets, asset_context, pending_asset_indexes, refresh_asset_source_context
from app.monthly_report_model import ResolvedBlock, profile_sections
from app.monthly_report_page_reference import page_identity

WORKFLOW_KEYS = ("business_hours_workflow", "after_hours_workflow")
# Bounded PNG raster decode: a 30 MiB compressed PNG can expand to gigabytes.
# Existing disposable image-conversion paths also cap raster work at 40 MP.
MAX_STANDING_PICTURE_PIXELS = 40_000_000


@dataclass(frozen=True)
class WorkflowStandard:
    key: str
    block: ResolvedBlock
    origin_contract: str
    origin_profile: str
    origin_fingerprint: str
    saved_at: str
    source_period: str = ""


@dataclass(frozen=True)
class WorkflowStandards:
    revision: int
    workflows: tuple[WorkflowStandard, ...]


def _contract(contract):
    from app.monthly_report_directory import canonical_contract
    # Match the directory's case/whitespace identity, never fuzzy aliases.
    value = canonical_contract(contract).casefold()
    library._contract_directory(value)  # Validate before any path is used.
    return value


def _path(contract=None):
    root = library._root() / "workflow_standards"
    return root if contract is None else root / "contracts" / library._contract_directory(_contract(contract))


def _eligible(block):
    return bool(block and block.key in WORKFLOW_KEYS and block.source != "Omit"
                and block.asset_hashes and not block.ai_written and not block.ai_paragraphs
                and not pending_asset_indexes(block))


def load_standards(contract=None):
    """Without a contract, read legacy migration input only; never use as defaults."""
    path = _path(contract) / "manifest.json"
    return _read(path, contract) if path.exists() else WorkflowStandards(0, ())


def _read(path, contract):
    try:
        value = library._read(path)
        if contract is not None and (value.get("workflow_scope") != "contract"
                                    or value.get("contract") != _contract(contract)):
            raise ValueError("Contract identity mismatch")
        workflows = tuple(WorkflowStandard(
            key=item["key"], block=library.block_from_dict(item["block"]),
            origin_contract=item["origin_contract"], origin_profile=item["origin_profile"],
            origin_fingerprint=item["origin_fingerprint"], saved_at=item["saved_at"],
            source_period=item.get("source_period", ""),
        ) for item in value["workflows"])
        if (type(value["revision"]) is not int or value["revision"] < 1
                or len(workflows) > 2 or len({item.key for item in workflows}) != len(workflows)
                or any(item.key not in WORKFLOW_KEYS or item.block.key != item.key
                       or not _eligible(item.block)
                       or any(not isinstance(text, str) or not text for text in (
                           item.origin_contract, item.origin_profile, item.origin_fingerprint, item.saved_at))
                       or not isinstance(item.source_period, str)
                       or item.source_period and not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", item.source_period)
                       or (contract is not None and _contract(item.origin_contract) != _contract(contract))
                       for item in workflows)):
            raise ValueError("Invalid procedure manifest")
        return WorkflowStandards(value["revision"], workflows)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise library.LibraryError("The saved outage procedures could not be read. Originals were retained.") from exc


def _contract_copy(contract, block):
    """Whether these are still the contract's own diagrams, in their current or an earlier version."""
    copied = {ref for index in range(len(block.asset_hashes)) for ref in asset_context(block, index)
              if ref.startswith("contract-workflow-standard:v1:")}
    if not copied:
        return False
    versions = [item.block for path in sorted((_path(contract) / "history").glob("*.json"))
                for item in _read(path, contract).workflows if copied & set(item.block.references)]
    return not versions or any(version.asset_hashes == block.asset_hashes for version in versions)


def _verify_asset(reference, raw):
    if not library._ASSET.fullmatch(reference):
        raise library.LibraryError("Invalid workflow asset reference.")
    if len(raw) > library.MAX_ASSET_BYTES:
        raise library.LibraryError("The workflow picture exceeds the size limit.")
    if library.asset_reference(raw, reference.rsplit(".", 1)[-1]) != reference:
        raise library.LibraryError("A workflow picture failed its integrity check.")
    # A matching content hash alone does not prove these bytes can be rendered.
    # Check only the disposable in-memory bytes, never rewrite the original.
    expected = "PNG" if reference.endswith(".png") else "JPEG"
    try:
        with open_image(BytesIO(raw), formats=(expected,)) as picture:
            if picture.format != expected:
                raise ValueError("Picture bytes do not match the saved file type.")
            if picture.width * picture.height > MAX_STANDING_PICTURE_PIXELS:
                raise ValueError("Workflow picture exceeds the safe decoded-pixel budget.")
            picture.verify()
        if expected == "PNG":
            # PNG verify() checks chunk CRCs, not that IDAT decodes enough
            # scanlines for the declared dimensions. Limit pixels first.
            with open_image(BytesIO(raw), formats=(expected,)) as picture:
                picture.load()
        if expected == "JPEG":
            # Pillow's verify() checks JPEG headers but accepts some incomplete
            # entropy streams. Decode a draft-resolution copy to detect them
            # without expanding an original full-size photograph in memory.
            with open_image(BytesIO(raw), formats=(expected,)) as picture:
                picture.draft("RGB", (1024, 1024))
                picture.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise library.LibraryError("A workflow picture is not a readable PNG or JPEG.") from exc
    return raw


def read_asset(reference, *, contract=None):
    if not library._ASSET.fullmatch(reference):
        raise library.LibraryError("Invalid workflow asset reference.")
    path = _path(contract) / "assets" / reference
    try:
        with path.open("rb") as source:
            raw = source.read(library.MAX_ASSET_BYTES + 1)
    except OSError as exc:
        raise library.LibraryError("A saved workflow picture is unavailable.") from exc
    return _verify_asset(reference, raw)


def _pinned(block, contract):
    identity = hashlib.sha256(library._json((_contract(contract), asdict(block)))).hexdigest()
    reference = "contract-workflow-standard:v1:" + identity
    # Share the reviewed diagram only. Site notes, contacts, chart nodes and
    # captions remain in the originating report, not in another site's default.
    return approve_all_assets(ResolvedBlock(
        block.key, "Library", asset_hashes=block.asset_hashes, references=(reference,),
        asset_provenance=tuple((asset, (reference,)) for asset in block.asset_hashes),
    ))


def _publish(contract, block, assets, *, origin_profile, origin_fingerprint,
             expected_revision, actor, confirmed, source_period="", automatic=False,
             first_fill_only=False):
    actor = library._confirmation(actor, confirmed)
    if type(expected_revision) is not int or expected_revision < 0:
        raise library.LibraryError("Review the current contract procedure version before saving.")
    if not isinstance(source_period, str) or source_period and not re.fullmatch(r"20\d{2}-(?:0[1-9]|1[0-2])", source_period):
        raise library.LibraryError("The workflow report month is invalid.")
    if not _eligible(block):
        raise library.LibraryError("Include and review every procedure picture before saving a contract default.")
    prepared = {ref: _verify_asset(ref, assets[ref]) for ref in block.asset_hashes}
    pinned = _pinned(block, contract)
    path = _path(contract)
    with library._locked(path):
        current = load_standards(contract)
        if current.revision != expected_revision:
            raise library.RevisionConflict("Contract procedures changed. Review the current version before saving again.")
        previous = next((item for item in current.workflows if item.key == block.key), None)
        # An old report may contain a valid, manually reviewed picture. Its
        # re-import is not a new decision to replace a contract default. Make
        # this check under the same lock as publication so two concurrent
        # first fills cannot silently replace one another.
        if first_fill_only and previous is not None:
            return current
        if automatic:
            from app.monthly_report_workflow_auto_policy import load as load_auto_policy
            policy = load_auto_policy(contract)
            if not policy.enabled or not source_period:
                return current
            latest = max(policy.baseline_period, previous.source_period if previous else "")
            if source_period <= latest:
                return current  # Older and same-month reports cannot replace a newer decision.
        if (previous and previous.block == pinned and previous.origin_profile == origin_profile
                and previous.origin_fingerprint == origin_fingerprint
                and previous.source_period == source_period):
            # An unchanged manifest can still have missing or damaged picture links.
            for ref, raw in prepared.items():
                library._atomic_write(path / "assets" / ref, raw)
            return current
        item = WorkflowStandard(block.key, pinned, _contract(contract), origin_profile,
                                origin_fingerprint, library._now(), source_period)
        entries = {entry.key: entry for entry in current.workflows}
        entries[block.key] = item
        state = WorkflowStandards(current.revision + 1,
                                  tuple(entries[key] for key in WORKFLOW_KEYS if key in entries))
        for ref, raw in prepared.items():
            library._atomic_write(path / "assets" / ref, raw)
        raw = library._store_json_bytes({"schema": 1, "workflow_scope": "contract", "contract": _contract(contract),
                             "actor": actor, **asdict(state)})
        library._atomic_write(path / "history" / f"{state.revision:08d}.json", raw)
        library._atomic_write(path / "manifest.json", raw)
        return state


def source_pages_allowed(block, sources, profile):
    """Picture approval never substitutes for current source-page or site consent."""
    from app.monthly_report_content_policy import page_allowed
    from app.monthly_report_source_scope import visual_source_scope_valid
    source_index = {source.id: source for source in sources}
    references = {ref for index in range(len(block.asset_hashes)) for ref in asset_context(block, index)}
    for reference in references:
        # These known non-page references have their own content-bound asset
        # receipt. Unknown/malformed provenance must not silently skip consent.
        if reference.startswith(("docx:", "contract-workflow-standard:v1:", "asset-source-context:v1:")):
            continue
        parts = reference.split(":")
        identity = page_identity(reference)
        if (identity is None
                or not re.fullmatch(r"[a-f0-9]{64}", parts[2])):
            return False
        source, page = source_index.get(identity[0]), identity[1]
        if (source is None or page not in source.selected_pages
                or not 1 <= page <= len(source.page_texts) or not page_allowed(source, page)
                or not visual_source_scope_valid(source, profile, artwork_keys=(block.key,))):
            return False
    return True


def save_standard(draft, block, assets, *, expected_revision, expected_fingerprint, confirmed):
    """An explicit report action publishes only this contract's reviewed picture."""
    if draft.synthetic:
        raise library.LibraryError("Demonstration reports cannot change contract procedures.")
    if block.fingerprint != expected_fingerprint:
        raise library.RevisionConflict("This report's procedure changed. Review it before saving a contract default.")
    current = next((b for b in draft.blocks if b.key == block.key), None)
    if current != block:
        raise library.RevisionConflict("The selected procedure no longer matches this report.")
    checked = refresh_asset_source_context(block, draft.sources)
    if not _eligible(checked):
        raise library.LibraryError("Include and review every procedure picture before saving a contract default.")
    if not source_pages_allowed(checked, draft.sources, draft.profile):
        raise library.LibraryError("Select and review every procedure source page and its selected-site scope before saving a contract default.")
    prepared = {ref: (assets[ref] if ref in assets else library.read_asset(
        draft.profile.contract, draft.profile.key, ref)) for ref in checked.asset_hashes}
    return _publish(draft.profile.contract, checked, prepared,
                    origin_profile=draft.profile.key, origin_fingerprint=checked.fingerprint,
                    expected_revision=expected_revision, actor=draft.prepared_by, confirmed=confirmed,
                    source_period=draft.period.key)


def persist_reference_workflows(draft, assets, *, source_sha, source_period="", automatic_slots=()):
    """Retain reviewed reference diagrams in unfilled contract slots.

    Call only at the accepted reference-import boundary, on the original
    imported draft. A diagram is published only when its pictures are
    already reviewed and bound to this exact source; pending pictures keep
    their review state and are skipped, never published unreviewed.
    An enabled automatic-update policy may advance its recognized slots;
    other existing defaults require an explicit replacement. Returns the
    workflow keys published.
    """
    return _publish_reviewed_workflows(draft, assets, source_sha=source_sha,
                                       source_period=source_period, automatic_slots=automatic_slots)


def publish_reviewed_workflows(draft, assets, *, before=None):
    """Save approved workflow diagrams as the contract defaults.

    Called after a successful report save: an approved diagram is saved
    for the entire contract, all sites and future reports, without a
    second approval. before is the report this save builds on; contract_month
    has the rule for what replaces the current version. Unchanged copies of a
    contract diagram and automatic import approvals are skipped, and an older
    report never rolls a newer default back. Pending pictures keep their
    review state. Returns the workflow keys published.
    """
    return _publish_reviewed_workflows(draft, assets, source_sha=None, before=before)


def _printed(draft, key):
    return any(section.included
               and section.key not in draft.omitted_sections
               and section.key not in draft.profile.excluded_sections
               and any(part.key == key for part in section.blocks)
               for section in draft.sections)


def _approved(draft, block):
    """Whether saving this report shares these diagrams: printed, reviewed, and only from approved source pages."""
    if block.source == "Omit" or not block.asset_hashes or not _printed(draft, block.key):
        return False
    checked = refresh_asset_source_context(block, draft.sources)
    return _eligible(checked) and source_pages_allowed(checked, draft.sources, draft.profile)


def _publish_reviewed_workflows(draft, assets, *, source_sha, source_period="", automatic_slots=(), before=None):
    from app.monthly_report_reference_visuals import contract_month
    if draft.synthetic:
        return ()
    if source_sha is not None and (not isinstance(source_sha, str)
                                   or not re.fullmatch(r"[0-9a-f]{64}", source_sha)):
        raise ValueError("Workflow diagrams must belong to the accepted reference source.")
    if any(key not in WORKFLOW_KEYS for key in automatic_slots):
        raise ValueError("Unknown automatic workflow destination.")
    published = []
    failure = None
    for key in WORKFLOW_KEYS:
        block = next((b for b in draft.blocks if b.key == key), None)
        if block is None or block.source == "Omit" or not block.asset_hashes:
            continue
        if source_sha is None:
            # Automatic import approvals belong to the original import. A
            # later ordinary report save is not a fresh manual decision and
            # must not resurrect an older standard or bypass a paused policy.
            if any(ref in block.asset_hashes for ref, _ in block.automatic_workflow_reviews):
                continue
            # Likewise, merely using a contract default in a report does not
            # re-publish that historical copy over a newer contract default.
            if _contract_copy(draft.profile.contract, block):
                continue
        if not _printed(draft, key):
            continue
        if source_sha is not None:
            contexts = {ref for index in range(len(block.asset_hashes))
                        for ref in asset_context(block, index)}
            bound = any(ref.startswith("docx:" + source_sha + ":") for ref in contexts) or any(
                ref.startswith("docx:" + source_sha + ":") for ref in block.references)
            if not bound:
                raise ValueError("Workflow diagrams must belong to the accepted reference source.")
        checked = refresh_asset_source_context(block, draft.sources)
        if not _eligible(checked):
            continue  # Unreviewed pictures keep their pending state.
        if not source_pages_allowed(checked, draft.sources, draft.profile):
            failure = ValueError("Select and review every procedure source page and its selected-site scope before saving a contract default.")
            continue
        prepared = {ref: (assets[ref] if ref in assets else library.read_asset(
            draft.profile.contract, draft.profile.key, ref)) for ref in checked.asset_hashes}
        current = load_standards(draft.profile.contract)
        month = source_period if key in automatic_slots else source_period or draft.period.key
        if source_sha is None:
            month = contract_month(draft, block, before,
                                   next((item for item in current.workflows if item.key == key), None), _approved)
            if month is None:
                continue
        result = _publish(draft.profile.contract, checked, prepared,
                          origin_profile=draft.profile.key, origin_fingerprint=checked.fingerprint,
                          expected_revision=current.revision, actor=draft.prepared_by, confirmed=True,
                          source_period=month,
                          automatic=key in automatic_slots,
                          first_fill_only=source_sha is not None and key not in automatic_slots)
        if result.revision != current.revision:
            published.append(key)
    if failure is not None:
        raise failure
    return tuple(published)


def legacy_candidate(contract, key):
    """Only expose a legacy procedure whose recorded origin matches this contract."""
    return next((item for item in load_standards().workflows
                 if item.key == key and _contract(item.origin_contract) == _contract(contract)), None)


def legacy_review_receipt(item):
    """Bind explicit preview/adoption to the entire stored record and revision."""
    state = load_standards()
    if item not in state.workflows:
        raise library.RevisionConflict("The legacy procedure changed. Preview it again.")
    return hashlib.sha256(library._json((state.revision, asdict(item)))).hexdigest()


def _independent_legacy(item):
    """Recognize only the exact historical picture-only pinned record shape.

    This establishes an independent artifact, not its lost source-page scope.
    Only explicit same-contract legacy adoption may use this boundary.
    """
    block = item.block
    if (len(block.references) != 1
            or not re.fullmatch(r"enfra-workflow-standard:[a-f0-9]{64}", block.references[0])
            or not re.fullmatch(r"[a-f0-9]{64}", item.origin_fingerprint)):
        return False
    library._valid_key(item.origin_profile)
    expected = approve_all_assets(ResolvedBlock(block.key, "Library", asset_hashes=block.asset_hashes,
        references=block.references,
        asset_provenance=tuple((ref, block.references) for ref in block.asset_hashes)))
    return block == expected


def adopt_legacy(draft, key, *, expected_revision, expected_legacy_fingerprint, confirmed, expected_legacy_receipt=None):
    if draft.synthetic:
        raise library.LibraryError("Demonstration reports cannot change contract procedures.")
    item = legacy_candidate(draft.profile.contract, key)
    if item is None or item.block.fingerprint != expected_legacy_fingerprint:
        raise library.RevisionConflict("The legacy procedure changed or belongs to another contract. Review it again.")
    if expected_legacy_receipt != legacy_review_receipt(item):
        raise library.RevisionConflict("The legacy procedure or its recorded origin changed. Preview it again.")
    independent = _independent_legacy(item)
    checked = item.block if independent else refresh_asset_source_context(item.block, draft.sources)
    if not _eligible(checked) or (not independent and not source_pages_allowed(checked, draft.sources, draft.profile)):
        raise library.LibraryError("Review the legacy procedure source pages and their selected-site scope before adoption.")
    library._confirmation(draft.prepared_by, confirmed)
    assets = {ref: read_asset(ref) for ref in checked.asset_hashes}
    # Serialize with the historical seeder after read-only admission/integrity checks.
    with library._locked(_path()):
        if expected_legacy_receipt != legacy_review_receipt(item):
            raise library.RevisionConflict("The legacy procedure changed while reading its pictures. Preview it again.")
        return _publish(draft.profile.contract, checked, assets,
                        origin_profile=item.origin_profile, origin_fingerprint=item.origin_fingerprint,
                        expected_revision=expected_revision, actor=draft.prepared_by, confirmed=confirmed)


def use_standard(draft, block, assets, *, expected_revision, expected_fingerprint):
    """Explicitly replace diagram pages, preserving the report's notes and tables."""
    if block.fingerprint != expected_fingerprint:
        raise library.RevisionConflict("The report procedure changed. Review it before replacing its pages.")
    current = load_standards(draft.profile.contract)
    if current.revision != expected_revision:
        raise library.RevisionConflict("Contract procedures changed. Review the current version before using it.")
    item = next((item for item in current.workflows if item.key == block.key), None)
    if item is None:
        raise library.LibraryError("No approved procedure is saved for this contract.")
    prepared = {ref: read_asset(ref, contract=draft.profile.contract) for ref in item.block.asset_hashes}
    references = block.references
    if (not block.text.strip() and not block.rows and not block.extra_tables
            and not block.ai_paragraphs and not block.org_nodes):
        # All pictures are replaced. Only pure-picture blocks let us safely
        # discard their evidence; mixed notes/tables may still depend on it.
        replaced = {ref for index in range(len(block.asset_hashes)) for ref in asset_context(block, index)}
        references = tuple(ref for ref in references if ref not in replaced)
    result = replace(block, source="This month", asset_hashes=item.block.asset_hashes,
                     asset_captions=(), asset_instances=(), asset_provenance=item.block.asset_provenance,
                     references=tuple(dict.fromkeys((*references, *item.block.references))),
                     reviewed_fingerprint="", client_reviewed_fingerprint="", client_asset_reviews=(), client_asset_deferrals=())
    result = approve_all_assets(result)
    assets.update(prepared)
    return result


def follow_contract(draft, assets):
    """Give a new month the contract's current version of the diagrams last month copied from the contract.

    A diagram this report added or changed itself stays, and one it left out stays left out.
    """
    from app.monthly_report_reference_visuals import with_own_captions
    current = load_standards(draft.profile.contract)
    for standard in current.workflows:
        block = next((b for b in draft.blocks if b.key == standard.key), None)
        if (block is None or block.source == "Omit" or block.asset_hashes == standard.block.asset_hashes
                or not _contract_copy(draft.profile.contract, block)):
            continue
        updated = with_own_captions(use_standard(draft, block, assets, expected_revision=current.revision,
                                                 expected_fingerprint=block.fingerprint), block)
        draft = replace(draft, blocks=tuple(updated if b.key == standard.key else b for b in draft.blocks))
    return draft


def apply_defaults(draft, assets, *, undecided=()):
    """Read selected-contract defaults only; keep populated and omitted slots pinned.

    undecided names the diagrams nobody has chosen for this site yet. A new
    report leaves those out by itself, which is not a person's choice, so the
    approved contract diagram fills them (owner decision 2026-12-29).
    """
    current = load_standards(draft.profile.contract)
    blocks = {block.key: block for block in draft.blocks}
    prepared = {}
    excluded = {spec.key for section in (*draft.sections, *profile_sections(draft.profile))
                if not section.included or section.key in draft.profile.excluded_sections
                for spec in section.blocks}
    for standard in current.workflows:
        if standard.key in excluded:
            continue
        block = blocks.get(standard.key)
        left_out = block and block.source == "Omit" and (standard.key not in undecided or block.references)
        if block and (left_out or block.text.strip() or block.rows
                      or block.extra_tables or block.asset_hashes or block.org_nodes):
            continue
        prepared.update({ref: read_asset(ref, contract=draft.profile.contract)
                         for ref in standard.block.asset_hashes})
        blocks[standard.key] = standard.block
    # A later corrupt picture must not leave partial additions in caller assets.
    assets.update(prepared)
    return replace(draft, blocks=tuple(blocks.values()))
