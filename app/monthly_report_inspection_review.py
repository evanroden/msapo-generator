"""Report-owned decisions for inspection candidates; never approves on read."""
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re

from app.monthly_report_inspection_measurements import prepare, review_identity
from app.monthly_report_work_order_review_flow import scope

_HASH = re.compile(r"[0-9a-f]{64}\Z")
_FIELDS = ("equipment", "date", "reading", "unit", "note")
COLUMNS = ("Facility", "Equipment", "Date", "Reading", "Unit", "Note")
NAMED_COLUMNS = ("Facility", "Equipment", "Date", "Measurement", "Reading", "Unit", "Note")
_PUBLICATION_LINK = "inspection-review:v1:"
# Sections a reviewer can choose for included readings. Activity stays the
# default; the choice is recorded in each table's own receipt, so reviews
# saved before it existed keep their meaning.
DESTINATIONS = {"activity_summary": "Activity", "equipment_issues": "Equipment Performance Issues"}


def open_sections(draft):
    """The destinations this report prints, in the order they are offered."""
    from app.monthly_report_model import used_block_keys
    printed = used_block_keys(draft) - {block.key for block in draft.blocks if block.source == "Omit"}
    return tuple(name for name in DESTINATIONS if name in printed)


def _encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _hash(value):
    return sha256(_encoded(value).encode()).hexdigest()


def decoded(text):
    """Validate storage structure without treating it as a current approval."""
    message = "The saved inspection review is damaged. Its original sources remain unchanged."
    if not isinstance(text, str) or len(text) > 4_000_000:
        raise ValueError(message)
    try:
        value = json.loads(text)
        if (not isinstance(value, dict) or set(value) != {
                "schema", "kind", "scope", "source_id", "source_fingerprint", "sources", "decisions", "published", "published_decisions"}
                or type(value["schema"]) is not int or value["schema"] != 1
                or value["kind"] != "inspection" or value["source_id"] != "inspection-review"
                or not isinstance(value["scope"], str) or not _HASH.fullmatch(value["scope"])
                or not isinstance(value["source_fingerprint"], str) or not _HASH.fullmatch(value["source_fingerprint"])
                or not isinstance(value["sources"], list) or len(value["sources"]) > 100
                # A separated conflict has one marker in addition to its rows;
                # the encoded receipt and original-row limits remain bounded.
                or not isinstance(value["decisions"], list) or len(value["decisions"]) > 10000
                or not isinstance(value["published"], list) or len(value["published"]) > 100
                or not isinstance(value["published_decisions"], str)
                or (value["published_decisions"] and not _HASH.fullmatch(value["published_decisions"]))
                or bool(value["published"]) != bool(value["published_decisions"])):
            raise ValueError(message)
        for source in value["sources"]:
            if (not isinstance(source, list) or len(source) != 3
                    or any(not isinstance(item, str) or not _HASH.fullmatch(item) for item in source)):
                raise ValueError(message)
        if len({source[0] for source in value["sources"]}) != len(value["sources"]):
            raise ValueError(message)
        seen = set()
        for item in value["decisions"]:
            if (not isinstance(item, dict) or set(item) != {"group", "choice", "included", "values"}
                    or not isinstance(item["group"], str) or not _HASH.fullmatch(item["group"])
                    or not isinstance(item["choice"], str) or not _HASH.fullmatch(item["choice"])
                    or type(item["included"]) is not bool or item["group"] in seen
                    or not isinstance(item["values"], dict) or set(item["values"]) != set(_FIELDS)
                    or any(not isinstance(item["values"][field], str) or len(item["values"][field]) > 500
                           for field in _FIELDS)):
                raise ValueError(message)
            seen.add(item["group"])
        for item in value["published"]:
            if (not isinstance(item, dict) or set(item) != {"reference", "columns", "rows", "receipt"}
                    or not isinstance(item["reference"], str) or len(item["reference"]) > 300
                    or item["columns"] not in (list(COLUMNS), list(NAMED_COLUMNS)) or not isinstance(item["rows"], list)
                    or len(item["rows"]) > 5000 or not isinstance(item["receipt"], str)
                    or len(item["receipt"]) > 4_000_000
                    or any(not isinstance(row, list) or len(row) != len(item["columns"])
                           or any(not isinstance(cell, str) or len(cell) > 500 for cell in row)
                           for row in item["rows"])):
                raise ValueError(message)
        return value
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError(message) from exc


def published_destination(value):
    """Block holding this review's included tables, or "" when there are none."""
    from app.monthly_report_source_scope import USE_PREFIX, _decode

    keys = [_decode(item["receipt"][len(USE_PREFIX):]).get("key") if item["receipt"].startswith(USE_PREFIX) else None
            for item in value["published"]]
    if not keys:
        return ""
    if keys.count(keys[0]) != len(keys) or keys[0] not in tuple(DESTINATIONS):
        raise ValueError("The included inspection tables no longer name one report section. Existing content is unchanged.")
    return keys[0]


def _references_after_removal(block, positions):
    """This block's references once only the tables at these positions remain.

    A reviewed Capital appendix beside the readings may be known only by its
    position, so its receipt has to follow the table to its new one.
    """
    from app.monthly_report_capital_replacement import remap_appendix_receipts
    return remap_appendix_receipts(block, {old: new for new, old in enumerate(positions)})


def without_inspection_tables(block):
    """This block for another month: a dated reading is never standing content."""
    from app.monthly_report_source_scope import USE_PREFIX, _decode, is_inspection_table

    positions = [index for index, table in enumerate(block.extra_tables) if not is_inspection_table(block, table)]
    kept = tuple(block.extra_tables[index] for index in positions)
    references = tuple(ref for ref in _references_after_removal(block, positions)
                       if not ref.startswith(_PUBLICATION_LINK)
                       and not (ref.startswith(USE_PREFIX)
                                and _decode(ref[len(USE_PREFIX):]).get("purpose") == "inspection-measurements-v1"))
    if kept == block.extra_tables and references == block.references:
        return block
    from app.monthly_report_asset_review import preserve_asset_reviews
    return preserve_asset_reviews(block, replace(block, extra_tables=kept, references=references))


def group_key(group):
    return _hash(review_identity(group))


def unresolved_key(row):
    return _hash(("unresolved", review_identity(row)))


def split_marker(group):
    return _hash(("separate-inspection-observations-v1", group_key(group)))


def split_row_key(group, row):
    return split_row_key_for(group_key(group), row)


def split_row_key_for(identity, row):
    return _hash(("separate-inspection-row-v1", identity, row.key))


def separated_groups(proposal, value):
    """Return only explicitly separated conflict groups from this exact proposal."""
    decisions = {item["group"]: item for item in value["decisions"]}
    result = {}
    for group in proposal.groups:
        identity = group_key(group)
        marker = decisions.get(identity)
        if marker is None or marker["choice"] != split_marker(group):
            continue
        rows = tuple(row for option in group.options for row in option)
        if (not group.conflict or len(rows) < 2 or len({row.key for row in rows}) != len(rows)
                or marker["included"] or any(marker["values"].values())):
            raise ValueError("The inspection separation no longer matches its original rows.")
        result[identity] = (group, rows)
    return result


def correctable(row):
    """Allow explicit field correction, never a site, period or payment waiver."""
    allowed = {"Equipment identity is missing.", "Unit is missing.",
               "Reading is missing or not an unambiguous number."}
    return bool(row.site and row.date and row.issues and set(row.issues) <= allowed)


def _current(draft, contents):
    contents = tuple(contents)
    proposal = prepare(draft, contents)
    sources = sorted([[item.source.id, item.source.sha256, item.source.fingerprint] for item in contents])
    return proposal, sources


def begin(draft, contents):
    """Prepare candidates for explicit review without accepting any row."""
    proposal, sources = _current(draft, contents)
    return {"schema": 1, "kind": "inspection", "scope": scope(draft),
            "source_id": "inspection-review", "source_fingerprint": proposal.fingerprint,
            "sources": sources, "decisions": [], "published": [], "published_decisions": ""}


def saved(draft):
    from app.monthly_report_row_review_receipts import decoded as decode_receipt
    values = []
    for raw in draft.source_row_reviews:
        if not isinstance(raw, str) or '"inspection"' not in raw:
            continue
        try:
            candidate = json.loads(raw)
        except ValueError:
            continue
        if isinstance(candidate, dict) and candidate.get("kind") == "inspection":
            values.append(decode_receipt(raw))
    if len(values) > 1:
        raise ValueError("Multiple inspection reviews need reconciliation; none were changed.")
    return values[0] if values else None


def validate(draft, contents, value):
    decoded(_encoded(value))
    proposal, sources = _current(draft, contents)
    if (value["scope"] != scope(draft) or value["sources"] != sources
            or value["source_fingerprint"] != proposal.fingerprint):
        raise ValueError("The report or inspection sources changed. The saved review remains unchanged; review current evidence.")
    groups = {group_key(group): group for group in proposal.groups}
    unresolved = {unresolved_key(row): row for row in proposal.needs_review}
    separated = separated_groups(proposal, value)
    separate_rows = {split_row_key_for(identity, row): row
                     for identity, (_, rows) in separated.items() for row in rows}
    for item in value["decisions"]:
        if item["group"] in separated:
            continue  # The separation marker itself was validated above.
        group = groups.get(item["group"])
        candidates = [row for option in group.options for row in option] if group else []
        if item["group"] in separate_rows:
            candidates = [separate_rows[item["group"]]]
        if item["group"] in unresolved:
            candidates = [unresolved[item["group"]]]
            if item["included"] and not correctable(unresolved[item["group"]]):
                raise ValueError("This inspection row needs its separate scope or financial review before inclusion.")
        selected = next((row for row in candidates if row.key == item["choice"]), None)
        if selected is None:
            raise ValueError("An inspection decision no longer names the same original row.")
        if item["included"]:
            _valid_values(draft, item["values"])
            if item["values"]["date"] != selected.date:
                raise ValueError("The inspection date differs from its original source. Review the source date separately.")
    return proposal


def _valid_values(draft, values):
    from app.monthly_report_text_cleanup import clean_characters
    if any(clean_characters(value) != value for value in values.values()):
        raise ValueError("Remove unsupported control characters from the inspection values before including them.")
    if not values["equipment"].strip() or not values["unit"].strip():
        raise ValueError("An inspection needs equipment, a reading and its unit.")
    try:
        from datetime import date
        parsed = date.fromisoformat(values["date"])
        number = Decimal(values["reading"])
        if (parsed.isoformat() != values["date"] or not draft.period.start <= parsed <= draft.period.end
                or not number.is_finite()):
            raise ValueError
    except (ValueError, InvalidOperation):
        raise ValueError("Use an unambiguous in-month date and numeric reading.") from None
    from app.monthly_report_content_policy import contains_price, source_has_payment_instructions
    if any(contains_price(value) or source_has_payment_instructions(value) for value in values.values()):
        raise ValueError("Financial content needs its separate review before inclusion.")


def decide(draft, contents, value, *, group, choice, included, values, confirmed):
    """Record one exact row choice; equivalent originals remain in the proposal."""
    contents = tuple(contents)
    proposal = validate(draft, contents, value)
    if confirmed is not True or type(included) is not bool:
        raise ValueError("Confirm the inspection row decision before saving it.")
    selected_group = next((item for item in proposal.groups if group_key(item) == group), None)
    candidates = [row for option in selected_group.options for row in option] if selected_group else []
    separated = separated_groups(proposal, value)
    for identity, (_, rows) in separated.items():
        candidates.extend(row for row in rows if split_row_key_for(identity, row) == group)
    if group in separated:
        raise ValueError("Choose one of the separately reviewed readings.")
    unresolved = next((row for row in proposal.needs_review if unresolved_key(row) == group), None)
    if unresolved is not None:
        if included and not correctable(unresolved):
            raise ValueError("This inspection row needs its separate scope or financial review before inclusion.")
        candidates = [unresolved]
    if not any(row.key == choice for row in candidates):
        raise ValueError("Choose a current inspection source row; no decision was saved.")
    if not isinstance(values, dict) or set(values) != set(_FIELDS) or any(
            not isinstance(values[field], str) or len(values[field]) > 500 for field in _FIELDS):
        raise ValueError("The inspection values could not be saved safely.")
    if included:
        _valid_values(draft, values)
        selected = next(row for row in candidates if row.key == choice)
        if values["date"] != selected.date:
            raise ValueError("The inspection date differs from its original source. Review the source date separately.")
    else:
        # An intentional omission needs only its original-row identity; do not
        # copy irrelevant or financial cells into the saved decision.
        values = {field: "" for field in _FIELDS}
    result = json.loads(_encoded(value))
    result["decisions"] = [item for item in result["decisions"] if item["group"] != group]
    result["decisions"].append({"group": group, "choice": choice, "included": included, "values": values})
    decoded(_encoded(result))
    return result


def separate(draft, contents, value, *, group, confirmed):
    """Explicitly review physical rows separately; never assume they differ."""
    proposal = validate(draft, tuple(contents), value)
    selected = next((item for item in proposal.groups if group_key(item) == group), None)
    if confirmed is not True or selected is None or not selected.conflict:
        raise ValueError("Confirm a current conflicting group before separating its readings.")
    if group in separated_groups(proposal, value):
        raise ValueError("These readings are already being reviewed separately.")
    rows = tuple(row for option in selected.options for row in option)
    if len(rows) < 2 or len({row.key for row in rows}) != len(rows):
        raise ValueError("The original readings are not distinct enough to separate safely.")
    result = json.loads(_encoded(value))
    prior = next((item for item in result["decisions"] if item["group"] == group), None)
    result["decisions"] = [item for item in result["decisions"] if item["group"] != group]
    result["decisions"].append({"group": group, "choice": split_marker(selected),
                                "included": False, "values": {field: "" for field in _FIELDS}})
    if prior and prior["included"]:
        selected_row = next(row for row in rows if row.key == prior["choice"])
        result["decisions"].append({**prior, "group": split_row_key(selected, selected_row)})
    decoded(_encoded(result))
    return result


def combine(draft, contents, value, *, group, confirmed):
    """Return to one conflict without silently discarding accepted readings."""
    proposal = validate(draft, tuple(contents), value)
    separated = separated_groups(proposal, value)
    if confirmed is not True or group not in separated:
        raise ValueError("Confirm a currently separated inspection group.")
    _, rows = separated[group]
    keys = {split_row_key_for(group, row) for row in rows}
    included = [item for item in value["decisions"] if item["group"] in keys and item["included"]]
    if len(included) > 1:
        raise ValueError("Leave out all but one reading before reviewing these as one conflict.")
    result = json.loads(_encoded(value))
    result["decisions"] = [item for item in result["decisions"]
                           if item["group"] != group and item["group"] not in keys]
    if included:
        result["decisions"].append({**included[0], "group": group})
    decoded(_encoded(result))
    return result


def accept_matching(draft, contents, value, *, groups, confirmed):
    """Explicitly accept a bounded, displayed set of unambiguous original rows."""
    proposal = validate(draft, tuple(contents), value)
    if (confirmed is not True or not isinstance(groups, (tuple, list)) or not 1 <= len(groups) <= 50
            or any(not isinstance(group, str) or not _HASH.fullmatch(group) for group in groups)
            or len(set(groups)) != len(groups)):
        raise ValueError("Confirm the displayed inspection readings before accepting them.")
    available = {group_key(group): group for group in proposal.groups}
    existing = {item["group"] for item in value["decisions"]}
    result = json.loads(_encoded(value))
    for identity in groups:
        group = available.get(identity)
        if group is None or group.conflict or identity in existing:
            raise ValueError("The displayed readings changed or need individual review. Nothing was accepted.")
        row = group.options[0][0]
        values = {field: getattr(row, field) for field in _FIELDS}
        _valid_values(draft, values)
        result["decisions"].append({"group": identity, "choice": row.key,
                                    "included": True, "values": values})
    decoded(_encoded(result))
    return result


def save(draft, contents, value, *, expected_revision=""):
    """Save only this report's exact review, refusing a concurrent replacement."""
    contents = tuple(contents)
    validate(draft, contents, value)
    from app.monthly_report_row_review_receipts import decoded as decode_receipt
    records = list(draft.source_row_reviews)
    matches = [index for index, text in enumerate(records)
               if decode_receipt(text).get("kind") == "inspection"]
    if len(matches) > 1:
        raise ValueError("Multiple inspection reviews need reconciliation; none were changed.")
    existing = records[matches[0]] if matches else ""
    if (_hash(json.loads(existing)) if existing else "") != expected_revision:
        raise ValueError("The inspection review changed. Reopen it before saving this decision.")
    prior = json.loads(existing) if existing else {"published": [], "published_decisions": ""}
    if (value["published"] != prior["published"]
            or value["published_decisions"] != prior["published_decisions"]):
        raise ValueError("Published inspection tables can change only through the report inclusion action.")
    encoded = _encoded(value)
    if matches:
        records[matches[0]] = encoded
    else:
        records.append(encoded)
    if len(records) > 100 or sum(map(len, records)) > 16_000_000:
        raise ValueError("This report's saved review budget is full; existing reviews are unchanged.")
    return replace(draft, source_row_reviews=tuple(records))


def _projection_rows(draft, contents, value):
    """Return source-bound selections in the same order as published rows."""
    contents = tuple(contents)
    proposal = validate(draft, contents, value)
    decisions = {item["group"]: item for item in value["decisions"]}
    if any(unresolved_key(row) not in decisions for row in proposal.needs_review):
        raise ValueError("Some inspection rows need site, date, unit or financial review before these sources can be included.")
    separated = separated_groups(proposal, value)
    for group in proposal.groups:
        identity = group_key(group)
        if identity not in decisions:
            raise ValueError("Decide each inspection group before preparing its report tables.")
        if identity in separated and any(split_row_key_for(identity, row) not in decisions
                                         for row in separated[identity][1]):
            raise ValueError("Decide each separate inspection reading before preparing its report tables.")
    from app.monthly_report_sources import source_reference
    sources = {source.id: source for source in draft.sources}
    facilities = {facility.key: facility.title for facility in draft.profile.facilities}
    tables = {}
    selections = []
    for group in proposal.groups:
        identity = group_key(group)
        if identity in separated:
            selections.extend((decisions[split_row_key_for(identity, row)], (row,))
                              for row in separated[identity][1])
        else:
            selections.append((decisions[identity], tuple(row for option in group.options for row in option)))
    selections.extend((decisions[unresolved_key(row)], (row,)) for row in proposal.needs_review)
    for decision, candidates in selections:
        if not decision["included"]:
            continue
        row = next(row for row in candidates if row.key == decision["choice"])
        if row.site not in facilities or row.source_id not in sources:
            raise ValueError("An inspection row no longer belongs to this report.")
        reference = source_reference(sources[row.source_id], row.page)
        tables.setdefault(reference, []).append((facilities[row.site], row.parameter, decision))
    return tables


def _tables_from_projection(tables):
    from app.monthly_report_model import ReportTable
    result = []
    for reference, rows in tables.items():
        named = any(parameter for _, parameter, _ in rows)
        columns = NAMED_COLUMNS if named else COLUMNS
        values = tuple((facility, decision["values"]["equipment"], decision["values"]["date"],
                        *((parameter,) if named else ()),
                        decision["values"]["reading"], decision["values"]["unit"], decision["values"]["note"])
                       for facility, parameter, decision in rows)
        result.append(ReportTable(columns, values, reference))
    return tuple(result)


def project(draft, contents, value):
    """Build source-linked tables only after every candidate has a decision.

    This is a read-only projection. The caller must separately validate and
    publish it into the current report; merely reviewing a row changes no
    output or contract-wide defaults.
    """
    return _tables_from_projection(_projection_rows(draft, contents, value))


def _remove_owned_tables(block, value):
    """Remove only the exact tables this receipt previously included.

    Their original source may have changed or been removed since inclusion.
    That cannot authorize new output, but it should not trap old output in the
    report. Verify the stored table and ownership marker without rebinding it
    to the new source; any intervening table edit stops the operation.
    """
    from app.monthly_report_model import ReportTable
    from app.monthly_report_source_scope import USE_PREFIX, _decode, _source_id, _table_digest

    retained, references = list(block.extra_tables), list(block.references)
    positions = list(range(len(retained)))
    links = _publication_links(block)
    previous_link = _PUBLICATION_LINK + value["published_decisions"] if value["published"] else ""
    if links != ([previous_link] if previous_link else []):
        raise ValueError("The included inspection review link changed. Existing content is unchanged.")
    if previous_link:
        references.remove(previous_link)
    for previous in value["published"]:
        old = ReportTable(tuple(previous["columns"]), tuple(tuple(row) for row in previous["rows"]), previous["reference"])
        receipt = previous["receipt"]
        record = _decode(receipt[len(USE_PREFIX):]) if receipt.startswith(USE_PREFIX) else {}
        if (record.get("version") != 1 or record.get("purpose") != "inspection-measurements-v1"
                or record.get("kind") != "rows" or record.get("key") != block.key
                or record.get("reference") != old.reference or not _source_id(old.reference)
                or record.get("columns") != list(old.columns)
                or record.get("row_values") != [list(row) for row in old.rows]
                or record.get("table") != _table_digest(old.columns, old.rows)
                or retained.count(old) != 1 or references.count(receipt) != 1):
            raise ValueError("An included inspection table was edited or removed. Keep those edits and review the table before replacing it.")
        place = retained.index(old)
        del retained[place], positions[place]
        references.remove(receipt)
    return retained, list(_references_after_removal(replace(block, references=tuple(references)), positions))


def _current_publication(draft, value, expected_revision, expected_block, confirmed, destination):
    from app.monthly_report_model import ResolvedBlock
    from app.monthly_report_row_review_receipts import decoded as decode_receipt

    current = next((block for block in draft.blocks if block.key == destination),
                   ResolvedBlock(destination, "This month"))
    if confirmed is not True or current.fingerprint != expected_block:
        raise ValueError(f"The {DESTINATIONS[destination]} section changed. Its existing content is unchanged; review it again.")
    records = list(draft.source_row_reviews)
    matches = [index for index, text in enumerate(records) if decode_receipt(text).get("kind") == "inspection"]
    if (len(matches) != 1 or _hash(json.loads(records[matches[0]])) != expected_revision
            or json.loads(records[matches[0]]) != value):
        raise ValueError("The saved inspection review changed. Reopen it before changing tables.")
    return current, records, matches[0]


def remove_published(draft, value, *, expected_revision, expected_block, confirmed):
    """Explicitly remove unchanged previously included tables, even if a source was removed."""
    destination = published_destination(value)
    if not destination:
        raise ValueError("There are no included inspection tables to remove.")
    current, records, index = _current_publication(
        draft, value, expected_revision, expected_block, confirmed, destination)
    retained, references = _remove_owned_tables(current, value)
    changed = replace(current, extra_tables=tuple(retained), references=tuple(references),
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    from app.monthly_report_asset_review import preserve_asset_reviews
    changed = preserve_asset_reviews(current, changed)
    next_value = json.loads(_encoded(value))
    next_value["published"], next_value["published_decisions"] = [], ""
    records[index] = _encoded(next_value)
    return replace(draft, blocks=tuple(changed if block.key == current.key else block for block in draft.blocks),
                   source_row_reviews=tuple(records))


def publish(draft, contents, value, *, expected_revision, expected_block, confirmed, destination=""):
    """Atomically add reviewed rows to this report, retaining existing edits.

    Tables already included stay in their section. Moving them is two explicit
    steps, remove then add, so no section changes without its own review.
    """
    from app.monthly_report_model import used_block_keys
    from app.monthly_report_source_scope import _source_id, inspection_table_receipt

    contents = tuple(contents)
    included_in = published_destination(value)
    destination = destination or included_in or "activity_summary"
    if destination not in DESTINATIONS:
        raise ValueError("Choose a report section that can hold inspection readings.")
    if included_in and destination != included_in:
        raise ValueError("Remove the included inspection tables before choosing another section.")
    name = DESTINATIONS[destination]
    if confirmed is not True or destination not in used_block_keys(draft):
        raise ValueError(f"Include the {name} section and confirm the inspection tables first.")
    current, records, index = _current_publication(
        draft, value, expected_revision, expected_block, confirmed, destination)
    if current.source == "Omit":
        raise ValueError(f"The {name} section changed or is omitted. Its existing content is unchanged; review it again.")
    tables = project(draft, contents, value)
    retained, references = _remove_owned_tables(current, value)
    source_by_id = {source.id: source for source in draft.sources}
    published = []
    for table in tables:
        owner = source_by_id.get(_source_id(table.reference))
        if owner is None or table in retained:
            raise ValueError("An inspection table has ambiguous source or existing ownership. Nothing was changed.")
        receipt = inspection_table_receipt(table.reference, draft.profile, draft.period, current.key,
                                           columns=table.columns, rows=table.rows, source=owner)
        if not receipt or receipt in references:
            raise ValueError("The inspection source could not be bound uniquely. Nothing was changed.")
        retained.append(table)
        references.append(receipt)
        published.append({"reference": table.reference, "columns": list(table.columns),
                          "rows": [list(row) for row in table.rows], "receipt": receipt})
    if published:
        references.append(_PUBLICATION_LINK + _hash(value["decisions"]))
    changed = replace(current, source="This month", extra_tables=tuple(retained),
                      references=tuple(references), reviewed_fingerprint="", client_reviewed_fingerprint="")
    from app.monthly_report_asset_review import preserve_asset_reviews
    changed = preserve_asset_reviews(current, changed)
    next_value = json.loads(_encoded(value))
    next_value["published"] = published
    next_value["published_decisions"] = _hash(value["decisions"]) if published else ""
    decoded(_encoded(next_value))
    records[index] = _encoded(next_value)
    if sum(map(len, records)) > 16_000_000:
        raise ValueError("This report's saved review budget is full; existing content is unchanged.")
    blocks = tuple(changed if block.key == current.key else block for block in draft.blocks)
    if not any(block.key == current.key for block in draft.blocks):
        blocks += (changed,)
    return replace(draft, blocks=blocks, source_row_reviews=tuple(records))


def _edited_table_plan(draft, contents, value, *, expected_revision, expected_block):
    """Propose only unambiguous edits to already-reviewed, source-bound rows."""
    from app.monthly_report_model import ReportTable

    contents = tuple(contents)
    destination = published_destination(value) or "activity_summary"
    current, _, _ = _current_publication(draft, value, expected_revision, expected_block, True, destination)
    if (current.source == "Omit" or not value["published"]
            or value["published_decisions"] != _hash(value["decisions"])):
        raise ValueError(f"Include {DESTINATIONS[destination]} and finish the current inspection review before reconciling table edits.")
    rows_by_source = _projection_rows(draft, contents, value)
    projected = _tables_from_projection(rows_by_source)
    by_reference = {table.reference: table for table in projected}
    if len(by_reference) != len(projected) or len(projected) != len(value["published"]):
        raise ValueError("Inspection sources are ambiguous. Existing table edits remain unchanged.")
    replacements, updates, changes = {}, {}, []
    for saved in value["published"]:
        old = ReportTable(tuple(saved["columns"]), tuple(tuple(row) for row in saved["rows"]), saved["reference"])
        matching = [table for table in current.extra_tables if table.reference == old.reference]
        if (by_reference.get(old.reference) != old or len(matching) != 1
                or matching[0].columns != old.columns or len(matching[0].rows) != len(old.rows)):
            raise ValueError("The edited inspection table's source, columns or row count changed. Existing edits remain unchanged.")
        edited = matching[0]
        rows = rows_by_source[old.reference]
        identity_length = 4 if old.columns == NAMED_COLUMNS else 3
        old_keys = [row[:identity_length] for row in old.rows]
        new_keys = [row[:identity_length] for row in edited.rows]
        if len(set(old_keys)) != len(old_keys) or old_keys != new_keys:
            raise ValueError("Site, equipment, date, measurement, row order or row identity changed. Review these edits separately; nothing was replaced.")
        if any(len(row) != len(old.columns) or any(not isinstance(cell, str) or len(cell) > 500 for cell in row)
               for row in edited.rows):
            raise ValueError("The edited inspection values are invalid. Existing edits remain unchanged.")
        for before, after, (_, _, decision) in zip(old.rows, edited.rows, rows):
            if before == after:
                continue
            fields = dict(decision["values"])
            fields.update(reading=after[-3], unit=after[-2], note=after[-1])
            _valid_values(draft, fields)
            if decision["group"] in updates:
                raise ValueError("The edited inspection rows are ambiguous. Existing edits remain unchanged.")
            updates[decision["group"]] = fields
            changes.append({"Site": before[0], "Equipment": before[1], "Date": before[2],
                "Measurement": before[3] if identity_length == 4 else "",
                "Before reading": before[-3], "After reading": after[-3],
                "Before unit": before[-2], "After unit": after[-2],
                "Before note": before[-1], "After note": after[-1]})
        replacements[old.reference] = old
    if not changes:
        raise ValueError("No supported inspection table edits were found to review.")
    original = replace(current, extra_tables=tuple(replacements.get(t.reference, t) for t in current.extra_tables))
    original_draft = replace(draft, blocks=tuple(original if b.key == current.key else b for b in draft.blocks))
    # Verify the untouched published receipts and current source/site scope
    # before offering any changed values for explicit review.
    _remove_owned_tables(original, value)
    if check_binding(original_draft):
        raise ValueError("The original inspection review or source changed. Existing edits remain unchanged.")
    return current, original_draft, updates, changes


def edited_table_changes(draft, contents, value, *, expected_revision, expected_block):
    """Display candidate corrections without accepting or changing anything."""
    return _edited_table_plan(draft, contents, value, expected_revision=expected_revision,
                              expected_block=expected_block)[3]


def accept_edited_tables(draft, contents, value, *, expected_revision, expected_block, confirmed):
    """Explicitly rebind supported manual edits to their original reviewed rows."""
    from collections import Counter

    if confirmed is not True:
        raise ValueError("Confirm the displayed inspection changes before including them.")
    contents = tuple(contents)
    current, original_draft, updates, _ = _edited_table_plan(
        draft, contents, value, expected_revision=expected_revision, expected_block=expected_block)
    changed_value = json.loads(_encoded(value))
    for decision in changed_value["decisions"]:
        if decision["group"] in updates:
            decision["values"] = updates[decision["group"]]
    staged = save(original_draft, contents, changed_value, expected_revision=expected_revision)
    original_block = next(b for b in staged.blocks if b.key == current.key)
    result = publish(staged, contents, changed_value, expected_revision=revision(changed_value),
                     expected_block=original_block.fingerprint, confirmed=True)
    published_block = next(b for b in result.blocks if b.key == current.key)
    if Counter(published_block.extra_tables) != Counter(current.extra_tables):
        raise ValueError("The reviewed tables do not match the edits. Nothing was replaced.")
    # Publish appends owned tables; retain the exact pre-action table order.
    reordered = replace(published_block, extra_tables=current.extra_tables)
    result = replace(result, blocks=tuple(reordered if b.key == current.key else b for b in result.blocks))
    if check_binding(result):
        raise ValueError("The reviewed inspection source changed. Nothing was replaced.")
    return result


_CHANGED = "Inspection decisions or source tables changed. Reopen the inspection review before creating the report."


def check_binding(draft):
    """Keep changed decisions or table edits from silently exporting old rows."""
    problem = binding_problem(draft)
    return problem[0] if problem else None


def binding_problem(draft):
    """The notice and printed section whose included readings need review, or None."""
    from app.monthly_report_model import used_block_keys
    from app.monthly_report_row_review_receipts import decoded as decode_receipt

    used = used_block_keys(draft)
    printed = {block.key: block for block in reversed(draft.blocks)
               if block.key in DESTINATIONS and block.key in used and block.source != "Omit"}
    linked = [key for key in DESTINATIONS if key in printed and _publication_links(printed[key])]
    if not printed:
        return None
    default = linked[0] if linked else next(key for key in DESTINATIONS if key in printed)
    try:
        reviews = []
        for raw in draft.source_row_reviews:
            if not isinstance(raw, str) or '"inspection"' not in raw:
                continue
            try:
                candidate = json.loads(raw)
            except (TypeError, ValueError):
                continue  # Other malformed receipt families keep their own gates.
            if isinstance(candidate, dict) and candidate.get("kind") == "inspection":
                reviews.append(decode_receipt(raw))
        if len(reviews) > 1 or (linked and len(reviews) != 1):
            return _CHANGED, default
        if not reviews:
            return None
        value = reviews[0]
        included_in = published_destination(value)
        for key in linked:
            if key != included_in:
                return _CHANGED, key
        # Tables included in a section this report leaves out are not printed.
        if included_in in printed and not _published_tables_current(draft, value, printed[included_in]):
            return _CHANGED, included_in
        return None
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return _CHANGED, default


def _publication_links(block):
    return [reference for reference in block.references if reference.startswith(_PUBLICATION_LINK)]


def _published_tables_current(draft, value, block):
    """Whether every included table still matches its decisions, source and site."""
    from app.monthly_report_model import ReportTable
    from app.monthly_report_inspection_measurements import _site, _site_scope_issues
    from app.monthly_report_page_reference import page_identity
    from app.monthly_report_source_scope import _source_id, inspection_table_receipt

    if _publication_links(block) != [_PUBLICATION_LINK + value["published_decisions"]]:
        return False
    sources = {source.id: source for source in draft.sources}
    if (len(sources) != len(draft.sources) or value["scope"] != scope(draft)
            or value["published_decisions"] != _hash(value["decisions"])
            or any(identity not in sources or sources[identity].sha256 != digest
                   or sources[identity].fingerprint != fingerprint
                   for identity, digest, fingerprint in value["sources"])):
        return False
    site_checks = {}
    for previous in value["published"]:
        table = ReportTable(tuple(previous["columns"]), tuple(tuple(row) for row in previous["rows"]), previous["reference"])
        owner = sources.get(_source_id(table.reference))
        identity = page_identity(table.reference)
        if not owner or not identity or identity[0] != owner.id:
            return False
        expected = inspection_table_receipt(table.reference, draft.profile, draft.period, block.key,
                                            columns=table.columns, rows=table.rows, source=owner)
        if (not expected or previous["receipt"] != expected or block.extra_tables.count(table) != 1
                or block.references.count(previous["receipt"]) != 1):
            return False
        # Existing published decisions can predate current site checks.
        # Recheck their exact output site against the still-bound source
        # and page; a saved review must not bypass a newer scope hold.
        for row in table.rows:
            site = _site(draft.profile, row[0])
            place = (owner.id, identity[1], site)
            if place not in site_checks:
                site_checks[place] = not site or bool(_site_scope_issues(
                    draft.profile, owner, identity[1], site))
            if site_checks[place]:
                return False
    return True


def workbook_row_decisions(draft, source, content):
    """(section, {(table, row): included}) for the XLSX rows a published review decided.

    The coverage view already has the bounded source extraction. Match its
    physical coordinates and original cells to the accepted decision and the
    exact published output row; never re-read the workbook or infer a match
    merely from a similar value. Old caches without coordinates stay pending.

    Tables are published only after every row they were read from is decided. A
    row whose reading is not included was therefore left out, or it is the same
    or another reading of an inspection for which the person chose a different row.
    """
    from collections import Counter
    from app import monthly_report_sources as sources
    from app.monthly_report_content_policy import table_has_payment_instructions
    from app.monthly_report_inspection_measurements import (
        MAX_CELLS, MAX_ROWS, MAX_TABLES, _INSPECTION_LABEL, _OTHER_FAMILY,
        _columns, _row, _text, original_row_key,
    )
    from app.monthly_report_page_reference import page_identity
    from app.monthly_report_model import used_block_keys

    nothing = "", {}
    if source.suffix != ".xlsx" or len(content.tables) > MAX_TABLES:
        return nothing
    current = [item for item in draft.sources if item.id == source.id]
    if len(current) != 1 or current[0] != source:
        return nothing
    try:
        value = saved(draft)
        if not value or not value["published"]:
            return nothing
        destination = published_destination(value)
        block = next((item for item in draft.blocks if item.key == destination), None)
        active_sections = (section for section in draft.sections
                           if section.included and section.key not in draft.omitted_sections
                           and section.key not in draft.profile.excluded_sections)
        if (destination not in used_block_keys(draft) or block is None or block.source == "Omit"
                or not any(any(spec.key == destination for spec in section.blocks)
                           for section in active_sections)):
            return nothing
        owned = [item for item in value["published"]
                 if (identity := page_identity(item["reference"])) and identity[0] == source.id]
        if source.id not in {reviewed for reviewed, _, _ in value["sources"]} or check_binding(draft):
            return nothing
        choices = {}
        duplicate_choices = set()
        for decision in value["decisions"]:
            if not decision["included"]:
                continue
            choice = decision["choice"]
            if choice in choices:
                duplicate_choices.add(choice)
            choices[choice] = decision
        available = Counter((item["reference"], tuple(item["columns"]), tuple(row))
                            for item in owned for row in item["rows"])
        facilities = {facility.key: facility.title for facility in draft.profile.facilities}
        decided, scanned = {}, 0
        source_fingerprint = source.fingerprint
        for number, table in enumerate(content.tables, 1):
            reference = sources.source_reference(source, number)
            mapping = _columns(table.columns)
            locations = sources.worksheet_row_locations(table)
            if (not _INSPECTION_LABEL.search(table.name) or _OTHER_FAMILY.search(table.name)
                    or mapping is None or table.hidden or table.missing_formula_cache_count
                    or len(locations) != len(table.rows) or len(table.rows) > MAX_ROWS
                    or sum(len(row) for row in table.rows) > MAX_CELLS
                    or table_has_payment_instructions(table.columns, table.rows)):
                continue
            scanned += len(table.rows)
            if scanned > MAX_ROWS:
                return nothing
            scope_cache = {}
            for index, cells in enumerate(table.rows):
                normalized = tuple(_text(cell) for cell in cells)
                key = original_row_key(source.sha256, number, locations[index], normalized)
                decision = choices.get(key)
                if not decision and any(normalized):
                    decided[number, index + 1] = False
                if not decision or key in duplicate_choices:
                    continue
                candidate = _row(draft.profile, draft.period, source, number, locations[index],
                                 table.columns, mapping, normalized,
                                 source_fingerprint=source_fingerprint, scope_cache=scope_cache)
                if candidate.issues and not correctable(candidate):
                    continue
                values = decision["values"]
                _valid_values(draft, values)
                if values["date"] != candidate.date or candidate.site not in facilities:
                    continue
                base = (facilities[candidate.site], values["equipment"], values["date"])
                tail = (values["reading"], values["unit"], values["note"])
                for columns in (COLUMNS, NAMED_COLUMNS):
                    output = (*base, *((candidate.parameter,) if columns == NAMED_COLUMNS else ()), *tail)
                    claim = (reference, columns, output)
                    if available[claim] > 0:
                        available[claim] -= 1
                        decided[number, index + 1] = True
                        break
        return destination, decided
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # Coverage must never manufacture a success from a damaged receipt.
        return nothing


def verify_output_sources(draft):
    """Check original bytes only for a published, included inspection review.

    This runs at output boundaries, not on ordinary editor reruns. Bounded
    streaming avoids copying whole workbooks and prevents a stale table from
    being exported after its original was damaged or removed behind the draft.
    """
    if problem := check_binding(draft):
        raise ValueError(problem)
    from app.monthly_report_model import used_block_keys
    printed = DESTINATIONS.keys() & used_block_keys(draft)
    if not any(block.key in printed and block.source != "Omit" and _publication_links(block)
               for block in draft.blocks):
        return  # No printed section holds an included reading.
    value = saved(draft)
    if not value or not value["published"]:
        return
    sources = {source.id: source for source in draft.sources}
    from app.monthly_report_sources import _stream_verified_original
    try:
        for identity, _, _ in value["sources"]:
            _stream_verified_original(draft.profile, sources[identity])
    except (KeyError, OSError, ValueError) as exc:
        raise ValueError("An inspection original changed or is unavailable. Restore the source or remove its included table before creating files.") from exc


def revision(value):
    return _hash(value)
