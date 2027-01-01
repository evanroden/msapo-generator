"""Explicit, versioned contract-level Priority Capital Renewal reuse.

This is an approved-default store, not an import parser or an automatic report
migration. Imported capital rows remain report-only unless someone reviews and
explicitly promotes a bounded, site-scoped list. A report pins the selected
approved revision; later master updates never edit that report/history.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date
from hashlib import sha256
import re

from app import monthly_report_library as library
from app.monthly_report_model import (
    CAPITAL_KINDS, ReportPeriod, ReportProfile, ReportTable, ResolvedBlock,
    capital_places, capital_titles, heading_name, with_capital_date_source)
from app.monthly_report_content_policy import contains_price, price_column, table_has_pricing

MAX_ROWS = 250
MAX_EXTRA_FIELDS = 12
MAX_SITES = 60
ROW_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}\Z")
MAIN_COLUMNS = ("Facility", "Priority", "Recommendation", "Date", "Source")
DETAIL_COLUMNS = ("Facility", "Capital ID", "Field", "Value")
MONTH = re.compile(r"(?:19|20|21)\d{2}-(?:0[1-9]|1[0-2])\Z")
DATE = re.compile(r"(?:19|20|21)\d{2}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])\Z")


@dataclass(frozen=True)
class CapitalItem:
    key: str
    priority: str
    recommendation: str
    asset: str = ""
    status: str = ""
    status_period: str = ""        # date/context, never automatic current work
    target_date: str = ""          # ISO full date or unknown empty
    site_keys: tuple[str, ...] = ()  # () is explicitly approved contract-wide
    override_of: str = ""          # site exception for an approved global item
    extra_fields: tuple[tuple[str, str], ...] = ()
    source_reference: str = ""     # reviewed source occurrence, not a file path


@dataclass(frozen=True)
class CapitalMaster:
    contract: str
    revision: int = 0
    items: tuple[CapitalItem, ...] = ()
    actor: str = ""
    updated_at: str = ""

    @property
    def reference(self):
        return ("capital-master:" + sha256(self.contract.encode()).hexdigest()[:16]
                + f":r{self.revision:08d}")


@dataclass(frozen=True)
class CapitalOccurrence:
    site_key: str
    site_title: str
    item: CapitalItem


@dataclass(frozen=True)
class CapitalSelection:
    master_reference: str
    period_key: str
    occurrences: tuple[CapitalOccurrence, ...]
    omitted: tuple[tuple[str, str], ...] = ()

    @property
    def historical_statuses(self):
        return tuple((entry.site_title, entry.item.key,
                      entry.item.status_period, entry.item.status)
                     for entry in self.occurrences
                     if entry.item.status and entry.item.status_period != self.period_key)


def _path(contract):
    return library._root() / "capital_masters" / library._contract_directory(contract)


def _item(item):
    if not isinstance(item, CapitalItem) or not isinstance(item.key, str) or not ROW_ID.fullmatch(item.key):
        raise ValueError("Each capital item needs one stable row identity.")
    for field in ("priority", "recommendation", "asset", "status",
                  "source_reference"):
        value = getattr(item, field)
        if not isinstance(value, str) or len(value) > (1200 if field == "recommendation" else 400):
            raise ValueError("Capital values must be bounded text.")
    if not item.priority.strip() or not item.recommendation.strip():
        raise ValueError("Supply the original reviewed priority and recommendation.")
    if (not isinstance(item.site_keys, tuple) or len(item.site_keys) > MAX_SITES
            or len(set(item.site_keys)) != len(item.site_keys)
            or any(not isinstance(site, str) or not ROW_ID.fullmatch(site)
                   for site in item.site_keys)):
        raise ValueError("Use explicit distinct site identifiers for capital applicability.")
    if item.override_of and (not ROW_ID.fullmatch(item.override_of)
                             or item.override_of == item.key or not item.site_keys):
        raise ValueError("A site exception must identify a separate contract-wide item.")
    if item.status_period and not MONTH.fullmatch(item.status_period):
        raise ValueError("Status confirmation needs an exact month.")
    if bool(item.status.strip()) != bool(item.status_period):
        raise ValueError("A capital status and its recorded month must be reviewed together.")
    if item.target_date:
        if not DATE.fullmatch(item.target_date):
            raise ValueError("The capital target date must be ISO YYYY-MM-DD or blank.")
        try:
            date.fromisoformat(item.target_date)
        except ValueError as exc:
            raise ValueError("The capital target date is not a real calendar day.") from exc
    if (not isinstance(item.extra_fields, tuple)
            or len(item.extra_fields) > MAX_EXTRA_FIELDS
            or any(not isinstance(entry, tuple) or len(entry) != 2
                   or any(not isinstance(v, str) or len(v) > 400 for v in entry)
                   for entry in item.extra_fields)):
        raise ValueError("Keep at most twelve bounded additional source fields.")
    names = [k.strip().casefold() for k, _ in item.extra_fields]
    if any(not name for name in names) or len(names) != len(set(names)):
        raise ValueError("Name each unknown source field once.")
    # Content can remain in the *immutable raw source* for operator review,
    # but explicitly approved client defaults may not include leaked finance.
    text = (item.priority, item.recommendation, item.asset, item.status,
            *(v for _, v in item.extra_fields))
    if any(contains_price(value) for value in text):
        raise ValueError("Remove or explicitly resolve financial content before approving capital defaults.")
    if any(price_column(name) for name, _ in item.extra_fields):
        raise ValueError("Financial source columns cannot enter approved client-report defaults.")
    if "\n" in item.source_reference or "\r" in item.source_reference:
        raise ValueError("Source reference must be a single bounded identity.")
    return item


def _validate(items):
    if not isinstance(items, tuple) or len(items) > MAX_ROWS:
        raise ValueError("Use at most 250 approved capital entries.")
    for item in items:
        _item(item)
    if len({item.key for item in items}) != len(items):
        raise ValueError("Duplicate capital IDs need explicit review.")
    index = {item.key: item for item in items}
    overrides = set()
    for item in items:
        if not item.override_of:
            continue
        parent = index.get(item.override_of)
        if parent is None or parent.site_keys or parent.override_of:
            raise ValueError("Capital site overrides require one approved contract-wide parent.")
        if item.asset.casefold().strip() != parent.asset.casefold().strip():
            raise ValueError("A site exception cannot silently change capital asset identity.")
        for site in item.site_keys:
            signature = (item.override_of, site)
            if signature in overrides:
                raise ValueError("Two capital overrides cannot target the same site and item.")
            overrides.add(signature)
    return items


def _decode(data, contract):
    if (not isinstance(data, dict) or data.get("schema") != 1
            or data.get("contract") != contract
            or type(data.get("revision")) is not int or data["revision"] < 0):
        raise library.LibraryError("The saved capital master has an invalid contract or revision.")
    try:
        items = tuple(CapitalItem(
            **{**record,
               "site_keys": tuple(record.get("site_keys", ())),
               "extra_fields": tuple(tuple(v) for v in record.get("extra_fields", ()) )})
            for record in data.get("items", ()))
        _validate(items)
        return CapitalMaster(contract, data["revision"], items,
                             data.get("actor", ""), data.get("updated_at", ""))
    except (ValueError, KeyError, TypeError) as exc:
        raise library.LibraryError("The saved capital master is unreadable; existing data was retained.") from exc


def load_capital_master(contract: str, revision: int | None = None) -> CapitalMaster:
    if revision is not None and (type(revision) is not int or revision < 1):
        raise ValueError("Choose an approved capital master revision.")
    path = _path(contract) / (
        f"history/{revision:08d}.json" if revision else "manifest.json")
    if not path.exists() and revision is None:
        return CapitalMaster(contract)
    return _decode(library._read(path), contract)


def save_capital_master(profile: ReportProfile, items: tuple[CapitalItem, ...], *,
                        expected_revision: int, actor: str,
                        confirmed: bool, removed_ids: tuple[str, ...] = ()) -> CapitalMaster:
    """Explicit approval with CAS; imported report-only rows are never auto-shared."""
    actor = library._confirmation(actor, confirmed)
    _validate(items)
    if (type(expected_revision) is not int or expected_revision < 0
            or not isinstance(removed_ids, tuple)
            or len(removed_ids) != len(set(removed_ids))
            or any(not isinstance(key, str) or not ROW_ID.fullmatch(key)
                   for key in removed_ids)):
        raise ValueError("Capital update needs an exact revision and removal identities.")
    folder = _path(profile.contract)
    chosen = {site.key for site in profile.facilities}
    with library._locked(folder):
        previous = load_capital_master(profile.contract)
        if expected_revision != previous.revision:
            raise library.RevisionConflict(
                "Capital defaults changed in another view. Reload before approving.")
        old = {item.key: item for item in previous.items}
        incoming = {item.key: item for item in items}
        if set(old) - set(incoming) != set(removed_ids):
            raise ValueError("Previously approved capital entries need explicit removal.")
        if any(key not in old for key in removed_ids):
            raise ValueError("Only existing approved capital entries can be removed.")
        # Exact row retirement may not erase an independently approved site
        # merely because another site has a current edit. Global rows require
        # deliberate contract-level approval; they are not inferred here.
        for key in removed_ids:
            old_item = old[key]
            if old_item.site_keys and not set(old_item.site_keys) <= chosen:
                raise ValueError("Removing another site's capital item requires its approved scope.")
        known_sites = chosen | {site for item in previous.items for site in item.site_keys}
        for item in items:
            if item.key not in old or item != old[item.key]:
                if any(key not in known_sites for key in item.site_keys):
                    raise ValueError("A new capital site requires explicit confirmed contract membership.")
                # Membership is not review authority: a site known from another
                # approved row may still be absent from the editor's profile.
                # Never add or expand site applicability outside selected scope.
                previously_selected = set(old[item.key].site_keys) if item.key in old else set()
                newly_affected = set(item.site_keys) - previously_selected
                if newly_affected - chosen:
                    raise ValueError(
                        "New capital site applicability requires selected facilities "
                        "for every newly affected site.")
                if (item.key in old and old[item.key].site_keys and
                        any(key not in chosen for key in old[item.key].site_keys)):
                    raise ValueError("Do not replace another site's capital entry from this report.")
        if items == previous.items:
            return previous
        saved = CapitalMaster(profile.contract, previous.revision + 1,
                              items, actor, library._now())
        raw = library._store_json_bytes({"schema": 1, **asdict(saved)})
        library._atomic_write(folder / "history" / f"{saved.revision:08d}.json", raw)
        library._atomic_write(folder / "manifest.json", raw)
        return saved


def select_capital(profile: ReportProfile, master: CapitalMaster,
                   period: ReportPeriod, *,
                   omitted: tuple[tuple[str, str], ...] = ()) -> CapitalSelection:
    """Return exactly one approved item version for each selected site."""
    if master.contract != profile.contract:
        raise ValueError("Capital defaults cannot cross contract boundaries.")
    if (master.revision < 1 or
            load_capital_master(profile.contract, master.revision) != master):
        raise ValueError("Only a verified approved capital revision can be reused.")
    _validate(master.items)
    sites = {site.key: site.title for site in profile.facilities}
    if (not isinstance(omitted, tuple) or len(omitted) != len(set(omitted))
            or any(not isinstance(item, tuple) or len(item) != 2
                   or item[0] not in sites or not isinstance(item[1], str)
                   for item in omitted)):
        raise ValueError("Capital omissions require exact current site and row identities.")
    exceptions = {(site, item.override_of): item for item in master.items
                  if item.override_of for site in item.site_keys}
    candidates = []
    for site, title in sites.items():
        for item in master.items:
            if item.override_of or item.site_keys and site not in item.site_keys:
                continue
            selected = exceptions.get((site, item.key), item)
            candidates.append(CapitalOccurrence(site, title, selected))
    available = {(item.site_key, item.item.key) for item in candidates}
    if set(omitted) - available:
        raise ValueError("A capital omission points to a row no longer selected at this site.")
    result = tuple(item for item in candidates
                   if (item.site_key, item.item.key) not in set(omitted))
    return CapitalSelection(master.reference, period.key, result, omitted)


def apply_capital_defaults(draft):
    """Start a fresh report from this contract's approved capital master.

    Only an empty, included Section 9 table is filled, scoped to the
    report's selected sites. A populated table, an explicit omission, or
    an excluded section is the report's own choice and stays untouched;
    another contract's master never applies.
    """
    master = load_capital_master(draft.profile.contract)
    if master.revision < 1 or not master.items:
        return draft
    excluded = {spec.key for section in draft.sections
                if not section.included or section.key in draft.omitted_sections
                or section.key in draft.profile.excluded_sections
                for spec in section.blocks}
    if "capital_renewal" in excluded:
        return draft
    blocks = []
    changed = False
    for block in draft.blocks:
        if (block.key != "capital_renewal" or block.source == "Omit" or block.rows
                or any(table.rows for table in block.extra_tables)
                or block.text.strip() or block.asset_hashes or block.references):
            blocks.append(block)
            continue
        selection = select_capital(draft.profile, master, draft.period)
        if not selection.occurrences:
            blocks.append(block)
            continue
        blocks.append(capital_report_block(draft.profile, selection, existing=block,
                                           columns=capital_titles(draft.sections)))
        changed = True
    return replace(draft, blocks=tuple(blocks)) if changed else draft


_FIELDS = (("Asset", "asset"), ("Recorded status", "status"),
           ("Status recorded month", "status_period"), ("Target date", "target_date"))


def approved_row(titles, site_title, item):
    """One approved item under this table's headings, and the facts it has no column for."""
    titles = titles or MAIN_COLUMNS[:3]
    facts = _facts(titles, item)
    row, shown = _fill(titles, _placed(titles, (site_title, item.priority, item.recommendation)), facts)
    # A design that shows a Capital ID column names the row there, so an
    # edited row still resolves to this item; the detail line below then
    # need not repeat it.
    id_place = next((place for place, title in enumerate(titles)
                     if heading_name(title) == "capital id"), None)
    if id_place is not None and not row[id_place]:
        row = (*row[:id_place], item.key, *row[id_place + 1:])
        return row, tuple(fact for index, fact in enumerate(facts) if index not in shown)
    return row, (("Capital ID", item.key), *(fact for index, fact in enumerate(facts) if index not in shown))


def reviewed_item(titles, row, item, details=None):
    """An approved item as its reviewed row and the lines below the table give it now.

    The reverse of approved_row: each cell speaks for the fact its column
    shows, and the lines below for every other one. Where a table has no such
    lines, or a row no cell for a column yet, those facts stay as they were.
    """
    titles = titles or MAIN_COLUMNS[:3]
    facts, places = _facts(titles, item), capital_places(titles)
    before, shown = _fill(titles, _placed(titles, ("", item.priority, item.recommendation)), facts)
    names = [None if index is None else facts[index][0] for index in shown]
    for name in ("Priority", "Recommendation"):
        if name.casefold() in places:
            names[places[name.casefold()]] = name
    own = dict.fromkeys(name for name, _value in item.extra_fields)
    if details and "Capital ID" in details and "Capital ID" not in own:
        raise ValueError("Capital detail identity cannot be edited.")
    # An empty fact only keeps another date or source out of its column. No line below shows it.
    kept = dict(facts) if details is None else {**{name: "" for name, value in facts if not value}, **details}
    emptied = []
    for column, (title, cell) in enumerate(zip(titles, row)):
        name, value = names[column], cell.strip()
        if column == places.get("facility") or name is None and not value:
            continue
        if name is None:
            # "Equipment" stays a field of its own, as in an imported table.
            name = ("Asset" if column == places.get("asset") and heading_name(title) != "equipment"
                    else approved_name(title))
            if name in names:
                raise ValueError("Two columns of this table hold the same field. Give each its own heading.")
            names[column] = name
            if name != "Asset":
                own[name] = None  # Free text: no exact date and no month of a status is asked for.
        else:
            # What a line below still says was never moved into its empty cell, nor cleared.
            value = value or (details or {}).get(name, "").strip()
            if value == before[column].strip():
                kept[name] = before[column]  # To the letter, also where it is empty.
                continue
        if value:
            kept[name] = value
        else:
            kept.pop(name, None)
            emptied.append((name, _words(title)))
    kept.update((name, "") for name, words in emptied if any(heading_name(other) in words for other in kept))
    known = {field: kept.pop(name, "") for name, field in _FIELDS if name not in own}
    return replace(item, priority=kept.pop("Priority", ""), recommendation=kept.pop("Recommendation", ""), **known,
                   extra_fields=tuple((name, kept[name]) for name in dict.fromkeys((*own, *kept)) if name in kept))


def approved_name(title):
    """The name a cell's fact gets in the approved list. A status without its month is never a current one."""
    return "Source status (historical, not current completion)" if heading_name(title) == "status" else title


def _facts(titles, item):
    """What an item says beside its facility, by name. The facts with a main column of this table are not in it."""
    places = capital_places(titles)
    main = (("Priority", item.priority), ("Recommendation", item.recommendation))
    return (*(fact for fact in main if fact[0].casefold() not in places),
            # An empty field of ours must not hide the one of that name from the item's own source.
            *((name, getattr(item, field)) for name, field in _FIELDS if getattr(item, field)), *item.extra_fields)


def _placed(titles, main):
    """The facility, priority and recommendation in their columns; every other cell still open."""
    places, cells = capital_places(titles), [None] * len(titles)
    for kind, value in zip(("facility", "priority", "recommendation"), main):
        if kind in places:
            cells[places[kind]] = value
    return cells


def _words(title):
    """Every name a fact of this column's kind can have. The plain one, such as Date, comes first."""
    name = heading_name(title)
    return next((words for _kind, words in CAPITAL_KINDS if name in words), (name,))


def _fill(titles, cells, facts):
    """Put each fact into the open cell of its column; tell which fact each column shows.

    First a column with a longer name takes the fact of that same name. Then
    Date shows the first date the item has left, and Source its first source.
    What is plainly called Date, Source or Asset can still stand under a
    longer name, an asset under Asset ID rather than under Equipment.
    """
    names, shown = [heading_name(name) for name, _value in facts], [None] * len(titles)
    own, words = [heading_name(title) for title in titles], [_words(title) for title in titles]

    def take(columns, wanted):
        for column in columns:
            if shown[column] is None:
                shown[column] = next((index for index, name in enumerate(names)
                                      if name in wanted(column) and index not in shown), None)
    still_open = [column for column, cell in enumerate(cells) if cell is None]
    longer = sorted((column for column in still_open if own[column] != words[column][0]),
                    key=lambda column: words[column].index(own[column]))
    take(longer, lambda column: own[column:column + 1])
    take([column for column in still_open if column not in longer], lambda column: words[column])
    take(longer, lambda column: words[column][:1])
    return tuple(cell if cell is not None else "" if index is None else facts[index][1]
                 for cell, index in zip(cells, shown)), shown


def show_date_and_source(draft):
    """Give the capital table its Date and Source columns; its rows stay as they are.

    Only a table an earlier version took from the approved list has its date and
    source in the details below it. They move up into the new columns.
    """
    titles = capital_titles(draft.sections)
    block = next((block for block in draft.blocks if block.key == "capital_renewal"), None)
    if not titles or block is not None and any(len(row) > len(titles) for row in block.rows):
        return draft  # Cells without a heading need the reviewer's own names first.
    sections = with_capital_date_source(draft.sections)
    if sections != draft.sections:
        draft = replace(draft, sections=sections)
    moved = _details_moved_up(draft, block, titles, capital_titles(sections)) if block is not None else block
    if moved == block:
        return draft
    # The same reviewed facts in another place: what was reviewed stays reviewed.
    moved = replace(moved, **{stamp: moved.fingerprint for stamp in ("reviewed_fingerprint", "client_reviewed_fingerprint")
                              if getattr(block, stamp) == block.fingerprint})
    return replace(draft, blocks=tuple(moved if item is block else item for item in draft.blocks))


def said(row):
    """A row without the empty cells at its end: they say nothing."""
    return tuple(row[:max((number for number, cell in enumerate(row, 1) if cell), default=0)])


def known_items(rows, approved, views, listed):
    """The approved item each row shows, or None where the rows leave it open.

    An item is known by its content, never by its place in the list. Each view
    compares one part of the rows with that part of the items, the whole row
    first. Rows that say the same can stand for each other. A row that could
    show either of two items gets neither: their details stay below the table,
    where each still names its own item.
    """
    found, unused = [None] * len(rows), list(approved)
    for of_row, of_item in views:
        places, items = {}, {}
        for place, row in enumerate(rows):
            if found[place] is None:
                places.setdefault(of_row(row), []).append(place)
        for chosen in unused:
            items.setdefault(of_item(chosen), []).append(chosen)
        for words, alike in places.items():
            named = items.get(words, [])
            if len(named) > len(alike):
                named = [chosen for chosen in named if (chosen.site_title, chosen.item.key) in listed]
            if len(named) <= len(alike) and len({said(rows[place]) for place in alike}) == 1:
                for place, chosen in zip(alike, named):
                    found[place] = chosen
                    unused.remove(chosen)
    return found


def _details_moved_up(draft, block, before, titles):
    reference = next((ref for ref in block.references if ref.startswith("capital-master:")), "")
    if not reference or all(len(row) == len(titles) for row in block.rows):
        return block
    try:
        approved = load_capital_master(draft.profile.contract, int(reference.rsplit(":r", 1)[1]))
        approved = select_capital(draft.profile, approved, draft.period).occurrences
    except (ValueError, IndexError, OSError):
        return block
    tables = [list(table.rows) if table.columns == DETAIL_COLUMNS else None for table in block.extra_tables]
    listed = {line[:2] for lines in tables if lines for line in lines}

    def written(chosen, titles=()):  # Without headings: the three cells of every earlier version.
        return said(approved_row(titles, chosen.site_title, chosen.item)[0])
    views = ((said, lambda chosen: written(chosen, before)),
             (said, written),
             (lambda row: row[:3], written),  # Someone worked in the further cells,
             (lambda row: row[:1] + row[2:3], lambda chosen: written(chosen)[::2]))  # or changed the priority.
    rows = []
    for row, chosen in zip(block.rows, known_items(block.rows, approved, views, listed)):
        if chosen is None or len(row) == len(titles):
            rows.append(row)
            continue
        row = said(row)  # What was never filled in is open, as in a shorter row.
        places = [(lines, index) for lines in tables if lines is not None for index, line in enumerate(lines)
                  if line is not None and len(line) == 4 and line[:2] == (chosen.site_title, chosen.item.key)
                  and line[2:] != ("Capital ID", chosen.item.key)]
        # Earlier versions wrote these three first, whatever the headings said.
        cells = (_placed(titles, row) if row == (
            chosen.site_title, chosen.item.priority, chosen.item.recommendation) else [])
        if cells.count(None) != len(titles) - len(row):
            cells = [*row, *[None] * (len(titles) - len(row))]
        cells, shown = _fill(titles, cells, [lines[index][2:] for lines, index in places])
        for number in shown:
            if number is not None:
                lines, index = places[number]
                lines[index] = None
        rows.append(cells)
    return replace(block, rows=tuple(rows), extra_tables=tuple(
        table if lines is None else replace(table, rows=tuple(line for line in lines if line is not None))
        for table, lines in zip(block.extra_tables, tables)))


def capital_report_block(profile: ReportProfile, selection: CapitalSelection,
                         *, existing: ResolvedBlock | None = None,
                         include_details: bool = True,
                         columns: tuple[str, ...] = MAIN_COLUMNS) -> ResolvedBlock:
    """Copy a pinned report-only Section 9 block; never advance shared defaults."""
    if not selection.occurrences:
        raise ValueError("There are no approved capital recommendations for this report.")
    label = re.fullmatch(r"capital-master:([a-f0-9]{16}):r([0-9]{8})",
                         selection.master_reference)
    if (label is None or
            label.group(1) != sha256(profile.contract.encode()).hexdigest()[:16]
            or int(label.group(2)) < 1 or not MONTH.fullmatch(selection.period_key)):
        raise ValueError("Capital source or reporting period is not valid.")
    period = ReportPeriod(*map(int, selection.period_key.split("-")))
    approved = load_capital_master(profile.contract, int(label.group(2)))
    if select_capital(profile, approved, period, omitted=selection.omitted) != selection:
        raise ValueError("Capital review differs from the approved site-specific source.")
    rows, details = [], []
    for chosen in selection.occurrences:
        row, rest = approved_row(columns, chosen.site_title, chosen.item)
        rows.append(row)
        details.extend((chosen.site_title, chosen.item.key, *field) for field in rest if field[1] != "")
        # Every fact is checked by its own name, in the table and in the details.
        main, fields = approved_row((), chosen.site_title, chosen.item)
        if table_has_pricing(MAIN_COLUMNS[:3], (main,)):
            raise ValueError("Capital recommendations contain unreviewed financial content.")
        if table_has_pricing(DETAIL_COLUMNS, tuple(
                (chosen.site_title, chosen.item.key, *field) for field in fields if field[1] != "")):
            raise ValueError("Capital detail fields contain unreviewed financial content.")
    extra = ((ReportTable(DETAIL_COLUMNS, tuple(details), selection.master_reference),)
             if details and include_details else ())
    block = ResolvedBlock(
        "capital_renewal", "Library", rows=tuple(rows), extra_tables=extra,
        references=(selection.master_reference,))
    if existing is None:
        return block
    if existing.key != "capital_renewal":
        raise ValueError("Choose the Priority Capital Renewal section.")
    if existing == block:
        return existing
    if (existing.source == "Omit" or existing.rows or existing.extra_tables
            or existing.text.strip() or existing.asset_hashes
            or existing.references):
        raise ValueError("Existing report-only capital edits or omissions require explicit replacement.")
    return block
