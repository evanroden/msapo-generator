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


def previous_period(period: ReportPeriod) -> ReportPeriod:
    return ReportPeriod(period.year - 1, 12) if period.month == 1 else ReportPeriod(period.year, period.month - 1)


def roll_period_labels(text: str, source: ReportPeriod, target: ReportPeriod) -> str:
    if source == target:
        return text

    def month(match):
        word = match[1]
        if word.casefold() in ("may", "march") and not match[4]:
            return match[0]  # an ordinary word, not necessarily a month
        if _SINCE.search(text[max(0, match.start() - 12):match.start()]):
            return match[0]
        if _NAMES[word.casefold()] != source.month or (match[4] and int(match[4]) != source.year):
            return match[0]
        full = len(word) > 4 or word.casefold() == calendar.month_name[source.month].casefold()
        name = calendar.month_name[target.month] if full else calendar.month_abbr[target.month]
        if word.isupper():
            name = name.upper()
        elif word.islower():
            name = name.lower()
        out = name + match[2]
        return out + (match[3] + str(target.year) if match[4] else "")

    def compact(match):
        if (int(match[1]), int(match[2])) != (source.month, source.year):
            return match[0]
        if _SINCE.search(text[max(0, match.start() - 12):match.start()]):
            return match[0]
        return (f"{target.month:02d}" if len(match[1]) == 2 else str(target.month)) + f"/{target.year}"

    return _MONTH_YEAR.sub(compact, _MONTH.sub(month, text))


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


def roll_block_labels(block, source: ReportPeriod, target: ReportPeriod):
    if block.key in DATED_KEYS:
        return block  # prior-month wording is dropped there, never renamed
    if block.key in SKIP_KEYS or not _manual(block) or not block.text:
        return block
    text = roll_period_labels(block.text, source, target)
    if text == block.text:
        return block
    return preserve_asset_reviews(block, replace(block, text=text, reviewed_fingerprint="",
                                                 client_reviewed_fingerprint=""))


def drop_earlier_dated_items(block, period: ReportPeriod, sources=()):
    from app.monthly_report_period_items import pending_items, resolve_item, restored_texts
    if block.key in SKIP_KEYS:
        return block
    restored = restored_texts(block, period)
    if block.key in DATED_KEYS and _manual(block) and block.text:
        for line in block.text.splitlines():
            if (line.strip() and line not in restored and names_prior_month(line, period)
                    and not contains_price(line)):
                block = resolve_item(block, period, block.text.splitlines().index(line), "exclude",
                                     expected_fingerprint=block.fingerprint, sources=sources) \
                    if any(i.text == line for i in pending_items(block, period, sources)) \
                    else _drop_line(block, period, line)
    for _ in range(len(block.text.splitlines()) + 1):
        item = next((i for i in pending_items(block, period, sources)
                     if i.historical_allowed and i.text not in restored), None)
        if item is None:
            break
        block = resolve_item(block, period, item.index, "exclude",
                             expected_fingerprint=block.fingerprint, sources=sources)
    # A "Historical context:" marker from an older version is never shown.
    from app.monthly_report_period_items import HISTORICAL
    if _manual(block) and HISTORICAL in block.text:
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
        again = drop_earlier_dated_items(new, draft.period, draft.sources)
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
