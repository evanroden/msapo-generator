"""Explicit contract-approved Capital Renewal controls beside Section 9's native editor."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import re

import streamlit as st

from app.monthly_report_asset_review import preserve_asset_reviews
from app.monthly_report_capital_master import (
    DETAIL_COLUMNS as DETAILS, MAIN_COLUMNS as MAIN, ROW_ID, CapitalItem, approved_name, approved_row,
    capital_report_block, known_items, load_capital_master, reviewed_item, said, save_capital_master, select_capital,
)
from app.monthly_report_content_policy import price_column, table_has_pricing
from app.monthly_report_model import (
    CAPITAL_DATE_TITLES, CAPITAL_SOURCE_TITLES, ColumnSpec, capital_places, capital_titles, heading_name)
from app.monthly_report_ui_text import literal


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


def _native(block):
    """Whether the rows come from an uploaded Word report, and not from the approved list."""
    return (any(ref.startswith("docx:") for ref in block.references)
            and not any(ref.startswith("capital-master:") for ref in block.references))


def _standard(titles):
    """Whether a table shows nothing but dates and sources beside its three main columns."""
    others = [name for name in map(heading_name, titles) if name not in (*CAPITAL_DATE_TITLES, *CAPITAL_SOURCE_TITLES)]
    return sorted(others) == sorted(map(heading_name, MAIN[:3]))


def _contact_column(title):
    return re.search(r"\b(?:contact|phone|email|address)\b", title.casefold())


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
    if any(map(_contact_column, headings)):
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
        extra = tuple((approved_name(title), value)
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
    """Reconcile an explicitly reviewed table without changing other sites."""
    profile = draft.profile
    if block.key != "capital_renewal" or block.source == "Omit" or not block.rows:
        raise ValueError("Review an included Section 9 capital table before approval.")
    refs = tuple(r for r in block.references if r.startswith("capital-master:"))
    if refs and refs != (master.reference,):
        raise ValueError("This report uses an earlier approved version. Use the current version explicitly before updating it.")
    titles = capital_titles(draft.sections)
    if _native(block) or not refs and not _standard(titles):
        return _native_capital_items(
            draft, block, master, confirm_priority_changes=confirm_priority_changes)
    titles = titles or MAIN[:3]
    if len({heading_name(title) for title in titles}) != len(titles):
        raise ValueError("Two capital columns share one heading; rename one before "
                         "approval so no fact is discarded.")
    if any(len(row) > len(titles) for row in block.rows) or table_has_pricing(titles, block.rows):
        raise ValueError("Review all capital columns and remove monetary content before approval.")
    if any(cell.strip() and _contact_column(title) for row in block.rows for title, cell in zip(titles, row)):
        raise ValueError("Private contact columns cannot enter approved capital defaults.")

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
            entry = detail_rows.setdefault((_site(profile, row[0]).title, row[1]), {})
            if row[2:] == ("Capital ID", row[1]):
                continue  # The line that names the item itself.
            if row[2] in entry:
                raise ValueError("Repeated capital detail fields need review.")
            entry[row[2]] = row[3]

    selected = {site.key for site in profile.facilities}
    occurrences = (select_capital(profile, master, draft.period).occurrences
                   if master.revision else ())
    places = capital_places(titles)
    sites, rows = [], []
    for row in block.rows:
        row = [cell.strip() for cell in row]
        if "facility" not in places and len(profile.facilities) == 1:
            sites.append(profile.facilities[0])
        else:
            place = places.get("facility", len(row))
            sites.append(_site(profile, "".join(row[place:place + 1])))
            row[place:place + 1] = [sites[-1].title]
        rows.append(tuple(row))

    def written(chosen):
        return tuple(cell.strip() for cell in approved_row(titles, chosen.site_title, chosen.item)[0])

    def part(*kinds):
        columns = [places[kind] for kind in kinds if kind in places]
        return lambda row: tuple("".join(row[column:column + 1]) for column in columns)
    # A shown Capital ID can name the row by its internal key, but it can
    # also hold the item's own imported Capital ID fact: approved_row
    # preserves that source value in the column instead of the key, and a
    # lowercase or numeric source ID ("c-17", "17") reads just like a key.
    # Resolve which of the two the column contains before treating the
    # value as identity. A value that is an item's imported fact is a fact
    # of whichever item the row's content identifies: exchanging two rows'
    # Capital ID cells exchanges their facts, never their keys or source
    # identities. So content is matched first, and the shown value names
    # the row only where its content no longer matches an approved item
    # (its words were edited beside an added row, say, which also disables
    # the same-order fallback below; without the value the row would be
    # rebuilt as new and its scope, override parent and source identity
    # silently cleared).
    id_place = next((place for place, title in enumerate(titles)
                     if heading_name(title) == "capital id"), None)
    shown_ids = [row[id_place].strip() if id_place is not None and id_place < len(row) else ""
                 for row in rows]

    def source_id(item):
        """The item's own imported Capital ID fact, if it has one."""
        return next((value.strip() for name, value in item.extra_fields
                     if heading_name(name) == "capital id"), "")

    def naming(site, capital_id):
        """Occurrences at this facility the shown value could name, by fact or key."""
        sources = [occ for occ in occurrences
                   if occ.site_key == site.key and source_id(occ.item) == capital_id]
        occurrence = next((occ for occ in occurrences
                           if occ.site_key == site.key and occ.item.key == capital_id), None)
        return sources, occurrence

    # The whole row first: equal recommendations of one facility keep their
    # own date and source after a reorder. Then the whole row apart from
    # its Capital ID cell, so editing that fact alone still finds its item
    # even where priority, recommendation and asset are alike. Then its
    # words, whatever else was filled in.
    def apart_from_id(row):
        if id_place is None or id_place >= len(row):
            return said(row)
        return said((*row[:id_place], "", *row[id_place + 1:]))

    views = (said, apart_from_id,
             part("facility", "priority", "recommendation", "asset"),
             part("facility", "recommendation", "asset"))
    content = known_items(rows, occurrences, [
        (view, lambda chosen, view=view: view(written(chosen))) for view in views],
        detail_rows)

    # The occurrence each shown value unambiguously names, if any, and
    # whether it names it by that item's own source fact rather than its
    # key. A contested value (one item's fact and another's key, or a fact
    # repeated at this facility) names neither until content or the
    # unclaimed-candidate pass below tells them apart. An ordinary fact
    # ("C-17"), an ID no approved item holds, or one approved for another
    # scope likewise names nothing here: content decides first, and only
    # otherwise does the value name a genuinely new row or refuse as
    # another scope's identity, where the candidate is built below.
    named = []
    for site, capital_id in zip(sites, shown_ids):
        sources, occurrence = naming(site, capital_id) if capital_id else ([], None)
        if len(sources) == 1 and occurrence in (None, sources[0]):
            named.append((sources[0], True))
        elif not sources and occurrence is not None and ROW_ID.fullmatch(capital_id):
            named.append((occurrence, False))
        else:
            named.append((None, False))

    found = [None] * len(rows)
    fact_rows = set()  # Rows whose shown value is their item's source fact.
    for position, chosen in enumerate(content):
        if chosen is None:
            continue
        occurrence, by_fact = named[position]
        if occurrence is None and any(
                other != position and named[other][0] == chosen
                and content[other] is None for other in range(len(rows))):
            # This row repeats the words of an item another row names by
            # its Capital ID while that row's own words were edited: the
            # named row keeps the item, and this one is a new row beside it.
            continue
        # Where the content and the shown value name different items, the
        # content is the row and the value is its Capital ID fact as
        # reviewed, edited or exchanged with another row's; the candidate
        # below still refuses the value where the column truly carries
        # this item's internal key instead of a fact of its own.
        found[position] = chosen
        if by_fact and occurrence == chosen:
            fact_rows.add(position)
    claimed = set()
    for position, (site, capital_id) in enumerate(zip(sites, shown_ids)):
        occurrence, by_fact = named[position]
        if found[position] is not None or occurrence is None:
            continue
        if occurrence in found or (site.key, capital_id) in claimed:
            raise ValueError(
                "Two capital rows claim the same Capital ID at one facility; "
                "review their identities before approval.")
        claimed.add((site.key, capital_id))
        found[position] = occurrence
        if by_fact:
            fact_rows.add(position)
    # A contested value left open above may still name exactly one
    # occurrence content matching has not claimed for another row (its
    # words were edited beside an added row, say). Resolve that one;
    # anything still ambiguous is refused where the candidate is built.
    while True:
        progress = False
        for position, (site, capital_id) in enumerate(zip(sites, shown_ids)):
            if found[position] is not None or not capital_id:
                continue
            sources, occurrence = naming(site, capital_id)
            if not sources:
                continue
            candidates = [occ for occ in (*sources, occurrence)
                          if occ is not None and occ not in found]
            claimants = [other for other, (other_site, other_id)
                         in enumerate(zip(sites, shown_ids))
                         if found[other] is None and other_site.key == site.key
                         and other_id == capital_id]
            if len(candidates) == 1 and len(claimants) == 1:
                found[position] = candidates[0]
                if candidates[0] in sources:
                    fact_rows.add(position)
                progress = True
        if not progress:
            break
    if refs and [site.key for site in sites] == [chosen.site_key for chosen in occurrences]:
        for site in profile.facilities:
            pending = [position for position, row_site in enumerate(sites)
                       if row_site.key == site.key and found[position] is None]
            candidates = [chosen for chosen in occurrences if chosen.site_key == site.key and chosen not in found]
            if pending and candidates:
                # Only items that look the same in this table are told apart by their order.
                if len(pending) != len(candidates) or len(set(map(written, candidates))) != 1:
                    raise ValueError(
                        "Several capital rows changed at the same site; their IDs cannot be "
                        "verified. Restore the approved rows and review one change at a time.")
                for position, chosen in zip(pending, candidates):
                    found[position] = chosen
    matched = {(chosen.site_key, chosen.item.key) for chosen in found if chosen}
    consumed_details = {(chosen.site_title, chosen.item.key) for chosen in found if chosen}
    proposed = {}
    for position, (row, site, chosen) in enumerate(zip(rows, sites, found)):
        old = chosen.item if chosen else None
        details = detail_rows.get((site.title, old.key), {}) if old and detail_rows else None
        candidate = reviewed_item(titles, row, old or CapitalItem(
            _new_key(site.key, row, position), "", "", site_keys=(site.key,)), details)
        capital_id = shown_ids[position]
        if capital_id and position not in fact_rows:
            if old is not None and source_id(old):
                # The column carries this item's own imported fact, so the
                # value is that fact as reviewed, edited or not; the item
                # keeps its internal key and reviewed_item kept the fact.
                pass
            elif old is not None and capital_id == old.key:
                # The ID names the row; it is not also a fact of the item.
                candidate = replace(candidate, extra_fields=tuple(
                    fact for fact in candidate.extra_fields
                    if heading_name(fact[0]) != "capital id"))
            elif not ROW_ID.fullmatch(capital_id):
                pass  # An ordinary fact of its own, kept by reviewed_item.
            elif old is not None:
                # The column truly carries the internal key here.
                if (any(item.key == capital_id for item in master.items)
                        and not any(occ.site_key == site.key
                                    and occ.item.key == capital_id
                                    for occ in occurrences)):
                    raise ValueError(
                        "That Capital ID is approved for another facility scope; "
                        "it cannot be reused or moved from this report.")
                raise ValueError("Capital identity cannot be edited in the table.")
            elif any(occ.site_key == site.key
                     and capital_id in (occ.item.key, source_id(occ.item))
                     for occ in occurrences):
                raise ValueError(
                    "Two capital rows claim the same Capital ID at one facility; "
                    "review their identities before approval.")
            elif any(item.key == capital_id for item in master.items):
                raise ValueError(
                    "That Capital ID is approved for another facility scope; "
                    "it cannot be reused or moved from this report.")
            else:
                # An ID no approved item holds names a genuinely new row;
                # it is not also a fact of the new item.
                candidate = replace(
                    candidate, key=capital_id,
                    extra_fields=tuple(fact for fact in candidate.extra_fields
                                       if heading_name(fact[0]) != "capital id"))
        if not candidate.priority.strip() or not candidate.recommendation.strip():
            raise ValueError("Every approved capital entry needs a priority and recommendation.")
        if old and old.site_keys and not set(old.site_keys) <= selected and candidate != old:
            raise ValueError("An approved row covering another site cannot be changed from this report.")
        if old and not old.site_keys and candidate != old:
            # Contract-wide entries stay intact; changed rows become explicit
            # site exceptions, keeping the original asset identity.
            candidate = replace(candidate, key=_new_key(site.key, row, position),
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
        native_source = _native(block)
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
