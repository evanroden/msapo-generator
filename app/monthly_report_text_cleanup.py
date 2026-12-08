"""Quiet cleanup of template leftovers and unsupported characters (zero-warning rule).

Applies to directly typed (non-AI, not omitted) block text, table cells and picture
captions. The saved report is not edited: preflight and the generated document see
the cleaned text, so the check never fires and the output never carries the problem.

* Unsupported control characters (the ones the Word writer cannot store) are removed.
* A line that is plainly an unfilled template instruction is removed. Only phrases
  that cannot be real report wording are covered; generic ones ("should include",
  "Lunch/Learn") stay as blocking checks because deleting them could lose content.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

INVALID_CHARS = re.compile(r"[\x00-\x08\x0e-\x1b\x1f\ud800-\udfff\ufffe\uffff]")
TEMPLATE_LINE_PHRASES = ("Example:", "Author: Name", "Insert image", "Month Year", "X Hours", "CM/PM Pics", "Team Pics")
_TEMPLATE = re.compile(
    "|".join(r"(?<!\w)" + r"\s+".join(re.escape(w) for w in p.split()) + r"(?!\w)" for p in TEMPLATE_LINE_PHRASES),
    re.IGNORECASE)


def clean_characters(text: str) -> str:
    return INVALID_CHARS.sub("", text) if text else text


def clean_template_lines(text: str) -> str:
    if not text or not _TEMPLATE.search(text):
        return text
    kept = [line for line in text.splitlines(keepends=True) if not _TEMPLATE.search(line)]
    return "".join(kept)


def _text(value: str) -> str:
    return clean_template_lines(clean_characters(value))


def _block(block):
    if block.source == "Omit" or block.ai_written or block.ai_paragraphs:
        return block
    text = _text(block.text)
    rows = tuple(tuple(clean_characters(cell) for cell in row) for row in block.rows)
    captions = tuple(clean_characters(c) for c in block.asset_captions)
    tables = tuple(replace(t, rows=tuple(tuple(clean_characters(cell) for cell in row) for row in t.rows))
                   for t in block.extra_tables)
    if (text, rows, captions, tables) == (block.text, block.rows, block.asset_captions, block.extra_tables):
        return block
    return replace(block, text=text, rows=rows, asset_captions=captions, extra_tables=tables,
                   reviewed_fingerprint="", client_reviewed_fingerprint="")


@dataclass(frozen=True)
class CleanupSummary:
    blocks: int = 0

    @property
    def note(self) -> str:
        return "" if not self.blocks else (
            f"Cleaned up template text and unsupported characters in {self.blocks} "
            f"item{'s' if self.blocks != 1 else ''} for you.")


def clean_draft(draft):
    changed = 0
    blocks = []
    for block in draft.blocks:
        new = _block(block)
        changed += new is not block
        blocks.append(new)
    if not changed:
        return draft, CleanupSummary()
    return replace(draft, blocks=tuple(blocks)), CleanupSummary(changed)
