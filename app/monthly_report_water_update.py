"""Monthly Water update drafting from the uploaded water-treatment report.

Owner decision (Evan, 2026-12-11): the tool drafts the monthly update from
the water PDF for human review. Drafting is deterministic wording from the
source's own extracted fields and labeled page lines — no paid reader. A
draft is only a proposal: nothing enters the report until the operator
reviews it and chooses to use it, after which it is ordinary editable
monthly wording. Legacy untouched auto-fills (pre-decision saves carrying
the water-auto marker) are kept only while supported, never refreshed from
new findings, and never overwritten once edited.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from hashlib import sha256

from app.monthly_report_content_policy import contains_price, contains_private_contact, page_fingerprint
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock
from app.monthly_report_page_reference import page_identity
from app.monthly_report_source_details import date_in_period, explicit_service_date, facility_choice
from app.monthly_report_source_scope import page_site_conflicts, reviewed_scope, visual_source_scope_valid

WATER_UPDATE_KEY = "water_monthly_update"
# Receipt reference on a block the legacy auto-fill filled. The trailing
# digest binds the exact filled text so a later edit is detectable.
_MARKER = "water-auto:v1:"
_AUTO_PAGE = "water-auto-page:v1:"
_MAX_COMPOSED = 6000
# Labeled lines a vendor page uses for its own summary facts. The label is
# stripped for plain results; exception/follow-up/recommendation lines keep
# a normalized prefix so the draft reads as one list.
_PAGE_LABELS = (
    ("results:", ""), ("result:", ""), ("findings:", ""), ("finding:", ""),
    ("observed:", ""), ("out of range:", "Out of range: "),
    ("out of limit:", "Out of range: "), ("follow-up:", "Follow-up: "),
    ("follow up:", "Follow-up: "), ("action:", ""), ("actions:", ""),
    ("recommendation:", "Recommendation: "), ("recommendations:", "Recommendation: "),
)
_EXCEPTION_PHRASES = (
    "out of range", "out of limit", "above limit", "below limit",
    "exceeds", "exceeded", "not within", "failed",
)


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


def _evidence(sources: tuple[ReportSource, ...], period: ReportPeriod, profile: ReportProfile,
              *, only_pages: dict[str, set[int]] | None = None):
    from app.monthly_report_sources import source_reference

    groups, references = [], []
    for source in sources:
        if only_pages is not None and source.id not in only_pages:
            continue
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
        selected = set(source.selected_pages)
        if only_pages is not None:
            selected &= only_pages[source.id]
        for number in sorted(selected):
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
            pages[number] = (page, anchors | {line[len(label):].strip() for line in anchors
                                       for label in fields if line.startswith(label)})
        lines, cited = [], set()
        seen = set()
        for field, prefix in ((source.findings, ""), (source.out_of_limit, "Out of range: "),
                              (source.follow_ups, "Follow-up: "), (source.actions, ""),
                              (source.recommendations, "Recommendation: ")):
            for line in _safe_lines(field):
                # The fields summarize a whole file; they don't establish what
                # page it came from. Require an actual retained source anchor.
                number = next((n for n, (_page, anchors) in pages.items() if _words(line) in anchors), None)
                if number is not None and _words(line) not in seen:
                    lines.append("- " + prefix + line)
                    seen.add(_words(line))
                    cited.add(number)
        # Supplement with the retained pages' own labeled lines and explicit
        # exception statements the field extraction did not capture. Whole
        # source lines only — nothing is paraphrased or invented.
        for number, (page, _anchors) in sorted(pages.items()):
            for raw in page.splitlines():
                line = raw.strip()
                if not line or contains_price(line) or contains_private_contact(line):
                    continue
                lowered = line.casefold()
                label = next((label for label, _p in _PAGE_LABELS
                              if lowered.startswith(label)), None)
                if label is None and not any(phrase in lowered for phrase in _EXCEPTION_PHRASES):
                    continue
                text = line[len(label):].strip() if label else line
                if not text or _words(text) in seen:
                    continue
                prefix = next((p for lab, p in _PAGE_LABELS if lab == label), "") if label else ""
                lines.append("- " + prefix + text)
                seen.add(_words(text))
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


@dataclass(frozen=True)
class WaterDraft:
    """A reviewable Water update proposal; inert until explicitly used."""

    text: str
    references: tuple[str, ...]
    signature: str


def propose_water_update(draft: ReportDraft) -> WaterDraft | None:
    """Draft the Water update from this month's eligible water reports.

    Returns None when no eligible evidence exists or the current update
    already says exactly this. The proposal never modifies the draft.
    """
    if "water" in draft.omitted_sections:
        return None
    text, references = _evidence(draft.sources, draft.period, draft.profile)
    if not text:
        return None
    block = next((b for b in draft.blocks if b.key == WATER_UPDATE_KEY), None)
    if block is not None and block.text == text:
        return None
    signature = sha256("\n".join((
        draft.profile.contract, draft.profile.key, draft.period.key,
        text, *references)).encode()).hexdigest()
    return WaterDraft(text, references, signature)


def apply_water_draft(draft: ReportDraft, text: str, references: tuple[str, ...],
                      *, mode: str = "replace") -> ReportDraft:
    """Apply a reviewed draft as ordinary operator-owned monthly wording."""
    if mode not in ("replace", "add"):
        raise ValueError("Choose replace or add for the reviewed Water draft.")
    cleaned = str(text).strip()
    if not cleaned:
        raise ValueError("The reviewed Water draft is empty; nothing was changed.")
    block = next((b for b in draft.blocks if b.key == WATER_UPDATE_KEY), None)
    if block is not None and (block.ai_written or block.ai_paragraphs):
        raise ValueError(
            "This Water update contains source-linked draft paragraphs. "
            "Use their existing evidence review to edit them.")
    if block is None:
        block = ResolvedBlock(WATER_UPDATE_KEY, "This month")
    combined = cleaned if mode == "replace" or not block.text.strip() else (
        block.text.rstrip() + "\n\n" + cleaned)
    preserved = tuple(r for r in block.references
                      if not r.startswith((_MARKER, _AUTO_PAGE)))
    updated = replace(block, source="This month", text=combined,
                      references=tuple(dict.fromkeys((*preserved, *references))),
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    blocks = tuple(updated if b.key == WATER_UPDATE_KEY else b for b in draft.blocks)
    if not any(b.key == WATER_UPDATE_KEY for b in draft.blocks):
        blocks = (*draft.blocks, updated)
    return replace(draft, blocks=blocks)


def water_draft_signature(draft: ReportDraft) -> str:
    """Signature of the current evidence, for proposal staleness checks."""
    proposal = propose_water_update(draft)
    return proposal.signature if proposal is not None else ""


def untouched_auto_fill(block: ResolvedBlock | None) -> bool:
    """True while a legacy auto-fill is exactly as generated (unedited)."""
    if block is None or not block.text.strip():
        return False
    marker = next((r for r in block.references if r.startswith(_MARKER)), "")
    return bool(marker) and marker == _MARKER + _digest(block.text)


def _wording_still_supported(existing: str, current: str) -> bool:
    """Keep each old generated line when new evidence adds other lines.

    The caller rebuilds groups in the legacy cited-original order. Compare
    each source's group in place, even when another source has the same label.
    Additional observations remain proposals, never accepted report wording.
    """
    from collections import Counter

    def groups(value):
        result = []
        for group in value.split("\n\n"):
            lines = group.splitlines()
            if (len(lines) < 2 or not lines[0].endswith(":")
                    or any(not line.startswith("- ") for line in lines[1:])):
                return None
            result.append((lines[0], Counter(lines[1:])))
        return result

    old, new = groups(existing), groups(current)
    return bool(old and new and len(old) == len(new) and all(
        heading == candidate and all(available[line] >= count for line, count in lines.items())
        for (heading, lines), (candidate, available) in zip(old, new)
    ))


def _existing_cited_wording(draft: ReportDraft, text: str, references: tuple[str, ...]) -> bool:
    """Whole-source review metadata can change without changing a cited original."""
    # Legacy _evidence wrote each group's page refs contiguously in the
    # same source order as the text. Reuse that order, not today's upload order.
    pages: dict[str, set[int]] = {}
    last_source = None
    for ref in references:
        identity = page_identity(ref)
        if identity is None or not re.fullmatch(r"[0-9a-f]{64}:[0-9]{1,6}:[0-9a-f]{64}", ref):
            return False
        source_id, number = identity
        if source_id in pages and source_id != last_source:
            return False  # Cannot assign an interleaved legacy receipt to one group.
        last_source = source_id
        numbers = pages.setdefault(source_id, set())
        if number in numbers:
            return False  # Ambiguous revisions of the same cited page.
        numbers.add(number)

    originals = [source for source in draft.sources if source.id in pages]
    if (len(originals) != len(pages) or {s.id for s in originals} != pages.keys()
            or any(source.sha256 != source.id for source in originals)):
        return False  # Only original content-addressed sources are comparable.

    # Independently revalidate the exact old pages and their exact wording.
    # Newly added sources or pages may create a proposal, never validate old prose.
    by_id = {source.id: source for source in originals}
    rebuilt, current = _evidence(tuple(by_id[source_id] for source_id in pages),
                                 draft.period, draft.profile, only_pages=pages)
    expected = {(source_id, number) for source_id, numbers in pages.items() for number in numbers}
    return (_wording_still_supported(text, rebuilt)
            and {page_identity(ref) for ref in current} == expected)


def auto_water_update(draft: ReportDraft) -> ReportDraft:
    """Withdraw stale legacy wording, but never publish new wording automatically.

    A legacy marker identifies generated text, not approval of future evidence.
    Keep existing wording while its original page references remain eligible.
    An unedited fill that lost its evidence can be offered again as a proposal;
    saved shared versions, operator edits, and deliberate clears are untouched.
    """
    if "water" in draft.omitted_sections:
        return draft
    block = next((b for b in draft.blocks if b.key == WATER_UPDATE_KEY), None)
    if (not untouched_auto_fill(block) or block.source == "Omit"
            or block.ai_written or block.ai_paragraphs):
        return draft

    text, current_references = _evidence(draft.sources, draft.period, draft.profile)
    old_generated = tuple(r[len(_AUTO_PAGE):] for r in block.references if r.startswith(_AUTO_PAGE))
    if old_generated and (set(old_generated).issubset(current_references)
                          or _existing_cited_wording(draft, block.text, old_generated)):
        return draft  # Adding a source can create a proposal, not printable prose.
    if not old_generated and block.text == text:
        return draft  # An older marker can lack page receipts; require exact text.
    preserved = tuple(r for r in block.references if r not in old_generated
                      and not r.startswith((_MARKER, _AUTO_PAGE)))
    updated = replace(block, text="", references=preserved,
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    return replace(draft, blocks=tuple(updated if b.key == WATER_UPDATE_KEY else b for b in draft.blocks))
