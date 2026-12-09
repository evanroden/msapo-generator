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


def roll_block_labels(block, source: ReportPeriod, target: ReportPeriod):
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
