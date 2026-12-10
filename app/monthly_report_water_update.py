"""Automatic monthly Water update from the uploaded water-treatment report.

When a water-treatment vendor report for the report's month is on file, the
Water section's monthly update starts from that report's extracted findings,
out-of-range readings, follow-up work and recorded actions instead of blank.
The fill is deterministic wording from the source's own fields. It never
overwrites operator wording, never revives a deliberate clear, and stays
editable, reviewable and removable like any other monthly wording.
"""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256

from app.monthly_report_content_policy import contains_price, contains_private_contact
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportSource, ResolvedBlock

WATER_UPDATE_KEY = "water_monthly_update"
# Receipt reference on a block this module filled. The trailing digest binds
# the exact filled text so a later edit is detectable and left untouched.
_MARKER = "water-auto:v1:"
_MAX_COMPOSED = 6000


def _digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()[:16]


def _safe_lines(text: str) -> list[str]:
    """Extracted field lines that may appear in client wording."""
    lines = []
    for line in (line.strip() for line in str(text).splitlines()):
        if not line or line in lines or contains_price(line) or contains_private_contact(line):
            continue
        lines.append(line)
    return lines


def _in_period(source: ReportSource, period: ReportPeriod) -> bool:
    """The document's own evidence month is the report month. Undated or
    conflicting documents are never treated as this month's results."""
    if source.service_month:
        return source.service_month == period.key
    if source.service_date:
        try:
            year, month = (int(part) for part in source.service_date.split("-")[:2])
        except ValueError:
            return False
        return (year, month) == (period.year, period.month)
    return False


def compose_water_update(sources: tuple[ReportSource, ...], period: ReportPeriod) -> str:
    """This month's water-treatment results, one labeled group per report."""
    groups = []
    for source in sources:
        if source.classification != "Water treatment" or not _in_period(source, period):
            continue
        lines = _safe_lines(source.findings)
        lines += ["Out of range: " + line for line in _safe_lines(source.out_of_limit)]
        lines += ["Follow-up: " + line for line in _safe_lines(source.follow_ups)]
        lines += _safe_lines(source.actions)
        if not lines:
            continue
        label = source.vendor or source.filename
        when = source.service_date or period.label
        groups.append("\n".join((f"{label}, {when}:", *("- " + line for line in lines))))
    return "\n\n".join(groups)[:_MAX_COMPOSED]


def auto_water_update(draft: ReportDraft) -> ReportDraft:
    """Fill the monthly Water update from this month's water-treatment report.

    Operator wording is never replaced: a block without this module's receipt,
    a receipt whose digest no longer matches the text (an edit), and a blank
    block that keeps the receipt (a deliberate clear) all pass through
    unchanged. A receipt matching the text exactly marks untouched filled
    wording, which follows the current evidence when reports change.
    """
    block = next((b for b in draft.blocks if b.key == WATER_UPDATE_KEY), None)
    text = compose_water_update(draft.sources, draft.period)
    if block is None:
        if not text:
            return draft
        block = ResolvedBlock(WATER_UPDATE_KEY, "This month")
    marker = next((r for r in block.references if r.startswith(_MARKER)), "")
    current = block.text.strip()
    if current:
        if not marker or marker != _MARKER + _digest(current) or not text or text == current:
            return draft
        updated = replace(block, source="This month", text=text,
                          references=(*tuple(r for r in block.references if not r.startswith(_MARKER)),
                                      _MARKER + _digest(text)),
                          reviewed_fingerprint="", client_reviewed_fingerprint="")
    else:
        if marker or not text:
            return draft
        updated = replace(block, source="This month", text=text,
                          references=(_MARKER + _digest(text),),
                          reviewed_fingerprint="", client_reviewed_fingerprint="")
    return replace(draft, blocks=tuple(updated if b.key == WATER_UPDATE_KEY else b for b in draft.blocks)
                   if any(b.key == WATER_UPDATE_KEY for b in draft.blocks)
                   else (*draft.blocks, updated))
