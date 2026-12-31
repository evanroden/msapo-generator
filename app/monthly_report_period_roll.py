"""Quiet, general auto-resolution of old-period wording after a starting-report import.

Limited to directly typed (non-AI) narrative text. Roll period *labels* forward. A bare month name or month/year that names the
   source report's own month ("October 2026", "Oct", "10/2026") becomes the new
   report month. Anything with a day number is a real event and is never edited.
Lines whose dates are all earlier than the report month are removed from the carried
text (owner decision 8 Dec): no prefix, no warning, no prompt. The removal reuses the
existing per-item "exclude" receipt, so a repeat import of the same file does not
bring them back and the explicit Undo still works. Lines with future, invalid or
priced wording, and lines mixing earlier and current dates, are left for the normal
one-tap review.

No client content, no site-specific rules. Source bytes and evidence are untouched.
"""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace

from app.monthly_report_asset_review import preserve_asset_reviews
from app.monthly_report_content_policy import contains_price
from app.monthly_report_model import ReportDraft, ReportPeriod

SKIP_KEYS = frozenset({"report_identity", "footer", "footer_text", "contact_matrix", "subcontractor_matrix"})
_NAMES = {calendar.month_name[i].casefold(): i for i in range(1, 13)}
_NAMES.update({calendar.month_abbr[i].casefold(): i for i in range(1, 13)})
_NAMES["sept"] = 9
_MONTH = re.compile(
    r"\b(" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\b(\.?)(?!\s+\d{1,2}(?!\d))(?:(\s+)(\d{4})(?!\d))?",
    re.IGNORECASE)
_MONTH_YEAR = re.compile(r"(?<![\w/\\.-])(\d{1,2})/((?:19|20|21)\d{2})(?![\w/\\-]|\.\d)")
_SINCE = re.compile(r"\bsince\s+$", re.IGNORECASE)
_STRUCTURAL_LABEL = re.compile(
    r"([ \t]*(?:(?:(?:monthly )?report|summary) for[ \t]+|"
    r"(?:reporting period|reporting month):[ \t]*))"
    r"(?:(?P<name>" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\b"
    r"(?P<dot>\.(?=[ \t]+\d{4}))?(?:(?P<space>[ \t]+)(?P<year>\d{4}))?"
    r"|(?P<number>\d{1,2})/(?P<compact_year>(?:19|20|21)\d{2}))"
    r"(?P<tail>\.?[ \t]*)", re.IGNORECASE)


def previous_period(period: ReportPeriod) -> ReportPeriod:
    return ReportPeriod(period.year - 1, 12) if period.month == 1 else ReportPeriod(period.year, period.month - 1)


def roll_period_labels(text: str, source: ReportPeriod | None, target: ReportPeriod) -> str:
    if source is None or (source.year, source.month) >= (target.year, target.month):
        return text

    def roll(line):
        content = line.rstrip("\r\n")
        match = _STRUCTURAL_LABEL.fullmatch(content)
        if not match:
            return line
        word = match["name"]
        if word:
            if (_NAMES[word.casefold()] != source.month or
                    (match["year"] and int(match["year"]) != source.year)):
                return line
            full = word.casefold() == calendar.month_name[source.month].casefold()
            label = calendar.month_name[target.month] if full else calendar.month_abbr[target.month]
            if word.isupper():
                label = label.upper()
            elif word.islower():
                label = label.lower()
            label += match["dot"] or ""
            # A month-only heading must remain unambiguous across New Year.
            if match["year"] or source.year != target.year:
                label += (match["space"] or " ") + str(target.year)
        else:
            if (int(match["number"]), int(match["compact_year"])) != (source.month, source.year):
                return line
            label = f'{str(target.month).zfill(len(match["number"]))}/{target.year}'
        return match[1] + label + match["tail"] + line[len(content):]

    return "".join(map(roll, text.splitlines(keepends=True)))


def _manual(block):
    return block.source != "Omit" and not block.ai_written and not block.ai_paragraphs


# Sections that describe one month's activity. On a month roll their prior-month
# content is dropped (nothing in a report is historical); standing sections such
# as contacts, org chart, proposals and capital lists carry untouched.
DATED_KEYS = frozenset({
    "work_orders", "activity_summary", "improvements", "utility_analysis", "mbcx_status",
    "service_calls", "water_monthly_update", "equipment_issues", "training_summary"})
CLEARED = "period-clear:v1:"


def names_prior_month(text: str, period: ReportPeriod) -> bool:
    """True when a bare month name in the text is the month before the report's."""
    prior = previous_period(period)
    for match in _MONTH.finditer(text):
        word = match[1].casefold()
        if word in ("may", "march") and not match[4]:
            continue
        if _SINCE.search(text[max(0, match.start() - 12):match.start()]):
            continue
        if _NAMES[word] == prior.month and (not match[4] or int(match[4]) == prior.year):
            return True
    return False


def _clear_record(block, period):
    from base64 import urlsafe_b64encode
    import json
    value = {"period": period.key, "text": block.text or "\n".join(p.text for p in block.ai_paragraphs)}
    return CLEARED + urlsafe_b64encode(json.dumps(value, ensure_ascii=False).encode()).decode()


def cleared_text(block, period) -> str:
    """Original wording of a block cleared by the roll, for the explicit Undo."""
    from base64 import urlsafe_b64decode
    import json
    for ref in reversed(block.references):
        if ref.startswith(CLEARED):
            try:
                value = json.loads(urlsafe_b64decode(ref[len(CLEARED):]))
            except (ValueError, TypeError, UnicodeError):
                continue
            if value.get("period") == period.key:
                return value.get("text", "")
    return ""


def was_cleared(block, period) -> bool:
    return bool(cleared_text(block, period))


def roll_placeholder(block, period: ReportPeriod) -> str:
    """Quiet note for a dated section the roll emptied and the person has not refilled."""
    if block.key not in DATED_KEYS or block.text.strip() or block.rows or block.asset_hashes:
        return ""
    emptied = was_cleared(block, period) or any(
        r.startswith("period-item:v1:") for r in block.references) and not block.ai_paragraphs
    return f"No {calendar.month_name[period.month]} entry yet." if emptied else ""


def restore_cleared(block, period: ReportPeriod):
    """The block with the roll's cleared text put back as typed text, or None when nothing was cleared."""
    text = cleared_text(block, period)
    if not text or block.text.strip():
        return None
    refs = tuple(r for r in block.references if not r.startswith(CLEARED))
    return preserve_asset_reviews(block, replace(
        block, text=text, references=refs, reviewed_fingerprint="", client_reviewed_fingerprint=""))


def _paragraph_text(block) -> str:
    return block.text or "\n".join(getattr(p, "text", "") for p in block.ai_paragraphs)


def clear_dated_ai_block(block, period: ReportPeriod):
    """AI-written dated block naming an earlier period: cleared whole, with a receipt."""
    from app.monthly_report_checks import stale_period_mentions
    if block.key not in DATED_KEYS or block.source == "Omit" or not (block.ai_written or block.ai_paragraphs):
        return block
    text = _paragraph_text(block)
    if not text or not (names_prior_month(text, period) or stale_period_mentions(text, period.year, period.month)):
        return block
    return preserve_asset_reviews(block, replace(
        block, text="", ai_written=False, ai_paragraphs=(), ai_evidence_fingerprint="",
        references=tuple(dict.fromkeys((*block.references, _clear_record(block, period)))),
        reviewed_fingerprint="", client_reviewed_fingerprint=""))


def drop_prior_month_rows(block, period: ReportPeriod):
    """Table rows of a dated section whose dates are all earlier than the report month."""
    from app.monthly_report_checks import stale_period_mentions
    from app.monthly_report_period_items import historical_allowed
    if block.key not in DATED_KEYS or not block.rows or block.source == "Omit":
        return block
    kept = tuple(row for row in block.rows
                 if not (stale_period_mentions(" ".join(row), period.year, period.month)
                         and historical_allowed(" ".join(row), period)))
    return block if len(kept) == len(block.rows) else preserve_asset_reviews(
        block, replace(block, rows=kept, reviewed_fingerprint="", client_reviewed_fingerprint=""))


def _references_registered_asset(caption: str, facility_keys) -> bool:
    """True when a caption positively names registered equipment of the report's sites.

    Such a photo documents the asset itself, not this month's work: it is an
    asset reference photo and stays in its section, dated or not. A wrong or
    invented tag resolves to nothing, so progress photos are never kept by a
    coincidental word.
    """
    if not caption:
        return False
    from app.assets import guess_asset_id
    return any(guess_asset_id(caption, key) for key in facility_keys)


def drop_prior_month_photos(block, period: ReportPeriod, facility_keys=()):
    """Progress photos and monthly attachments leave the roll; pinned and asset
    reference photos stay.

    Photos in one-month-activity sections (DATED_KEYS) are that month's work:
    they clear whether or not their caption is dated. Pinned artwork (cover and
    brand images, workflow and org-chart pages) and photos in every other
    section stay, dated or not, and inside a dated section a caption that
    positively names registered equipment marks an asset reference photo, which
    also stays. Captions with money wording always stay for normal review. The
    saved originals remain in the library."""
    from app.monthly_report_saved_pictures_ui import remove_saved_picture
    if block.source == "Omit" or not block.asset_captions or block.key in SKIP_KEYS:
        return block
    if block.key not in DATED_KEYS:
        return block
    for index in reversed(range(min(len(block.asset_captions), len(block.asset_hashes)))):
        caption = block.asset_captions[index]
        if not caption or contains_price(caption):
            continue
        if _references_registered_asset(caption, facility_keys):
            continue
        block = remove_saved_picture(block, index)
    return block


def _rolled_none_cell(text, source: ReportPeriod, target: ReportPeriod):
    """Move a "No <month year> ... included" placeholder to the new month.

    Only a whole-cell sentence that starts with "No" and names exactly the
    source month is rolled (for example "No October 2026 Priority Zero
    recommendations are included in this report."). Facts with a day, other
    months or several months stay as written.
    """
    from app.monthly_report_start_import import mentioned_periods
    if (not isinstance(text, str) or not re.match(r"\s*no\b", text, re.IGNORECASE)
            or len(text) > 240 or mentioned_periods(text) != {(source.year, source.month)}
            or not _NOTHING_INCLUDED.search(text) or _DAY_DATE.search(text)):
        return None
    changed, count = _NONE_MONTH.subn(
        lambda m: m[0] if (_NAMES[m["name"].casefold()], int(m["year"])) != (source.month, source.year)
        else calendar.month_name[target.month] + m["space"] + str(target.year), text)
    return changed if count and changed != text else None


# Only the "nothing is included this month" placeholder rolls; a finding
# such as "No deficiencies were found on 15 October 2026" or "No October
# 2026 recommendations were approved" is a dated fact and stays as written.
_NOTHING_INCLUDED = re.compile(
    r"\b(?:are|is|were|was)\s+(?:not\s+)?included\b|\bto report\b|\bthis (?:month|period)\b|\bat this time\b",
    re.IGNORECASE)
_DAY_DATE = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\b"
    r"|\b(?:" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\.?\s+\d{1,2}(?:st|nd|rd|th)?\b(?!\d)"
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b|\b20\d{2}-\d{2}-\d{2}\b", re.IGNORECASE)


_NONE_MONTH = re.compile(
    r"\b(?P<name>" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\.?(?P<space>\s+)(?P<year>20\d{2})\b",
    re.IGNORECASE)


def roll_none_rows(block, source: ReportPeriod | None, target: ReportPeriod):
    """Carry a month-specific "nothing this month" table row into the new month.

    A starting report's empty Capital Renewal table often says, for example,
    "No October 2026 ... recommendations are included in this report."
    Copied unchanged into November it is wrong (#1780). The row rolls only
    when it is the sole text in its row; any listed item keeps its wording.
    """
    if source is None or (source.year, source.month) >= (target.year, target.month) or block.source == "Omit":
        return block

    def roll_rows(rows):
        result, changed = [], False
        for row in rows:
            filled = [i for i, cell in enumerate(row) if str(cell or "").strip()]
            new = _rolled_none_cell(row[filled[0]], source, target) if len(filled) == 1 else None
            if new is None:
                result.append(row)
                continue
            cells = list(row)
            cells[filled[0]] = new
            result.append(type(row)(cells) if isinstance(row, (list, tuple)) else row)
            changed = True
        return tuple(result), changed

    rows, any_changed = roll_rows(block.rows)
    tables = []
    for table in block.extra_tables:
        table_rows, changed = roll_rows(table.rows)
        tables.append(replace(table, rows=table_rows) if changed else table)
        any_changed = any_changed or changed
    if not any_changed:
        return block
    return preserve_asset_reviews(block, replace(block, rows=rows, extra_tables=tuple(tables),
                                                 reviewed_fingerprint="", client_reviewed_fingerprint=""))


def roll_block_labels(block, source: ReportPeriod | None, target: ReportPeriod):
    # Only whole-line structural labels roll (see roll_period_labels), so
    # dated sections keep their facts while their headings move forward.
    if block.key not in SKIP_KEYS and _manual(block):
        block = roll_none_rows(block, source, target)
    if block.key in SKIP_KEYS or not _manual(block) or not block.text:
        return block
    text = roll_period_labels(block.text, source, target)
    if text == block.text:
        return block
    return preserve_asset_reviews(block, replace(block, text=text, reviewed_fingerprint="",
                                                 client_reviewed_fingerprint=""))



def _valid_named_dates(text: str) -> bool:
    """False when a day number beside a month name is not a real date.

    Malformed dates need a person's review, never a silent drop.
    """
    from datetime import date as _date
    for match in _MONTH.finditer(text):
        month = _NAMES[match[1].casefold()]
        year = int(match[4]) if match[4] else 2000
        before = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?[ \t]+$", text[:match.start()], re.I)
        after = re.search(r"\s+(\d{1,2})(?!\d)", text[match.end():])
        for found in (before, after):
            if found:
                try:
                    _date(year, month, int(found[1]))
                except ValueError:
                    return False
    return True


def drop_earlier_dated_items(block, period: ReportPeriod, sources=(), *, retained=None, source_period=None,
                             drop_prior_month_names=False, keep_trailing_newline_state=False):
    from app.monthly_report_period_items import exclude_line, historical_allowed, is_historical, restored_texts

    if block.key in SKIP_KEYS or not _manual(block):
        return block
    # Exact wordings the person deliberately restored are never auto-removed.
    restored = restored_texts(block, period)
    retained_lines = set(retained.text.splitlines()) if retained is not None else set()
    lines = block.text.splitlines()
    for index in reversed(range(len(lines))):
        line = lines[index]
        if line in restored:
            continue
        if (historical_allowed(line, period, imported=True, source_period=source_period)
                and not is_historical(block, line, period, sources)):
            # A matching line already in the editor's draft belongs to the
            # editor. Removing its incoming duplicate must not suppress it.
            block = exclude_line(block, period, index, record=line not in retained_lines,
                                 keep_trailing_newline_state=keep_trailing_newline_state)
    # On a carried-draft roll, dated sections also drop bare prior-month
    # lines the stale-date scanner does not flag (December to January);
    # nothing in a report is historical. Imported projections keep yearless
    # wording unless its source month is established, so they skip this.
    if drop_prior_month_names and block.key in DATED_KEYS and block.text:
        from app.monthly_report_period_items import pending_items, resolve_item
        for line in block.text.splitlines():
            if (line.strip() and line not in restored and names_prior_month(line, period)
                    and not contains_price(line) and _valid_named_dates(line)):
                block = resolve_item(block, period, block.text.splitlines().index(line), "exclude",
                                     expected_fingerprint=block.fingerprint, sources=sources) \
                    if any(i.text == line for i in pending_items(block, period, sources)) \
                    else _drop_line(block, period, line)
    # A "Historical context:" marker from an older version is never shown.
    from app.monthly_report_period_items import HISTORICAL
    if HISTORICAL in block.text:
        text = "".join(line.removeprefix(HISTORICAL) for line in block.text.splitlines(keepends=True))
        if text != block.text:  # a phrase in the middle of a line is left alone
            block = preserve_asset_reviews(block, replace(block, text=text, reviewed_fingerprint="",
                                                          client_reviewed_fingerprint=""))
    return block


def _drop_line(block, period, line):
    """Exclude one prior-month line the stale-date scanner does not flag (December to January)."""
    from app.monthly_report_period_items import _record
    lines = block.text.splitlines(keepends=True)
    index = next(i for i, text in enumerate(lines) if text.rstrip("\r\n") == line)
    del lines[index]
    # A removed paragraph takes one blank separator with it; leaving the
    # separator behind would show an empty gap in the report.
    if index < len(lines) and not lines[index].strip():
        del lines[index]
    elif index > 0 and not lines[index - 1].strip():
        del lines[index - 1]
    record = _record({"period": period.key, "action": "exclude", "text": line,
                      "remaining": sum(t.rstrip("\r\n") == line for t in lines)})
    text = "".join(lines)
    if not block.text.endswith("\n"):
        text = text.rstrip("\n")
    return preserve_asset_reviews(block, replace(
        block, text=text, references=tuple(dict.fromkeys((*block.references, record))),
        reviewed_fingerprint="", client_reviewed_fingerprint=""))


@dataclass(frozen=True)
class RollSummary:
    rolled_blocks: int = 0
    dropped_blocks: int = 0

    @property
    def note(self) -> str:
        total = self.rolled_blocks + self.dropped_blocks
        return "" if not total else (
            f"Updated old month references in {total} item{'s' if total != 1 else ''} for you.")


def auto_roll_period_references(draft: ReportDraft, source: ReportPeriod | None = None) -> tuple[ReportDraft, RollSummary]:
    source = source or previous_period(draft.period)
    rolled = dropped = 0
    blocks = []
    for block in draft.blocks:
        new = roll_block_labels(block, source, draft.period)
        rolled += new is not block
        again = drop_earlier_dated_items(new, draft.period, draft.sources, source_period=source,
                                         drop_prior_month_names=True)
        again = drop_prior_month_rows(clear_dated_ai_block(again, draft.period), draft.period)
        again = drop_prior_month_photos(again, draft.period,
                                        tuple(f.key for f in draft.profile.facilities))
        dropped += again is not new
        blocks.append(again)
    return replace(draft, blocks=tuple(blocks)), RollSummary(rolled, dropped)


def auto_roll_imported_blocks(draft: ReportDraft, keys, source: ReportPeriod | None = None) -> ReportDraft:
    """Run the auto-roll only on blocks that came from the imported report."""
    keys = frozenset(keys)
    kept = tuple(b for b in draft.blocks if b.key in keys)
    rolled, _ = auto_roll_period_references(replace(draft, blocks=kept), source)
    done = {b.key: b for b in rolled.blocks}
    return replace(draft, blocks=tuple(done.get(b.key, b) for b in draft.blocks))


# A Starting contribution is already stored under a content hash, original
# digest, selected sites and target month. Record an ambiguous cover choice
# only on its immutable receipt; never add these references to output blocks.
_COVER_CHOICE = "starting-cover-period:v1:"


def record_cover_period(draft, source_sha, period):
    if period is None:
        return draft
    blocks = list(draft.blocks)
    for index, block in enumerate(blocks):
        if block.key not in SKIP_KEYS and block.key != "cover_photo" and block.text and _manual(block):
            receipt = f"{_COVER_CHOICE}{source_sha}:{draft.period.key}:{block.fingerprint}:{period.key}"
            blocks[index] = replace(block, references=(*block.references, receipt))
            return replace(draft, blocks=tuple(blocks))
    return draft


def read_cover_period(draft, source_sha):
    if draft is None:
        return None, None
    for index, block in enumerate(draft.blocks):
        for ref in block.references:
            if not ref.startswith(_COVER_CHOICE):
                continue
            original = replace(block, references=tuple(r for r in block.references if r != ref))
            prefix = f"{_COVER_CHOICE}{source_sha}:{draft.period.key}:{original.fingerprint}:"
            if not ref.startswith(prefix) or not re.fullmatch(r"\d{4}-(?:0[1-9]|1[0-2])", ref[len(prefix):]):
                raise ValueError("The saved source-month choice no longer matches this original contribution.")
            period = ReportPeriod(*(int(part) for part in ref[len(prefix):].split("-")))
            return replace(draft, blocks=(*draft.blocks[:index], original, *draft.blocks[index + 1:])), period
    return draft, None


def merge_period_checked_import(existing, incoming, previous, *, source_period, verified, cover_choice_explicit,
                                previous_source_period=None, cover_periods=()):
    """Project each source review using the cover choice that produced it."""
    from app.monthly_report_start_replay import merge_starting_drafts

    def project(block, retained=None, *, period=source_period):
        result = drop_earlier_dated_items(
            roll_block_labels(block, period, incoming.period), incoming.period,
            incoming.sources, retained=retained, source_period=period)
        from app.monthly_report_capital_replacement import mark_carried
        return mark_carried(result, period, incoming.period, sections=incoming.sections)

    prior_projection = None
    if previous is not None and cover_periods:
        if previous_source_period is None:
            # A legacy receipt cannot tell which of conflicting cover titles
            # an operator selected. Refuse only if the choice changes a block.
            for block in previous.blocks:
                proposed = project(block)
                if any(project(block, period=period) != proposed for period in cover_periods):
                    raise ValueError("The earlier source-month choice was not recorded. Keep this report and "
                                     "correct the affected wording in its editor. The import did not change the saved report.")
        elif previous_source_period not in cover_periods:
            raise ValueError("The saved source month does not match this original cover.")
        elif previous_source_period != source_period:
            def prior_projection(block):
                return project(block, period=previous_source_period)

    return merge_starting_drafts(
        existing, incoming, previous, verified=verified, cover_choice_explicit=cover_choice_explicit,
        project_contribution=project, project_previous=prior_projection)
