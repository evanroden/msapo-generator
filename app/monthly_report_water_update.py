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

from app.monthly_report_content_policy import contains_price, contains_private_contact, page_fingerprint
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock
from app.monthly_report_source_details import date_in_period, explicit_service_date, facility_choice
from app.monthly_report_source_scope import page_site_conflicts, reviewed_scope, visual_source_scope_valid

WATER_UPDATE_KEY = "water_monthly_update"
# Receipt reference on a block this module filled. The trailing digest binds
# the exact filled text so a later edit is detectable and left untouched.
_MARKER = "water-auto:v1:"
_AUTO_PAGE = "water-auto-page:v1:"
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
    # If both stamps exist they must agree; neither overrides the other.
    return date_in_period(source, period) is True and (
        not source.service_month or source.service_month == period.key
    )


def _words(text: str) -> str:
    return " ".join(text.casefold().split())


def _evidence(sources: tuple[ReportSource, ...], period: ReportPeriod, profile: ReportProfile):
    from app.monthly_report_sources import source_reference

    groups, references = [], []
    for source in sources:
        if (source.classification != "Water treatment" or not _in_period(source, period)
                or not visual_source_scope_valid(source, profile)):
            continue
        review = reviewed_scope(source, profile)
        keys = set(review["facilities"]) if review else {facility_choice(source, profile)}
        facilities = tuple(site for site in profile.facilities if site.key in keys)
        if not facilities:
            continue
        page_profile = replace(profile, facilities=facilities)
        pages = {}
        excluded = dict(source.client_page_exclusions)
        for number in sorted(set(source.selected_pages)):
            if not 1 <= number <= len(source.page_texts) or number in source.needs_vision:
                continue
            page = source.page_texts[number - 1]
            if (number in excluded and excluded[number] == page_fingerprint(source, number)
                    or page_site_conflicts(page, page_profile)):
                continue
            labeled, when = explicit_service_date(page)
            if labeled and (when is None or not period.start <= when <= period.end):
                continue
            anchors = {_words(line) for line in page.splitlines() if line.strip()}
            fields = ("findings:", "out of range:", "out of limit:", "follow-up:", "action:", "actions:")
            pages[number] = anchors | {line[len(label):].strip() for line in anchors
                                       for label in fields if line.startswith(label)}
        lines, cited = [], set()
        for field, prefix in ((source.findings, ""), (source.out_of_limit, "Out of range: "),
                              (source.follow_ups, "Follow-up: "), (source.actions, "")):
            for line in _safe_lines(field):
                # The fields summarize a whole file; they don't establish what
                # page it came from. Require an actual retained source anchor.
                number = next((n for n, page in pages.items() if _words(line) in page), None)
                if number is not None:
                    lines.append("- " + prefix + line)
                    cited.add(number)
        if not lines:
            continue
        label = next((line for candidate in (source.vendor, source.filename)
                      for line in _safe_lines(candidate)), "Water treatment report")
        group = "\n".join((f"{label}, {source.service_date or period.label}:", *lines))
        if sum(len(g) + 2 for g in groups) + len(group) > _MAX_COMPOSED:
            break  # don't publish a truncated finding or a detached citation
        groups.append(group)
        references.extend(source_reference(source, number) for number in sorted(cited))
    return "\n\n".join(groups), tuple(dict.fromkeys(references))


def compose_water_update(sources: tuple[ReportSource, ...], period: ReportPeriod,
                         profile: ReportProfile) -> str:
    """Current, site-scoped Water wording from retained source pages."""
    return _evidence(sources, period, profile)[0]


def auto_water_update(draft: ReportDraft) -> ReportDraft:
    """Refresh only our own untouched wording; preserve intentional changes."""
    if "water" in draft.omitted_sections:
        return draft
    block = next((b for b in draft.blocks if b.key == WATER_UPDATE_KEY), None)
    if block is not None:
        marker = next((r for r in block.references if r.startswith(_MARKER)), "")
        current = block.text
        if ((block.source == "Omit" and (marker or current.strip()))
                or block.ai_written or block.ai_paragraphs
                or marker and marker != _MARKER + _digest(current)
                or (current.strip() and not marker)):
            return draft
    text, references = _evidence(draft.sources, draft.period, draft.profile)
    if block is None:
        if not text:
            return draft
        block = ResolvedBlock(WATER_UPDATE_KEY, "This month")
    old_generated = {r[len(_AUTO_PAGE):] for r in block.references if r.startswith(_AUTO_PAGE)}
    preserved = tuple(r for r in block.references if r not in old_generated
                      and not r.startswith((_MARKER, _AUTO_PAGE)))
    generated = ((_MARKER + _digest(text), *references,
                  *(_AUTO_PAGE + r for r in references)) if text else ())
    desired = tuple(dict.fromkeys((*preserved, *generated)))
    if block.text == text and block.references == desired:
        return draft
    updated = replace(block, source="This month", text=text, references=desired,
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    return replace(draft, blocks=tuple(updated if b.key == WATER_UPDATE_KEY else b for b in draft.blocks)
                   if any(b.key == WATER_UPDATE_KEY for b in draft.blocks)
                   else (*draft.blocks, updated))
