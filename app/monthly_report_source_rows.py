"""Where each row of an uploaded file went, once a person has reviewed it.

A reviewed row is seldom a copy of its source: dates are written out, a site gets
its full name, a price column stays away. Comparing cells alone left every
reviewed row "in need of review" for good. This also reads the file's own saved
reviews and says for each source row:

* which section it is in, while what the review made of it is still there;
* that it stays out on purpose, while the review that left it out still stands;
* nothing, when it is still open. That includes a row edited after its review.

It approves nothing. Every section keeps its own checks before a report is made.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import lru_cache
import re
from typing import NamedTuple

from app.monthly_report_model import ReportDraft, capital_row_within

# What proves a claim: its words are a row of a table in the section, certain tables
# stand there, another file's list has the order, or the rest of its review stands.
PRINTED, STANDS, SUPPLIED, LEFT_OUT, OPEN = "printed", "stands", "supplied", "left out", "open"
_SHOWN = (PRINTED, STANDS)


@dataclass(frozen=True)
class Settled:
    """One settled source row: its section's block, or "" when it stays out."""
    section: str
    reason: str


class _Claim(NamedTuple):
    """What one saved review says about one row, to be checked against the report."""
    row: tuple[int, int]  # The file's table (Word: its item) and the row in it; 0 is the rest of that table.
    kind: str
    section: str = ""
    proof: object = None
    reason: str = ""


_EMPTY = Settled("", "Empty row.")


def _rest(number):
    return _Claim((number, 0), LEFT_OUT, reason="Heading, empty or left-out row of a reviewed table.")


def settled_rows(draft, source, content, *, uses, accepted):
    """{(table or Word item, row): Settled} for every row that needs nobody's attention."""
    placed, left = _copied_rows(draft, source, content, uses, accepted), {}
    report, sizes = _Report(draft), None
    for part in _review_parts(draft, source, content):
        if sizes is None:
            sizes = {number: size for number, size, table in _tables(source, content) if _as_read(source, number, table)}
        claims = [claim for claim in part if claim.row[0] in sizes]
        found = [claim for claim in claims if report.holds(claim)]
        for claim in found:
            (placed if claim.section else left).setdefault(claim.row, Settled(claim.section, claim.reason))
        if not found or (any(claim.kind in _SHOWN for claim in claims)
                         and not any(claim.kind in _SHOWN for claim in found)):
            continue  # Its rows were edited away, or their section is left out: what it left out is open again too.
        named = {claim.row for claim in claims}
        for (number, row), kind, _, _, reason in claims:
            if kind == LEFT_OUT:
                rest = (each for each in range(1, sizes[number] + 1) if (number, each) not in named)
                for each in (row,) if row else rest:
                    left.setdefault((number, each), Settled("", reason))
    for number, table in enumerate(content.tables, 1):
        for index, row in enumerate(table.rows, 1):
            if not any(str(cell).strip() for cell in row):
                left.setdefault((number, index), _EMPTY)
    return {**left, **placed}


def left_out_pages(source):
    """Pages a person left out of the report; a decision about an older reading does not count."""
    from app.monthly_report_content_policy import page_fingerprint
    return {number for number, receipt in source.client_page_exclusions
            if type(number) is int and 1 <= number <= len(source.page_texts) and receipt == page_fingerprint(source, number)}


def settled_pages(source, content, rows):
    """{page or Word item: Settled} where the text is one table with every row settled."""
    result = {}
    for number, size, table in _tables(source, content):
        states = [rows.get((number, index)) for index in range(1, size + 1)]
        if all(states) and any(state is not _EMPTY for state in states) and _as_read(source, number, table):
            section = next((state.section for state in states if state.section), "")
            result[number] = Settled(section, "Every row of this table is settled.")
    return result


def _tables(source, content):
    """(page or Word item, number of rows, table) for each table this file was read into."""
    if source.suffix == ".docx":
        return [(table.item_number, len(table.row_digests), None) for table in content.docx_tables]
    return [(number, len(table.rows), table) for number, table in enumerate(content.tables, 1)]


def _as_read(source, number, table):
    """Whether this is the table on the page as saved: no older reading, and no other text beside it."""
    return 1 <= number <= len(source.page_texts) and (table is None or source.page_texts[number - 1] == "\n".join(
        "\t".join(map(str, row)) for row in (table.columns, *table.rows)))


def _copied_rows(draft, source, content, uses, accepted):
    """Rows an accepted section shows in the file's own words, one occurrence each."""
    from app.monthly_report_source_scope import included_scope_valid
    found, sections, in_scope = Counter(), {}, None
    for use in uses:
        if use[0] != "rows" or not isinstance(use[2], tuple):
            continue
        copies = _exact_rows(source, content, use) if use in accepted else Counter()
        if use[1] in ("proposals", "capital_renewal"):
            in_scope = included_scope_valid(draft, source) if in_scope is None else in_scope
            if in_scope:
                copies |= _mapped_rows(draft, content, use)  # The same report row is one place, however it is recognized.
        found.update(copies)
        for key in copies:
            sections.setdefault(key, use[1])
    result = {}
    for number, table in enumerate(content.tables, 1):
        for index, row in enumerate(table.rows, 1):
            key = number, tuple(row)
            if found[key] > 0:
                found[key] -= 1
                result[number, index] = Settled(sections[key], "Exact accepted row in its section.")
    return result


def _exact_rows(source, content, use):
    """{(table, source row): how often} for the source rows a report table repeats word for word."""
    _, key, (columns, rows), references = use
    copies = Counter()
    for number, table in enumerate(content.tables, 1):
        if not any(reference.startswith(f"{source.id}:{number}:") for reference in references):
            continue
        width = len(table.columns)
        for row in rows:
            # The report's table has a Date and a Source column, the file perhaps not.
            if key == "capital_renewal" and capital_row_within(columns, row[:width], row):
                row = row[:width]
            copies[number, tuple(row)] += 1
    return copies


def _mapped_rows(draft, content, use):
    """The same for rows whose cells were moved into the report's own columns.

    A natively mapped row (CSV proposals into the design table) is an exact accepted
    destination for its source row once the source's site scope is established: the
    mapped wording is in the report, occurrence for occurrence.
    """
    from app.monthly_report_structured_uploads import mapped_row_origins
    _, key, (columns, rows), _ = use
    copies, remaining = Counter(), Counter(tuple(row) for row in rows)
    # The fullest first: a row that says less could be any of several.
    for number, row_number, mapped in sorted(
            mapped_row_origins(content, key, columns, profile=draft.profile, period=draft.period),
            key=lambda origin: -sum(map(bool, origin[2]))):
        mapped = tuple(mapped)
        if remaining[mapped] <= 0 and key == "capital_renewal":
            # The report may add a date or source, but must not lack one the file has.
            mapped = next((row for row, count in remaining.items()
                           if count > 0 and capital_row_within(columns, mapped, row)), mapped)
        if remaining[mapped] > 0:
            remaining[mapped] -= 1
            if number <= len(content.tables):
                copies[number, tuple(content.tables[number - 1].rows[row_number - 1])] += 1
    return copies


class _Report:
    """What the report's sections show at this moment, each printed row counted once."""

    def __init__(self, draft):
        hidden = {*draft.omitted_sections, *draft.profile.excluded_sections}
        keys = {spec.key for section in draft.sections
                if section.included and section.key not in hidden for spec in section.blocks}
        self._blocks = {block.key: block for block in draft.blocks if block.key in keys and block.source != "Omit"}
        self._rows, self._orders = {}, None

    def _tables(self, section):
        block = self._blocks.get(section)
        return block.extra_tables if block else ()

    def holds(self, claim):
        if claim.kind in (LEFT_OUT, OPEN):
            return False
        if claim.kind == STANDS:
            return all(table in self._tables(claim.section) for table in claim.proof)
        if claim.kind == SUPPLIED:
            own_reference, order = claim.proof
            return any(reference != own_reference for reference in self._listed().get(order, ()))
        reference, columns, cells, repeats = claim.proof
        shown = self._printed(claim.section, reference, columns)
        if shown[cells] <= 0:
            return False
        shown[cells] -= not repeats
        return True

    def _printed(self, section, reference, columns):
        """How often each row stands in this table; without columns, in the section's own rows."""
        key = section, reference, columns
        if key not in self._rows:
            self._rows[key] = Counter(row for table in self._tables(section)
                                      if (table.reference, table.columns) == key[1:] for row in table.rows)
            if not columns and section in self._blocks and reference in self._blocks[section].references:
                self._rows[key].update(self._blocks[section].rows)
        return self._rows[key]

    def _listed(self):
        """The work orders each order list of the Work Orders section names."""
        from app.monthly_report_cross_source_conflicts import work_order_identity
        if self._orders is None:
            self._orders = defaultdict(set)
            for table in self._tables("work_orders"):
                if table.columns[:2] == ("Work order", "Site"):
                    for row in table.rows:
                        self._orders[work_order_identity(row[1], row[0])].add(table.reference)
        return self._orders


def _review_parts(draft, source, content):
    """The claims of every current saved review of this file, one tuple per decision made there."""
    texts = [text for text in draft.source_row_reviews if isinstance(text, str) and source.id in text]
    if not texts or source.suffix == ".pdf":
        return  # A person decides a PDF page by page.
    for text in texts:
        yield from _saved_parts(text, draft.profile, draft.period, source)
    yield _invoices(draft, source, content, texts)
    yield _readings(draft, source, content)


@lru_cache(maxsize=16)
def _saved_parts(text, profile, period, source):
    from app.monthly_report_row_review_receipts import decoded
    draft = ReportDraft(profile, period, "", (), (), sources=(source,))
    try:
        value = decoded(text)
        read = {"workorders": _orders, "maintenance": _orders, "training": _training}.get(value["kind"])
        return tuple(map(tuple, read(draft, value, source))) if read and value["source_id"] == source.id else ()
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return ()  # A damaged, older or other-site review settles nothing.


def _orders(draft, value, source):
    """A work-order or service-call file: its list, its Maintenance split and its year grids."""
    from app import monthly_report_work_order_review_flow as flow
    if not any(value.get(key) for key in ("published", "cross_source_receipts", "maintenance_projection", "grid_receipt")):
        return  # Saved, and not yet used anywhere.
    flow._validate(draft, value)
    word = source.suffix == ".docx"
    groups = []
    for index, group in enumerate(value["groups"], 1):
        review = flow.restored_group(value, group) if group["record"] else None
        number = review.table_number if review else int(re.search(r"\d+$", group["label"])[0]) if word else index
        groups.append((number, group, review))
    omitted = [_rest(number) for number, group, _ in groups if group["omitted"]]
    if value["published"] or value.get("cross_source_receipts"):
        yield _list(value, groups, word)
    if value.get("maintenance_projection"):
        yield [*_split(draft, value, groups, word), *omitted]
    if value.get("grid_receipt"):
        yield [*_grid(draft, value, groups, word), *omitted]


def _place(number, origin, word, header=0):
    """A reviewed row's place in its file's table; `header` for a review that counts the heading line."""
    if word:
        return number, getattr(origin, "native_row_number", 0) or origin.row_number
    return number, origin.row_number - header


def _list(value, groups, word):
    """Nothing was inserted before every group was decided, so what is not printed was left out."""
    from app import monthly_report_work_order_review_flow as flow
    from app.monthly_report_cross_source_conflicts import work_order_identity
    from app.monthly_report_service_call_mapping import OUTPUT_COLUMNS, call_row
    orders = value["kind"] == "workorders"
    section, columns = ("work_orders", flow.LIST_COLUMNS) if orders else ("service_calls", OUTPUT_COLUMNS)
    published = defaultdict(Counter)
    for table in value["published"]:
        if tuple(table["columns"]) == columns:
            published[table["reference"]].update(map(tuple, table["rows"]))
    for number, group, review in groups:
        kept = not group["omitted"]
        for row in sorted(review.rows if review else (), key=lambda item: item.excluded):
            place = _place(number, row.origin, word, header=not orders)
            reference = review.source_reference
            known = orders or any(row.site == key for key, _, _ in review.facilities)
            cells = (flow.list_row(row) if orders else call_row(review, row)) if known else None
            if published[reference][cells] > 0:
                published[reference][cells] -= 1
                yield _Claim(place, PRINTED, section, (reference, columns, cells, False), "Reviewed row in the section's list.")
            elif row.excluded or not kept:
                yield _Claim(place, LEFT_OUT, reason="Left out in this file's row review.")
            elif orders:
                yield _Claim(place, SUPPLIED, "", (reference, work_order_identity(row.site, row.work_order)),
                             "Another file's reviewed list has this work order.")
            else:
                yield _Claim(place, OPEN)
        unmatched = (group["unmatched"] and not group["omit_unmatched"]
                     or not orders and review and not all(item.excluded for item in review.unmatched))
        if not kept or review and not group["notes"] and not unmatched:
            yield _rest(number)


def _split(draft, value, groups, word):
    """Completed work that is not preventive: onsite calls, and vendor work in Activity."""
    from app import monthly_report_work_order_review_flow as flow
    from app.monthly_report_maintenance_workflow import preview
    state = value["maintenance_projection"]
    publication = state.get("publication")
    number, group, review = groups[state["group_index"]]
    if (not publication or group["omitted"] or review.revision != publication["review_revision"]
            or flow.revision(state["corrections"]) != publication["corrections_revision"]):
        return
    withheld = frozenset(publication.get("withheld_sites", ()))
    result = preview(draft, value, state["group_index"], state=state, withheld_sites=withheld)
    tables = {"onsite": ("service_calls", result.onsite_table), "vendor_activity": ("work_orders", result.vendor_activity_table)}
    rows = {name: iter(table.rows) for name, (_, table) in tables.items() if table}
    for item in result.candidates:
        place = _place(number, item.original, word)
        if item.disposition == "not_eligible":
            yield _Claim(place, LEFT_OUT, reason="Not completed non-PM work of this month; the Maintenance review keeps it out.")
        elif item.disposition in rows and item.site not in withheld:
            section, table = tables[item.disposition]
            yield _Claim(place, PRINTED, section, (table.reference, table.columns, next(rows[item.disposition], None), False),
                         "Reviewed row in the section's list.")


def _grid(draft, value, groups, word):
    """Work orders shown as numbers in the month-by-month grids."""
    from app import monthly_report_work_order_review_flow as flow
    from app.monthly_report_rolling_workflow import validate_receipt
    from app.monthly_report_work_order_coverage import restore_decision
    from app.monthly_report_work_order_rolling import CoveredMonth, rolling_months, tally_reviewed_months
    receipt = value["grid_receipt"]
    number, group, review = groups[receipt["group_index"]]
    if (group["omitted"] or review.revision != receipt["review_revision"]
            or flow.revision(value.get("coverage", [])) != receipt["coverage_revision"]):
        return
    months, reference = rolling_months(draft.period), review.source_reference
    covered = tuple(dict.fromkeys(
        CoveredMonth(decision.site, metric, month, reference)
        for decision in map(restore_decision, value.get("coverage", ())) if decision.table_number == number
        for month in months if decision.start_month <= month <= decision.end_month for metric in receipt["metrics"]))
    counts = tally_reviewed_months(
        (review,), draft.period, draft.profile.facilities, approved_revisions={reference: review.revision},
        pm_categories=("PM",) if any(metric.startswith("pm_") for metric in receipt["metrics"]) else (),
        closed_statuses=receipt["closed_statuses"], covered_months=covered,
        coverage_approvals={(item.site, item.metric, item.month): reference for item in covered})
    counted = {name for cell in counts.cells if cell.value is not None for name in cell.source_rows}
    grids = tuple(table for table in validate_receipt(receipt)[1] if table.rows)
    if not grids:
        return
    for row in review.rows:
        place = _place(number, row.origin, word)
        if f"{reference}#{row.key}" in counted:
            yield _Claim(place, STANDS, "work_orders", grids, "Counted in the month-by-month work orders.")
        elif row.work_date and not {row.work_date[:7], row.completed_date[:7]} & set(months):
            yield _Claim(place, LEFT_OUT, reason="Both dates are outside the twelve months this report shows.")


def _training(draft, value, source):
    """Sessions and yearly requirements, once their review was inserted."""
    from app import monthly_report_training as training, monthly_report_training_review_flow as flow
    from app.monthly_report_training_import import report_row
    flow.validate(draft, value)
    published = value["published"]
    if not published or published["decision"] not in {
            flow.revision((value["record"], value["history"], carried)) for carried in (False, True)}:
        return
    review, history = flow._selected_review(draft, value)
    word, number = source.suffix == ".docx", review.source.number
    past = Counter(history)
    past_table = (flow.history_reference(source.id, number), flow.history_columns(review))
    if review.kind == "events":
        reference, columns = training.EVENT_REF, training.EVENT_COLUMNS
    else:
        reference, columns = training.year_matrix_reference(draft.period.year), review.normalized_columns
    claims = [_rest(number)]
    for row in review.rows:
        place = _place(number, row.origin, word, header=1)
        if row.excluded and past[row.values] > 0 and row.key in value["history"]:
            past[row.values] -= 1
            proof = (*past_table, row.values, False)
        elif row.excluded:
            claims.append(_Claim(place, LEFT_OUT, reason="Left out in this file's row review."))
            continue
        else:
            proof = (reference, columns, report_row(review, row, draft.period.year), True)
        claims.append(_Claim(place, PRINTED, "training_summary", proof, "Reviewed row in the section's table."))
    yield claims


def _invoices(draft, source, content, texts):
    """Reviewed invoices of the Accounts Receivable status table."""
    from app import monthly_report_receivable_intake as intake
    from app.monthly_report_correction_targets import report_identity
    claims = []
    for text in texts:
        if f'"kind":"{intake.KIND}"' not in text:
            continue
        try:
            receipt = intake.decoded(text)
        except ValueError:
            continue
        number = receipt["table_number"]
        if (receipt["report"] != report_identity(draft) or receipt["source_id"] != source.id
                or receipt["source_sha256"] != source.sha256 or number > len(content.tables)
                or [list(row) for row in content.tables[number - 1].rows] != [row["cells"] for row in receipt["rows"]]):
            continue
        link = intake._RECEIPT_LINK + intake._digest(receipt)
        claims.extend(_Claim((number, index), PRINTED, "accounts_receivable", (link, (), tuple(row), False),
                             "Reviewed invoice in the section's table.")
                      for index, row in enumerate(receipt["output_rows"], 1))
    return tuple(claims)


def _readings(draft, source, content):
    """Inspection readings: the review decided every row of the tables it read."""
    from app.monthly_report_inspection_review import workbook_row_decisions
    section, decisions = workbook_row_decisions(draft, source, content)
    return tuple(_Claim(place, STANDS, section, (), "Reviewed inspection reading at this place in the workbook.")
                 if included else
                 _Claim(place, STANDS, "", (), "The inspection review used another reading or left this one out.")
                 for place, included in sorted(decisions.items()))
