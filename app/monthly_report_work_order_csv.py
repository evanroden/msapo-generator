"""Deterministic, provenance-linked metrics from explicit work-order CSV/XLSX rows.

Never infer complete monthly CMMS coverage or site allocation from a bare
filename. Only unambiguous status, identity and dated source rows contribute.
"""
from dataclasses import dataclass
from datetime import date, datetime
import re

from app.monthly_report_sources import SourceContent, source_reference
from app.monthly_report_cross_source_conflicts import work_order_identity
from app.monthly_report_model import ReportPeriod, ReportProfile
from app.monthly_report_work_order_normalized import source_header_positions


@dataclass(frozen=True)
class WorkOrderEvidence:
    source_id: str
    filename: str
    reference: str
    text: str
    total: int
    completed: int
    open: int
    rows: tuple[tuple[str, str, str], ...]
    needs_site_confirmation: bool
    notices: tuple[str, ...] = ()
    legacy_text: str = ""
    date_column: str = ""


_HEADERS = {
    "identity": {"workorder", "workordernumber", "workorderid", "wonumber", "wo", "woid", "id"},
    "status": {"status", "workorderstatus", "state", "currentstatus"},
    "date": {"date", "workdate", "receiveddate", "datereceived",
             "reporteddate", "servicedate", "eventdate"},
    "facility": {"facility", "site", "location", "building", "hospital"},
}
_COMPLETE = {"completed", "complete", "closed", "finished", "done"}
_OPEN = {"open", "pending", "inprogress", "notstarted", "unresolved", "awaitingparts"}


def _name(value):
    return re.sub(r"[^a-z0-9]", "", str(value).casefold())


def _column_positions(columns, kind):
    return source_header_positions(columns, _HEADERS[kind])

def _column(columns, kind):
    positions = _column_positions(columns, kind)
    return positions[0] if len(positions) == 1 else None


def requires_work_order_column_mapping(content: SourceContent) -> bool:
    """Hold ambiguous CMMS records out of generic Activity, not just totals."""
    if content.source.suffix not in (".csv", ".xlsx"):
        return False
    from app.monthly_report_sources import _csv_first_row_is_data
    return any(
        (
            content.source.suffix == ".csv" and table.rows
            and all(title == f"Column {index + 1}"
                    for index, title in enumerate(table.columns))
            and _csv_first_row_is_data(table.rows[0])
        ) or (
            all(_column_positions(table.columns, kind) for kind in
                ("identity", "status", "date"))
            and any(len(_column_positions(table.columns, kind)) > 1
                    for kind in ("identity", "status", "date", "facility"))
        )
        for table in content.tables
    )


def _date(value):
    for fmt in ("%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S",
                "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.strptime(value.strip(), fmt).date()
        except ValueError:
            continue
    return None


def is_work_order_source(content: SourceContent) -> bool:
    # Duplicate or competing site aliases cannot silently select a site.
    return (content.source.suffix in (".csv", ".xlsx")
            and not requires_work_order_column_mapping(content)
            and any(not table.hidden and all(_column(table.columns, kind) is not None
                        for kind in ("identity", "status", "date"))
                    for table in content.tables))


def _joined(titles, word):
    return f" {word} ".join(filter(None, (", ".join(titles[:-1]), titles[-1])))


def work_order_evidence(content: SourceContent, period: ReportPeriod,
                        profile: ReportProfile) -> tuple[WorkOrderEvidence, ...]:
    if content.source.suffix not in (".csv", ".xlsx") or requires_work_order_column_mapping(content):
        # Do not produce legacy totals while any work-order/site mapping is ambiguous.
        return ()
    output, counted = [], []
    sites = {}
    for facility_profile in profile.facilities:
        for label in (facility_profile.key, facility_profile.title, *facility_profile.aliases):
            # CSV normalization removes punctuation, unlike profile validation.
            # Distinct valid aliases can therefore collide here. Do not choose
            # whichever selected facility happened to be visited last.
            normalized = _name(label)
            if normalized:
                sites.setdefault(normalized, set()).add(facility_profile.key)
    for number, table in enumerate(content.tables, 1):
        if table.hidden:
            continue  # A hidden sheet is never an automatic counted work order.
        wo, status, dated = (_column(table.columns, kind)
                             for kind in ("identity", "status", "date"))
        if None in (wo, status, dated):
            continue
        facility = _column(table.columns, "facility")
        if len(table.rows) > 20000:
            continue  # existing upload limits should reject oversized tables
        observations, notices = {}, []
        conflicts = set()
        unrecognized = outside_sites = ambiguous_sites = undated = 0
        for row in table.rows:
            def cell(index):
                return str(row[index]).strip() if index is not None and index < len(row) else ""
            identity = cell(wo)
            state = _name(cell(status))
            when = _date(cell(dated))
            if not identity or state not in _COMPLETE | _OPEN:
                unrecognized += 1
                continue
            if when is None:
                undated += 1
                continue
            if (when.year, when.month) != (period.year, period.month):
                continue
            site_key = ""
            if facility is not None:
                matches = sites.get(_name(cell(facility)), set())
                if not matches:
                    outside_sites += 1
                    continue
                if len(matches) != 1:
                    ambiguous_sites += 1
                    continue
                site_key = next(iter(matches))
            # A CMMS may number orders independently at each site. Keep the
            # same-site duplicate/conflict rules without collapsing siblings
            # from another selected site. Missing site retains one unassigned
            # cohort and still requires explicit site confirmation below.
            # Different case at the same site is an ambiguous duplicate,
            # not a new work order. Retain the literal ID in each recorded
            # value so conflicting source spellings cannot pick a winner.
            scoped_identity = work_order_identity(site_key, identity)
            value = (identity, when.isoformat(), "Completed" if state in _COMPLETE else "Open")
            if scoped_identity in observations and observations[scoped_identity][0] != value:
                # Differing case, date, or status is ambiguous; do not pick a winner.
                # Identical observations remain one order in this legacy summary.
                conflicts.add(scoped_identity)
            else:
                observations[scoped_identity] = (value, site_key)
        for identity in conflicts:
            observations.pop(identity, None)
        if unrecognized:
            notices.append(f"{unrecognized} rows had an unrecognized status or missing work-order ID.")
        if undated:
            notices.append(f"{undated} rows had an unrecognized or missing date.")
        if outside_sites:
            notices.append(f"{outside_sites} source rows did not match the selected sites and were excluded.")
        if ambiguous_sites:
            notices.append(f"{ambiguous_sites} source rows had an ambiguous site label and were excluded.")
        if conflicts:
            notices.append(f"{len(conflicts)} work-order identities conflicted and were excluded.")
        if not observations:
            continue
        counted.append((number, table, dated, facility, observations, tuple(notices)))
    # One workbook can keep each site on its own worksheet. Decide which sites
    # have counted rows across the whole upload before any sheet says one is
    # missing.
    upload_sites = {site_key for *_, observations, _ in counted
                    for _, site_key in observations.values() if site_key}
    for number, table, dated, facility, observations, notices in counted:
        rows = tuple(sorted((value for value, _ in observations.values()),
                            key=lambda v: (v[1], v[0])))
        table_sites = {site_key for _, site_key in observations.values() if site_key}
        completed = sum(row[2] == "Completed" for row in rows)
        opened = sum(row[2] == "Open" for row in rows)
        total = len(rows)
        pct = f"{completed / total * 100:.1f}"
        label = f"{period.label} work orders in the uploaded {content.source.filename}"
        legacy_text = (f"{label}: {total} total, {completed} completed, {opened} open; "
                       f"{pct}% of these recorded work orders completed.")
        text = (f"{label}: {total} total, {completed} completed, {opened} open "
                f"according to the statuses recorded in the file ({pct}% marked completed). "
                f"Rows are selected using {table.columns[dated]}; a completed status does not "
                "establish when the work was completed. Counts cover matching uploaded rows only.")
        if facility is not None and len(profile.facilities) > 1:
            # A combined-site report must not let one site's rows read as the
            # whole report, and missing rows are never a confirmed zero.
            # "Counted" also stays true when a site's rows were held back,
            # hidden or had no site.
            elsewhere = [site.title for site in profile.facilities
                         if site.key in upload_sites - table_sites]
            missing = [site.title for site in profile.facilities
                       if site.key not in upload_sites]
            if elsewhere:
                text += (f" Rows for {_joined(elsewhere, 'and')} are on another worksheet "
                         "of this file and are counted separately.")
            if missing:
                subject = "that site's activity is" if len(missing) == 1 \
                    else "those sites' activity is"
                text += (f" No matching rows were counted for {_joined(missing, 'or')} "
                         f"from this upload; {subject} incomplete, not confirmed zero.")
        output.append(WorkOrderEvidence(content.source.id, content.source.filename,
            source_reference(content.source, number), text, total, completed, opened,
            rows, facility is None, notices, legacy_text, table.columns[dated]))
    return tuple(output)
