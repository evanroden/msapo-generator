"""Site-first report selection and safe reuse of a contract's report design."""

from dataclasses import asdict, replace
import hashlib

from app import monthly_report_library as library
from app.monthly_report_model import BandedWorkOrderTable, ReportDraft, ReportPeriod, ReportTable, ResolvedBlock, profile_sections, layout_blocks
from app.monthly_report_setup import start_report_month


def membership_key(facilities):
    return tuple(sorted(f.key for f in facilities))


def matching_profiles(profiles, facilities):
    return tuple(p for p in profiles if membership_key(p.facilities) == membership_key(facilities))


def refresh_profile_identity(draft, current_profile):
    """Apply a saved group rename to working reports for these exact sites.

    Saved snapshots stay immutable and retain their original table/design
    schemas. Only the current group's visible identity is refreshed, never
    content, section choices, or a report with different site membership.
    """
    old = draft.profile
    if ((old.contract, old.key) != (current_profile.contract, current_profile.key)
            or membership_key(old.facilities) != membership_key(current_profile.facilities)):
        return draft
    identity = replace(old, title=current_profile.title, facilities=current_profile.facilities,
                       scope_type=current_profile.scope_type)
    return replace(draft, profile=identity)


def report_key(facilities):
    # The saved identity survives renaming a site combination.
    return "sites-" + hashlib.sha256("\0".join(membership_key(facilities)).encode()).hexdigest()[:20]


def latest_snapshot(contract, key, period):
    paths = sorted(library._profile_path(contract, key, snapshots=True).glob("????-??.json"), reverse=True)
    for path in paths:
        if path.stem < period.key:
            year, month = map(int, path.stem.split("-"))
            return library.load_snapshot(contract, key, ReportPeriod(year, month))
    return None


def latest_saved_draft(contract, key, period, *, before=False):
    """Choose the newest usable month, including an import not yet generated.

    A later snapshot of that month supersedes its import. An import made against
    the current snapshot revision is newer work and must win at that same month.
    """
    saved = None if before else library.load_snapshot(contract, key, period)
    saved = saved or latest_snapshot(contract, key, period)
    imported = library.load_imported_draft(contract, key)
    return _select_saved_draft(saved, imported, contract, key, period, before=before)


def _select_saved_draft(saved, imported, contract, key, period, *, before=False, import_revision=None):
    if imported and (imported.period.key < period.key if before else imported.period.key <= period.key):
        if not saved or imported.period.key > saved.draft.period.key:
            return imported
        if imported.period == saved.draft.period:
            revision = (library.imported_snapshot_revision(contract, key)
                        if import_revision is None else import_revision)
            if revision == saved.revision:
                return imported
    return saved.draft if saved else None


def read_starting_state(contract, key, period):
    """Read both starting candidates with one fresh, bounded source proof.

    Keep the existing snapshot lookup order and month/revision precedence.
    The imported result is local to this call, never session/global state.
    """
    with library._imported_draft_read(contract, key) as (imported, import_revision):
        prior = latest_snapshot(contract, key, period)
        saved = latest_snapshot(contract, key, period)
        prior_draft = _select_saved_draft(saved, imported, contract, key, period,
                                        before=True, import_revision=import_revision)
    return imported, prior, prior_draft


def rollover_prior_draft(contract, key, period, browser_token=None):
    """The newest prior-month state a rollover may seed from.

    Saved snapshots and imports are the shared truth. This browser's
    recovery journal for a prior month is newer than the snapshot it was
    based on — standing choices made there (section selection, capacity
    inclusion) are the operator's latest decisions and must carry into
    the next month even before that month is saved. A journal based on a
    superseded snapshot head is stale and never wins. Returns
    (imported, prior, prior_draft, prior_assets) like read_starting_state
    plus any journal pictures the seeded draft still references.
    """
    imported, prior, prior_draft = read_starting_state(contract, key, period)
    assets = {}
    if not browser_token:
        return imported, prior, prior_draft, assets
    from app import monthly_report_active_work as active_work
    from app.monthly_report_draft_expiry import set_aside_copy
    if not active_work.enabled(browser_token):
        return imported, prior, prior_draft, assets
    # Search back a full year: reporting months can be skipped, and the
    # operator's latest standing choices may live in an earlier journal.
    candidates = set()
    year, month = period.year, period.month
    for _ in range(12):
        month -= 1
        if month == 0:
            year, month = year - 1, 12
        candidates.add(ReportPeriod(year, month))
    if prior_draft is not None:
        candidates.add(prior_draft.period)
    if imported is not None:
        candidates.add(imported.period)
    # Search newest first; loading a journal validates and opens its picture
    # bytes. No earlier journal can beat the first eligible winner, or a
    # newer shared draft that we already have.
    for candidate in sorted(candidates, key=lambda item: item.key, reverse=True):
        if candidate.key >= period.key:
            continue
        if prior_draft is not None and candidate.key < prior_draft.period.key:
            break
        try:
            active = active_work.load(browser_token, contract, key, candidate)
            if active is None and (cleared := set_aside_copy(browser_token, contract, key, candidate)):
                # Cleared after 30 days without use (#1642), but for now still
                # this browser's latest choices.
                active = cleared.work
        except (library.LibraryError, OSError):
            continue
        if active is None:
            continue
        snapshot = library.load_snapshot(contract, key, candidate)
        if snapshot is not None:
            head = snapshot.revision
        elif imported is not None and imported.period == candidate:
            head = library.imported_snapshot_revision(contract, key)
        else:
            head = 0
        if active.base_snapshot_revision == head:
            return imported, prior, active.draft, dict(active.assets)
    return imported, prior, prior_draft, assets


def recommended_designs(profile, profiles, period):
    """Rank explicit site overlap, scope and recency; never infer membership."""
    candidates = [p for p in profiles if p.contract == profile.contract and p.key != profile.key]
    target = set(membership_key(profile.facilities))
    def rank(candidate):
        seed = latest_saved_draft(candidate.contract, candidate.key, period)
        return (-len(target & set(membership_key(candidate.facilities))),
                candidate.scope_type != profile.scope_type,
                -(seed.period.year * 12 + seed.period.month) if seed else 0,
                candidate.title.casefold(), candidate.key)
    return tuple(sorted(candidates, key=rank))


def design_seed(profile, period, actor, source=None):
    """Reuse layout/schema/branding, never another site's activity or contacts."""
    if source and source.profile.contract != profile.contract:
        raise ValueError("Choose a starting report from the same contract.")
    if source:
        profile = replace(source.profile, key=profile.key, title=profile.title, facilities=profile.facilities,
                          scope_type=profile.scope_type, imported_from="", asset_tags=profile.asset_tags)
    prior_blocks = {}
    if source:
        seed = latest_saved_draft(source.profile.contract, source.profile.key, period)
        if seed:
            prior_blocks = {b.key: b for b in seed.blocks}
            profile = replace(profile, section_order=tuple(s.key for s in seed.sections),
                              excluded_sections=(),
                              section_titles=tuple((s.key, s.title) for s in seed.sections),
                              section_block_order=tuple((s.key, tuple(b.key for b in s.blocks)) for s in seed.sections),
                              block_overrides=tuple(b for s in seed.sections for b in s.blocks if b.type == "table" and b.columns))
    from app.monthly_report_content_policy import price_column
    # New designs never ask asset managers to enter client-facing prices.
    # Existing saved schemas remain pinned to their original snapshots.
    overrides = {spec.key: spec for spec in profile.block_overrides}
    for section in profile_sections(profile):
        for spec in section.blocks:
            if any(price_column(c.title,c.type) for c in spec.columns):
                columns = tuple(c for c in spec.columns if not price_column(c.title,c.type))
                if columns:
                    overrides[spec.key] = replace(spec, type="table", columns=columns)
    profile = replace(profile, block_overrides=tuple(overrides.values()), excluded_sections=())
    blocks, assets = [], {}
    specs = (*[b for s in profile_sections(profile) for b in s.blocks], *layout_blocks())
    for spec in specs:
        prior = prior_blocks.get(spec.key) or (source.block(spec.key) if source else None)
        reusable = spec.key in ("brand_logo", "client_logo") or spec.key.startswith("divider_")
        if reusable and prior:
            block = replace(prior, source="Omit" if prior.source == "Omit" else "Library",
                            references=(), reviewed_fingerprint="", client_reviewed_fingerprint="")
            for reference in block.asset_hashes:
                assets[reference] = library.read_asset(source.profile.contract, source.profile.key, reference)
        else:
            # Table schemas are retained in profile overrides. No copied values,
            # org charts, site photographs or contact records can be mistaken for
            # this site's information.
            tables = ()
            if prior:
                tables = tuple(ReportTable(tuple(c for c in t.columns if not price_column(c)), (), "")
                    if isinstance(t, BandedWorkOrderTable) else
                    replace(t, columns=tuple(c for c in t.columns if not price_column(c)), rows=(), reference="")
                    for t in prior.extra_tables)
            block = ResolvedBlock(spec.key, "This month", extra_tables=tables)
        blocks.append(block)
    from app.monthly_report_branding import apply_defaults
    from app.monthly_report_designs import pin
    profile = pin(profile, latest_master=True)
    draft = ReportDraft(profile, period, actor, profile_sections(profile), tuple(blocks))
    draft = apply_defaults(draft, assets)
    # A fresh master is a physical design, not an authorization to reuse any
    # old client's facts. Install independently editable, empty native tables
    # only on the initial design seed; existing monthly work stays untouched.
    if source is None:
        from app.monthly_report_master_tables import initialize_master_tables
        draft = initialize_master_tables(draft)
    else:
        from app.monthly_report_master_tables import rebind_carried_master_tables
        prior = {b.key: prior_blocks.get(b.key) or source.block(b.key)
                 for b in blocks}
        different_sites = membership_key(source.profile.facilities) != membership_key(profile.facilities)
        work = prior.get("work_orders") if different_sites else None
        required = {t.reference for t in work.extra_tables
                    if t.reference.startswith("master-table:")} if work else set()
        if work:
            if required and draft.profile.template != source.profile.template:
                raise ValueError("The pinned master changed; choose a fresh design for the new sites.")
            # A different site group may reuse the physical master frames,
            # never the previous group's month cells or band identity.
            prior["work_orders"] = replace(work, extra_tables=tuple(
                ReportTable(table.columns, (), table.reference) for table in work.extra_tables))
        draft = rebind_carried_master_tables(draft, prior, source.profile.template)
        if required:
            new = next((block for block in draft.blocks if block.key == "work_orders"), None)
            if new is None or not required.issubset({t.reference for t in new.extra_tables}):
                raise ValueError("The pinned master is unavailable; choose a fresh design for the new sites.")
    return draft, assets


def save_design_start(draft, assets, *, actor, confirmed):
    """Publish a new saved design only after assets and seed are durable."""
    actor = library._confirmation(actor, confirmed)
    profile = draft.profile
    library._validate_profile(profile)
    path = library._profile_path(profile.contract, profile.key)
    with library._locked(path):
        if (path / "manifest.json").exists():
            raise library.RevisionConflict("A report for these sites was just created. Choose the saved report to continue it.")
        for reference, raw in assets.items():
            if not library._ASSET.fullmatch(reference) or library.asset_reference(raw, reference.rsplit('.', 1)[-1]) != reference:
                raise ValueError("Invalid starting-design image.")
            library._atomic_write(path / "assets" / reference, raw)
        for block in draft.blocks:
            for ref in block.asset_hashes:
                library.read_asset(profile.contract, profile.key, ref)
        at = library._now()
        versions, current = [], []
        for block in draft.blocks:
            if not block.asset_hashes:
                continue
            identity = hashlib.sha256(library._json(asdict(block))).hexdigest()
            versions.append(asdict(library.LibraryVersion(identity, block.key, block.key.replace('_', ' '), block, actor, at)))
            current.append((block.key, identity))
        value = {"schema": 1, "profile": asdict(profile), "revision": 1, "versions": versions,
                 "current": current, "bootstrap": library.shared_draft_dict(draft), "bootstrap_snapshot_revision": 0,
                 "audit": [{"action": "design_start", "actor": actor, "at": at, "period": draft.period.key}]}
        raw = library._store_json_bytes(value)
        library._atomic_write(path / "history" / "00000001.json", raw)
        library._atomic_write(path / "manifest.json", raw)
    return library.load_profile(profile.contract, profile.key)


def returning_draft(state, period, actor):
    prior = latest_snapshot(state.profile.contract, state.profile.key, period)
    if prior:
        return replace(start_report_month(prior.draft, period, profile=state.profile), prepared_by=actor), prior
    return None, None
