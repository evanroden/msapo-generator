"""Suggest the reporting month from the files a person added.

A notice can be shown when every file names the same single month. The
selected report period does not change on the strength of filename evidence.
"""
from __future__ import annotations

import calendar
from datetime import date
import re

from app.monthly_report_start_import import mentioned_periods

_ABBREVIATIONS = {calendar.month_abbr[m].casefold(): m for m in range(1, 13)} | {"sept": 9}
_NAMES = {calendar.month_name[m].casefold(): m for m in range(1, 13)}
_WORD = "|".join(sorted({*_ABBREVIATIONS, *_NAMES}, key=len, reverse=True))
_FULL_NAMED_DATE = re.compile(
    rf"(?<![A-Za-z])(?P<name>{_WORD})[\s._-]+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
    r"[,\s._-]+(?P<year>20\d{2})(?!\d)", re.I,
)
_NAME_YEAR = re.compile(rf"(?<![A-Za-z])({_WORD})[\s._\-]*(20\d{{2}}|\d{{2}})(?!\d)", re.I)
_NUM_YEAR = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])[\s._\-](20\d{2})(?!\d)")
_YEAR_NUM = re.compile(r"(?<!\d)(20\d{2})[\s._\-](0[1-9]|1[0-2])(?!\d)")


def periods_in_name(filename: str) -> set[tuple[int, int]]:
    """Months a file name states: Nov26, Nov 2026, November_2026, 11-2026, 2026-11."""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    found = set()
    # Consume the complete named date first: the day is neither a short
    # year ("Nov-14-2026") nor a numeric month ("Nov-03-2026").
    matches = tuple(_FULL_NAMED_DATE.finditer(stem))
    for match in matches:
        year = int(match["year"])
        month = (_NAMES | _ABBREVIATIONS)[match["name"].casefold()]
        try:
            date(year, month, int(match["day"]))
        except ValueError:
            continue
        found.add((year, month))
    stem = _FULL_NAMED_DATE.sub(" ", stem)
    for match in _NAME_YEAR.finditer(stem):
        year = int(match[2])
        found.add((year + 2000 if year < 100 else year, (_NAMES | _ABBREVIATIONS)[match[1].casefold()]))
    found.update((int(m[2]), int(m[1])) for m in _NUM_YEAR.finditer(stem))
    found.update((int(m[1]), int(m[2])) for m in _YEAR_NUM.finditer(stem))
    return found


def file_period(filename: str, text: str = ""):
    """The one month a file names, or None when it names none or several."""
    periods = periods_in_name(filename) | mentioned_periods(text or "")
    return next(iter(periods)) if len(periods) == 1 else None


def infer_period(files):
    """files: iterable of (filename, text). Return (year, month) when every file
    names the same single month, else None."""
    found = {file_period(name, text) for name, text in files}
    if not found or None in found or len(found) != 1:
        return None
    return next(iter(found))


def content_files(contents):
    return tuple((c.source.filename, "\n".join(c.source.page_texts)) for c in contents)
