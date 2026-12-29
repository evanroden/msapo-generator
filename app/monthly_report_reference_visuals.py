"""First-fill, unreviewed contract artwork from an accepted Starting Report.

These are candidates, not approved standing defaults.  They keep their exact
source occurrence, and every new report still requires the ordinary picture
review.  Existing report choices and the separately published defaults win.
Each candidate carries an immutable snapshot of the review accepted for its
own month, so re-accepting the same Starting Report for a later month cannot
orphan it; a same-month re-acceptance with changed decisions still refuses it.
"""

from dataclasses import asdict, replace
import hashlib
import re

from app import monthly_report_library as library
from app.monthly_report_asset_instances import asset_instances, with_asset_instances
from app.monthly_report_asset_review import asset_context
from app.monthly_report_model import ReportPeriod, ResolvedBlock

KEYS = ("cover_photo", "org_chart", "business_hours_workflow", "after_hours_workflow")
_DIGEST = re.compile(r"[0-9a-f]{64}\Z")


def _contract(contract):
    from app.monthly_report_directory import canonical_contract

    value = canonical_contract(contract).casefold()
    library._contract_directory(value)
    return value


def _path(contract):
    return library._root() / "reference_visual_candidates" / library._contract_directory(_contract(contract))


def _manifest(contract):
    path = _path(contract) / "manifest.json"
    if not path.exists():
        return {"schema": 1, "contract": _contract(contract), "revision": 0, "items": {}}
    value = library._read(path)
    if (value.get("contract") != _contract(contract) or type(value.get("revision")) is not int
            or value["revision"] < 1 or not isinstance(value.get("items"), dict)
            or any(key not in KEYS for key in value["items"])):
        raise library.LibraryError("Saved reference artwork candidates have an invalid contract or revision.")
    for record in value["items"].values():
        if (not isinstance(record, dict)
                or set(record) not in ({"contract", "profile", "period", "source", "block", "review"},
                                       {"contract", "profile", "period", "source", "block", "review",
                                        "accepted_review"})
                or any(not isinstance(item, str) for item in record.values())
                or _contract(record["contract"]) != _contract(contract)
                or any(not _DIGEST.fullmatch(record[key]) for key in ("source", "block", "review"))
                or "accepted_review" in record and not _DIGEST.fullmatch(record["accepted_review"])):
            raise library.LibraryError("Saved reference artwork candidates have invalid source evidence.")
        library._valid_key(record["profile"])
        _period(record["period"])
    return value


def _period(value):
    if not re.fullmatch(r"\d{4}-\d{2}", value):
        raise library.LibraryError("Reference artwork has an invalid report month.")
    try:
        return ReportPeriod(int(value[:4]), int(value[5:]))
    except ValueError as exc:
        raise library.LibraryError("Reference artwork has an invalid report month.") from exc


def _block_digest(block):
    return hashlib.sha256(library._json(asdict(block))).hexdigest()


def _verify_original(contract, profile, digest):
    from app.monthly_report_import import MAX_DOCX_BYTES

    path = library._profile_path(contract, profile) / "imports" / (digest + ".docx")
    hasher, size = hashlib.sha256(), 0
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DOCX_BYTES:
                    raise library.LibraryError("The reference artwork original exceeds the import limit.")
                hasher.update(chunk)
    except OSError as exc:
        raise library.LibraryError("The reference artwork original is unavailable.") from exc
    if not size or hasher.hexdigest() != digest:
        raise library.LibraryError("The reference artwork original no longer matches its saved source.")


def _included(draft, key):
    if key == "cover_photo":
        return True
    return any(section.included and section.key not in draft.omitted_sections
               and section.key not in draft.profile.excluded_sections
               and any(spec.key == key for spec in section.blocks) for section in draft.sections)


def _picture(block, digest):
    """Copy only unambiguous source-owned pictures, never neighboring content."""
    if (block.source == "Omit" or not block.asset_hashes or block.ai_written or block.ai_paragraphs
            or (block.key == "cover_photo" and len(block.asset_hashes) != 1)):
        return None
    contexts = tuple(asset_context(block, index) for index in range(len(block.asset_hashes)))
    pattern = re.compile(r"docx:" + re.escape(digest) + r":[A-Za-z0-9_-]+\Z")
    if any(len(context) != 1 or not pattern.fullmatch(context[0])
           or context[0] not in block.references for context in contexts):
        return None
    references = tuple(dict.fromkeys(context[0] for context in contexts))
    result = ResolvedBlock(block.key, "This month", asset_hashes=block.asset_hashes, references=references)
    instances = tuple(replace(item, references=contexts[index], source_caption=None)
                      for index, item in enumerate(asset_instances(block)))
    return with_asset_instances(result, instances)


def _source_draft(contract, profile, period, digest):
    source, verified = library.starting_contribution(contract, profile, period, digest)
    if (not verified or source is None or source.synthetic or source.profile.imported_from != digest
            or source.profile.contract != contract or source.profile.key != profile):
        raise library.LibraryError("Reference artwork has no matching accepted Starting Report contribution.")
    _verify_original(contract, profile, digest)
    return source


def _mutable_review(contract, profile, digest):
    """Return the latest import review for these source bytes, or None.

    The digest-named review file and the manifest's source-view review slot
    are mutable: re-accepting the same DOCX for another month replaces them.
    """
    path = library._profile_path(contract, profile)
    manifest = library._read(path / "manifest.json")
    if manifest.get("import_review") == digest and "import_source_view" in manifest:
        review = manifest.get("import_source_view_review")
        return review if isinstance(review, dict) else None
    review_path = path / "imports" / (digest + ".json")
    if not review_path.exists():
        return None
    return library._read(review_path)


def _validate_review(review, digest, period_key):
    if (not isinstance(review, dict) or review.get("sha256") != digest or review.get("period") != period_key
            or not isinstance(review.get("actor"), str) or not review["actor"].strip()):
        raise library.LibraryError("The saved reference artwork review no longer matches its source and month.")


def _contribution(contract, profile, period, digest):
    source = _source_draft(contract, profile, period, digest)
    review = _mutable_review(contract, profile, digest)
    _validate_review(review, digest, period.key)
    return source, review


def _snapshot_path(contract, snapshot_digest):
    return _path(contract) / "reviews" / (snapshot_digest + ".json")


def _write_snapshot(contract, review):
    """Persist the accepted review immutably, addressed by its content hash."""
    raw = library._json(review)
    snapshot_digest = hashlib.sha256(raw).hexdigest()
    path = _snapshot_path(contract, snapshot_digest)
    if path.exists():
        if hashlib.sha256(library._json(library._read(path))).hexdigest() != snapshot_digest:
            raise library.LibraryError("The saved reference artwork review changed. Review the original before reusing it.")
    else:
        library._atomic_write(path, library._store_json_bytes(review))
    return snapshot_digest


def _load_snapshot(contract, record):
    snapshot_digest = record["accepted_review"]
    review = library._read(_snapshot_path(contract, snapshot_digest))
    if hashlib.sha256(library._json(review)).hexdigest() != snapshot_digest:
        raise library.LibraryError("The saved reference artwork review changed. Review the original before reusing it.")
    _validate_review(review, record["source"], record["period"])
    return review


def _candidate_review(contract, record):
    """Resolve the accepted review a candidate is bound to.

    The mutable latest import review governs only while it is still the
    acceptance for the candidate's own month, so a same-month re-acceptance
    with changed decisions still refuses the candidate.  Once another month
    has replaced that review, the candidate's immutable period-scoped
    snapshot governs instead.  Candidates recorded before snapshots existed
    keep the mutable lookup and fail closed when it no longer matches.
    """
    mutable, mutable_error = None, None
    try:
        mutable = _mutable_review(contract, record["profile"], record["source"])
    except library.LibraryError as exc:
        mutable_error = exc
    if (isinstance(mutable, dict) and mutable.get("sha256") == record["source"]
            and mutable.get("period") == record["period"]):
        _validate_review(mutable, record["source"], record["period"])
        return mutable
    if "accepted_review" in record:
        return _load_snapshot(contract, record)
    if mutable_error is not None:
        raise mutable_error
    _validate_review(mutable, record["source"], record["period"])
    return mutable


def _review_binding(review, source, picture):
    """Recheck source-site scope and each exact image's accepted destination."""
    inferred = review.get("inferred_source")
    sites = inferred.get("source_sites") if isinstance(inferred, dict) else None
    if (not isinstance(sites, list) or not sites or any(not isinstance(site, dict)
            or not isinstance(site.get("key"), str) or not site["key"] for site in sites)):
        raise library.LibraryError("The reference artwork review has no verified source sites.")
    source_keys = {site["key"] for site in sites}
    target_keys = {site.key for site in source.profile.facilities}
    relation = "same" if source_keys == target_keys else "subset" if source_keys < target_keys else "other"
    if (len(source_keys) != len(sites) or relation not in ("same", "subset")
            or inferred.get("site_relation") != relation):
        raise library.LibraryError("The reference artwork review no longer matches the selected sites.")
    items, plans = review.get("items"), review.get("section_plans")
    if not isinstance(items, list) or not isinstance(plans, list):
        raise library.LibraryError("The reference artwork review has no accepted image mappings.")
    evidence = []
    for index in range(len(picture.asset_hashes)):
        context = asset_context(picture, index)
        item_id = context[0].rsplit(":", 1)[-1]
        matching = [item for item in items if isinstance(item, dict) and item.get("id") == item_id]
        decisions = [plan for plan in plans if isinstance(plan, dict)
                     and isinstance(plan.get("destinations"), dict) and item_id in plan["destinations"]]
        if (len(matching) != 1 or matching[0].get("kind") != "image" or len(decisions) != 1
                or decisions[0]["destinations"][item_id] != picture.key
                or not isinstance(decisions[0].get("action"), str)
                or decisions[0].get("omit") is not False or decisions[0].get("approved") is not True
                or not isinstance(decisions[0].get("selected"), list)
                or item_id not in decisions[0]["selected"]
                or decisions[0].get("source_sha256") != source.profile.imported_from
                or decisions[0].get("source_site_relation") != relation
                or "omit" in decisions[0]["action"].casefold()
                or "leave out" in decisions[0]["action"].casefold()):
            raise library.LibraryError("The reference artwork review no longer matches an accepted picture destination.")
        covered = decisions[0].get("covered_sites")
        if (relation == "subset" and (not isinstance(covered, list)
                or any(not isinstance(site, str) for site in covered)
                or len(covered) != len(source_keys) or set(covered) != source_keys)):
            raise library.LibraryError("The reference artwork review no longer matches its covered sites.")
        evidence.append((matching[0], decisions[0].get("key"), decisions[0].get("target"),
                         decisions[0]["action"], picture.key))
    return hashlib.sha256(library._json((relation, sorted(source_keys), evidence))).hexdigest()


def remember_reference(draft, *, source_sha):
    """Remember only first candidates after the exact import was saved durably."""
    if not isinstance(source_sha, str) or not _DIGEST.fullmatch(source_sha):
        raise library.LibraryError("Reference artwork has an invalid source identity.")
    if not any(block.key in KEYS and _included(draft, block.key) and _picture(block, source_sha)
               for block in draft.blocks):
        return
    path = _path(draft.profile.contract)
    origin_path = library._profile_path(draft.profile.contract, draft.profile.key)
    # The profile lock prevents an overlapping import from swapping its
    # contribution between verification and the contract's first-fill write.
    with library._locked(path), library._locked(origin_path):
        source, review = _contribution(draft.profile.contract, draft.profile.key, draft.period, source_sha)
        if source != draft:
            raise library.RevisionConflict("The saved Starting Report contribution changed before artwork was recorded.")
        additions = {}
        for block in source.blocks:
            if block.key not in KEYS or not _included(source, block.key):
                continue
            picture = _picture(block, source_sha)
            if picture is None:
                continue
            # Verify every content-addressed asset before recording any candidate.
            for reference in picture.asset_hashes:
                library.read_asset(source.profile.contract, source.profile.key, reference)
            additions[block.key] = {"contract": source.profile.contract, "profile": source.profile.key,
                                    "period": source.period.key, "source": source_sha,
                                    "block": _block_digest(block),
                                    "review": _review_binding(review, source, picture),
                                    "accepted_review": hashlib.sha256(library._json(review)).hexdigest()}
        if not additions:
            return
        state = _manifest(source.profile.contract)
        updates = {}
        for key, value in additions.items():
            existing = state["items"].get(key)
            if existing is None:
                updates[key] = value
            elif "accepted_review" not in existing and existing["review"] == value["review"]:
                # A candidate recorded before snapshots existed is repaired
                # only while this month's acceptance still matches its binding.
                updates[key] = {**existing, "accepted_review": value["accepted_review"]}
        if updates:
            _write_snapshot(source.profile.contract, review)
            state["items"].update(updates)
            state["revision"] += 1
            library._atomic_write(path / "manifest.json", library._store_json_bytes(state))


def _uploaded_month(draft, block):
    """The month of the starting report that brought all of these pictures, "" when it is not known.

    None when a person added one of them, or a chart, in the tool.
    """
    contexts = [[ref for ref in asset_context(block, index) if ref.startswith("docx:")]
                for index in range(len(block.asset_hashes))]
    if not contexts or not all(contexts):
        return None
    months = []
    for digest in {ref.split(":")[1] for context in contexts for ref in context}:
        try:
            review = _mutable_review(draft.profile.contract, draft.profile.key, digest) if _DIGEST.fullmatch(digest) else None
            months.append(ReportPeriod(*review["inferred_source"]["source_period"]).key)
        except (library.LibraryError, OSError, KeyError, TypeError, ValueError):
            return ""
    return min(max(months), draft.period.key)


def contract_month(draft, block, before, previous, approved):
    """The report month for which a save shares this approved part with the whole contract, or None.

    before is the report this save builds on: its last saved version, or that
    of an earlier month. previous is the contract's current version, and
    approved(report, block) says whether saving a report shares its part. What
    before had approved already is no new decision, so it only fills an empty
    place and never replaces what another report approved since. An older month
    never replaces a newer one. Pictures that came with a starting report count
    for that report's own month and replace only an older version.
    """
    def same(other):
        return (other.asset_hashes, other.org_nodes) == (block.asset_hashes, block.org_nodes)

    uploaded = _uploaded_month(draft, block)
    month = draft.period.key if uploaded is None else uploaded
    if previous is not None:
        earlier = next((old for old in before.blocks if old.key == block.key), None) if before else None
        if (month < previous.source_period
                or month == previous.source_period and (uploaded is not None or same(previous.block))
                or earlier is not None and same(earlier) and approved(before, earlier)):
            return None
    return month


def with_own_captions(picture, block):
    """Keep the captions a site wrote under its pages. Each one waits for a check against the new picture."""
    captions = block.asset_captions[:len(picture.asset_hashes)]
    return replace(picture, asset_captions=captions) if any(text.strip() for text in captions) else picture


def layout_only(draft):
    """Whether a new report took no more than a layout, so nobody has chosen its pictures yet.

    "Start this report" saves an empty design, and a Word report of other sites
    supplies its table headings only. A site's own report keeps what its review chose.
    """
    source = draft.profile.imported_from
    if not source:
        return True
    try:
        review = _mutable_review(draft.profile.contract, draft.profile.key, source)
    except (library.LibraryError, OSError):
        return False
    inferred = review.get("inferred_source") if review else None
    return isinstance(inferred, dict) and inferred.get("site_relation") == "other"


def apply_candidates(draft, assets, *, initial_profile_state):
    """Seed a newly created report only, keeping each picture unreviewed."""
    if initial_profile_state.profile != draft.profile:
        raise library.LibraryError("Reference artwork candidates belong to a different profile.")
    state = _manifest(draft.profile.contract)
    if not state["items"]:
        return draft
    from app import monthly_report_org_chart_defaults as charts
    from app import monthly_report_workflow_standards as workflows

    chart_default = charts.selected_default(draft.profile, charts.load_defaults(draft.profile.contract))
    workflow_defaults = {item.key for item in workflows.load_standards(draft.profile.contract).workflows}
    blocks = {block.key: block for block in draft.blocks}
    prepared, updates, origins, reviews = {}, {}, {}, {}
    for key, record in state["items"].items():
        block = blocks.get(key, ResolvedBlock(key, "This month"))
        # "No cover photograph" names the pictures it left out; a bare Omit only marks an unused slot.
        left_out = block.source == "Omit" and block.references
        if (initial_profile_state.block(key) is not None or not _included(draft, key) or left_out
                or block.asset_hashes or block.org_nodes or block.text.strip() or block.rows
                or block.extra_tables or block.ai_paragraphs or key == "org_chart" and chart_default is not None
                or key in workflow_defaults):
            continue
        identity = (record["contract"], record["profile"], record["period"], record["source"])
        if identity not in origins:
            origins[identity] = _source_draft(identity[0], identity[1], _period(identity[2]), identity[3])
        source = origins[identity]
        review_key = identity + (record.get("accepted_review"),)
        if review_key not in reviews:
            reviews[review_key] = _candidate_review(draft.profile.contract, record)
        review = reviews[review_key]
        original = next((item for item in source.blocks if item.key == key), None)
        if (original is None or not _included(source, key) or _block_digest(original) != record["block"]
                or (picture := _picture(original, record["source"])) is None):
            raise library.LibraryError("The saved reference artwork changed. Review the original before reusing it.")
        if _review_binding(review, source, picture) != record["review"]:
            raise library.LibraryError("The saved reference artwork review changed. Review the original before reusing it.")
        for reference in picture.asset_hashes:
            prepared[reference] = library.read_asset(identity[0], identity[1], reference)
        updates[key] = picture
    # Never leave half a batch in the caller's assets after a corrupt source.
    assets.update(prepared)
    return replace(draft, blocks=tuple({**blocks, **updates}.values()))
