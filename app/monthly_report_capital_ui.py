"""Explicit contract-approved Capital Renewal controls beside Section 9's native editor."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import re

import streamlit as st

from app.monthly_report_asset_review import preserve_asset_reviews
from app.monthly_report_capital_master import (
    DETAIL_COLUMNS as DETAILS, ROW_ID, CapitalItem, approved_row,
    capital_report_block, load_capital_master, save_capital_master, select_capital,
)
from app.monthly_report_content_policy import price_column, table_has_pricing
from app.monthly_report_model import (
    CAPITAL_DATE_TITLES, CAPITAL_KINDS, CAPITAL_SOURCE_TITLES, ColumnSpec,
    capital_places, capital_titles, heading_name)
from app.monthly_report_ui_text import literal


KNOWN = {"Capital ID", "Asset", "Recorded status", "Status recorded month", "Target date"}


def _site(profile, name):
    label = " ".join(str(name).casefold().split())
    found = [site for site in profile.facilities
             if label in {" ".join(s.casefold().split())
                          for s in (site.key, site.title, *site.aliases)}]
    if len(found) != 1:
        raise ValueError("Each approved capital row must identify exactly one selected facility.")
    return found[0]


def _row_id(kind: str, value: str) -> str:
    """A new capital row ID that the client price check can never read as money.

    A bare hex ending such as "...5cad" or "...7aed" reads as an amount in
    Canadian dollars or dirhams, and the report then refuses its capital
    details (about one ID in 3,000). A final non-hex letter means no currency
    code and no number can close the ID. Saved IDs keep their value.
    """
    return f"{kind}-{sha256(value.encode()).hexdigest()[:24]}x"


def _new_key(site, row, position):
    return _row_id("report", repr((site, row, position)))



# Only named native columns are eligible for contract approval. A DOCX import
# keeps its original headings/rows in the report; this adapter does not rewrite
# that source or infer current status from a historical cell.
_NATIVE_ROLES = {
    "facility": {"facility", "facilityname", "site", "sitename"},
    "priority": {"priority", "prioritylevel", "rank"},
    "recommendation": {"recommendation", "recommendedaction", "capitalrecommendation"},
    "asset": {"asset", "assetid", "equipmentid"},
}


_ASSET_TITLES = dict(CAPITAL_KINDS)["asset"]
_KNOWN_TITLES = {heading_name(name): name for name in KNOWN}


def _further_kind(title):
    """What a column beyond facility/priority/recommendation holds.

    A date or source column may use a supported alias (Inspection date,
    Source note) and a table may show several of one kind, each under its
    own heading. Asset and the other named facts have one column each;
    anything else (Condition, Remarks) is a further fact of that name.
    """
    heading = heading_name(title)
    if heading in CAPITAL_DATE_TITLES:
        return "date"
    if heading in CAPITAL_SOURCE_TITLES:
        return "source"
    if heading in _ASSET_TITLES:
        return "asset"
    return _KNOWN_TITLES.get(heading, "extra")


def _design_problem(titles):
    """Why a design's further columns cannot be approved as they stand."""
    names = [heading_name(title) for title in titles]
    if len(set(names)) != len(names):
        return ("Two capital columns share one heading; rename one before "
                "approval so no fact is discarded.")
    kinds = [_further_kind(title) for title in titles]
    if any(kinds.count(kind) > 1 for kind in set(kinds)
           if kind not in ("date", "source", "extra")):
        return ("One capital fact is shown in two columns; review it in one "
                "column before approval.")
    return ""


def _design_order(titles):
    """Where the facility, priority and recommendation stand in a design,
    and its further columns; nothing when the first three cannot be told.

    The main columns are found exactly where the approved list puts them
    (capital_places), so a design may name or order them in its own way
    and show further columns such as Asset beside them (#270).
    """
    if not titles or _design_problem(titles):
        return []
    places = capital_places(titles)
    if not all(kind in places for kind in ("facility", "priority", "recommendation")):
        return []
    main = [places[kind] for kind in ("facility", "priority", "recommendation")]
    if len(set(main)) != 3:
        return []
    further = [(place, title) for place, title in enumerate(titles)
               if place not in main]
    return main, further


def _design_row(order, row):
    """Facility, priority, recommendation, then each further cell the row has.

    A row without a cell for a further column yet does not claim one: a
    legacy three-wide row stays three wide under a wider design.
    """
    places, further = order
    main = tuple(row[place] if place < len(row) else "" for place in places)
    return main + tuple(row[place] for place, _title in further if place < len(row))


def _reviewed_fields(old, shown, details):
    """An item's other facts after review. The table's cells speak for the dates
    and sources they show, under the same names the approved list showed them:
    a plain Date or Source column shows the item's first fact of that kind, a
    longer heading only the fact of that same name, or one plainly called
    Date or Source. Each fact is spoken for by one column only. A further
    column of a design (Condition, Remarks) speaks for the fact of its own
    name; clearing its cell clears that fact.
    """
    earlier = dict(old.extra_fields) if old else {}
    kept = earlier if details is None else {
        name: value for name, value in details.items() if name not in KNOWN}
    cells, spoken = {}, set()
    for title, cell in shown:
        heading = heading_name(title)
        if heading not in (*CAPITAL_DATE_TITLES, *CAPITAL_SOURCE_TITLES):
            name = next((known for known in (*earlier, *kept)
                         if heading_name(known) == heading),
                        " ".join(title.split()))
            # A fact still listed below the table was never moved into it,
            # nor cleared, exactly as for a date or source below.
            value = cell.strip() or next(
                (known for field, known in (details or {}).items()
                 if heading_name(field) == heading), "")
            if value:
                cells[name] = value
            kept = {other: known for other, known in kept.items()
                    if heading_name(other) != heading}
            continue
        words = CAPITAL_DATE_TITLES if heading in CAPITAL_DATE_TITLES else CAPITAL_SOURCE_TITLES
        named = [name for name in earlier
                 if name not in spoken and heading_name(name) in words]
        # The fact this column showed, exactly as it was put there.
        name = next((name for name in named
                     if heading_name(name) == heading or heading == words[0]),
                    next((name for name in named if heading_name(name) == words[0]), None))
        if name is None and any(heading_name(other) == heading for other in spoken):
            # This fact already stands in an earlier column of the table, so
            # this column was left blank for it; a different value here would
            # say two things about the one fact.
            if cell.strip() and cell.strip() != cells.get(
                    next(other for other in spoken if heading_name(other) == heading), ""):
                raise ValueError(
                    "One capital date or source is shown with two values; "
                    "review it in one column before approval.")
            continue
        spoken.add(name if name is not None else " ".join(title.split()))
        name = name if name is not None else " ".join(title.split())
        # A date still listed below the table was never moved into it, nor cleared.
        value = cell.strip() or (details or {}).get(name, "")
        # A cleared cell stays blank ahead of another date or source of the same
        # item, shown in its own column or listed below, so that other fact is
        # never shown in its place. A column the item had no fact for adds
        # nothing while it stays blank.
        if value or (name in earlier and any(
                other != name and heading_name(other) in words
                for other in (*earlier, *kept))):
            cells[name] = value
        kept = {other: known for other, known in kept.items() if other != name}
    kept = {**{name: value for name, value in earlier.items() if not value and name not in kept}, **kept, **cells}
    return tuple((name, kept[name]) for name in dict.fromkeys((*earlier, *kept)) if name in kept)


def _native_capital_items(draft, block, master, *, confirm_priority_changes=False):
    """Copy reviewed DOCX table occurrences to contract defaults, without editing the table.

    Existing site-scoped approvals absent from this import are retained. A
    native imported row has its own stable source occurrence identity: priority
    and time-varying status are deliberately not part of that identity.
    """
    specs = [part for section in draft.sections for part in section.blocks
             if part.key == "capital_renewal"]
    if len(specs) != 1:
        raise ValueError("The imported capital column schema cannot be verified.")
    headings = tuple(column.title for column in specs[0].columns)
    if not any(ref.startswith("docx:") for ref in block.references):
        names = [heading_name(title) for title in headings]
        standard = (sorted(name for name in names
                           if name in ("facility", "priority", "recommendation"))
                    == ["facility", "priority", "recommendation"]
                    and all(name in ("facility", "priority", "recommendation",
                                     *CAPITAL_DATE_TITLES, *CAPITAL_SOURCE_TITLES)
                            for name in names)
                    and len(set(names)) == len(names))
        if standard:
            return None  # Existing manual and approved-table paths remain unchanged.
        if _design_order(headings):
            # A design with further columns (Asset, Condition) re-approves
            # the approved list it was taken from. Without that reference
            # these rows are an unverified source table, however readable
            # their headings are, and stay fail-closed.
            if any(ref.startswith("capital-master:") for ref in block.references):
                return None
            raise ValueError(
                "A capital table with further columns needs its approved-list "
                "or verified DOCX source identity before approval.")
        if problem := _design_problem(headings):
            raise ValueError(problem)
    if (len(block.references) != 1 or
            not re.fullmatch(r"docx:[0-9a-f]{64}:[a-zA-Z0-9][\w.:-]{0,159}",
                             block.references[0])):
        raise ValueError("Imported capital rows need one verified DOCX source identity.")
    if block.extra_tables:
        raise ValueError("Review other capital source tables separately; nothing was discarded.")
    # Every capital table has a Date and a Source column. A row whose file had
    # neither holds no cells there until someone fills them in.
    rows = tuple((*row, *("" for _ in headings[len(row):]))
                 if set(headings[len(row):]) <= {"Date", "Source"} else row for row in block.rows)
    if not headings or any(len(row) != len(headings) for row in rows):
        raise ValueError("Imported capital rows do not match their original column schema.")

    def position(role, *, required=True):
        matched = [i for i, heading in enumerate(headings)
                   if re.sub(r"[^a-z0-9]", "",
                             re.sub(r"\s+\(\d+\)$", "", heading).casefold())
                   in _NATIVE_ROLES[role]]
        if len(matched) > 1 or required and not matched:
            raise ValueError("Imported capital column mapping is missing or ambiguous: " + role)
        return matched[0] if matched else None

    facility = position("facility")
    priority = position("priority")
    recommendation = position("recommendation")
    asset = position("asset", required=False)
    if any(price_column(heading) for heading in headings) or table_has_pricing(headings, rows):
        raise ValueError("Financial source columns cannot be approved; review them in the native report.")
    # Do not accidentally release contact metadata in public technical reports.
    if any(re.search(r"\b(?:contact|phone|email|address)\b", heading.casefold())
           for heading in headings):
        raise ValueError("Private contact source columns cannot enter approved capital defaults.")

    source_items = [item for item in master.items if item.source_reference]
    by_source = {item.source_reference: item for item in source_items}
    if len(by_source) != len(source_items):
        raise ValueError("Duplicate approved capital source identities require explicit review.")
    selected = {site.key for site in draft.profile.facilities}
    proposed = {}
    occurrences = {}
    for row in rows:
        site = _site(draft.profile, row[facility])
        level, action = row[priority].strip(), row[recommendation].strip()
        if not level or not action:
            raise ValueError("Every imported capital row needs an explicit priority and recommendation.")
        equipment = row[asset].strip() if asset is not None else ""
        extra = tuple((("Source status (historical, not current completion)"
                        if title.strip().casefold() == "status" else title), value)
                      for i, (title, value) in enumerate(zip(headings, row))
                      if i not in (facility, priority, recommendation, asset)
                      and not (title in ("Date", "Source") and not value.strip()))
        # A duplicate recommendation on a different asset is a separate item.
        # Exact duplicates remain separate numbered source occurrences.
        signature = (site.key, action.casefold(), equipment.casefold())
        occurrence = occurrences.get(signature, 0) + 1
        occurrences[signature] = occurrence
        source = (block.references[0] + ":r-" +
                  sha256(repr(signature).encode()).hexdigest()[:20] +
                  f"-{occurrence:03d}")
        old = by_source.get(source)
        if old is None:
            # A later month's DOCX has a new file SHA. Reuse a unique reviewed
            # site/item identity rather than appending an identical row; the
            # original approved source pointer remains intact.
            matching = [item for item in master.items
                        if item.site_keys == (site.key,) and not item.override_of
                        and item.recommendation.casefold() == action.casefold()
                        and item.asset.casefold() == equipment.casefold()]
            if len(matching) > 1:
                raise ValueError("Duplicate reviewed capital recommendations need exact row identity.")
            old = matching[0] if matching else None
        if old is not None and set(old.site_keys) != {site.key}:
            raise ValueError("Imported capital identity conflicts with approved facility scope.")
        # A native source is not permission to duplicate or replace a global
        # recommendation. The existing approved-list action supports explicit
        # site exceptions while preserving its contract-wide parent.
        if old is None and any(
                not parent.site_keys and not parent.override_of and (
                    parent.recommendation.casefold() == action.casefold() or
                    bool(equipment) and parent.asset.casefold() == equipment.casefold())
                for parent in master.items):
            raise ValueError("A matching contract-wide capital item is approved. "
                             "Use the approved list to review a site exception.")
        # A newly imported historical table can update source wording, but it
        # is never evidence that an already reviewed completion state, its
        # recorded month, or a target date was removed.  Retain those fields
        # (and any approved override metadata) when the unique site/item
        # identity reconciles to a prior master row.
        item = (replace(
            old,
            priority=level,
            recommendation=action,
            asset=equipment,
            site_keys=(site.key,),
            extra_fields=extra,
            source_reference=old.source_reference or source,
        ) if old is not None else CapitalItem(
            key=_row_id("import", source),
            priority=level,
            recommendation=action,
            asset=equipment,
            site_keys=(site.key,),
            extra_fields=extra,
            source_reference=source,
        ))
        if old is not None and old.priority != level and not confirm_priority_changes:
            raise ValueError("Approved capital priority changes need separate explicit confirmation.")
        if item.key in proposed:
            raise ValueError("Repeated imported capital row identities need review.")
        proposed[item.key] = item

    # An import might be only one page of a larger reviewed capital list.
    # Never retire approved rows that were not present in this source.
    retained = {item.key: item for item in master.items}
    for key, item in proposed.items():
        if key in retained and (not retained[key].site_keys
                                or not set(retained[key].site_keys) <= selected):
            raise ValueError("Imported capital cannot replace an unselected site's approved row.")
        retained[key] = item
    return tuple(retained.values()), ()



def reviewed_capital_items(draft, block, master, *, confirm_priority_changes=False):
    """Reconcile an explicitly reviewed native table without changing other sites."""
    profile = draft.profile
    if block.key != "capital_renewal" or block.source == "Omit" or not block.rows:
        raise ValueError("Review an included Section 9 capital table before approval.")
    native = _native_capital_items(
        draft, block, master, confirm_priority_changes=confirm_priority_changes)
    if native is not None:
        return native
    refs = tuple(r for r in block.references if r.startswith("capital-master:"))
    if refs and refs != (master.reference,):
        raise ValueError("This report uses an earlier approved version. Use the current version explicitly before updating it.")
    titles = capital_titles(draft.sections)
    order = _design_order(titles)
    if not order:
        raise ValueError("The capital table needs facility, priority and "
                         "recommendation columns before approval.")
    original_rows = block.rows
    rows = tuple(_design_row(order, row) for row in original_rows)
    if (any(len(row) > len(titles) for row in original_rows)
            or any(price_column(title) for title in titles)
            or table_has_pricing(titles, original_rows)):
        raise ValueError("Review all capital columns and remove monetary content before approval.")
    # Do not accidentally release contact metadata in public technical reports.
    if any(re.search(r"\b(?:contact|phone|email|address)\b", title.casefold())
           for title in titles):
        raise ValueError("Private contact columns cannot enter approved capital defaults.")
    block = replace(block, rows=rows)

    detail_rows = {}
    for table in block.extra_tables:
        if not table.rows:
            continue
        if table.columns != DETAILS or table.reference != master.reference:
            raise ValueError("Other source columns need explicit review before capital approval; no fields were discarded.")
        if table_has_pricing(table.columns, table.rows):
            raise ValueError("Monetary capital details cannot be approved for client output.")
        for row in table.rows:
            if len(row) != 4 or not row[1] or not row[2]:
                raise ValueError("Each capital detail needs its exact row ID and field.")
            _site(profile, row[0])
            if row[2] == "Capital ID" and row[3] != row[1]:
                raise ValueError("Capital detail identity cannot be edited.")
            entry = detail_rows.setdefault((row[0], row[1]), {})
            if row[2] in entry:
                raise ValueError("Repeated capital detail fields need review.")
            entry[row[2]] = row[3]

    selected = {site.key for site in profile.facilities}
    occurrences = (select_capital(profile, master, draft.period).occurrences
                   if master.revision else ())
    same_order = (refs == (master.reference,)
                  and len(block.rows) == len(occurrences)
                  and tuple(row[0] for row in block.rows) ==
                  tuple(occ.site_title for occ in occurrences))
    unused = list(occurrences)
    matched = set()
    proposed = {}
    sites = []
    for row in block.rows:
        sites.append(_site(profile, row[0]))
        if not row[1].strip() or not row[2].strip():
            raise ValueError("Every approved capital entry needs a priority and recommendation.")
    # A shown Capital ID is identity, not a new key: resolve it to the
    # approved occurrence at this facility before rebuilding. An edited row
    # no longer matches by content, and an added row beside it disables the
    # same-order fallback below, so without this the row would overwrite the
    # approved item under its own ID with its scope, override parent and
    # source identity silently cleared.
    sources = [None] * len(block.rows)
    id_place = next((place for place, title in order[1]
                     if _further_kind(title) == "Capital ID"), None)
    if id_place is not None:
        approved_ids = {item.key for item in master.items}
        for position, site in enumerate(sites):
            original = original_rows[position]
            capital_id = original[id_place].strip() if id_place < len(original) else ""
            if not capital_id:
                continue
            if not ROW_ID.fullmatch(capital_id):
                raise ValueError("The Capital ID column needs one stable row identity.")
            occurrence = next((occ for occ in unused
                               if occ.site_key == site.key
                               and occ.item.key == capital_id), None)
            if occurrence is not None:
                sources[position] = occurrence
                unused.remove(occurrence)
            elif any(occ.site_key == site.key and occ.item.key == capital_id
                     for occ in occurrences):
                raise ValueError(
                    "Two capital rows claim the same Capital ID at one facility; "
                    "review their identities before approval.")
            elif capital_id in approved_ids:
                raise ValueError(
                    "That Capital ID is approved for another facility scope; "
                    "it cannot be reused or moved from this report.")
            # An ID no approved item holds names a genuinely new row; the
            # rebuild below keeps it as that row's key.
    # Rows without a shown ID are identified by content: a row equal to an
    # approved occurrence keeps that occurrence even after rows of one
    # facility were reordered.
    for position, (row, site) in enumerate(zip(block.rows, sites)):
        if sources[position] is not None:
            continue
        # Every shown value counts, so equal recommendations of one facility
        # keep their own date and source after a reorder.
        exact = next((occ for occ in unused if occ.site_key == site.key and
                      _design_row(order, approved_row(
                          titles, occ.site_title, occ.item)[0])[:len(row)] == row), None)
        if exact is not None:
            sources[position] = exact
            unused.remove(exact)
    if same_order:
        for site in profile.facilities:
            pending = [position for position, row_site in enumerate(sites)
                       if row_site.key == site.key and sources[position] is None]
            candidates = [occ for occ in unused if occ.site_key == site.key]
            if pending and candidates:
                if len(pending) != 1 or len(candidates) != 1:
                    raise ValueError(
                        "Several capital rows changed at the same site; their IDs cannot be "
                        "verified. Restore the approved rows and review one change at a time.")
                sources[pending[0]] = candidates[0]
    consumed_details = set()
    for position, (row, site) in enumerate(zip(block.rows, sites)):
        priority, recommendation = row[1].strip(), row[2].strip()
        source = sources[position]
        if source is not None:
            matched.add((site.key, source.item.key))
            consumed_details.add((row[0], source.item.key))
        old = source.item if source else None
        has_details = old is not None and any(
            table.rows and table.columns == DETAILS for table in block.extra_tables)
        values = detail_rows.get((row[0], old.key), {}) if old else {}
        # The further cells this row actually has, under their own headings.
        shown = tuple((title, original_rows[position][place])
                      for place, title in order[1]
                      if place < len(original_rows[position]))
        extra = _reviewed_fields(
            old, tuple((title, cell) for title, cell in shown
                       if _further_kind(title) in ("date", "source", "extra")),
            values if has_details else None)
        if old is not None and sorted(extra) == sorted(old.extra_fields):
            extra = old.extra_fields
        named = {_further_kind(title): cell.strip() for title, cell in shown
                 if _further_kind(title) not in ("date", "source", "extra")}

        def known(kind, detail, before):
            # A shown column speaks for its fact; a blank cell over a fact
            # still listed below the table was never moved into it, nor
            # cleared, exactly as for a date or source.
            if kind in named:
                return named[kind] or values.get(detail, "")
            return values.get(detail, "" if has_details else before)

        capital_id = named.get("Capital ID", "")
        if capital_id and old is not None and capital_id != old.key:
            raise ValueError("Capital identity cannot be edited in the table.")
        if capital_id and not ROW_ID.fullmatch(capital_id):
            raise ValueError("The Capital ID column needs one stable row identity.")
        candidate = CapitalItem(
            key=old.key if old else capital_id or _new_key(site.key, tuple(row), position),
            priority=priority, recommendation=recommendation,
            asset=known("asset", "Asset", old.asset if old else ""),
            status=known("Recorded status", "Recorded status", old.status if old else ""),
            status_period=known("Status recorded month", "Status recorded month",
                                old.status_period if old else ""),
            target_date=known("Target date", "Target date", old.target_date if old else ""),
            site_keys=old.site_keys if old else (site.key,),
            override_of=old.override_of if old else "",
            extra_fields=extra,
            source_reference=old.source_reference if old else "",
        )
        if old and old.site_keys and not set(old.site_keys) <= selected and candidate != old:
            raise ValueError("An approved row covering another site cannot be changed from this report.")
        if old and not old.site_keys and candidate != old:
            # Contract-wide entries stay intact; changed rows become explicit
            # site exceptions, keeping the original asset identity.
            candidate = replace(candidate, key=_new_key(site.key, tuple(row), position),
                                site_keys=(site.key,), override_of=old.key)
        if candidate.key in proposed and proposed[candidate.key] != candidate:
            raise ValueError("A capital row identity conflicts across selected sites.")
        proposed[candidate.key] = candidate

    if detail_rows.keys() - consumed_details:
        raise ValueError(
            "Capital details have no verified main-table row. Review their facility and "
            "Capital ID before approval; no detail fields were discarded.")
    if any(not occ.item.site_keys and (occ.site_key, occ.item.key) not in matched
           for occ in occurrences):
        raise ValueError("A contract-wide capital entry cannot be removed from one report.")
    removed = tuple(item.key for item in master.items
                    if item.site_keys and set(item.site_keys) <= selected
                    and item.key not in proposed)
    # Rebuild the selected sites only. Old site-specific rows are replaced by
    # their reviewed versions; all other approved scope stays byte-identical.
    retained = {item.key: item for item in master.items
                if not item.site_keys or not set(item.site_keys) <= selected}
    for key, item in proposed.items():
        if key in retained and retained[key] != item:
            raise ValueError("A capital item has conflicting site scope.")
        retained[key] = item
    return tuple(retained.values()), removed



def persist_reference_capital(draft, *, source_sha, expected_revision):
    """Persist an accepted native reference's capital rows without a second approval.

    Call only at the accepted reference-import boundary, on the original
    imported draft before merging report edits. The importer must establish
    contract/site scope and provide its verified DOCX digest. This operation
    does not rewrite the report, publish omitted content, retire missing
    rows, or grant authority to a different contract. Ambiguous mappings,
    changed priorities, and stale revisions still require resolution.
    """
    blocks = [block for block in draft.blocks if block.key == "capital_renewal"]
    if not blocks:
        return None
    if len(blocks) != 1:
        raise ValueError("Reference capital table identity is ambiguous.")
    block = blocks[0]
    if block.source == "Omit":
        return None
    if not block.rows:
        # Starting Report preserves a native table in extra_tables so its
        # original headings and cells remain in the report.  The contract
        # master needs the same verified cells as a temporary native view;
        # never rewrite the report block or flatten a second table into it.
        original = block
        draft, block = _reference_native_draft(draft, block)
        if not block.rows:
            # A table that only says there are no recommendations this month
            # has no items to remember, so there is nothing to verify (#1780).
            if all(_table_shape(table) == "end_of_life" or _no_items_placeholder(table)
                   for table in original.extra_tables):
                return None
            if original.extra_tables or original.references:
                raise ValueError("The reference Capital Renewal table could not be verified.")
            return None
    # An omitted section can retain its native rows for later report-local
    # restoration. Retained rows are not authorization to publish defaults.
    if not any(
        section.included
        and section.key not in draft.omitted_sections
        and section.key not in draft.profile.excluded_sections
        and any(part.key == "capital_renewal" for part in section.blocks)
        for section in draft.sections
    ):
        return None
    if (not isinstance(source_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", source_sha)
            or len(block.references) != 1
            or not block.references[0].startswith("docx:" + source_sha + ":")):
        raise ValueError("Capital rows must belong to the accepted reference source.")
    master = load_capital_master(draft.profile.contract)
    if type(expected_revision) is not int or expected_revision != master.revision:
        from app.monthly_report_library import RevisionConflict
        raise RevisionConflict("Capital defaults changed. Reload before saving reference rows.")
    items, removed = reviewed_capital_items(draft, block, master)
    if removed:
        raise ValueError("A reference upload cannot retire existing capital rows.")
    return save_capital_master(
        draft.profile, items, expected_revision=expected_revision,
        actor=draft.prepared_by, confirmed=True)


def _no_items_placeholder(table):
    """A table whose rows each hold one cell that starts with "No", such as
    "No October 2026 Priority Zero capital-renewal recommendations ..."."""
    rows = [row for row in table.rows if any(str(cell or "").strip() for cell in row)]
    return bool(rows) and all(
        len([cell for cell in row if str(cell or "").strip()]) == 1
        and _NO_ITEMS.match(str(row[0] or "").strip()) is not None
        for row in rows)


# An explicit statement that there is nothing to list, not any sentence that
# begins with "No" ("No spare parts are available; replace the controller" is
# a recommendation and still raises the verification notice).
_NO_ITEMS = re.compile(
    r"(?i)(?:none|n/?a|no\b(?:(?!\b(?:available|longer|spare)\b)[^.;]){0,120}?"
    r"\b(?:recommendations?|items?|projects?|entries|capital[- ]renewal)\b[^.;]{0,80}?"
    r"\b(?:included|identified|listed|to report|at this time|this (?:month|period))\b[^;]{0,60}"
    # A bare empty-list sentence: "No recommendations." "No capital projects are required."
    r"|no\s+(?:capital\s+(?:renewal\s+)?)?(?:recommendations?|items?|projects?|entries)"
    r"(?:\s+(?:are|is|were|was))?(?:\s+(?:required|needed|planned|recommended|proposed))?\.?)$")


def _table_shape(table):
    """Classify a Section 9 source table by its heading roles."""
    from app.monthly_report_start_import import end_of_life_table
    if end_of_life_table(table):
        return "end_of_life"
    roles = {re.sub(r"[^a-z0-9]", "", re.sub(r"\s+\(\d+\)$", "", str(column)).casefold())
             for column in table.columns}
    if (roles & _NATIVE_ROLES["facility"] and roles & _NATIVE_ROLES["priority"]
            and roles & _NATIVE_ROLES["recommendation"]):
        return "items"
    return "other"


def _reference_native_draft(draft, block):
    """Expose one untouched Starting Report table to the native master reader.

    ``build_section_import`` intentionally puts arbitrary native schemas in
    ``extra_tables``. That preserves every column in the report itself. The
    Capital master reader validates its input through block rows and matching
    BlockSpec columns, so this creates an in-memory adapter only when one
    exact verified DOCX table is present. Ambiguous/mixed tables remain
    ineligible for automatic standing data. A covered-asset (end-of-life)
    table beside the items table is its own standing block: it stays in
    the report and never blocks or enters the capital master.
    """
    if block.rows:
        others = [table for table in block.extra_tables if _table_shape(table) != "end_of_life"]
        if others:
            return draft, block
        if not block.extra_tables:
            return draft, block
        covered_refs = {table.reference for table in block.extra_tables}
        adapted = replace(block, extra_tables=(), references=tuple(
            ref for ref in block.references if ref not in covered_refs))
        return replace(
            draft,
            blocks=tuple(adapted if item.key == "capital_renewal" else item
                         for item in draft.blocks),
        ), adapted
    items_tables = [table for table in block.extra_tables if _table_shape(table) == "items"]
    if len(items_tables) != 1 or any(
            _table_shape(table) == "other" for table in block.extra_tables):
        return draft, block
    table = items_tables[0]
    if (not table.rows or not table.columns or table.reference not in block.references
            or any(not isinstance(value, str) for value in table.columns)):
        return draft, block
    columns = tuple(ColumnSpec(f"imported_{index}", title)
                    for index, title in enumerate(table.columns))
    # Prose in the section has its own provenance reference.  Bind the
    # in-memory native view to the one table reference, so downstream source
    # checks remain exact rather than accepting a mixed section by accident.
    adapted = replace(block, rows=table.rows, extra_tables=(),
                      references=(table.reference,))
    found = 0
    sections = []
    for section in draft.sections:
        specs = []
        for spec in section.blocks:
            if spec.key == "capital_renewal":
                found += 1
                specs.append(replace(spec, columns=columns))
            else:
                specs.append(spec)
        sections.append(replace(section, blocks=tuple(specs)))
    if found != 1:
        return draft, block
    return replace(
        draft,
        sections=tuple(sections),
        blocks=tuple(adapted if item.key == "capital_renewal" else item
                     for item in draft.blocks),
    ), adapted


def use_approved_capital(draft, block, master, *, replace_existing=False):
    if block.key != "capital_renewal":
        raise ValueError("Choose the Section 9 capital table.")
    if (block.rows or any(t.rows for t in block.extra_tables)) and not replace_existing:
        raise ValueError("Confirm replacement of this report's existing capital tables.")
    selection = select_capital(draft.profile, master, draft.period)
    approved = capital_report_block(draft.profile, selection, columns=capital_titles(draft.sections))
    # Keep notes, approved images and their references, but not provenance
    # belonging solely to obsolete report-table cells.
    old_refs = (tuple(r for r in block.references if not r.startswith("capital-master:"))
                if block.text.strip() or block.asset_hashes else ())
    changed = replace(block, source="Library", rows=approved.rows,
                      extra_tables=approved.extra_tables,
                      references=tuple(dict.fromkeys((*old_refs, master.reference))),
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    return preserve_asset_reviews(block, changed)


def render_capital_master(draft, block, prefix):
    """Neither reuse nor shared promotion happens without an author click."""
    scope = sha256(repr((draft.profile.contract, draft.profile.key, draft.period.key)).encode()).hexdigest()[:20]
    key = prefix + "_approved_capital_" + scope
    with st.expander("Approved Capital Renewal (optional)", expanded=False):
        if not draft.prepared_by.strip():
            st.caption("Enter Prepared by above before using or updating approved capital.")
            return block
        try:
            master = load_capital_master(draft.profile.contract)
        except (ValueError, OSError) as exc:
            st.warning("Approved capital is unavailable; report edits were kept: " + literal(str(exc)))
            return block
        baseline_key = key + "_expected_revision"
        baseline = st.session_state.setdefault(baseline_key, master.revision)
        if master.revision:
            st.caption(f"Contract-approved version {master.revision} · {len(master.items)} items · approved by {literal(master.actor)}.")
        else:
            st.caption("No Capital Renewal list is approved for this contract.")
        st.caption("Report edits are separate from approved contract versions.")
        if baseline != master.revision:
            st.warning("The approved list changed. Reload it before use or approval; this report is unchanged.")
            if st.button("Reload approved capital", key=key + "_reload"):
                st.session_state[baseline_key] = master.revision
                st.rerun()
            return block

        if master.revision and master.items:
            existing = bool(block.rows or any(t.rows for t in block.extra_tables))
            replace_ok = (st.checkbox(
                "Replace this report's existing capital tables (keep notes and pages)",
                key=key + "_replace_" + block.fingerprint) if existing else True)
            if st.button("Use approved Capital Renewal in this report",
                         key=key + "_use_" + master.reference + "_" + block.fingerprint,
                         disabled=not replace_ok):
                try:
                    chosen = use_approved_capital(
                        draft, block, master, replace_existing=bool(replace_ok))
                except (ValueError, OSError) as exc:
                    st.warning("This report is unchanged: " + literal(str(exc)))
                else:
                    st.success(f"Copied approved version {master.revision} into this report only.")
                    st.session_state[prefix + "_period_editor_refresh"] = True
                    return chosen

        if block.source == "Omit" or not block.rows:
            st.caption("Add and review capital rows in the Section 9 table above before approval.")
            return block
        st.markdown("**Approve this report's reviewed Section 9 table for future reuse**")
        st.caption("Only selected sites are updated; no vendor prices, private notes or attachments are shared.")
        native_source = any(ref.startswith("docx:") for ref in block.references)
        if native_source:
            st.caption("Native source columns stay in this report. Capital approval copies only reviewed site, priority, recommendation and nonfinancial source details; undated status is historical source context, not current completion.")
        confirm_priority_changes = (st.checkbox(
            "I also confirm changes to previously approved capital priorities from this imported source",
            key=key + "_priority_changes_" + block.fingerprint + "_" + str(baseline))
            if native_source and master.revision else False)
        confirmed = st.checkbox(
            "I reviewed these capital recommendations and approve a new contract version",
            key=key + "_confirm_" + block.fingerprint + "_" + str(baseline))
        if st.button("Save approved Capital Renewal version",
                     key=key + "_save_" + block.fingerprint + "_" + str(baseline),
                     disabled=not confirmed):
            try:
                items, removed = reviewed_capital_items(
                    draft, block, master, confirm_priority_changes=confirm_priority_changes)
                saved = save_capital_master(
                    draft.profile, items, expected_revision=baseline,
                    actor=draft.prepared_by, confirmed=True, removed_ids=removed)
            except (ValueError, OSError) as exc:
                st.warning("Approved capital list was not changed: " + literal(str(exc)))
            else:
                st.session_state[baseline_key] = saved.revision
                st.success(f"Approved contract version {saved.revision}. This report and its pinned revision are unchanged.")
    return block
