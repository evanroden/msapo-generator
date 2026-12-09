"""Quiet cleanup of template leftovers and unsupported characters (zero-warning rule).

Applies to directly typed (non-AI, not omitted) block text, table cells and picture
captions. The saved report is not edited: preflight and the generated document see
the cleaned text, so the check never fires and the output never carries the problem.

* Unsupported control characters (the ones the Word writer cannot store) are removed.
* A line that is plainly an unfilled template instruction is removed. Only complete
  known template lines are covered; ambiguous wording stays available to the
  existing preflight rather than being deleted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace

INVALID_CHARS = re.compile(r"[\x00-\x08\x0e-\x1b\x1f\ud800-\udfff\ufffe\uffff]")
# These controls were already treated as paragraph boundaries in prose by
# splitlines(). Normalize them for cells/captions too, where Word XML rejects
# the raw control but a newline retains the original separation.
_XML_LINE_SEPARATORS = re.compile(r"[\x0b\x0c\x1c-\x1e]")
TEMPLATE_LINE_PHRASES = (
    "Example:", "Author: Name", "Insert image", "Insert image here",
    "Month Year", "Month Year summary", "X Hours", "CM/PM Pics", "Team Pics",
)
_TEMPLATE_LINES = frozenset(p.casefold() for p in TEMPLATE_LINE_PHRASES)


def clean_characters(text: str) -> str:
    if not text:
        return text
    return _XML_LINE_SEPARATORS.sub("\n", INVALID_CHARS.sub("", text))


def clean_template_lines(text: str) -> str:
    if not text:
        return text
    # Remove only complete, known template lines, never a substring of a
    # sentence, equipment identifier, example, caption or financial claim.
    # Ambiguous text remains available for the existing preflight decision.
    return "".join(line for line in text.splitlines(keepends=True)
                   if " ".join(line.split()).casefold() not in _TEMPLATE_LINES)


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
