"""Find an explicit vendor quote identifier in the active quote text."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from typing import Any

MAX_QUOTE_REFERENCE_LENGTH = 100

# Restrict suggestions to explicit labels. A PO number, invoice number, date,
# price, or a number appearing elsewhere in the quote is not a quote number.
_LABEL_AND_VALUE = re.compile(
    r"(?<!\w)(?:vendor[ \t]+)?(?:quotation|quote|proposal|estimate)"
    r"[ \t]*(?:(?:number|no\.?|num\.?|id|reference|ref\.?)"
    r"[ \t]*[:#]*[ \t]*|\#[ \t]*:?[ \t]*|:[ \t]*)"
    r"(?:\r?\n[ \t]*)?"
    r"(?P<value>(?=[A-Za-z0-9._/-]*\d)[A-Za-z0-9][A-Za-z0-9._/-]{0,99})"
    r"(?![A-Za-z0-9._/-])",
    re.IGNORECASE,
)
_DATE = re.compile(r"(?:\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})\Z")
_PRIOR = re.compile(r"\b(?:previous|prior|superseded|old|former)\s*$", re.IGNORECASE)


def normalize_quote_reference(value: Any) -> str:
    """Keep the reviewed identifier on one safe, bounded document line."""
    text = unicodedata.normalize("NFC", str(value or ""))
    text = "".join(" " if ch.isspace() else ch for ch in text
                   if not unicodedata.category(ch).startswith("C") or ch.isspace())
    return " ".join(text.split())[:MAX_QUOTE_REFERENCE_LENGTH]


def suggest_quote_reference(quote_text: str) -> str:
    """Return a single unambiguous labeled identifier, or no suggestion."""
    candidates: dict[str, str] = {}
    text = str(quote_text or "")
    for match in _LABEL_AND_VALUE.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        if _PRIOR.search(text[line_start:match.start()]):
            continue
        value = match.group("value").rstrip(".,")
        # Do not take the first digits of a comma-formatted amount or identifier.
        if (not value or _DATE.fullmatch(value)
                or re.match(r",\d", text[match.end():])):
            continue
        candidates.setdefault(value.casefold(), value)
    return next(iter(candidates.values())) if len(candidates) == 1 else ""


def selected_quote_reference(state: Mapping[str, Any], token: str, quote_text: str) -> str:
    """Use the reviewed field, including an intentional blank, when present."""
    value = state.get(f"quote_ref_{token}")
    return normalize_quote_reference(
        suggest_quote_reference(quote_text) if value is None else value
    )
