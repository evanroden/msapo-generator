"""Find previously reviewed procedures without changing reports or defaults.

Search is explicit and bounded. A selected source is reloaded and verified at
the point of use; a search result is never itself authority to publish it.
"""

from dataclasses import dataclass, replace
from itertools import islice

from app import monthly_report_library as library
from app import monthly_report_workflow_standards as workflows
from app.monthly_report_asset_review import refresh_asset_source_context
from app.monthly_report_model import ReportPeriod

MAX_PROFILES = 40
MAX_SNAPSHOTS = 250
MAX_HISTORY_VERSIONS = 300
MAX_PAGES = 10


@dataclass(frozen=True)
class Candidate:
    profile_key: str
    profile_title: str
    kind: str
    period: str
    revision: int
    draft_fingerprint: str
    block_fingerprint: str
    references: tuple[str, ...]


@dataclass(frozen=True)
class SearchResult:
    candidates: tuple[Candidate, ...]
    skipped: int
    truncated: bool


def _period(value):
    if not isinstance(value, str) or len(value) != 7 or value[4] != "-":
        raise ValueError("Invalid saved report period.")
    return ReportPeriod(int(value[:4]), int(value[5:]))


def _checked(draft, contract, profile_key, key):
    if (draft is None or draft.synthetic or key not in workflows.WORKFLOW_KEYS
            or (draft.profile.contract, draft.profile.key) != (contract, profile_key)):
        return None
    block = next((item for item in draft.blocks if item.key == key), None)
    if block is None or not any(
        section.included and section.key not in draft.omitted_sections
        and section.key not in draft.profile.excluded_sections
        and any(spec.key == key for spec in section.blocks)
        for section in draft.sections
    ):
        return None
    checked = refresh_asset_source_context(block, draft.sources)
    if (not workflows._eligible(checked) or len(checked.asset_hashes) > MAX_PAGES
            or not workflows.source_pages_allowed(checked, draft.sources, draft.profile)):
        return None
    return block


def _candidate(draft, contract, profile_key, key, kind, revision):
    block = _checked(draft, contract, profile_key, key)
    if block is None:
        return None
    return Candidate(profile_key, draft.profile.title, kind, draft.period.key, revision,
                     draft.fingerprint, block.fingerprint, block.asset_hashes)


def find_reviewed(contract, key):
    """Find same-contract reviewed pictures in imports and bounded saved history.

    The result is advisory. Broken records and a bounded search are reported
    separately so an incomplete search is never presented as definitive.
    """
    if key not in workflows.WORKFLOW_KEYS:
        raise ValueError("Unknown outage procedure.")
    profiles = library.list_profiles(contract)
    truncated = len(profiles) > MAX_PROFILES
    candidates = []
    seen_pictures = set()
    skipped = count = history_count = 0

    def add(item):
        nonlocal skipped
        # A digest can name identical pictures in multiple profile folders.
        # Do not suppress a healthy alternative until this particular source's
        # bytes have passed the same integrity checks used at adoption.
        if item is None or item.references in seen_pictures:
            return
        try:
            for reference in item.references:
                workflows._verify_asset(reference, library.read_asset(contract, item.profile_key, reference))
        except (ValueError, OSError, KeyError, TypeError):
            skipped += 1
            return
        seen_pictures.add(item.references)
        candidates.append(item)

    def add_draft(draft, profile_key, kind, revision):
        nonlocal skipped
        if draft is not None and any(block.key == key and len(block.asset_hashes) > MAX_PAGES
                                     for block in draft.blocks):
            skipped += 1
            return
        add(_candidate(draft, contract, profile_key, key, kind, revision))

    for profile in profiles[:MAX_PROFILES]:
        try:
            draft = library.load_imported_draft(contract, profile.key)
            add_draft(draft, profile.key, "import", 0)
        except (ValueError, OSError, KeyError, TypeError):
            skipped += 1
        directory = library._profile_path(contract, profile.key, snapshots=True)
        remaining = MAX_SNAPSHOTS - count
        paths = list(islice(directory.glob("????-??.json"), remaining + 1))
        if len(paths) > remaining:
            truncated = True
            paths = paths[:remaining]
        count += len(paths)
        for path in sorted(paths, reverse=True):
            try:
                period = _period(path.stem)
                saved = library.load_snapshot(contract, profile.key, period)
                if saved is not None:
                    add_draft(saved.draft, profile.key, "snapshot", saved.revision)
                    remaining_history = MAX_HISTORY_VERSIONS - history_count
                    if saved.revision - 1 > remaining_history:
                        truncated = True
                    for revision in range(saved.revision - 1,
                                          max(0, saved.revision - 1 - remaining_history), -1):
                        history_count += 1
                        try:
                            older = library.load_snapshot_version(contract, profile.key, period, revision)
                            add_draft(older.draft, profile.key, "history", revision)
                        except (ValueError, OSError, KeyError, TypeError):
                            skipped += 1
            except (ValueError, OSError, KeyError, TypeError):
                skipped += 1
    return SearchResult(tuple(candidates), skipped, truncated)


def load_candidate(contract, key, candidate):
    """Reload the exact saved record and integrity-check every picture."""
    if not isinstance(candidate, Candidate):
        raise ValueError("Find the earlier procedure again before using it.")
    if candidate.kind == "import" and candidate.revision == 0:
        draft = library.load_imported_draft(contract, candidate.profile_key)
    elif candidate.kind == "snapshot" and candidate.revision > 0:
        saved = library.load_snapshot(contract, candidate.profile_key, _period(candidate.period))
        if saved is None or saved.revision != candidate.revision:
            raise ValueError("The saved report changed. Find earlier procedures again.")
        draft = saved.draft
    elif candidate.kind == "history" and candidate.revision > 0:
        saved = library.load_snapshot_version(contract, candidate.profile_key,
                                              _period(candidate.period), candidate.revision)
        draft = saved.draft
    else:
        raise ValueError("Find the earlier procedure again before using it.")
    block = _checked(draft, contract, candidate.profile_key, key)
    if (block is None or draft.period.key != candidate.period
            or draft.fingerprint != candidate.draft_fingerprint
            or block.fingerprint != candidate.block_fingerprint
            or block.asset_hashes != candidate.references):
        raise ValueError("The saved procedure changed or needs review. Find earlier procedures again.")
    assets = {ref: workflows._verify_asset(ref, library.read_asset(contract, candidate.profile_key, ref))
              for ref in block.asset_hashes}
    return draft, block, assets


def save_candidate(contract, key, candidate, *, actor, expected_revision):
    """Publish a reviewed source only after a deliberate, version-bound choice."""
    draft, block, assets = load_candidate(contract, key, candidate)
    # Attribution is the person performing this action, not the earlier author.
    draft = replace(draft, prepared_by=actor)
    return workflows.save_standard(draft, block, assets, expected_revision=expected_revision,
                                   expected_fingerprint=block.fingerprint, confirmed=True)
