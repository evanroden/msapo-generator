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

import json
import re
from collections import Counter
from dataclasses import dataclass, replace
from hashlib import sha256

from app.monthly_report_content_policy import contains_price, contains_private_contact, page_fingerprint, private_or_boilerplate
from app.monthly_report_model import ReportDraft, ReportPeriod, ReportProfile, ReportSource, ResolvedBlock, WaterDraftReview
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
# A physical PDF line ending on one of these words (or a comma/hyphen) is a
# wrapped sentence, not a complete observation: drafting it as-is cuts the
# sentence off mid-thought ("...within range but the").
_DANGLING_WORDS = frozenset((
    "a", "an", "the", "and", "or", "but", "is", "are", "was", "were", "be",
    "been", "being", "to", "of", "in", "on", "at", "for", "with", "that",
    "it", "as", "by", "from", "into", "over", "under", "per", "than",
    "then", "so", "if", "when", "while", "which", "who", "its", "their",
    "this", "these", "those", "not", "no", "will", "would", "should",
    "can", "could", "has", "have", "had", "may", "might", "must", "shall",
    "our", "your", "every", "very", "due", "during", "between", "within",
    "because", "although", "unless", "until", "whether", "where", "via",
))
# Vendors often leave out the final period, and these words also end complete
# results. Taking those for cut off would drop the result or run the next
# sentence into it. The patterns end at the last word of the line.
_COMPLETE_ENDING = re.compile("(?:" + "|".join((
    # An answer or a setting: "Leaks detected: no", "Heat trace: on".
    r"[:=?] ?(?:no|not|on|in|over|under)", r"[,/\u2013\u2014-] ?no",
    # "Leave the setpoint as is", "the level is where it should be".
    r"\bas is", r"\b(?:leave|left|keep|kept|remains?|stays?)\b.*\bas (?:it|they) (?:is|are|was|were)",
    r"\b(?:where|what|how|than) (?:it|they|this|that) (?:should |has |have |had )?(?:is|are|was|were|be|been)",
    r"\b(?:do|does|did|done|doing|or|if|even|it|them) so", r"\b(?:or|if|why) not",
    r"\b(?:since|by|until|before) then", r"\b(?:of|like|after|before|do|does|did|done|doing) (?:this|that|these|those)",
    # A pronoun that already has its verb or preposition: "in and around it".
    r"\b(?:in|on|around|of|with|from|to|for|by|above|below|near|under|over|behind|inside|outside|through"
    r"|into|onto|after|before|against|do|did|done|leave|keep|need|needs|clean|replace|repair|flush|drain"
    r"|refill|inspect|check|test|monitor|isolate|remove|reset|restart|adjust|correct|verify) it",
    # "The pump was switched on", "keep the heater on", "both pumps are in".
    r"\b(?:is|are|was|were|be|been|back|remains?|remained|stays?|stayed|switch(?:ed)?|turn(?:ed)?|power(?:ed)?"
    r"|shut|leave|left|keep|kept|hold|held|comes?|came|goe?s?|went|put|cuts?|kick(?:ed|s)|sent|brought|called"
    r"|locked|plugged|valved|changed|took|taken|carried|boiled|spilled|flowed) (?:on|in|over)",
    r"\b(?:switch(?:ed)?|turn(?:ed)?|power(?:ed)?|leave|left|keep|kept)"
    r" (?:(?!(?:at|by|for|in|of|to|based|depending|located) )\S+ ){1,3}on",
    r"\b(?:stand|standing|stood) by",
)) + ")$", re.IGNORECASE)
_TERMINAL = re.compile(r'[.!?]["\')\]]*$')
_FIELD_LINE = re.compile(r"^[A-Za-z][^:\r\n=]{0,60}\s*[:=]")
_LIST_LINE = re.compile(r"^(?:[-*•‣▪]\s|\d+[.)]\s)")


def _dangling(text: str) -> bool:
    stripped = text.rstrip()
    if _TERMINAL.search(stripped):
        return False
    if stripped.endswith((",", "-")):
        return True
    words = stripped.rstrip('"\')]').split()
    if not words:
        return False
    last = words[-1].strip(".,;:")
    # An equipment identifier ("loop A", "Unit A") is a complete ending,
    # not the article "a" dangling mid-sentence.
    if last == "A" and len(words) > 1:
        previous = words[-2].strip(".,;:").casefold()
        if previous.isalpha() and previous not in _DANGLING_WORDS:
            return False
    return last.casefold() in _DANGLING_WORDS and not _COMPLETE_ENDING.search(" ".join(words))


def _is_continuation(previous: str, line: str) -> bool:
    """True when `line` continues the wrapped sentence in `previous`."""
    if (not line or _TERMINAL.search(previous.rstrip())
            or contains_price(previous) or contains_private_contact(previous)
            or contains_price(line) or contains_private_contact(line)
            or _LIST_LINE.match(line) or _FIELD_LINE.match(line)
            or any(line.casefold().startswith(label) for label, _p in _PAGE_LABELS)):
        return False
    # "pH 9.6 above limit" starts a result of its own despite its small letter.
    return _dangling(previous) or line[0].islower() and not line.startswith("pH")


def _join(previous: str, line: str) -> str:
    if previous.endswith("-") and len(previous) > 1 and previous[-2].isalpha() \
            and line[:1].islower():
        return previous[:-1] + line
    return previous + " " + line


def _join_all(lines: list[str]) -> str:
    text = lines[0]
    for line in lines[1:]:
        text = _join(text, line)
    return text


def _independent_subgroups(constituents: list[str]) -> list[list[str]]:
    """Split a merged field group where no dangling predecessor forced
    the join — those boundaries separate independent observations."""
    subgroups = [[constituents[0]]]
    for line in constituents[1:]:
        if _dangling(_join_all(subgroups[-1])):
            subgroups[-1].append(line)
        else:
            subgroups.append([line])
    return subgroups


def _logical_lines(text: str) -> list[str]:
    """Physical lines with wrapped-sentence continuations rejoined."""
    lines: list[str] = []
    boundary = True
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            # A blank line ends the paragraph: the next line starts a new
            # observation, never a wrap continuation of the previous one.
            boundary = True
            continue
        if lines and not boundary and _is_continuation(lines[-1], line):
            lines[-1] = _join(lines[-1], line)
        else:
            lines.append(line)
        boundary = False
    return lines


def _digest(text: str) -> str:
    return sha256(text.encode()).hexdigest()[:16]


def _safe_lines(text: str) -> list[str]:
    """Extracted field lines that may appear in client wording."""
    lines = []
    for line in (line.strip() for line in str(text).splitlines()):
        if not line or line in lines or contains_price(line) or private_or_boilerplate(line):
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


def _eligible_water_pages(source, period, profile, only_pages=None):
    """Validate precisely the source pages eligible to support Water wording."""
    if (source.classification != "Water treatment" or not _in_period(source, period)
            or not visual_source_scope_valid(source, profile)):
        return {}
    review = reviewed_scope(source, profile)
    keys = set(review["facilities"]) if review else {facility_choice(source, profile)}
    facilities = tuple(site for site in profile.facilities if site.key in keys)
    if not facilities:
        return {}
    page_profile = replace(profile, facilities=facilities)
    pages = {}
    excluded = dict(source.client_page_exclusions)
    selected = set(source.selected_pages)
    if only_pages is not None:
        selected &= only_pages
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
    return pages


def _anchored_pages(pages, needle):
    return (number for number, (_page, anchors) in pages.items() if needle in anchors)


def _extend_from_page(line: str, pages, want: str | None = None):
    """Complete a wrapped field fragment from its page's following lines.

    Returns (text, supporting page numbers) where support names only the
    pages whose own lines produce that exact completed wording — a page
    repeating the first line without its continuation does not support
    the completed sentence. A fragment that cannot be completed stays
    dangling and is dropped by the caller rather than drafted cut off.
    """
    candidates: list[tuple[str, int]] = []
    for number, (page, _anchors) in pages.items():
        # Blank entries stay: a paragraph break ends any wrap, so a
        # continuation in the next paragraph cannot complete a fragment.
        physical = [raw.strip() for raw in page.splitlines()]
        for index, candidate in enumerate(physical):
            if not candidate or _words(candidate) != _words(line):
                continue
            text = candidate
            for following in physical[index + 1:]:
                if not following or not _is_continuation(text, following):
                    break
                text = _join(text, following)
            if not _dangling(text):
                candidates.append((text, number))
    if want is not None:
        matching = [number for text, number in candidates
                    if _words(text) == _words(want)]
        if matching:
            return want, sorted(set(matching))
    if not candidates:
        return line, []
    completed = candidates[-1][0]
    support = sorted({number for text, number in candidates
                      if _words(text) == _words(completed)})
    return completed, support


def _field_observations(source, pages, *, field_only_legacy=False, normalize_labels=True,
                        legacy=False):
    fields = ((source.findings, ""), (source.out_of_limit, "Out of range: "),
              (source.follow_ups, "Follow-up: "), (source.actions, ""))
    if not field_only_legacy:
        fields += ((source.recommendations, "Recommendation: "),)
    for field, prefix in fields:
        if legacy:
            # Historical writer drafted each physical line as-is: no wrap
            # merging, completion, dangling drop, or label stripping.
            # Legacy validation must reproduce exactly that wording.
            for line in _safe_lines(field):
                yield line, prefix, _anchored_pages(pages, _words(line))
            continue
        # Rejoin wraps recorded inside the field itself; the first physical
        # line is the page anchor proving where the observation came from.
        merged: list[list[str]] = []
        for line in _safe_lines(field):
            if merged and _is_continuation(_join_all(merged[-1]), line):
                merged[-1].append(line)
            else:
                merged.append([line])
        # A merged group whose join the page cannot verify may really be
        # independently anchored observations collected nonadjacently
        # (joined only because the next starts lowercase); those split
        # back apart instead of silently discarding all but the anchor.
        # Joins a dangling predecessor forced stay joined: their parts
        # are fragments, not observations.
        groups = list(merged)
        while groups:
            constituents = groups.pop(0)
            line, anchor = _join_all(constituents), constituents[0]
            # Whole-file metadata alone cannot establish a page reference.
            support = list(_anchored_pages(pages, _words(anchor)))
            if len(constituents) > 1:
                # Every merged continuation must be proven on the same
                # eligible page as its anchor; field text alone could
                # splice in a line from an unselected or foreign page.
                # Support binds to pages producing the completed wording,
                # not every page repeating the anchor line.
                verified, support = _extend_from_page(anchor, pages, want=line)
                if _words(verified) != _words(line):
                    subgroups = _independent_subgroups(constituents)
                    if len(subgroups) > 1:
                        groups = subgroups + groups
                        continue
                    # The join was dangling-forced but the page disproves
                    # it (e.g. the fragment came from an unselected page):
                    # later constituents that stand on their own eligible
                    # page are independent findings, not part of the
                    # rejected sentence, so recover them individually.
                    # Bare amounts carry no finding and stay dropped.
                    recovered = [[part] for part in constituents[1:]
                                 if any(ch.isalpha() for ch in part)
                                 and list(_anchored_pages(pages, _words(part)))]
                    groups = recovered + groups
                    line = verified
                    if not support and not _dangling(line):
                        # Unverified splice dropped; the complete anchor
                        # sentence itself is still page-supported.
                        support = list(_anchored_pages(pages, _words(anchor)))
            elif _dangling(line):
                line, support = _extend_from_page(anchor, pages)
            if _dangling(line):
                continue  # never draft a sentence cut off mid-thought
            # A field copy may keep its printed label ("Findings: ...")
            # while the page copy strips it; they are one observation, so
            # drop a label that adds no prefix of its own (or repeats the
            # field's) instead of drafting the sentence twice.
            lowered = line.casefold()
            for label, label_prefix in _PAGE_LABELS if normalize_labels else ():
                if lowered.startswith(label) and label_prefix in ("", prefix):
                    line = line[len(label):].strip()
                    break
            # Fragments safe alone can join into pricing or a private
            # contact (\"cost is\" + \"500.\"); recheck the completed text,
            # as the page-observation path does, before yielding it.
            if line and not contains_price(line) \
                    and not contains_private_contact(line):
                yield line, prefix, iter(support)


def _observations(source, pages, *, legacy=False):
    """Yield exact printable observations and all pages supporting each."""
    yield from _field_observations(source, pages, normalize_labels=not legacy,
                                   legacy=legacy)
    # Supplement extracted fields with complete labeled or explicit exception lines.
    for number, (page, _anchors) in pages.items():
        # Legacy fills were drafted from physical lines; only new proposals
        # rejoin wrapped sentences into logical lines.
        page_lines = ([raw.strip() for raw in page.splitlines() if raw.strip()]
                      if legacy else _logical_lines(page))
        for line in page_lines:
            if contains_price(line) or private_or_boilerplate(line):
                continue
            lowered = line.casefold()
            label = next((label for label, _p in _PAGE_LABELS if lowered.startswith(label)), None)
            if label is None and not any(phrase in lowered for phrase in _EXCEPTION_PHRASES):
                continue
            text = line[len(label):].strip() if label else line
            if text and (legacy or not _dangling(text)):
                prefix = next((p for lab, p in _PAGE_LABELS if lab == label), "") if label else ""
                yield text, prefix, iter((number,))


def _group_heading(source, period):
    label = next((line for candidate in (source.vendor, source.filename)
                  for line in _safe_lines(candidate)), "Water treatment report")
    return f"{label}, {source.service_date or period.label}:"


def _evidence(sources: tuple[ReportSource, ...], period: ReportPeriod, profile: ReportProfile,
              *, legacy: bool = False):
    from app.monthly_report_sources import source_reference

    groups, references = [], []
    for source in sources:
        pages = _eligible_water_pages(source, period, profile)
        lines, cited, seen = [], set(), set()
        for line, prefix, support in _observations(source, pages, legacy=legacy):
            key = _words(line)
            if key in seen:
                continue
            number = next(support, None)
            if number is not None:
                lines.append("- " + prefix + line)
                seen.add(key)
                cited.add(number)
        if not lines:
            continue
        group = "\n".join((_group_heading(source, period), *lines))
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


def propose_water_update(draft: ReportDraft, *, include_matching: bool = False) -> WaterDraft | None:
    """Draft the Water update from this month's eligible water reports.

    Returns None when no eligible evidence exists or the current update
    already says exactly this, unless requested for citation-only review.
    The proposal never modifies the draft.
    """
    if "water" in draft.omitted_sections:
        return None
    text, references = _evidence(draft.sources, draft.period, draft.profile)
    if not text:
        return None
    block = next((b for b in draft.blocks if b.key == WATER_UPDATE_KEY), None)
    if not include_matching and block is not None and block.text == text:
        return None
    signature = sha256("\n".join((
        draft.profile.contract, draft.profile.key, draft.period.key,
        text, *references)).encode()).hexdigest()
    return WaterDraft(text, references, signature)


_MAX_REVIEW_TEXT = 16000


def review_from_dict(value) -> WaterDraftReview | None:
    """Validate the stored working fields without treating them as approval."""
    if value is None:
        return None
    required = {"text", "scope", "evidence", "baseline", "approved", "dismissed", "epoch"}
    if (not isinstance(value, dict) or set(value) != required
            or not isinstance(value["text"], str) or len(value["text"]) > _MAX_REVIEW_TEXT
            or type(value["dismissed"]) is not bool
            or type(value["epoch"]) is not int or not 0 <= value["epoch"] < 2**63
            or any(not isinstance(value[key], str) or re.fullmatch(r"[0-9a-f]{64}", value[key]) is None
                   for key in ("scope", "evidence", "baseline"))
            or not isinstance(value["approved"], str)
            or re.fullmatch(r"(?:[0-9a-f]{64})?", value["approved"]) is None):
        raise ValueError("Invalid saved Water review draft.")
    return WaterDraftReview(**value)


def _review_digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return sha256(raw.encode("utf-8")).hexdigest()


def review_scope(draft, strategy: str) -> str:
    profile = draft.profile
    return _review_digest((strategy, profile.template, profile.imported_from, profile.contract,
                           profile.key, draft.period.key, profile.scope_type,
                           sorted(site.key for site in profile.facilities)))


def review_binding(review: WaterDraftReview) -> str:
    return _review_digest((review.scope, review.evidence, review.baseline, review.text, review.epoch))


def draft_review_for(proposal: WaterDraft, current: ResolvedBlock, scope: str) -> WaterDraftReview:
    return WaterDraftReview(proposal.text, scope, proposal.signature, current.fingerprint)


def review_is_current(review: WaterDraftReview, proposal: WaterDraft | None,
                      current: ResolvedBlock, scope: str) -> bool:
    return bool(proposal is not None and review.scope == scope
                and review.evidence == proposal.signature and review.baseline == current.fingerprint)


def revoke_water_review(review: WaterDraftReview) -> WaterDraftReview:
    return replace(review, approved="", epoch=review.epoch + 1)


def invalidate_water_approval(draft: ReportDraft, strategy: str) -> ReportDraft:
    """Record revocation even when a source edit occurs off the Water page."""
    review = draft.water_draft_review
    if review is None or not review.approved:
        return draft
    block = next((item for item in draft.blocks if item.key == WATER_UPDATE_KEY), None)
    if (block is None or review.approved != review_binding(review)
            or not review_is_current(review, propose_water_update(draft), block, review_scope(draft, strategy))):
        return replace(draft, water_draft_review=revoke_water_review(review))
    return draft


def _shared_water_refs(block: ResolvedBlock) -> set[str]:
    from app.monthly_report_source_scope import contribution_reference_uses

    shared = set(contribution_reference_uses(block))
    shared.update(ref for _, refs in block.asset_provenance for ref in refs)
    shared.update(ref for asset in block.asset_instances for ref in asset.references)
    # Untagged picture/table provenance cannot prove a reference was used only
    # by prose. Keep ambiguous uses in mixed historical blocks.
    known_assets = {asset for asset, refs in block.asset_provenance if refs}
    known_assets.update(asset.asset for asset in block.asset_instances if asset.references)
    if (set(block.asset_hashes) - known_assets or block.rows or block.extra_tables or block.org_nodes):
        shared.update(block.references)
    return shared


def withdrawn_water_refs(draft: ReportDraft, block: ResolvedBlock, *, include_owned: bool = False) -> tuple[str, ...]:
    """Offer only exact, currently withdrawn references without another known use."""
    if block.key != WATER_UPDATE_KEY or block.ai_written or block.ai_paragraphs or not block.text.strip():
        return ()
    shared = _shared_water_refs(block)
    for other in draft.blocks:
        if other.key != block.key:
            shared.update(other.references)
            shared.update(_shared_water_refs(other))
            shared.update(table.reference for table in other.extra_tables)
            shared.update(ref for paragraph in other.ai_paragraphs for ref in paragraph.references)
    shared.update(ref for item in draft.follow_ups for ref in item.references)
    shared_pages = {page_identity(ref) for ref in shared}
    source_ids = {source.id for source in draft.sources}
    owner_refs = set(block.water_prose_references)
    eligible = []
    for ref in block.references:
        if ((ref in owner_refs and not include_owned)
                or re.fullmatch(r"[0-9a-f]{64}:[1-9][0-9]{0,5}:[0-9a-f]{64}", ref) is None):
            continue
        page = page_identity(ref)
        if page and page[0] not in source_ids and page not in shared_pages:
            eligible.append(ref)
    return tuple(dict.fromkeys(eligible))


def matching_water_citation_repairs(draft: ReportDraft) -> tuple[tuple[str, str], ...]:
    """Offer exact old citations when the currently printed wording needs no edit."""
    block = next((item for item in draft.blocks if item.key == WATER_UPDATE_KEY), None)
    if block is None:
        return ()
    proposal = propose_water_update(draft, include_matching=True)
    if proposal is None or block.text != proposal.text:
        return ()
    scope = review_scope(draft, "guided-monthly")
    return tuple((ref, _review_digest((scope, proposal.signature, block.fingerprint, ref)))
                 for ref in withdrawn_water_refs(draft, block, include_owned=True))


def retire_matching_water_citation(draft: ReportDraft, reference: str, binding: str) -> ReportDraft:
    """Retire one confirmed citation, retaining evidence for owned wording."""
    if (reference, binding) not in matching_water_citation_repairs(draft):
        raise ValueError("That Water citation is no longer eligible. Nothing was removed.")
    proposal = propose_water_update(draft, include_matching=True)
    def repair(block):
        if block.key != WATER_UPDATE_KEY:
            return block
        references = tuple(ref for ref in block.references if ref != reference)
        owned = tuple(ref for ref in block.water_prose_references if ref != reference)
        if reference in block.water_prose_references:
            # The exact current-source proposal has the same wording. Adopt its
            # citations only as part of this explicitly confirmed replacement;
            # references already owned elsewhere remain independent.
            added = tuple(ref for ref in proposal.references if ref not in references)
            references = tuple(dict.fromkeys((*references, *proposal.references)))
            owned = tuple(dict.fromkeys((*owned, *added)))
        return replace(block, references=references, water_prose_references=owned)
    blocks = tuple(repair(block) for block in draft.blocks)
    return replace(draft, blocks=blocks)


def apply_water_draft(draft: ReportDraft, text: str, references: tuple[str, ...],
                      *, mode: str = "replace", retire_unowned: tuple[str, ...] = ()) -> ReportDraft:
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
    existing = tuple(r for r in block.references if not r.startswith((_MARKER, _AUTO_PAGE)))
    owned = set(block.water_prose_references).intersection(existing)
    shared = _shared_water_refs(block)
    if retire_unowned and (mode != "replace" or not set(retire_unowned) <= set(withdrawn_water_refs(draft, block))):
        raise ValueError("An old Water citation can no longer be removed safely. Recheck it before replacing the update.")
    retired = ((owned - shared) | set(retire_unowned)) if mode == "replace" else set()
    preserved = tuple(ref for ref in existing if ref not in retired)
    # Register only newly contributed references as prose-owned. If a manual
    # or separate source use already owns the ref, keep that independent use.
    added_owned = tuple(ref for ref in references if ref not in preserved)
    next_owned = (() if mode == "replace" else tuple(
        ref for ref in block.water_prose_references if ref in preserved and ref not in shared))
    updated = replace(block, source="This month", text=combined,
                      references=tuple(dict.fromkeys((*preserved, *references))),
                      water_prose_references=tuple(dict.fromkeys((*next_owned, *added_owned))),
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


def _match_bullet_occurrences(bullets: list[str], keys: dict[str, set[str]]) -> bool:
    """Assign one distinct historical raw-text dedup key to each old bullet."""
    owners: dict[str, int] = {}
    for occurrence in range(len(bullets)):
        pending = [occurrence]
        previous: dict[str, int] = {}
        for current in pending:
            for key in keys.get(bullets[current], ()):
                if key in previous:
                    continue
                previous[key] = current
                if key in owners:
                    pending.append(owners[key])
                    continue
                # An unused key ends the path. Reassign earlier matches back
                # along it so a flexible bullet never blocks a narrower one.
                while (matched := previous[key]) != occurrence:
                    old_key = next(k for k in keys[bullets[matched]] if owners.get(k) == matched)
                    owners[key] = matched
                    key = old_key
                owners[key] = occurrence
                break
            else:
                continue
            break
        else:
            return False
    return True


def _field_only_legacy_supports(source, eligible, bullets, numbers):
    """The earlier cited writer deduped within each field, not across fields."""
    wanted = Counter(bullets)
    available = Counter()
    cited = set()
    for line, prefix, support in _field_observations(source, eligible, field_only_legacy=True, normalize_labels=False, legacy=True):
        bullet = "- " + prefix + line
        if bullet in wanted and (supporting := tuple(support)):
            available[bullet] += 1
            cited.update(supporting)
    return cited == numbers and all(available[b] >= n for b, n in wanted.items())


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

    # Prove the legacy text itself, not a capped proposal or its preferred
    # deduplicated citations. No new source/page can justify any old bullet.
    by_id = {source.id: source for source in originals}
    groups = text.split("\n\n")
    if len(groups) != len(pages):
        return False
    supports_deduped = supports_field_only = True
    for group, (source_id, numbers) in zip(groups, pages.items()):
        source = by_id[source_id]
        lines = group.splitlines()
        if (len(lines) < 2 or lines[0] != _group_heading(source, draft.period)
                or any(not line.startswith("- ") for line in lines[1:])):
            return False
        eligible = _eligible_water_pages(source, draft.period, draft.profile, numbers)
        if set(eligible) != numbers:
            return False
        bullets = lines[1:]
        wanted = set(bullets)
        keys: dict[str, set[str]] = {}
        cited = set()
        for line, prefix, support in _observations(source, eligible, legacy=True):
            bullet = "- " + prefix + line
            if bullet in wanted:
                supporting = tuple(support)
                if supporting:
                    keys.setdefault(bullet, set()).add(_words(line))
                    cited.update(supporting)
        # The historical formatter deduped raw text before adding prefixes.
        # Different raw keys can render identically, but a key can't prove
        # multiple occurrences (even if multiple fields/pages provide it).
        supports_deduped = (supports_deduped and cited == numbers
                            and _match_bullet_occurrences(bullets, keys))
        supports_field_only = (supports_field_only
                               and _field_only_legacy_supports(source, eligible, bullets, numbers))
        if not (supports_deduped or supports_field_only):
            return False
    return True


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

    old_generated = tuple(r[len(_AUTO_PAGE):] for r in block.references if r.startswith(_AUTO_PAGE))
    if old_generated:
        if _existing_cited_wording(draft, block.text, old_generated):
            return draft  # New evidence can create a proposal, not printable prose.
    else:
        # An older marker can lack page receipts; require exact text.
        # That text was written by the historical extraction, so compare
        # against it (printed labels, physical lines) as well as today's.
        text, _ = _evidence(draft.sources, draft.period, draft.profile)
        historical, _ = _evidence(draft.sources, draft.period, draft.profile,
                                   legacy=True)
        if block.text in (text, historical):
            return draft
    preserved = tuple(r for r in block.references if r not in old_generated
                      and not r.startswith((_MARKER, _AUTO_PAGE)))
    updated = replace(block, text="", references=preserved,
                      reviewed_fingerprint="", client_reviewed_fingerprint="")
    return replace(draft, blocks=tuple(updated if b.key == WATER_UPDATE_KEY else b for b in draft.blocks))
