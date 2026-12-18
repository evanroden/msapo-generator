"""Report-owned decisions for inspection candidates; never approves on read."""
from dataclasses import asdict, replace
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import re

from app.monthly_report_inspection_measurements import prepare
from app.monthly_report_work_order_review_flow import scope

_HASH = re.compile(r"[0-9a-f]{64}\Z")
_FIELDS = ("equipment", "date", "reading", "unit", "note")
COLUMNS = ("Facility", "Equipment", "Date", "Reading", "Unit", "Note")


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
                "schema", "kind", "scope", "source_id", "source_fingerprint", "sources", "decisions"}
                or type(value["schema"]) is not int or value["schema"] != 1
                or value["kind"] != "inspection" or value["source_id"] != "inspection-review"
                or not isinstance(value["scope"], str) or not _HASH.fullmatch(value["scope"])
                or not isinstance(value["source_fingerprint"], str) or not _HASH.fullmatch(value["source_fingerprint"])
                or not isinstance(value["sources"], list) or len(value["sources"]) > 100
                or not isinstance(value["decisions"], list) or len(value["decisions"]) > 5000):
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
        return value
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError(message) from exc


def group_key(group):
    return _hash(asdict(group))


def unresolved_key(row):
    return _hash(("unresolved", asdict(row)))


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
            "sources": sources, "decisions": []}


def validate(draft, contents, value):
    decoded(_encoded(value))
    proposal, sources = _current(draft, contents)
    if (value["scope"] != scope(draft) or value["sources"] != sources
            or value["source_fingerprint"] != proposal.fingerprint):
        raise ValueError("The report or inspection sources changed. The saved review remains unchanged; review current evidence.")
    groups = {group_key(group): group for group in proposal.groups}
    unresolved = {unresolved_key(row): row for row in proposal.needs_review}
    for item in value["decisions"]:
        group = groups.get(item["group"])
        candidates = [row for option in group.options for row in option] if group else []
        if item["group"] in unresolved:
            candidates = [unresolved[item["group"]]]
            if item["included"]:
                raise ValueError("This inspection row needs its separate scope or financial review before inclusion.")
        selected = next((row for row in candidates if row.key == item["choice"]), None)
        if selected is None:
            raise ValueError("An inspection decision no longer names the same original row.")
        if item["included"]:
            _valid_values(draft, item["values"])
    return proposal


def _valid_values(draft, values):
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
    unresolved = next((row for row in proposal.needs_review if unresolved_key(row) == group), None)
    if unresolved is not None:
        if included:
            raise ValueError("This inspection row needs its separate scope or financial review before inclusion.")
        candidates = [unresolved]
    if not any(row.key == choice for row in candidates):
        raise ValueError("Choose a current inspection source row; no decision was saved.")
    if not isinstance(values, dict) or set(values) != set(_FIELDS) or any(
            not isinstance(values[field], str) or len(values[field]) > 500 for field in _FIELDS):
        raise ValueError("The inspection values could not be saved safely.")
    if included:
        _valid_values(draft, values)
    else:
        # An intentional omission needs only its original-row identity; do not
        # copy irrelevant or financial cells into the saved decision.
        values = {field: "" for field in _FIELDS}
    result = json.loads(_encoded(value))
    result["decisions"] = [item for item in result["decisions"] if item["group"] != group]
    result["decisions"].append({"group": group, "choice": choice, "included": included, "values": values})
    validate(draft, contents, result)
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
    encoded = _encoded(value)
    if matches:
        records[matches[0]] = encoded
    else:
        records.append(encoded)
    if len(records) > 100 or sum(map(len, records)) > 16_000_000:
        raise ValueError("This report's saved review budget is full; existing reviews are unchanged.")
    return replace(draft, source_row_reviews=tuple(records))


def project(draft, contents, value):
    """Build source-linked tables only after every candidate has a decision.

    This is a read-only projection. The caller must separately validate and
    publish it into the current report; merely reviewing a row changes no
    output or contract-wide defaults.
    """
    contents = tuple(contents)
    proposal = validate(draft, contents, value)
    decisions = {item["group"]: item for item in value["decisions"]}
    if any(unresolved_key(row) not in decisions for row in proposal.needs_review):
        raise ValueError("Some inspection rows need site, date, unit or financial review before these sources can be included.")
    if any(group_key(group) not in decisions for group in proposal.groups):
        raise ValueError("Decide each inspection group before preparing its report tables.")
    from app.monthly_report_model import ReportTable
    from app.monthly_report_sources import source_reference
    sources = {source.id: source for source in draft.sources}
    facilities = {facility.key: facility.title for facility in draft.profile.facilities}
    tables = {}
    for group in proposal.groups:
        decision = decisions[group_key(group)]
        if not decision["included"]:
            continue
        row = next(row for option in group.options for row in option if row.key == decision["choice"])
        if row.site not in facilities or row.source_id not in sources:
            raise ValueError("An inspection row no longer belongs to this report.")
        reference = source_reference(sources[row.source_id], row.page)
        values = decision["values"]
        tables.setdefault(reference, []).append((facilities[row.site], *(values[field] for field in _FIELDS)))
    return tuple(ReportTable(COLUMNS, tuple(rows), reference) for reference, rows in tables.items())


def revision(value):
    return _hash(value)
