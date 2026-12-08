#!/usr/bin/env python3
"""Extract private candidates, not approved settings, from two local JDE workbooks."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys

from openpyxl import load_workbook

from app.expense_coding import COMPONENT, JOB_ID


def _text(cell):
    # Do not rely on cached formulas, macros, links, date or float conversions.
    if cell.data_type in {"f", "e", "b", "d"}:
        return ""
    value = cell.value
    if type(value) is int:
        raw = str(value)
        fmt = cell.number_format
        return raw.zfill(len(fmt)) if re.fullmatch(r"0{2,16}", fmt) else raw
    return value.strip() if isinstance(value, str) else ""


def extract(active_path, setup_path):
    active = load_workbook(active_path, read_only=True, data_only=False, keep_links=False, keep_vba=False)
    try:
        setup = load_workbook(setup_path, read_only=True, data_only=False, keep_links=False, keep_vba=False)
        try:
            return _candidates(active, setup)
        finally:
            setup.close()
    finally:
        active.close()


def _candidates(active, setup):
    active_rows = []
    development = []
    work = []
    rejected = Counter()
    rows = enumerate(active["Active Jobs"].iter_rows(min_row=2, min_col=2, max_col=8), 2)
    for row, cells in rows:
        project, site, job, _, _, _, travel = map(_text, cells)
        if not any((project, site, job)):
            continue
        if not project or not site or not JOB_ID.fullmatch(job):
            rejected["active row without usable project/site/job"] += 1
            continue
        entry = {"row": row, "project": project, "site": site, "job_id": job}
        if travel:
            fields = travel.split(".")
            if len(fields) == 3 and fields[0] == job and all(COMPONENT.fullmatch(x) for x in fields[1:]):
                entry["travel_candidate"] = {"object_candidate": fields[1], "type_candidate": fields[2]}
            elif travel.upper() not in {"N/A", "NA", "NONE"}:
                rejected["travel coding not safely parsed"] += 1
        active_rows.append(entry)
    for row, cells in enumerate(active["Development Jobs"].iter_rows(min_row=2, min_col=2, max_col=3), 2):
        project, job = map(_text, cells)
        if project and JOB_ID.fullmatch(job):
            development.append({"row": row, "project": project, "job_id": job})
        elif project or job:
            rejected["development row without usable project/job"] += 1
    for row, cells in enumerate(setup["WBS"].iter_rows(min_row=6, min_col=1, max_col=4), 6):
        area, activity, _, description = map(_text, cells)
        if area and activity and description:
            work.append({"row": row, "area": area, "activity": activity, "description": description})
    return {
        "status": "CANDIDATES_ONLY_DO_NOT_DEPLOY",
        "active_jobs": active_rows,
        "development_jobs": development,
        "wbs_reference": work,
        "skipped_counts": dict(rejected),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("overhead_workbook", type=Path)
    parser.add_argument("setup_workbook", type=Path)
    parser.add_argument("private_output", type=Path)
    args = parser.parse_args(argv)
    try:
        result = extract(args.overhead_workbook, args.setup_workbook)
        # Do not overwrite existing reviewed settings. Contents are never printed.
        fd = os.open(args.private_output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    except (ValueError, OSError, KeyError):
        parser.exit(1, "Could not read the expected workbook tabs or create a new private output.\n")
    print("Private candidates written:", ", ".join(
        f"{len(result[k])} {k.replace('_', ' ')}"
        for k in ("active_jobs", "development_jobs", "wbs_reference")), file=sys.stderr)


if __name__ == "__main__":
    main()
