"""Explicit, source-bound reconciliation of carried capital replacement years.

Only a row with an exact site, item and asset identity in a reviewed local
spreadsheet can be applied. This module never updates the shared capital master
or opens a prior snapshot for writing.
"""
from __future__ import annotations

from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import date
from hashlib import sha256
import json
import re
from threading import get_ident

from app.monthly_report_asset_review import preserve_asset_reviews
from app.monthly_report_model import ReportDraft

PREFIX = "capital-replacement:v1:"
CARRIED = "capital-carry:v1:"
REVIEW_LABEL = " (needs review)"
REVIEW_NOTE = "This carried asset schedule needs review before its replacement timings can be relied upon."
_CAPITAL_BLOCKS = frozenset({"capital_renewal", "end_of_life"})
# A matching covered-asset appendix table can sit beside Training or
# Equipment Performance Issues without its own section (#1640/#1709);
# only its extra tables with an asset and end-of-life column reconcile.
_APPENDIX_BLOCKS = frozenset({"training_summary", "equipment_issues"})
_SCHEDULE_BLOCKS = _CAPITAL_BLOCKS | _APPENDIX_BLOCKS
MAX_SOURCE_BYTES = 20 * 1024 * 1024
MAX_ROWS = 5000
_READ_CACHE_ENTRIES = 4
_READ_CACHE_BYTES = 8 * 1024 * 1024
_READ_SESSION = ContextVar("capital_source_read_session", default=None)
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_YEAR = re.compile(r"(?:19|20|21)[0-9]{2}\Z")
_ITEM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}\Z")
_UNKNOWN = frozenset({"", "unknown", "not established", "not verified", "pending", "tbd"})
_ROLES = {
    "site": {"facility", "facilityname", "site", "sitename", "campus"},
    "item": {"item", "itemno", "itemnumber", "itemid"},
    "asset": {"asset", "assetid", "assetnumber", "equipment", "equipmentid", "equipmentdescription", "description"},
    # A bare "replacement year" may mean the year work was performed,
    # not the equipment's projected end of life. Hold that ambiguity.
    "year": {"endofusefullife", "estimatedendofusefullife", "expectedendofusefullife",
             "expectedreplacementtiming", "expectedreplacementyear", "endoflife"},
    "date": {"replacementdate", "replacementeffectivedate", "effectivedate", "asofdate"},
}


class _SourceReadSession:
    def __init__(self):
        self.owner = get_ident()
        self.entries = OrderedDict()
        self.bytes = 0


@contextmanager
def source_read_session():
    """Reuse bounded parsed rows only during this synchronous render operation.

    Each lookup still reads and hashes the currently owned original first.
    Nested render calls share the session; it is cleared on exit, and a copied
    context used by another thread receives its own independent session.
    """
    current = _READ_SESSION.get()
    if current is not None and current.owner == get_ident():
        yield
        return
    current = _SourceReadSession()
    token = _READ_SESSION.set(current)
    try:
        yield
    finally:
        current.entries.clear()
        current.bytes = 0
        _READ_SESSION.reset(token)


def _session_cache():
    current = _READ_SESSION.get()
    return current if current is not None and current.owner == get_ident() else None


def _remember_rows(cache, key, rows):
    if cache is None:
        return
    # Rows contain only bounded review fields, not the full worksheet. Count
    # string storage conservatively and skip an entry that exceeds the budget.
    size = sum(512 + sum(4 * len(value) if isinstance(value, str) else 32 for value in row)
               for row in rows)
    if size > _READ_CACHE_BYTES:
        return
    while cache.entries and (len(cache.entries) >= _READ_CACHE_ENTRIES
                             or cache.bytes + size > _READ_CACHE_BYTES):
        _, (_, old_size) = cache.entries.popitem(last=False)
        cache.bytes -= old_size
    cache.entries[key] = (rows, size)
    cache.bytes += size


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _identity(value):
    return " ".join(str(value or "").split()).casefold()


def _columns(columns, required):
    positions = {}
    for role in required:
        matches = [i for i, title in enumerate(columns)
                   if re.sub(r"[^a-z0-9]", "", str(title).casefold()) in _ROLES[role]]
        if len(matches) != 1:
            return None
        positions[role] = matches[0]
    return positions


def _site(profile, value):
    name = _identity(value)
    matches = [site.key for site in profile.facilities if name and name in
               {_identity(site.key), _identity(site.title), *(_identity(a) for a in site.aliases)}]
    return matches[0] if len(matches) == 1 else ""


def _active(draft):
    # Rendering follows each current section's included flag. A profile's
    # excluded list is only its starting default and can be re-enabled in
    # this report; using that old default here would bypass source checks.
    return {spec.key for section in draft.sections if section.included
            for spec in section.blocks}


def _scope(draft):
    return _digest((draft.profile.contract, draft.profile.key,
                    sorted(site.key for site in draft.profile.facilities)))


@dataclass(frozen=True)
class Target:
    block: str
    table: int  # -1 means the block's primary rows
    row: int
    year_column: int
    table_ref: str
    columns_digest: str
    old_value: str
    row_digest: str


@dataclass(frozen=True)
class Alternative:
    source_id: str
    source_fingerprint: str
    source_name: str
    table: int
    row: int
    row_digest: str
    location: str
    year: str
    effective: str


@dataclass(frozen=True)
class Candidate:
    source_id: str
    source_sha: str
    source_fingerprint: str
    source_name: str
    source_table: int
    source_row: int
    source_row_digest: str
    location: str
    site: str
    item: str
    asset: str
    year: str
    effective: str
    draft_fingerprint: str
    targets: tuple[Target, ...]
    alternatives: tuple[Alternative, ...] = ()


def _effective_columns(block):
    """Each extra table's columns, with continuation headers inherited.

    Use the same structural rule as fold_continuation_tables: an
    immediately following, headerless fragment can inherit its header
    only when every physical row has the previous table's exact width.
    """
    previous_columns = None
    for table in block.extra_tables:
        columns = table.columns
        if (not columns and table.rows and previous_columns
                and all(len(row) == len(previous_columns) for row in table.rows)
                and any(cell is not None and str(cell).strip() for row in table.rows for cell in row)):
            columns = previous_columns
        else:
            previous_columns = columns
        yield columns


def _tables(draft, block):
    specs = [part for section in draft.sections for part in section.blocks if part.key == block.key]
    if len(specs) == 1 and block.rows:
        yield -1, "", tuple(c.title for c in specs[0].columns), block.rows
    for number, (table, columns) in enumerate(zip(block.extra_tables, _effective_columns(block))):
        if table.rows:
            yield number, table.reference, columns, table.rows


def _without_review_label(value):
    value = str(value or "").strip()
    return value[:-len(REVIEW_LABEL)].rstrip() if value.casefold().endswith(REVIEW_LABEL.casefold()) else value


def _site_rows(draft, columns, rows):
    """Resolve each row using an explicit site column or its campus band."""
    site_col = _columns(columns, ("site",))
    current_band = ""
    for index, row in enumerate(rows):
        if len(row) != len(columns):
            yield index, row, "", False
            continue
        filled = [str(cell or "").strip() for cell in row if str(cell or "").strip()]
        if site_col is None and len(filled) == 1:
            current_band = _site(draft.profile, filled[0])
            yield index, row, "", True
            continue
        site = _site(draft.profile, row[site_col["site"]]) if site_col else current_band
        yield index, row, site, False


def _targets(draft, site, item, asset):
    active = _active(draft)
    result = []
    for block in draft.blocks:
        if block.key not in _SCHEDULE_BLOCKS or block.key not in active or block.source == "Omit":
            continue
        for table_index, reference, columns, rows in _tables(draft, block):
            if block.key in _APPENDIX_BLOCKS and table_index < 0:
                continue  # Appendix evidence is a table, never primary rows.
            roles = _columns(columns, ("asset", "year"))
            if roles is None:
                continue
            item_col = _columns(columns, ("item",))
            matches = []
            for index, row, row_site, is_band in _site_rows(draft, columns, rows):
                if len(row) != len(columns) or is_band:
                    continue
                if (row_site != site or _identity(row[roles["asset"]]) != _identity(asset)
                        or item_col and _identity(row[item_col["item"]]) != _identity(item)):
                    continue
                old = str(row[roles["year"]] or "").strip()
                unlabelled = _without_review_label(old)
                if _identity(unlabelled) not in _UNKNOWN and not _YEAR.fullmatch(unlabelled):
                    raise ValueError("A matching capital row has an ambiguous replacement year. Review that row first.")
                matches.append(Target(block.key, table_index, index, roles["year"], reference,
                                      _digest(columns), old, _digest(row)))
            if len(matches) > 1:
                raise ValueError("A capital table has repeated matching asset rows. Resolve their identity before applying a replacement year.")
            result.extend(matches)
    seen_tables = set()
    for target in result:
        key = (target.block, target.table_ref) if target.table_ref else (target.block, target.table)
        if key in seen_tables:
            raise ValueError("Repeated capital table identities need review before applying a replacement year.")
        seen_tables.add(key)
    return tuple(result)


def _source_rows(draft, source):
    from app.monthly_report_source_scope import reviewed_scope
    from app.monthly_report_sources import _existing_original_path, _spreadsheet, worksheet_row_locations
    scope = reviewed_scope(source, draft.profile)
    if (source.suffix not in (".csv", ".xlsx") or source.classification not in ("Capital renewal", "Reference only")
            or not scope or scope["kind"] != "sites"):
        return ()
    path = _existing_original_path(draft.profile, source.sha256, source.suffix)
    try:
        if path.stat().st_size > MAX_SOURCE_BYTES:
            raise ValueError("Replacement evidence is too large for row review. Export the relevant sheet as a smaller file.")
        # Bound the read itself too: an original may change after stat().
        with path.open("rb") as stream:
            raw = stream.read(MAX_SOURCE_BYTES + 1)
    except OSError as exc:
        raise ValueError("A reviewed replacement source is unavailable. Restore it or review another source.") from exc
    if len(raw) > MAX_SOURCE_BYTES:
        raise ValueError("Replacement evidence is too large for row review. Export the relevant sheet as a smaller file.")
    if sha256(raw).hexdigest() != source.sha256:
        raise ValueError("A source file failed its integrity check.")
    cache = _session_cache()
    key = (draft.profile.contract, draft.profile.key, draft.period.key,
           tuple((site.key, site.title, tuple(site.aliases)) for site in draft.profile.facilities),
           source.sha256, source.suffix, source.fingerprint, tuple(sorted(scope["facilities"])))
    if cache is not None and key in cache.entries:
        cached, _ = cache.entries[key]
        cache.entries.move_to_end(key)
        return cached
    tables = _spreadsheet(raw, source.suffix)
    if sum(len(table.rows) for table in tables) > MAX_ROWS:
        raise ValueError("Replacement evidence has too many rows for one review. Export the relevant rows separately.")
    result = []
    for number, table in enumerate(tables):
        if table.hidden or table.missing_formula_cache_count:
            continue
        roles = _columns(table.columns, ("site", "item", "asset", "year", "date"))
        if roles is None:
            continue
        locations = worksheet_row_locations(table) if source.suffix == ".xlsx" else ()
        for index, row in enumerate(table.rows):
            if len(row) != len(table.columns):
                continue
            site = _site(draft.profile, row[roles["site"]])
            item, asset = str(row[roles["item"]]).strip(), str(row[roles["asset"]]).strip()
            year, effective = str(row[roles["year"]]).strip(), str(row[roles["date"]]).strip()
            if (site not in scope["facilities"] or not _ITEM.fullmatch(item) or not asset
                    or len(asset) > 200):
                continue
            location = locations[index] if locations else f"{table.name} parsed record {index + 1}"
            try:
                day = date.fromisoformat(effective)
            except ValueError:
                day = None
            # A future record is not evidence for this report. An incomplete
            # in-scope identity, however, must keep a competing record from
            # looking unambiguous until a reviewer resolves it.
            if day and day > draft.period.end:
                continue
            valid = bool(day and day.isoformat() == effective and _YEAR.fullmatch(year))
            result.append((number, index, _digest((table.columns, row)), location, site, item, asset,
                           year if valid else "", effective))
    result = tuple(result)
    _remember_rows(cache, key, result)
    return result


def _alternatives(group):
    return tuple(sorted((Alternative(source.id, source.fingerprint, source.filename, row[0], row[1],
                                     row[2], row[3], row[7], row[8]) for source, row in group),
                        key=lambda entry: (entry.source_id, entry.table, entry.row)))


def _resolution(alternatives):
    return _digest([asdict(entry) for entry in alternatives]) if alternatives else ""


def propose(draft: ReportDraft, *, include_conflicts=False, include_resolved=False):
    """Return review candidates and unresolved source/conflict notices; never write."""
    if not isinstance(draft, ReportDraft):
        raise ValueError("Choose the current report before reviewing replacement evidence.")
    notices, rows = [], []
    for source in draft.sources:
        try:
            for row in _source_rows(draft, source):
                rows.append((source, row))
        except (OSError, ValueError) as exc:
            notices.append(f"{source.filename}: {exc}")
    by_identity, groups = {}, {}
    for source, row in rows:
        key = (row[4], _identity(row[5]), _identity(row[6]))
        by_identity.setdefault(key, set()).add(row[7])
        groups.setdefault(key, []).append((source, row))
    result = []
    try:
        existing = tuple(record for _, records in _active_records(draft) for record in records)
    except (ValueError, TypeError):
        return (), ("A saved replacement review is invalid; review that asset before applying another update.",)
    for source, row in rows:
        number, index, digest, location, site, item, asset, year, effective = row
        key = (site, _identity(item), _identity(asset))
        conflicted = "" in by_identity[key] or len(by_identity[key]) > 1
        if conflicted:
            notices.append("Conflicting or incomplete replacement evidence needs review before a matching asset can be updated.")
            if not include_conflicts or len(groups[key]) > 20 or not year:
                continue
        alternatives = _alternatives(groups[key]) if conflicted else ()
        try:
            targets = _targets(draft, site, item, asset)
        except ValueError as exc:
            notices.append(str(exc))
            continue
        def already_reviewed(target):
            return any((bool(alternatives) or (record["source_id"] == source.id
                       and record["source_fingerprint"] == source.fingerprint
                       and record["source_row_digest"] == digest and record["year"] == year))
                       and record["target"]["block"] == target.block
                       and record["target"]["table_ref"] == target.table_ref
                       and (bool(target.table_ref) or record["target"]["table"] == target.table)
                       and record["reviewed_period"] == draft.period.key
                       and record["resolution"] == _resolution(alternatives)
                       and record["target"]["row_digest"] == target.row_digest for record in existing)
        if targets and (include_resolved and alternatives or not all(already_reviewed(target) for target in targets)):
            result.append(Candidate(source.id, source.sha256, source.fingerprint, source.filename,
                number, index, digest, location, site, item, asset, year, effective, draft.fingerprint, targets,
                alternatives))
    return tuple(result), tuple(dict.fromkeys(notices))


def _encode(record):
    return PREFIX + urlsafe_b64encode(json.dumps(record, sort_keys=True, separators=(",", ":"),
                                               ensure_ascii=False).encode()).decode()


def _decode(reference):
    if not isinstance(reference, str) or not reference.startswith(PREFIX) or len(reference) > 12000:
        raise ValueError("The saved replacement review is invalid.")
    try:
        value = json.loads(urlsafe_b64decode(reference[len(PREFIX):]))
        keys = {"version", "scope", "source_id", "source_sha", "source_fingerprint", "source_table", "source_row",
                "source_row_digest", "site", "item", "asset", "year", "effective", "reviewed_period", "note",
                "resolution", "resolution_sources", "target"}
        if (not isinstance(value, dict) or set(value) != keys or type(value["version"]) is not int or value["version"] != 1
                or any(not isinstance(value[k], str) or not _HASH.fullmatch(value[k])
                       for k in ("scope", "source_id", "source_sha", "source_fingerprint", "source_row_digest"))
                or any(type(value[k]) is not int or value[k] < 0 for k in ("source_table", "source_row"))
                or any(not isinstance(value[k], str) or not value[k] or len(value[k]) > 200
                       for k in ("site", "item", "asset", "year", "effective", "reviewed_period"))
                or value["source_id"] != value["source_sha"]
                or not _YEAR.fullmatch(value["year"]) or not isinstance(value["target"], dict)
                or not isinstance(value["note"], str) or not value["note"] or len(value["note"]) > 800
                or any(ord(char) < 32 for char in value["note"])
                or not isinstance(value["resolution"], str)
                or value["resolution"] and not _HASH.fullmatch(value["resolution"])
                or not isinstance(value["resolution_sources"], list) or len(value["resolution_sources"]) > 20
                or any(not isinstance(item, str) or not _HASH.fullmatch(item) for item in value["resolution_sources"])
                or bool(value["resolution"]) != bool(value["resolution_sources"])
                or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", value["reviewed_period"])):
            raise ValueError
        day = date.fromisoformat(value["effective"])
        if day.isoformat() != value["effective"]:
            raise ValueError
        target = value["target"]
        if (set(target) != {"block", "table", "row", "year_column", "table_ref", "columns_digest", "old_value", "row_digest"}
                or target["block"] not in _SCHEDULE_BLOCKS
                or type(target["table"]) is not int or target["table"] < -1
                or any(type(target[k]) is not int or target[k] < 0 for k in ("row", "year_column"))
                or any(not isinstance(target[k], str) for k in ("table_ref", "columns_digest", "old_value", "row_digest"))
                or len(target["table_ref"]) > 500 or len(target["old_value"]) > 40
                or (_identity(_without_review_label(target["old_value"])) not in _UNKNOWN
                    and not _YEAR.fullmatch(_without_review_label(target["old_value"])))
                or not _HASH.fullmatch(target["columns_digest"]) or not _HASH.fullmatch(target["row_digest"])):
            raise ValueError
        return value
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as exc:
        raise ValueError("The saved replacement review is invalid.") from exc


def _target_key(target):
    return (target["block"], target["table"], target["row"], target["year_column"], target["table_ref"])


def _record_key(record):
    target = record["target"]
    table = ("ref", target["table_ref"]) if target["table_ref"] else ("index", target["table"])
    return (target["block"], table, record["site"], _identity(record["item"]), _identity(record["asset"]))


def _active_records(draft):
    active = _active(draft)
    for block in draft.blocks:
        if block.key not in active or block.source == "Omit":
            continue
        latest = {}
        for ref in block.references:
            if ref.startswith(PREFIX):
                record = _decode(ref)
                latest[_record_key(record)] = record
        yield block, tuple(latest.values())


def bound_appendix_evidence(block):
    """Bound appendix tables/notes on a host block, latest receipt only.

    Returns ``(table_indices, latest_notes, all_notes)``: tables and notes
    the active (latest-per-identity, as in ``_active_records``) receipts
    bind, plus every historical note so superseded provenance is never
    treated as ordinary host-section prose. Recognizable asset-schedule
    appendix tables are included even before their first receipt, so
    host-section normalization cannot destroy a reconciliation target.
    Raises ``ValueError`` on a corrupt receipt, leaving it for the
    binding check to report.
    """
    records = [_decode(ref) for ref in block.references
               if isinstance(ref, str) and ref.startswith(PREFIX)]
    latest = {}
    for record in records:
        latest[_record_key(record)] = record

    def appendix_target(record):
        target = record["target"]
        return target if target["block"] == block.key and target["table"] >= 0 else None

    all_notes = tuple(dict.fromkeys(record["note"] for record in records
                                    if appendix_target(record) is not None))
    bound_tables, bound_notes = set(), []
    for record in latest.values():
        target = appendix_target(record)
        if target is None:
            continue
        # A referenced table is identified by its reference wherever it
        # now sits, as in check_binding; the recorded index is only the
        # identity of a target that carries no reference.
        if target["table_ref"]:
            indices = [index for index, table in enumerate(block.extra_tables)
                       if table.reference == target["table_ref"]]
        elif target["table"] < len(block.extra_tables):
            indices = [target["table"]]
        else:
            indices = []
        if indices:
            bound_tables.update(indices)
            if record["note"] not in bound_notes:
                bound_notes.append(record["note"])
    # A recognizable asset-schedule appendix is a reconciliation target
    # before its first replacement receipt too: opening the host section
    # first must not convert its rows into host-section prose/cards and
    # strand the old replacement years where Capital review cannot
    # reconcile them. Eligibility matches _targets (asset + end-of-life
    # columns, continuation headers inherited).
    if block.key in _APPENDIX_BLOCKS:
        for index, (table, columns) in enumerate(
                zip(block.extra_tables, _effective_columns(block))):
            if table.rows and _columns(columns, ("asset", "year")):
                bound_tables.add(index)
    return bound_tables, tuple(bound_notes), all_notes


def carried_appendix_receipts(block, table_slots):
    """Receipts and backing source IDs to carry into the next month.

    Rollover may drop host-section tables (the Training event table),
    shifting a preserved appendix to a lower index. A receipt whose
    target carries no table reference is identified by that index
    (``_record_key``/``check_binding``), so remap it through
    ``table_slots`` (prior index -> rolled index) or the carried
    binding strands. The receipt's source and conflict-resolution
    sources must travel with it, as in ``apply``: host rollover drops
    the block's other references, and without them source retention
    removes the evidence the receipt validates against.
    """
    receipts, source_ids = [], []
    for ref in block.references:
        if not isinstance(ref, str) or not ref.startswith(PREFIX):
            continue
        record = _decode(ref)
        ref = _remapped_receipt(block, ref, record, table_slots)
        receipts.append(ref)
        source_ids.extend((record["source_id"], *record["resolution_sources"]))
    return tuple(receipts), tuple(dict.fromkeys(source_ids))


def _remapped_receipt(block, ref, record, table_slots):
    target = record["target"]
    if (target["block"] == block.key and target["table"] >= 0
            and not target["table_ref"]
            and table_slots.get(target["table"], target["table"]) != target["table"]):
        return _encode({**record,
                        "target": {**target, "table": table_slots[target["table"]]}})
    return ref


def remap_appendix_receipts(block, table_slots):
    """Block references with receipt identities following moved tables.

    Host-section normalization (the Training editor moving its matrix /
    session table after the remaining tables) shifts an unreferenced
    appendix's index; its receipt is identified by that index, so remap
    it through ``table_slots`` (prior index -> new index) or the
    binding strands and file generation blocks. Other references and
    referenced-table receipts pass through unchanged.
    """
    references = []
    for ref in block.references:
        if isinstance(ref, str) and ref.startswith(PREFIX):
            try:
                ref = _remapped_receipt(block, ref, _decode(ref), table_slots)
            except ValueError:
                pass  # Leave a corrupt receipt for check_binding to surface.
        references.append(ref)
    return tuple(references)


def materialize_bound_columns(block, bound_tables):
    """Bound tables by index, inherited continuation headers made explicit.

    A bound headerless fragment only has a recognizable asset/year schema
    through the headed table (and any populated fragments) before it.
    Callers that clear those unbound neighbours while preserving the
    bound fragment must materialize its inherited columns first, or the
    empty placeholders reset the inheritance and the binding check
    rejects the preserved rows. The materialized columns are exactly
    the inherited ones the receipt's columns digest was taken over.
    """
    return {index: replace(table, columns=columns) if columns != table.columns else table
            for index, (table, columns) in enumerate(zip(block.extra_tables, _effective_columns(block)))
            if index in bound_tables}


def has_bound_replacement(draft):
    """Whether a visible report section depends on a replacement receipt."""
    if not isinstance(draft, ReportDraft):
        return False
    active = _active(draft)
    return any(block.key in active and block.source != "Omit"
               and any(isinstance(ref, str) and ref.startswith(PREFIX) for ref in block.references)
               for block in draft.blocks)


def apply(draft, candidate, *, confirmed, conflict_confirmed=False):
    """Apply one reviewed proposal atomically to all exact matching report rows."""
    if confirmed is not True or not isinstance(candidate, Candidate) or candidate.draft_fingerprint != draft.fingerprint:
        raise ValueError("Review the current report and replacement evidence before applying it.")
    if candidate.alternatives and conflict_confirmed is not True:
        raise ValueError("Compare and explicitly resolve the conflicting replacement evidence first.")
    proposals, _ = propose(draft, include_conflicts=True, include_resolved=True)
    if candidate not in proposals:
        raise ValueError("The replacement evidence or matching rows changed. Review them again.")
    blocks = {block.key: block for block in draft.blocks}
    if len(blocks) != len(draft.blocks):
        raise ValueError("The capital section contains duplicate blocks. Review them before applying a replacement.")
    previous_records = {block.key: records for block, records in _active_records(draft)}
    site_title = next(site.title for site in draft.profile.facilities if site.key == candidate.site)
    # The note is client-readable; the full source hash, exact row and prior
    # value stay in the report's internal audit record, not in the document.
    clean = lambda value: " ".join(str(value).split())
    note = (f"Source for {clean(site_title)}, {clean(candidate.asset)} (item {clean(candidate.item)}): "
            f"reviewed replacement record effective {candidate.effective}; "
            f"expected end of useful life {candidate.year}.")
    if any(ord(char) < 32 for char in note) or len(note) > 800:
        raise ValueError("The replacement record's identity is too long or contains unsupported characters.")
    for target in candidate.targets:
        block = blocks[target.block]
        if target.table < 0:
            rows = list(block.rows)
        else:
            rows = list(block.extra_tables[target.table].rows)
        original = rows[target.row]
        if _digest(original) != target.row_digest:
            raise ValueError("A matching capital row changed. Review the evidence again.")
        updated = list(original)
        updated[target.year_column] = candidate.year
        rows[target.row] = tuple(updated)
        record = {"version": 1, "scope": _scope(draft), "source_id": candidate.source_id,
                  "source_sha": candidate.source_sha, "source_fingerprint": candidate.source_fingerprint,
                  "source_table": candidate.source_table, "source_row": candidate.source_row,
                  "source_row_digest": candidate.source_row_digest, "site": candidate.site,
                  "item": candidate.item, "asset": candidate.asset, "year": candidate.year,
                  "effective": candidate.effective, "reviewed_period": draft.period.key,
                  "note": note,
                  "resolution": _resolution(candidate.alternatives),
                  "resolution_sources": sorted({entry.source_id for entry in candidate.alternatives}),
                  "target": {**asdict(target), "row_digest": _digest(rows[target.row])}}
        if target.table < 0:
            edited = replace(block, rows=tuple(rows))
        else:
            tables = list(block.extra_tables)
            tables[target.table] = replace(tables[target.table], rows=tuple(rows))
            edited = replace(block, extra_tables=tuple(tables))
        old_notes = {old["note"] for old in previous_records.get(target.block, ())
                     if _record_key(old) == _record_key(record)}
        paragraphs = [line for line in edited.text.split("\n\n") if line not in old_notes]
        if note not in paragraphs:
            paragraphs.append(note)
        required_sources = {candidate.source_id, *(entry.source_id for entry in candidate.alternatives)}
        references = (*edited.references, *sorted(required_sources - set(edited.references)))
        edited = replace(edited, text="\n\n".join(part for part in paragraphs if part),
                         references=(*references, _encode(record)),
                         reviewed_fingerprint="", client_reviewed_fingerprint="")
        blocks[target.block] = preserve_asset_reviews(block, edited)
    return replace(draft, blocks=tuple(blocks[block.key] for block in draft.blocks))


def check_binding(draft):
    """Check report-local review bindings without reading or rewriting files."""
    sources = {source.id: source for source in draft.sources}
    matches_by_asset = {}
    try:
        for block, records in _active_records(draft):
            for record in records:
                target = record["target"]
                source = sources.get(record["source_id"])
                if (target["block"] != block.key or record["scope"] != _scope(draft) or source is None
                        or source.sha256 != record["source_sha"] or source.fingerprint != record["source_fingerprint"]
                        or any(source_id not in sources for source_id in record["resolution_sources"])
                        or record["site"] not in {site.key for site in draft.profile.facilities}
                        or record["effective"] > draft.period.end.isoformat()
                        or record["reviewed_period"] > draft.period.key):
                    raise ValueError
                if record["note"] not in block.text.split("\n\n"):
                    raise ValueError
                identity = (record["site"], _identity(record["item"]), _identity(record["asset"]))
                if identity not in matches_by_asset:
                    matches_by_asset[identity] = _targets(draft, record["site"], record["item"], record["asset"])
                matching = matches_by_asset[identity]
                matching = [item for item in matching if item.block == block.key
                            and item.table_ref == target["table_ref"]
                            and (bool(item.table_ref) or item.table == target["table"])
                            and item.year_column == target["year_column"]
                            and item.columns_digest == target["columns_digest"]
                            and item.row_digest == target["row_digest"] and item.old_value == record["year"]]
                if len(matching) != 1:
                    raise ValueError
    except (ValueError, TypeError, IndexError, StopIteration, KeyError):
        return "A reviewed replacement year or its source changed. Review that asset again before creating files."
    return ""


def mark_carried(block, source_period, target_period, *, sections=()):
    """Identify prior schedule content without claiming it has been verified.

    A left-out block is marked too: its rows are kept, and "Include in this
    report" makes it current-looking, so the marker must already be there for
    re-included previous-month timings to keep their needs-review label.
    """
    if (block.key not in _SCHEDULE_BLOCKS or source_period is None
            or source_period.start >= target_period.start
            or not (block.rows or any(table.rows for table in block.extra_tables))):
        return block
    if block.key != "end_of_life":
        specs = [spec for section in sections for spec in section.blocks if spec.key == block.key]
        primary_columns = tuple(c.title for c in specs[0].columns) if len(specs) == 1 else ()
        if not ((block.key in _CAPITAL_BLOCKS and block.rows
                 and _columns(primary_columns, ("asset", "year")))
                or any(table.rows and _columns(table.columns, ("asset", "year"))
                       for table in block.extra_tables)):
            # Ordinary Priority Zero recommendations and Training/performance
            # content have no timing column; keep their rollover unchanged.
            return block
    if any(ref.startswith(CARRIED) for ref in block.references):
        return block
    return replace(block, references=(*block.references, CARRIED + source_period.key))


def carried_unverified(draft):
    """Whether an active carried schedule contains a nonempty unverified timing."""
    try:
        reviewed = {(_record_key(record)[0], _record_key(record)[1], record["site"],
                     record["target"]["row_digest"])
                    for _, records in _active_records(draft) for record in records
                    if record["reviewed_period"] == draft.period.key}
        for block in draft.blocks:
            if (block.key not in _SCHEDULE_BLOCKS or block.key not in _active(draft) or block.source == "Omit"
                    or not (block.source == "Last month" or any(
                        ref.startswith((CARRIED, "docx:")) for ref in block.references))):
                continue
            for table_index, reference, columns, rows in _tables(draft, block):
                if block.key in _APPENDIX_BLOCKS and table_index < 0:
                    continue
                roles = _columns(columns, ("asset", "year"))
                if roles is None:
                    # A populated schedule with an unknown schema is not proven.
                    if block.key == "end_of_life":
                        return True
                    continue
                for _, row, site, is_band in _site_rows(draft, columns, rows):
                    if is_band or len(row) != len(columns) or not str(row[roles["asset"]] or "").strip():
                        continue
                    table_key = ("ref", reference) if reference else ("index", table_index)
                    if (block.key, table_key, site, _digest(row)) not in reviewed:
                        return True
    except (ValueError, TypeError, IndexError, KeyError):
        return True
    return False


def label_carried_timings_for_output(draft):
    """Add visible review status to carried values in a disposable render view.

    The saved draft, source rows and audit receipts retain their exact values.
    Verification is performed against those originals before this view is used.
    A current-period reviewed row keeps its original numeric value and the
    independently recorded source note. A previous label is never duplicated.
    """
    reviewed = {(_record_key(record)[0], _record_key(record)[1], record["site"],
                 record["target"]["row_digest"])
                for _, records in _active_records(draft) for record in records
                if record["reviewed_period"] == draft.period.key}
    active = _active(draft)
    blocks = []
    for block in draft.blocks:
        if (block.key not in _SCHEDULE_BLOCKS or block.key not in active
                or block.source == "Omit" or not (block.source == "Last month" or any(
                    ref.startswith((CARRIED, "docx:")) for ref in block.references))):
            blocks.append(block)
            continue
        primary, tables, needs_note = block.rows, list(block.extra_tables), False
        for table_index, reference, columns, rows in _tables(draft, block):
            if block.key in _APPENDIX_BLOCKS and table_index < 0:
                continue
            roles = _columns(columns, ("asset", "year"))
            if roles is None:
                if block.key == "end_of_life" and any(
                        str(cell or "").strip() for row in rows for cell in row):
                    needs_note = True
                continue
            table_key = ("ref", reference) if reference else ("index", table_index)
            displayed = []
            for _, row, site, is_band in _site_rows(draft, columns, rows):
                value = str(row[roles["year"]] or "").strip() if len(row) == len(columns) else ""
                if (not is_band and value and _identity(_without_review_label(value)) not in _UNKNOWN
                        and str(row[roles["asset"]] or "").strip()
                        and (block.key, table_key, site, _digest(row)) not in reviewed
                        and not value.casefold().endswith(REVIEW_LABEL.casefold())):
                    cells = list(row)
                    cells[roles["year"]] = value + REVIEW_LABEL
                    row = tuple(cells)
                displayed.append(row)
            if table_index < 0:
                primary = tuple(displayed)
            else:
                table = tables[table_index]
                fields = {"rows": tuple(displayed)}
                if hasattr(table, "bold_rows"):
                    # A display-only suffix does not revoke emphasis that was
                    # verified against the original, unchanged row.
                    fields["bold_rows"] = tuple((index, tuple(displayed[index]))
                        for index, expected in table.bold_rows
                        if 0 <= index < len(rows) and tuple(rows[index]) == tuple(expected))
                tables[table_index] = replace(table, **fields)
        paragraphs = block.text.split("\n\n") if block.text else []
        if needs_note and REVIEW_NOTE not in paragraphs:
            paragraphs.append(REVIEW_NOTE)
        blocks.append(replace(block, rows=primary, extra_tables=tuple(tables),
                              text="\n\n".join(paragraphs)))
    return replace(draft, blocks=tuple(blocks))


def verify_originals(draft):
    """Verify source bytes at output boundaries; no report or source writes."""
    if not has_bound_replacement(draft):
        return
    problem = check_binding(draft)
    if problem:
        raise ValueError(problem)
    sources = {source.id: source for source in draft.sources}
    parsed = {}
    records = tuple(record for _, group in _active_records(draft) for record in group)
    for record in records:
        source = sources[record["source_id"]]
        if source.id not in parsed:
            parsed[source.id] = _source_rows(draft, source)
        if not any(row[0] == record["source_table"] and row[1] == record["source_row"]
                   and row[2] == record["source_row_digest"] and row[4] == record["site"]
                   and row[5] == record["item"] and row[6] == record["asset"]
                   and row[7] == record["year"] and row[8] == record["effective"]
                   for row in parsed[source.id]):
            raise ValueError("A reviewed replacement source changed. Review that asset again before creating files.")
    # A later source must not quietly contradict an earlier reviewed year.
    # Unrelated unreadable sources retain their ordinary source-review gate.
    if records:
        required = {source_id for record in records for source_id in record["resolution_sources"]}
        for source in draft.sources:
            if source.id not in parsed:
                try:
                    parsed[source.id] = _source_rows(draft, source)
                except (OSError, ValueError):
                    if source.id in required:
                        raise ValueError("A source used to resolve a replacement conflict changed. Review it again.")
                    continue
        groups = {}
        for source_id, rows in parsed.items():
            for row in rows:
                identity = (row[4], _identity(row[5]), _identity(row[6]))
                groups.setdefault(identity, []).append((sources[source_id], row))
        for record in records:
            identity = (record["site"], _identity(record["item"]), _identity(record["asset"]))
            group = groups.get(identity, ())
            years = {row[7] for _, row in group}
            conflicted = "" in years or len(years) > 1
            current = _resolution(_alternatives(group)) if conflicted or record["resolution"] else ""
            if (conflicted and not record["resolution"] or current != record["resolution"]
                    or record["resolution"] and sorted({source.id for source, _ in group}) != record["resolution_sources"]):
                raise ValueError("Conflicting replacement evidence needs review before creating files.")
