"""Quiet, general auto-resolution of old-period wording after a starting-report import.

Limited to incoming, directly typed (non-AI) text. Roll only whole-line
report labels that match the month established by the source cover. A date
inside a sentence, a status as-of date, or a measured result is not a label.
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
_STRUCTURAL_LABEL = re.compile(
    r"([ \t]*(?:(?:(?:monthly )?report|summary) for[ \t]+|"
    r"(?:reporting period|reporting month):[ \t]*))"
    r"(?:(?P<name>" + "|".join(sorted(_NAMES, key=len, reverse=True)) + r")\b"
    r"(?P<dot>\.(?=[ \t]+\d{4}))?(?:(?P<space>[ \t]+)(?P<year>\d{4}))?"
    r"|(?P<number>\d{1,2})/(?P<compact_year>(?:19|20|21)\d{2}))"
    r"(?P<tail>\.?[ \t]*)", re.IGNORECASE)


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
                    (match["year"] and int(match["year"]) != source.year) or
                    (not match["year"] and word.casefold() in {"may", "march"})):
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


def roll_block_labels(block, source: ReportPeriod | None, target: ReportPeriod):
    if block.key in SKIP_KEYS or not _manual(block) or not block.text:
        return block
    text = roll_period_labels(block.text, source, target)
    if text == block.text:
        return block
    return preserve_asset_reviews(block, replace(block, text=text, reviewed_fingerprint="",
                                                 client_reviewed_fingerprint=""))


def drop_earlier_dated_items(block, period: ReportPeriod, sources=(), *, retained=None):
    from app.monthly_report_period_items import pending_items, resolve_item
    if block.key in SKIP_KEYS:
        return block
    retained_lines = set(retained.text.splitlines()) if retained is not None else set()
    for _ in range(len(block.text.splitlines()) + 1):
        item = next((i for i in pending_items(block, period, sources) if i.historical_allowed), None)
        if item is None:
            break
        before = block.references
        block = resolve_item(block, period, item.index, "exclude",
                             expected_fingerprint=block.fingerprint, sources=sources)
        if item.text in retained_lines:
            # The incoming copy is stale, but the same line already belongs
            # to the editor's report. No exclusion receipt may target it.
            block = preserve_asset_reviews(block, replace(block, references=before))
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
    """Normalize a draft made only of incoming contributions."""
    rolled = dropped = 0
    blocks = []
    for block in draft.blocks:
        new = roll_block_labels(block, source, draft.period)
        rolled += new is not block
        again = drop_earlier_dated_items(new, draft.period, draft.sources)
        dropped += again is not new
        blocks.append(again)
    return replace(draft, blocks=tuple(blocks)), RollSummary(rolled, dropped)


def merge_period_checked_import(existing, incoming, previous, *, source_period, verified, cover_choice_explicit):
    """Project incoming narrative only; keep the immutable replay receipt raw."""
    from app.monthly_report_start_replay import merge_starting_drafts

    def project(block, retained=None):
        return drop_earlier_dated_items(
            roll_block_labels(block, source_period, incoming.period), incoming.period,
            incoming.sources, retained=retained)

    return merge_starting_drafts(
        existing, incoming, previous, verified=verified, cover_choice_explicit=cover_choice_explicit,
        project_contribution=project)
