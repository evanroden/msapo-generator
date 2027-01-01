"""Item-specific scope evidence; no filename, classification or blanket waiver.

Source corrections bind the scope-determining source revision and contract. Accepted
mapping/totals receipts bind the particular contribution and reporting window.
Neither changes original bytes or turns a report-only edit into standing data.
"""
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json
import re

from app.monthly_report_model import included_sections, used_block_keys

MULTIPLE_FACILITIES = "__source_multiple_facilities__"
CONTRACT_ARTWORK = "__source_contract_artwork__"
USE_PREFIX = "source-scope-use:v1:"
_ROW_COVER_WORK_LIMIT = 200_000
ARTWORK_KEYS = frozenset({"brand_logo", "client_logo", "business_hours_workflow", "after_hours_workflow"})


def _encode(value):
    return urlsafe_b64encode(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).decode()


def _decode(value):
    try:
        record = json.loads(urlsafe_b64decode(value))
        return record if isinstance(record, dict) else {}
    except (ValueError, TypeError, UnicodeError, RecursionError):
        return {}


_PAGE_TOKEN = re.compile(r"[0-9]{1,6}\Z")


def _source_id(reference):
    """Recognize only bounded, positive ASCII source page references."""
    parts = reference.split(":") if isinstance(reference, str) else ()
    if (len(parts) != 3 or not parts[0] or not parts[2]
            or _PAGE_TOKEN.fullmatch(parts[1]) is None
            or int(parts[1]) < 1):
        return None
    return parts[0]


def revision(source):
    # Inclusion and visual-review controls do not change which sites the
    # original file covers. Binding them would require another site decision
    # after every page Include/Exclude/caption review. Extracted content and
    # source metadata remain revision-bound; original bytes are bound below.
    return replace(source, scope_review="", selected_pages=(), captions=(),
                   client_page_reviews=(), client_page_exclusions=(),
                   financial_source_review=None, financial_page_reviews=()).fingerprint


# What a person or the tool notes about a file without touching its identity, dates or content. None of it
# changes which sites the file covers, so none of it asks for the sites again. Facts do when they name
# a site the file is not recorded for.
_DESCRIPTIVE = {"classification": "", "confidence": "", "vendor": "", "work_order": "", "tags": (), "notices": (),
                "facts": (), "client_page_include_overrides": ()}
SCOPE_VERSION = 3


def _site_revision(source, version=SCOPE_VERSION):
    """What a file's recorded sites are bound to, by the version of the record.

    Keep contribution_receipt's existing revision above: changing a source
    identity used by accepted work-order rows still needs factual review.
    """
    if version == 1:
        return revision(source)
    return revision(replace(source, **(_DESCRIPTIVE if version == SCOPE_VERSION else {"vendor": "", "work_order": ""})))


def _other_fact_sites(source, profile, sites):
    """The site names in a file's accepted facts that stand for none of these sites."""
    own = {name.strip().casefold() for site in profile.facilities if site.key in sites
           for name in (site.key, site.title, *site.aliases)}
    return {fact.facility.strip().casefold() for fact in source.facts} - own - {""}


def source_review(source):
    return _decode(source.scope_review) if source.scope_review else {}


def reviewed_scope(source, profile):
    record = source_review(source)
    version = record.get("version")
    if (version not in (1, 2, SCOPE_VERSION) or record.get("source") != source.id
            or record.get("sha256") != source.sha256
            or record.get("contract") != profile.contract):
        return None
    if record.get("revision") != _site_revision(source, version):
        return None
    sites, known = record.get("facilities"), record.get("fact_sites", [])
    if any(not isinstance(names, list) or any(not isinstance(name, str) for name in names) for names in (sites, known)):
        return None
    if version == SCOPE_VERSION and _other_fact_sites(source, profile, sites) - set(known):
        return None  # A fact accepted since this decision names another site.
    if record.get("kind") == "sites" and sites and set(sites) <= {site.key for site in profile.facilities}:
        return record
    if record.get("kind") == "contract_artwork" and not sites:
        return record
    return None


def recorded_sites(source, profile):
    """Keys of this report's sites a file is recorded for: one, several, or none while that is open."""
    if source.scope_review:
        return tuple((reviewed_scope(source, profile) or {}).get("facilities", ()))
    name = source.facility.strip().casefold()
    matches = [site.key for site in profile.facilities if name and name in {
        value.strip().casefold() for value in (site.key, site.title, *site.aliases)}]
    return tuple(matches) if len(matches) == 1 else ()


def sites_text(source, profile):
    """The sites a file is recorded for, in words."""
    scope = reviewed_scope(source, profile)
    if scope:
        if scope["kind"] == "contract_artwork":
            return "Shared contract artwork"
        return ", ".join(site.title for site in profile.facilities if site.key in scope["facilities"])
    if source.scope_review:
        return "Scope needs review" + (" · source facility: " + source.facility if source.facility else "")
    return source.facility or "Site not established"


_PAGE_SITE_LABEL = re.compile(
    r"(?im)^[ \t]*(?:facility|site|building)[ \t]*[:=][ \t]*([^\r\n]{1,160})")


def page_site_labels(text):
    """Return explicit page labels without inferring from incidental mentions."""
    return tuple(_PAGE_SITE_LABEL.findall(text))


def page_site_conflicts(text, profile):
    """True when a page's own site label falls outside the report scope.

    A whole-file facility correction establishes scope for pages without
    conflicting evidence; it never overrides a page's explicit site label.
    Pages with no site label keep the existing file-scope flow, and a page
    naming any of the report's selected sites is in scope.
    """
    if profile is None:
        return False
    names = {" ".join(name.casefold().split()) for facility in profile.facilities
             for name in (facility.key, facility.title, *facility.aliases)}
    return any(" ".join(label.casefold().split()) not in names
               for label in page_site_labels(text))


def visual_source_scope_valid(source, profile, *, artwork_keys=()):
    """Source-site admission before publishing a reviewed reusable visual.

    Match the report check's strict foreign-site refusal. An unknown or
    explicitly corrected scope must retain its current source/hash/contract
    receipt; image/page approval is not site approval. Only established shared
    artwork roles may use a contract-artwork receipt (not organization charts).
    """
    names = {name.strip().casefold() for site in profile.facilities
             for name in (site.key, site.title, *site.aliases)}
    facility = source.facility.strip().casefold()
    if facility and facility not in names:
        return False
    if not facility or source.scope_review:
        scope = reviewed_scope(source, profile)
        if not scope:
            return False
        return scope["kind"] == "sites" or bool(artwork_keys) and all(
            is_artwork_key(key) for key in artwork_keys)
    return True


def correct_scope(source, profile, facilities=(), *, contract_artwork=False, artwork_keys=()):
    selected = tuple(dict.fromkeys(facilities))
    if contract_artwork:
        if selected or not artwork_keys or not all(is_artwork_key(key) for key in artwork_keys):
            raise ValueError("Contract-wide scope is only available for this source's shared report artwork.")
    elif not selected or set(selected) - {site.key for site in profile.facilities}:
        raise ValueError("Choose the exact selected sites covered by this source.")
    record = {"version": SCOPE_VERSION, "source": source.id, "sha256": source.sha256,
              "revision": _site_revision(source), "contract": profile.contract,
              "kind": "contract_artwork" if contract_artwork else "sites",
              "facilities": list(selected)}
    return replace(source, scope_review=_encode(_with_fact_sites(record, source, profile)))


def _with_fact_sites(record, source, profile):
    """Note the other sites this file's facts named when its own sites were decided."""
    known = sorted(_other_fact_sites(source, profile, record["facilities"]))
    return {**record, "fact_sites": known} if known else record


def preserve_descriptive_scope(previous, updated, profile):
    """Carry a valid older site decision through an edit of the file's descriptive details.

    Browsing leaves historical records untouched. The record must validate by
    its own, wider revision before the edit, and everything that decides the
    sites must still match afterwards. A stale or replaced receipt is never renewed.
    """
    if (not previous.scope_review or previous.scope_review != updated.scope_review
            or all(getattr(previous, name) == getattr(updated, name) for name in _DESCRIPTIVE)
            or _site_revision(previous) != _site_revision(updated)):
        return updated
    record = reviewed_scope(previous, profile)
    if not record or record["version"] == SCOPE_VERSION:
        return updated
    return _renewed(record, previous, updated, profile)


def _renewed(record, previous, updated, profile):
    return replace(updated, scope_review=_encode(_with_fact_sites(
        {**record, "version": SCOPE_VERSION, "revision": _site_revision(updated)}, previous, profile)))


def keep_sites(previous, updated, profile):
    """Carry the sites a person chose for a file to the same original once more of its pages are read.

    Each page that names a site of its own is still checked by that name.
    """
    record = reviewed_scope(previous, profile)
    return _renewed(record, previous, updated, profile) if record else updated


def is_artwork_key(key):
    return key in ARTWORK_KEYS or key.startswith("divider_")


def source_uses(draft, source_id, *, primary_rows_only=False):
    """Included contributions, preserving the ordinary source provenance model."""
    uses = []
    def cites(references):
        return any(_source_id(ref) == source_id for ref in references)
    keys = used_block_keys(draft)
    specs = {spec.key: spec for section in included_sections(draft.sections) for spec in section.blocks}
    for block in draft.blocks:
        if block.key not in keys or block.source == "Omit":
            continue
        broad = cites(block.references)
        if block.text.strip() and broad and not primary_rows_only:
            uses.append(("text", block.key, block.text, block.references))
        if any(cell.strip() for row in block.rows for cell in row) and broad:
            columns = tuple(c.title for c in specs.get(block.key).columns) if block.key in specs else ()
            uses.append(("rows", block.key, (columns, block.rows), block.references))
        if primary_rows_only:
            continue
        for table in block.extra_tables:
            # A specifically accepted inspection table carries its own exact
            # row/source receipt. Existing block-wide citations still bind all
            # other content; they do not claim this separate source's table.
            # If that receipt becomes stale or rows change, retain the older,
            # conservative broad attribution until it is reviewed again.
            own_inspection = _current_inspection_table(draft, block, table)
            attributed = cites((table.reference,)) if own_inspection else broad or cites((table.reference,))
            if any(cell.strip() for row in table.rows for cell in row) and attributed:
                uses.append(("rows", block.key, (table.columns, table.rows), block.references))
        for paragraph in block.ai_paragraphs:
            if paragraph.text.strip() and cites(paragraph.references):
                uses.append(("text", block.key, paragraph.text, ()))
        provenance = dict(block.asset_provenance)
        if any(broad or cites(provenance.get(asset, ())) for asset in block.asset_hashes):
            uses.append(("artwork" if is_artwork_key(block.key) else "image", block.key, None, ()))
        if block.org_nodes and broad:
            uses.append(("organization", block.key, None, ()))
    if primary_rows_only:
        return tuple(uses)
    sections = {section.key for section in included_sections(draft.sections)}
    for item in draft.follow_ups:
        key = "issues" if item.category == "issue" else "proposals"
        if item.included and key in sections and cites(item.references):
            uses.append(("follow_up", key, None, ()))
    return tuple(uses)


def _current_inspection_table(draft, block, table):
    owner_id = _source_id(table.reference)
    owners = [source for source in draft.sources if source.id == owner_id]
    if len(owners) != 1:
        return False
    for reference in block.references:
        if not reference.startswith(USE_PREFIX):
            continue
        record = _decode(reference[len(USE_PREFIX):])
        if (record.get("purpose") == "inspection-measurements-v1"
                and record.get("reference") == table.reference
                and record.get("columns") == list(table.columns)
                and record.get("table") == _table_digest(table.columns, table.rows)
                and _current_receipt(record, owners[0], draft.profile, draft.period, block.key, "rows")):
            return True
    return False


def is_inspection_table(block, table):
    """Presentation hint only; current authority still uses the exact receipt."""
    for reference in block.references:
        if not reference.startswith(USE_PREFIX):
            continue
        record = _decode(reference[len(USE_PREFIX):])
        if (record.get("purpose") == "inspection-measurements-v1"
                and record.get("reference") == table.reference):
            return True
    return False


def contribution_reference_uses(block):
    """Exact source references with an independent acceptance receipt."""
    return frozenset(record["reference"] for ref in block.references
                     if ref.startswith(USE_PREFIX)
                     for record in (_decode(ref[len(USE_PREFIX):]),)
                     if isinstance(record.get("reference"), str))


def text_edit_references(block, text):
    """Retire an exactly deleted accepted paragraph, never an edited claim.

    The old and new paragraphs are known at the ordinary edit boundary. Only
    whole-paragraph deletions qualify, and only a receipt that explicitly kept
    independent wording can identify the source contribution being removed.
    Ambiguous edits and mixed text/table/picture uses retain their safety gates.
    This does not mutate a source, its original bytes or historical snapshots.
    """
    # A completely empty block already has no included use. Preserve its
    # references for the existing explicit Clear/Undo action, which restores
    # text into that exact block rather than inventing fresh provenance.
    if not text.strip():
        return block.references
    before = Counter(part for part in block.text.split("\n\n") if part)
    after = Counter(part for part in text.split("\n\n") if part)
    if before == after or not after <= before:
        return block.references
    if (block.ai_written or block.ai_paragraphs or block.asset_hashes or block.org_nodes
            or any(cell.strip() for row in block.rows for cell in row)
            or any(cell.strip() for table in block.extra_tables for row in table.rows for cell in row)):
        return block.references
    records = {reference: _decode(reference[len(USE_PREFIX):])
               for reference in block.references if reference.startswith(USE_PREFIX)}
    retired = set()
    for reference, record in records.items():
        paragraph, origin = record.get("text"), record.get("reference")
        if (record.get("version") == 1 and record.get("kind") == "text"
                and record.get("key") == block.key
                and record.get("allows_independent_text") is True
                and isinstance(paragraph, str) and paragraph and before[paragraph]
                and not after[paragraph] and _source_id(origin)
                and origin in block.references):
            retired.add(reference)
    # Another receipt may still use this exact source/page reference. Keep it
    # unless every receipt paired with it was removed by this exact edit.
    origins = {records[reference]["reference"] for reference in retired}
    origins = {origin for origin in origins if all(
        reference in retired for reference, record in records.items()
        if record.get("reference") == origin)}
    return tuple(reference for reference in block.references
                 if reference not in retired and reference not in origins)


def is_design_year_grid(table):
    """A month-by-month work-order grid of the report design, whoever filled it."""
    from app.monthly_report_master_tables import is_work_order_history_grid
    from app.monthly_report_model import BandedWorkOrderTable
    return (table.reference.startswith(("master-table:", "generic-work-order-grid:v1:"))
            and (isinstance(table, BandedWorkOrderTable) or is_work_order_history_grid(table)))


def unlist_withdrawn_files(draft, keys, source_ids):
    """Stop listing files in these sections once nothing left there rests on them.

    A file's table names it, and a saved review remembers the year grids it
    filled. Text, typed rows and pictures name no file, so a section holding
    one of those keeps its whole list.
    """
    from app.monthly_report_row_review_receipts import decoded

    def filled(rows):
        return any(cell.strip() for row in rows for cell in row)

    def listed(block):
        tables = [table for table in block.extra_tables if filled(table.rows)]
        used = {_source_id(table.reference) for table in tables}
        grids = [table for table in tables if is_design_year_grid(table)]
        if (block.text.strip() or filled(block.rows) or block.ai_paragraphs or block.asset_hashes or block.org_nodes
                or any(_source_id(table.reference) is None and table not in grids for table in tables)):
            return block.references
        if grids:
            try:
                used |= {review["source_id"] for review in map(decoded, draft.source_row_reviews)
                         if review.get("grid_receipt")}
            except ValueError:
                return block.references  # A damaged review can't say what it filled.
        return tuple(ref for ref in block.references if _source_id(ref) not in set(source_ids) - used)

    return replace(draft, blocks=tuple(
        replace(block, references=listed(block)) if block.key in keys else block for block in draft.blocks))


def accepted_use(draft, source, use):
    """A current accepted contribution, or rows this file's current row review settles."""
    if _covered_use(use, source, draft.profile, draft.period, sources=draft.sources):
        return True
    if use[0] != "rows":
        return False
    from app.monthly_report_work_order_review_flow import row_review_settles
    return row_review_settles(draft, source, use[1], *use[2])


def contribution_dates_bound(draft, source):
    """Every included use has current accepted row/totals reporting dates.

    Wording review, site review and a receipt for just one of several uses do
    not establish the date of the others. Original page/image uses stay on the
    existing file-date path even when this source also supplied accepted rows.
    """
    uses = source_uses(draft, source.id)
    return bool(uses) and all(use[0] in {"text", "rows"} and accepted_use(draft, source, use) for use in uses)


def artwork_scope_keys(draft, source_id):
    uses = source_uses(draft, source_id)
    return tuple(dict.fromkeys(use[1] for use in uses)) if uses and all(use[0] == "artwork" for use in uses) else ()


def contribution_receipt(reference, profile, period, key, *, text="", columns=(), rows=(), source=None,
                         prior_block=None, purpose=""):
    """Record a real, source-bound acceptance; caller supplies its actual result."""
    if _source_id(reference) is None:
        return ""  # Legacy non-source references are not scope evidence.
    record = {"version": 1, "reference": reference, "contract": profile.contract,
              "facilities": sorted(site.key for site in profile.facilities), "period": period.key,
              "key": key, "kind": "text" if text else "rows", "text": text,
              "columns": list(columns),
              "table": _table_digest(columns, rows) if not text else ""}
    if purpose:
        record["purpose"] = purpose
    if not text:
        record["row_values"] = [list(row) for row in rows]
    if source is not None:
        if _source_id(reference) != source.id or reference.split(":")[-1] != source.fingerprint:
            raise ValueError("This source changed before its contribution was accepted.")
        record["source_revision"] = revision(source)
    if text:
        # Scope belongs to these accepted totals, not every paragraph which
        # happens to share a block-wide source reference. Independent human
        # and other-source wording is allowed only when this source had no
        # prior narrative, or its earlier contribution is already covered.
        prior_cites_source = (prior_block is not None and prior_block.text.strip()
            and any(_source_id(ref) == _source_id(reference) for ref in prior_block.references))
        record["allows_independent_text"] = bool(prior_block is not None and
            (not prior_cites_source or source is not None and _covered_use(
                ("text", key, prior_block.text, prior_block.references), source, profile, period)))
    return USE_PREFIX + _encode(record)


def accepted_sources(references):
    """Files among these references with a recorded acceptance, which holds for one reading of the file."""
    records = (_decode(reference[len(USE_PREFIX):]) for reference in references if reference.startswith(USE_PREFIX))
    return {_source_id(record.get("reference")) for record in records} - {None}


INCIDENT_EXCERPT_STALE = ("A reviewed incident passage or its source changed. "
                         "Undo the edit or clear and review the original again before previewing or exporting.")


def invalid_incident_excerpt(draft, *, candidates=True):
    """Do not preview or export a stale incident passage or its source citation."""
    active = used_block_keys(draft)
    checked = {}
    for block in draft.blocks:
        if block.key not in active or block.source == "Omit" or not block.text.strip():
            continue
        for reference in block.references:
            if not reference.startswith(USE_PREFIX):
                continue
            record = _decode(reference[len(USE_PREFIX):])
            if record.get("purpose") != "incident-excerpt-v1":
                continue
            origin = record.get("reference")
            owners = [source for source in draft.sources if source.id == _source_id(origin)]
            if (len(owners) != 1 or origin not in block.references
                    or not _current_receipt(record, owners[0], draft.profile, draft.period, block.key, "text")
                    or record.get("text") not in block.text.split("\n\n")):
                return block.key
            source = owners[0]
            if source.id not in checked:
                # A matching draft record is insufficient when its persisted
                # original disappeared, was replaced, or was never valid.
                from app.monthly_report_vendor_excerpt import reviewed_excerpt_candidates, valid_incident_original
                try:
                    checked[source.id] = (reviewed_excerpt_candidates(source, draft.profile, draft.period)
                                          if candidates else valid_incident_original(draft.profile, source))
                except (OSError, ValueError, RuntimeError):
                    return block.key
            valid = checked[source.id]
            if not valid or (candidates and not any(item.page == int(origin.split(":")[1]) and item.text == record["text"]
                                                   for item in valid)):
                return block.key
    return ""


def has_incident_excerpt(draft):
    if draft is None:
        return False
    active = used_block_keys(draft)
    return any(_decode(ref[len(USE_PREFIX):]).get("purpose") == "incident-excerpt-v1"
               for block in draft.blocks if block.key in active and block.source != "Omit" and block.text.strip()
               for ref in block.references if ref.startswith(USE_PREFIX))


def verify_incident_originals(draft):
    """Check live stored bytes even on a preview cache hit or after conversion."""
    if invalid_incident_excerpt(draft, candidates=False):
        raise ValueError(INCIDENT_EXCERPT_STALE)


def _incident_receipts(block):
    return {ref: record for ref in block.references if ref.startswith(USE_PREFIX)
            for record in (_decode(ref[len(USE_PREFIX):]),)
            if record.get("purpose") == "incident-excerpt-v1"}


def _without_incident_receipts(block, retired):
    """Drop these reviews and any page citation that nothing else still uses."""
    others = {record.get("reference") for ref in block.references
              if ref.startswith(USE_PREFIX) and ref not in retired
              for record in (_decode(ref[len(USE_PREFIX):]),)}
    origins = {record.get("reference") for record in retired.values()} - others
    return tuple(ref for ref in block.references if ref not in retired and ref not in origins)


def clear_dormant_incident_references(block):
    """A new explicit review on an empty block replaces its dormant reviews.

    Clear by itself keeps the exact receipt for Undo. Only a distinct, new
    source acceptance retires that old empty-block review.
    """
    if block.text.strip():
        return block.references
    return _without_incident_receipts(block, _incident_receipts(block))


def incident_passages(block):
    """This block's paragraphs that are exact, reviewed incident wording."""
    recorded = {record.get("text") for record in _incident_receipts(block).values()}
    return tuple(part for part in block.text.split("\n\n") if part in recorded)


def without_incident_passages(block, passages=None):
    """Remove reviewed incident wording with its own review; all of it by default."""
    receipts = _incident_receipts(block)
    if passages is not None:
        receipts = {ref: record for ref, record in receipts.items() if record.get("text") in passages}
    if not receipts:
        return block
    leaving = {record.get("text") for record in receipts.values()}
    return replace(block, references=_without_incident_receipts(block, receipts),
                   text="\n\n".join(part for part in block.text.split("\n\n") if part not in leaving))


def inspection_table_receipt(reference, profile, period, key, *, columns, rows, source):
    """Mark only one exact, explicitly accepted table as separately sourced."""
    receipt = contribution_receipt(reference, profile, period, key, columns=columns, rows=rows, source=source)
    if not receipt:
        return ""
    record = _decode(receipt[len(USE_PREFIX):])
    record["purpose"] = "inspection-measurements-v1"
    return USE_PREFIX + _encode(record)


def carry_independent_service_rows(existing, incoming, columns, profile):
    """Preserve only exact uncited rows that predate this mapped source.

    Mapped rows retain their own receipt. Never treat a matching work order
    as independent: it can merge fields and needs normal coverage instead.
    """
    if existing.references or not existing.rows or incoming.key != "service_calls":
        return incoming
    # Work-order display rows use canonical site titles. Accept only a
    # unique selected title; an unresolved label can never be exempted.
    titles = Counter(" ".join(facility.title.casefold().split()) for facility in profile.facilities)

    def identity(row):
        return tuple(" ".join(cell.casefold().split()) for cell in row[:2])

    imported = {identity(row) for row in incoming.rows}
    prior = tuple(row for row in existing.rows if len(row) == len(columns) and all(identity(row))
                  and titles[identity(row)[0]] == 1 and identity(row) not in imported)
    if not prior:
        return incoming
    refs = []
    for ref in incoming.references:
        record = _decode(ref[len(USE_PREFIX):]) if ref.startswith(USE_PREFIX) else {}
        if (record.get("kind") == "rows" and record.get("key") == incoming.key
                and record.get("source_revision") and record.get("reference") in incoming.references
                and record.get("contract") == profile.contract
                and record.get("facilities") == sorted(site.key for site in profile.facilities)
                and record.get("columns") == list(columns)
                and record.get("table") == _table_digest(columns, incoming.rows)):
            record["independent_rows"] = [list(row) for row in prior]
            ref = USE_PREFIX + _encode(record)
        refs.append(ref)
    return replace(incoming, references=tuple(refs))


def _table_digest(columns, rows):
    return sha256(json.dumps([columns, rows], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _current_receipt(record, source, profile, period, key, kind):
    origin = record.get("reference", "")
    if not isinstance(origin, str):
        return False
    same_revision = (record["source_revision"] == revision(source) if record.get("source_revision")
                     else origin.split(":")[-1] == source.fingerprint)
    return (record.get("version") == 1 and _source_id(origin) == source.id and same_revision
            and record.get("contract") == profile.contract
            and record.get("facilities") == sorted(site.key for site in profile.facilities)
            and record.get("period") == period.key and record.get("key") == key
            and record.get("kind") == kind)


def _accepted_rows_cover(key, columns, rows, records):
    # Only the established service-description field is freely editable.
    # Counts, dates, identity, area, tags and custom schemas remain bound.
    service_columns = ("Facility", "WO #", "Finish Date", "Area", "Task Code-Description", "Tag #")
    description = 4 if key == "service_calls" and tuple(columns) == service_columns else None

    def facts(row):
        return tuple("" if i == description else cell for i, cell in enumerate(row))

    available = Counter()
    for record in records:
        accepted = record.get("row_values")
        if (record.get("columns") != list(columns) or not isinstance(accepted, list)
                or any(not isinstance(row, list) or len(row) != len(columns)
                       or any(not isinstance(cell, str) for cell in row) for row in accepted)
                or record.get("table") != _table_digest(columns, accepted)):
            continue
        # A repeated receipt/source cannot multiply an already accepted row.
        available |= Counter(facts(row) for row in accepted if any(cell.strip() for cell in row))
    pending = []
    for row in rows:
        if not any(cell.strip() for cell in row):
            continue
        wanted = facts(row)
        if len(wanted) != len(columns) or not columns:
            return False
        # Reserve every exact output occurrence before considering merged rows.
        # A partial row must not be consumed merely because it is compatible.
        if available[wanted]:
            available[wanted] -= 1
        else:
            pending.append(wanted)
    if not pending:
        return True
    pending.sort()  # Equivalent output permutations have the same search.
    by_cell = [{} for _ in columns]
    for candidate, count in available.items():
        if count:
            for i, value in enumerate(candidate):
                by_cell[i].setdefault(value, set()).add(candidate)

    class CoverageLimit(Exception):
        pass

    budget = _ROW_COVER_WORK_LIMIT

    def spend(amount=1):
        nonlocal budget
        budget -= amount
        if budget < 0:
            raise CoverageLimit

    def covers(wanted):
        # Existing merges may fill blanks from other current accepted sources.
        # Every resulting fact must have evidence; each occurrence is used once.
        index = min(range(len(columns)), key=lambda i:
                    len(by_cell[i].get("", ())) + len(by_cell[i].get(wanted[i], ())))
        candidates = set(by_cell[index].get("", ())) | set(by_cell[index].get(wanted[index], ()))
        spend(len(candidates) * len(columns))
        compatible = sorted(candidate for candidate in candidates if available[candidate]
                            and all(not value or value == wanted[i]
                                    for i, value in enumerate(candidate)))
        required = [i for i, value in enumerate(wanted) if value]
        full = sum(1 << i for i in required)
        if not full:
            return ()  # No exact occurrence remains to prove this empty fact row.
        masks = [sum(1 << i for i in required if candidate[i]) for candidate in compatible]
        providers = {i: [j for j, mask in enumerate(masks) if mask & (1 << i)] for i in required}
        if any(not choices for choices in providers.values()):
            return ()
        stack, seen, options = [(0, ())], {()}, set()
        while stack:
            spend()
            covered, chosen = stack.pop()
            if covered == full:
                # Keep only inclusion-minimal covers, not redundant partial rows.
                spend(len(chosen) ** 2)
                minimal = True
                for omitted in chosen:
                    remainder = 0
                    for j in chosen:
                        if j != omitted:
                            remainder |= masks[j]
                    if remainder == full:
                        minimal = False
                        break
                if minimal:
                    options.add(tuple(compatible[j] for j in chosen))
                continue
            cell = min((i for i in required if not covered & (1 << i)),
                       key=lambda i: (len(providers[i]), i))
            for j in providers[cell]:
                next_chosen = tuple(sorted((*chosen, j)))
                if next_chosen not in seen:
                    spend()
                    seen.add(next_chosen)
                    stack.append((covered | masks[j], next_chosen))
        return sorted(options, key=lambda option: (len(option), option))

    try:
        # Iterative backtracking lets a later row retain evidence needed by it.
        # Exhaustion stays unresolved; there is no recursion or blanket waiver.
        stack = [[0, iter(covers(pending[0])), None]]
        while stack:
            spend()
            frame = stack[-1]
            if frame[2] is not None:
                for candidate in frame[2]:
                    available[candidate] += 1
                frame[2] = None
            choice = next(frame[1], None)
            if choice is None:
                stack.pop()
                continue
            for candidate in choice:
                available[candidate] -= 1
            frame[2] = choice
            following = frame[0] + 1
            if following == len(pending):
                return True
            stack.append([following, iter(covers(pending[following])), None])
    except CoverageLimit:
        return False
    return False


def _covered_use(use, source, profile, period, *, sources=()):
    kind, key, value, references = use
    accepted_text, accepted_references, independent = set(), set(), []
    current_sources = {item.id: item for item in sources}
    current_sources[source.id] = source
    records, own_records = [], []
    for ref in references:
        if not ref.startswith(USE_PREFIX):
            continue
        record = _decode(ref[len(USE_PREFIX):])
        origin = record.get("reference", "")
        owner = current_sources.get(_source_id(origin))
        if owner is None or not _current_receipt(record, owner, profile, period, key, kind):
            continue
        records.append(record)
        if owner.id != source.id:
            continue
        own_records.append(record)
        if kind == "text" and isinstance(record.get("text"), str) and record["text"] in value.split("\n\n"):
            accepted_text.add(record["text"])
            accepted_references.add(origin)
            independent.append(record.get("allows_independent_text") is True)
        if kind == "rows":
            columns, rows = value
            if (record.get("columns") == list(columns)
                    and record.get("table") == _table_digest(columns, rows)):
                return True
    if kind == "rows" and own_records:
        columns, rows = value
        if key == "service_calls":
            # Only unchanged, explicitly independent prior rows are omitted
            # from this source check. Imported facts still need current proof.
            independent_rows = Counter()
            for record in records:
                prior = record.get("independent_rows", ())
                if record.get("columns") == list(columns) and isinstance(prior, list):
                    independent_rows |= Counter(tuple(row) for row in prior
                        if isinstance(row, list) and len(row) == len(columns)
                        and all(isinstance(cell, str) for cell in row))
            remaining = []
            for row in rows:
                if independent_rows[row]:
                    independent_rows[row] -= 1
                else:
                    remaining.append(row)
            rows = tuple(remaining)
        return _accepted_rows_cover(key, columns, rows, records)
    if kind == "text" and accepted_text:
        if set(filter(None, value.split("\n\n"))) <= accepted_text:
            return True
        source_references = {ref for ref in references if _source_id(ref) == source.id}
        return all(independent) and source_references <= accepted_references
    return False


_CMMS_SCHEMAS = {
    "service_calls": ("table", ("facility", "wo", "finished", "area", "task", "tag"),
                      ("Facility", "WO #", "Finish Date", "Area", "Task Code-Description", "Tag #")),
    "work_orders": ("work_order_grid", ("month", "facility", "pm", "cm", "total"),
                    ("Month", "Facility", "PM completed", "CM completed", "Total completed")),
}


def mapped_cmms_scope_problem(draft, source):
    """Validate included, mapped CMMS facts even with a known file-level site."""
    if source.suffix not in {".csv", ".xlsx"}:
        return ""
    names = Counter(" ".join(site.title.casefold().split()) for site in draft.profile.facilities)
    specs = {spec.key: spec for section in included_sections(draft.sections) for spec in section.blocks}
    for use in source_uses(draft, source.id, primary_rows_only=True):
        kind, key, value, refs = use
        if kind != "rows" or key not in _CMMS_SCHEMAS:
            continue
        columns, rows = value
        table_kind, column_keys, column_titles = _CMMS_SCHEMAS[key]
        spec = specs.get(key)
        owned_schema = (spec is not None and spec.type == table_kind
                        and tuple(column.key for column in spec.columns) == column_keys)
        receipts = (_decode(ref[len(USE_PREFIX):]) for ref in refs if ref.startswith(USE_PREFIX))
        mapped_receipt = any(record.get("key") == key and record.get("kind") == "rows"
            and _source_id(record.get("reference")) == source.id
            and record.get("columns") == list(column_titles) for record in receipts)
        if not mapped_receipt and not (owned_schema and source.classification == "CMMS export"):
            continue  # Custom, unbound tables follow their ordinary scope rules.
        if not owned_schema or tuple(columns) != column_titles:
            return "The mapped work-order columns changed. Review the mapping again or remove its linked rows."
        if key == "work_orders" and not any(any(cell.strip() for cell in row[2:]) for row in rows):
            continue  # A generated grid with no counts is not a fact from the source.
        site_column = int(key == "work_orders")
        if any(len(row) != len(columns) or names[" ".join(row[site_column].casefold().split())] != 1
               for row in rows if any(cell.strip() for cell in row)):
            return "A mapped work-order table still has a row outside the report's confirmed sites. Review or remove that row from the report."
        if not _covered_use(use, source, draft.profile, draft.period, sources=draft.sources):
            return "The mapped work-order fields no longer match their accepted source review. Review the mapping again or remove its linked rows."
    return ""


def included_scope_valid(draft, source):
    uses = source_uses(draft, source.id)
    if not uses:
        # A malformed included source/page token can fail strict use parsing.
        # Absence of recognized uses does not approve a cited original's site.
        from app.monthly_report_model import used_source_ids
        return source.id not in used_source_ids(draft)
    scope = reviewed_scope(source, draft.profile)
    if scope:
        return scope["kind"] == "sites" or all(use[0] == "artwork" for use in uses)
    return all(accepted_use(draft, source, use) for use in uses)
