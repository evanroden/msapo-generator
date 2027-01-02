"""One starting report, with reuse decided from its content and site identity.

The cover supplies the original report period; dated current work takes
precedence when an old cover has not yet been updated. Unrelated sites
contribute design rather than contacts or activity. Omitted content remains
in the saved original document.
"""

import calendar
import re
from dataclasses import dataclass, replace

from app.monthly_report_content_policy import contains_price, table_has_pricing
from app.monthly_report_import import (
    MappedImport, is_logo_artwork, is_header_artwork, report_period_from_title_candidates,
)
from app.monthly_report_model import known_sections, layout_blocks
from app.monthly_report_picture_titles import WORKFLOW_PICTURES, keep_titles, read_titles
from app.monthly_report_sections import (
    build_section_import, _build_section_import,
    default_slot, is_formatting,
    section_reviews,
    small_artwork,
    table_without_prices,
)
from app.monthly_report_setup import MONTHLY_BLOCKS, MONTHLY_CARRYOVER_BLOCKS, PERIOD_REVIEW_BLOCKS
from app.monthly_report_source_content_roles import source_text_role, validate_role_reviews
from app.monthly_report_source_table_roles import source_table_role, validate_table_role_reviews


@dataclass(frozen=True)
class StartingReportAnalysis:
    source_sites: tuple
    site_relation: str
    current_items: tuple[str, ...]
    older_items: tuple[str, ...]
    uncertain_items: tuple[str, ...]
    source_period: tuple[int, int] | None = None
    period_review_items: tuple[str, ...] = ()
    prior_capital_notes: tuple[str, ...] = ()
    prior_capital_captions: tuple[tuple[str, str], ...] = ()


def _words(value):
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _named_group(profile):
    """Only a distinctive multi-site group name is membership evidence.

    Report labels and contract names describe many sites. In particular a
    saved design called 'Monthly Report' must never identify an unknown site's
    report as the selected facility. Individual facilities must match their
    actual known names/aliases instead of a freely named report design.
    """
    if len(profile.facilities) < 2:
        return False
    boilerplate = {
        "a", "an", "the", "and", "for", "of", "at", "in", "to", "enfra", "bernhard",
        "monthly", "month", "report", "reports", "status", "progress", "update", "summary",
        "operations", "operation", "operational", "maintenance", "review", "management",
        "asset", "assets", "facility", "facilities", "site", "sites", "hospital", "hospitals",
        "individual", "multi", "multiple", "combined", "group", "region", "regional",
        "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
        *_words(profile.contract).split(),
        "".join(word[0] for word in _words(profile.contract).split()),
        *(name.casefold() for name in calendar.month_name if name),
        *(name.casefold() for name in calendar.month_abbr if name),
    }
    return any(token.isalpha() and token not in boilerplate for token in _words(profile.title).split())


def authoritative_cover_lines(inspection):
    """Only witnessed first-page cover text grants source-site/month authority.

    Legacy hand-constructed inspections have no physical-page receipt. Their
    title candidates remain usable for tests/older saved data, while a freshly
    inspected DOCX never upgrades later-page unheaded narrative into a cover.
    """
    lines = getattr(inspection, "cover_title_candidates", None)
    if lines is not None:
        return tuple(lines)
    # Older hand-built/imported inspections have no physical cover receipt.
    # Preserve their existing cover-item inference so saved/imported identity
    # contracts are not silently reinterpreted; new DOCX inspections always
    # set the field and never admit text from an unheaded later page.
    return tuple((*inspection.title_candidates, *(
        item.text for item in inspection.items
        if item.kind == "text" and item.part == "word/document.xml"
        and item.section in ("", "cover") and 0 <= item.position <= 80)))


def cover_report_periods(inspection):
    """Explicit report-month captions, including split title/month cover lines."""
    lines = authoritative_cover_lines(inspection)
    candidates = (*lines, *(a + " " + b for a, b in zip(lines, lines[1:])))
    periods = set()
    for title in candidates:
        identified, _ = report_period_from_title_candidates((title,))
        if identified is not None:
            periods.add((identified.year, identified.month))
        # The strict reporting-label reader does not cover MM/YYYY; admit that
        # format only when it appears next to explicit report/month wording.
        # Never use an issue/printed/signature date as a report-month vote.
        headline = re.split(r"\b(?:printed|prepared|issued|signed)?\s*Date\s*:", title,
                            maxsplit=1, flags=re.I)[0]
        if re.search(r"\b(?:monthly\s+(?:report|review)|report(?:ing)?\s+(?:month|period))\b", headline, re.I):
            periods.update(mentioned_periods(headline))
        # Covers sometimes put the report month on a line of its own.
        # A standalone month/year is authoritative; a signature or issue
        # date, service event, or incidental narrative remains untrusted.
        if re.fullmatch(r"\s*(?:month\s*(?:of|:)\s*)?"
                        r"(?:[A-Za-z]{3,9}\.?\s+20\d{2}|(?:0?[1-9]|1[0-2])/20\d{2})\s*",
                        title, re.I):
            periods.update(mentioned_periods(title))
    return tuple(sorted(periods))


# Words that many sites share. They never tell one site from another.
GENERAL_SITE_WORDS = frozenset({
    "and", "building", "campus", "center", "centre", "clinic", "community", "facility",
    "health", "healthcare", "hospital", "medical",
})
_PLURAL_SITE_WORD = re.compile(r"\b(building|campus|center|centre|clinic|hospital)(?:e?s)\b")
_JOINING = r"[^\S\n]*(?:&|\+|/|\band\b)[^\S\n]*"
# Whoever prepared the report is not one of its sites.
_SIGNED_LINE = re.compile(
    r"^\W*(?:prepared|submitted|written|issued|presented|compiled|reviewed|approved|signed)\b|@", re.I)


def _site_terms(site):
    """A site's complete names as plain words, with and without a joining "and" or "&"."""
    terms = []
    for name in (site.title, *site.aliases):
        spelled = _words(name.replace("&", " and "))
        terms += (_words(name), spelled, " ".join(w for w in spelled.split() if w != "and"))
    return tuple(dict.fromkeys(filter(None, terms)))


def _site_initials(site):
    """The capitals a longer site name is written as: USH, UMMC, NWCH."""
    found = []
    for name in (site.title, *site.aliases):
        words = [w for w in re.findall(r"[A-Za-z][A-Za-z'\u2019]*", name) if w.casefold() not in ("and", "the")]
        if len(words) > 2:
            found.append("".join(w[0] for w in words).casefold())
    return found


def _short_names(site):
    """A site's own words, without the closing "Hospital" or "Medical Center"."""
    found = []
    for words in (_words(name).split() for name in (site.title, *site.aliases)):
        found += (" ".join(words[:end]) for end in range(1, len(words))
                  if set(words[end:]) <= GENERAL_SITE_WORDS and not set(words[:end]) <= GENERAL_SITE_WORDS)
    return found


def _names_of_one(sites, names_of, *, taken=()):
    """{name: its site} for the names that exactly one of these sites has."""
    owners = {}
    for site in sites:
        for name in names_of(site):
            owners.setdefault(name, {})[site.key] = site
    return {name: next(iter(found.values())) for name, found in owners.items()
            if len(found) == 1 and name not in taken}


def _joined_sites(line, names, initials):
    """Two or more sites joined in one line: "Unity and USH", "North, East & West Hospitals".

    Each name must stand directly at the joining word and belong to another
    site, so "Operations and Maintenance" or a town after a hospital adds none.
    """
    if not re.search(_JOINING, line, re.I):
        return ()

    def beside(text, *, before):
        capitals = re.search(r"\b([A-Z]{3,})\W*$" if before else r"^\W*([A-Z]{3,})\b", text)
        if capitals and capitals[1].casefold() in initials:
            return initials[capitals[1].casefold()]
        words = _words(_PLURAL_SITE_WORD.sub(r"\1", text.casefold())).split()
        for length in range(len(words), 0, -1):
            if site := names.get(" ".join(words[-length:] if before else words[:length])):
                return site
        return None

    # "A, B and C" is one list. A comma alone also stands before a town.
    parts = re.split(_JOINING + r"|[^\S\n]*,[^\S\n]*", line, flags=re.I)
    pairs = ((beside(left, before=True), beside(right, before=False)) for left, right in zip(parts, parts[1:]))
    return tuple(site for left, right in pairs if left and right and left.key != right.key for site in (left, right))


def cover_site_names(inspection, known_sites):
    """(site, its name) for the known sites the actual cover names, never from body pages.

    A complete name or alternate name counts wherever the cover writes it. A
    longer name also counts in its capitals (USH), and a short name where the
    cover joins it to another site (Unity and USH).
    """
    known_sites = tuple(known_sites)
    lines = authoritative_cover_lines(inspection)
    cover = " " + _words("\n".join(lines)) + " "
    complete = _names_of_one(known_sites, _site_terms)
    written = {term for site in known_sites for term in _site_terms(site)}
    initials = _names_of_one(known_sites, _site_initials, taken=written)
    names = {**_names_of_one(known_sites, _short_names, taken=written), **complete}
    shortened = {}
    for line in (line for line in lines if not _SIGNED_LINE.search(line)):
        found = [initials.get(word.casefold()) for word in re.findall(r"\b[A-Z]{3,}\b", line)]
        shortened.update((site.key, site) for site in (*found, *_joined_sites(line, names, initials)) if site)
    matches = []
    for site in known_sites:
        matches += ((site, term) for term in _site_terms(site) if " " + term + " " in cover)
        if site.key in shortened:
            matches.append((site, _words(site.title)))
    # A short alias such as Unity must not manufacture a second site when the
    # document explicitly names Unity Specialty Hospital.
    return tuple((site, term) for site, term in matches
                 if not any(other.key != site.key and term != longer
                            and " " + term + " " in " " + longer + " "
                            for other, longer in matches))


def source_sites(inspection, known_sites):
    """The known sites the actual cover names, never from body pages."""
    return tuple({site.key: site for site, _ in cover_site_names(inspection, known_sites)}.values())


def cover_group(inspection, contract, profiles):
    """The saved multi-site report whose own group name this cover carries, if only one fits."""
    cover = " " + _words("\n".join(authoritative_cover_lines(inspection))) + " "
    groups = [p for p in profiles if p.contract == contract and _named_group(p)
              and " " + _words(p.title) + " " in cover]
    memberships = {tuple(sorted(f.key for f in p.facilities)) for p in groups}
    return groups[0] if len(memberships) == 1 else None


def cover_sites(inspection, contract, known_sites, profiles):
    """The sites a cover names, or the confirmed sites of the group it names."""
    sites = source_sites(inspection, known_sites)
    group = cover_group(inspection, contract, profiles)
    # A known group name supplies its already confirmed membership.
    if group is not None and {s.key for s in sites} <= {s.key for s in group.facilities}:
        return group.facilities
    return sites


def mentioned_periods(text):
    """Dates with explicit years; undated words such as 'September' stay unknown."""
    periods = set()
    for month in range(1, 13):
        name = calendar.month_name[month]
        variants = rf"{name}|{name[:3]}\.?"
        if month == 9:
            variants += r"|Sept\.?"
        for match in re.finditer(
                rf"\b(?:{variants})\s+(?:\d{{1,2}}(?:st|nd|rd|th)?,?\s+)?(20\d{{2}})\b",
                text, re.IGNORECASE):
            periods.add((int(match[1]), month))
        for match in re.finditer(
                rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+(?:{variants})\s+(20\d{{2}})\b",
                text, re.IGNORECASE):
            periods.add((int(match[1]), month))
    for match in re.finditer(r"\b(20\d{2})[-/](0?[1-9]|1[0-2])(?:[-/]\d{1,2})?\b", text):
        periods.add((int(match[1]), int(match[2])))
    for match in re.finditer(r"\b(0?[1-9]|1[0-2])/\d{1,2}/(20\d{2})\b", text):
        periods.add((int(match[2]), int(match[1])))
    # Self-contained MM/YYYY dates are valid on covers and in body facts.
    # A Windows path, work-order suffix, longer date or decimal is not a date.
    for match in re.finditer(
            r"(?<![\w/\\.\-])(0?[1-9]|1[0-2])/(20\d{2})(?![\w/\\.\-])",
            text):
        periods.add((int(match[2]), int(match[1])))
    return periods


def _names_earlier_month(text, source_period, requested):
    """True when text names the source report's month or any earlier date.

    A bare month word ("October vendor evidence") has no year, so it is only
    read against the source report's own cover month. Bare "May" without
    a day is skipped because it is also an ordinary word.
    """
    periods = mentioned_periods(text)
    if any(p < requested for p in periods):
        # A current-month mention does not make the older part of the same
        # paragraph current. Keep mixed-period text together for review.
        return True
    # A yearless month/day can also be a ratio; this is only a reason to
    # review the text, not an inferred event date or completion.
    if re.search(rf"(?<![\w/\\.\-])0?{source_period[1]}/(?:0?[1-9]|[12]\d|3[01])(?![\w/\\.\-])", text):
        return True
    name = calendar.month_name[source_period[1]]
    variants = (name, calendar.month_abbr[source_period[1]])
    if source_period[1] == 9:
        variants += ("Sept",)
    month = r"(?:" + "|".join(map(re.escape, variants)) + r")"
    # A year-qualified future/current occurrence is not a bare reference to
    # the source month. A separate bare occurrence still needs review even
    # when the same paragraph also names a current or future explicit date.
    undated = re.sub(rf"\b{month}\.?(?:\s+\d{{1,2}}(?:st|nd|rd|th)?,?)?\s+20\d{{2}}\b", " ", text,
                     flags=re.IGNORECASE)
    undated = re.sub(rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{month}\.?\s+20\d{{2}}\b", " ", undated,
                     flags=re.IGNORECASE)
    if name == "May":
        # A bare "may" is commonly a verb; a day beside the month still
        # identifies the earlier source month for review.
        day = r"(?:0?[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?"
        return re.search(rf"\b(?:May\s+{day}|{day}\s+May)\b", undated, re.IGNORECASE) is not None
    return re.search(rf"\b{month}\b", undated, re.IGNORECASE) is not None


# A source cover can be one month behind unfinished work. A *planned* event
# mentioned for the requested month is not proof that the event happened.
# Inspect clauses rather than all body dates together: a completed September
# repair and an October schedule often occur in adjacent paragraphs.
_PROSPECTIVE = re.compile(
    r"\b(?:plan(?:s|ned|ning)?|schedul(?:e|ed|ing)|upcoming|future|"
    r"expect(?:ed|ing|s)?|anticipat(?:ed|ing|e)?|intend(?:ed|s)?|"
    r"propos(?:ed|al)|forecast|projected|targeted|tentative|"
    r"will|to\s+be|not\s+yet|pending)\b", re.IGNORECASE
)


def _target_month_evidence(text, requested):
    """(dated actual/unclear work, scheduled-only mention) in one source item.

    Date detection intentionally reuses the existing explicit-year rules.
    A future-looking clause can contain the right month while describing
    work which has not occurred. Such text stays editable and is not
    automatically discarded; it simply needs the ordinary period review.
    """
    current = planned = False
    clauses = re.split(r"[;\n]+|(?<=[.!?])\s+(?=[A-Z])", text)
    for clause in clauses:
        if requested not in mentioned_periods(clause):
            continue
        if _PROSPECTIVE.search(clause):
            planned = True
        else:
            current = True
    return current, planned


def merge_source_site_choices(*groups):
    """Keep saved identities without losing known aliases on the same key.

    A target/saved site may have no aliases. Replacing the catalog entry with
    that record must not erase distinctive cover abbreviations. Different
    titles for one key remain ambiguous and are not silently combined.
    """
    choices = {}
    for group in groups:
        for site in group:
            prior = choices.get(site.key)
            if prior is not None and _words(prior.title) == _words(site.title):
                site = replace(site, aliases=tuple(dict.fromkeys((*prior.aliases, *site.aliases))))
            choices[site.key] = site
    return tuple(choices.values())


def analyze_starting_report(inspection, profile, period, known_sites=(), *, confirmed_sites=None,
                            known_profiles=(), confirmed_period=None):
    known = {}
    # Existing target membership wins over a catalog's spelling/key for the
    # same named facility. A directory import must not turn a same-site report
    # into a different-site design just because it generated a longer slug.
    for site in (*profile.facilities, *known_sites):
        names = {_words(n) for n in (site.title, *site.aliases)}
        overlaps = [prior for prior in known.values()
                    if names.intersection(_words(n) for n in (prior.title, *prior.aliases))]
        if len(overlaps) == 1:
            prior = overlaps[0]
            known[prior.key] = replace(prior, aliases=tuple(dict.fromkeys((*prior.aliases, *(n for n in (site.title, *site.aliases) if n != prior.title)))))
        else:
            known.setdefault(site.key, site)
    sites = (tuple(confirmed_sites) if confirmed_sites is not None
             else cover_sites(inspection, profile.contract, known.values(), (*known_profiles, profile)))
    target = {site.key for site in profile.facilities}
    source_keys = {s.key for s in sites}
    if sites and source_keys == target:
        relation = "same"
    elif sites and source_keys < target:
        # A source covering only some of the report's sites is a subset, not
        # a foreign report: its covered-site content belongs in this report
        # (contract-wide pictures once; contact rows site-scoped), while a
        # disjoint source stays fully excluded as "other".
        relation = "subset"
    elif sites:
        relation = "other"
    else:
        relation = "unknown"
    current, older, uncertain, prospective, prior_capital_notes = [], [], [], [], []
    prior_outside_monthly = set()
    requested = (period.year, period.month)
    report_periods = cover_report_periods(inspection)
    if confirmed_period is not None:
        if tuple(confirmed_period) not in report_periods:
            raise ValueError("The selected source reporting month is not on this original cover.")
        source_period = tuple(confirmed_period)
    elif len(report_periods) == 1:
        source_period = report_periods[0]
    elif len(report_periods) > 1:
        source_period = None  # Require one explicit, source-bound choice in the UI.
    else:
        # A plain date or print/issue timestamp cannot certify a report month.
        source_period = None
    period_blocks = MONTHLY_BLOCKS | PERIOD_REVIEW_BLOCKS
    known_slots = {b.key for section in known_sections() for b in section.blocks} | {
        b.key for b in layout_blocks()}
    known_section_keys = {section.key for section in known_sections()}
    capital_captions = (_capital_picture_captions(inspection.items)
                        if source_period and source_period < requested else {})
    for item in inspection.items:
        if is_formatting(item):
            continue
        slot = item.suggested_slot
        # Text with no recognized slot uses the same section fallback as the
        # automatic import plan. Captions must not evade month review because
        # the inspector left their individual routing hint empty. Do not infer
        # a monthly role for cover/unknown sections or for standing tables.
        if (item.kind == "text" and slot not in known_slots
                and item.section in known_section_keys):
            slot = default_slot(item.section)
        if item.id in capital_captions:
            continue  # Not monthly narrative or undated work.
        if (item.section == "capital" and item.kind == "text"
                and source_period and source_period < requested and not source_text_role(item)
                and not (slot == "end_of_life" and standing_asset_heading(item.text))):
            # The prior report can supply standing Capital tables. Its prose
            # is not fresh monthly work, even when it mentions the new month.
            prior_capital_notes.append(item.id)
            continue
        if (item.section == "subcontractors" and item.kind in ("text", "image")
                and source_period and source_period < requested
                and not (slot or "").startswith("divider_")
                and not source_text_role(item)):
            # Section 6 carries a standing vendor roster (the table). Prose
            # and report pages beside it are an earlier month's service
            # evidence, not a new completion, so a new month keeps only the
            # roster. The original file keeps the evidence unchanged.
            older.append(item.id)
            continue
        if (slot == "mbcx_status" and item.kind == "text"
                and source_period and source_period < requested):
            # The MBCx status note has no editor (owner decision, 25 Nov
            # 2026), so an earlier month's note is left out, not held for a
            # month check. The original file keeps it unchanged.
            older.append(item.id)
            continue
        if slot not in period_blocks:
            # Prose in a section with no monthly text block (for example a
            # vendor-status narrative under the subcontractor table) is still
            # dated work. When it names the earlier source month, or only
            # earlier dated months, hold it for the same month review.
            if (item.kind == "text" and item.section in known_section_keys
                    and source_period and source_period < requested
                    and not source_text_role(item)
                    and _names_earlier_month(item.text, source_period, requested)):
                uncertain.append(item.id)
                prior_outside_monthly.add(item.id)
            continue
        # Explicit source examples, author instructions, and placeholders are
        # not evidence of completed work even when their cells contain this
        # report's date. Keep the original and require an explicit role choice.
        if item.kind == "image" or source_text_role(item) or source_table_role(item):
            uncertain.append(item.id)
            continue
        text = "\n".join((item.text, *(" ".join(row) for row in item.rows)))
        periods = mentioned_periods(text)
        actual_month, scheduled_month = _target_month_evidence(text, requested)
        if scheduled_month:
            # A matching *future plan* is not a completion record. Even when
            # an actual current task appears elsewhere, review this distinct
            # planned paragraph or source table before presenting it as work.
            prospective.append(item.id)
        if actual_month:
            current.append(item.id)
        # Only standalone dated prose is safely left out automatically. Tables
        # can contain cumulative history; images cannot inherit a nearby date.
        elif (slot in MONTHLY_BLOCKS and item.kind == "text" and periods
              and all(p < requested for p in periods)):
            older.append(item.id)
        else:
            uncertain.append(item.id)
    # A cover can lag unfinished body edits. An incidental scheduled target-
    # month mention must neither waive independent undated work review nor
    # become current work simply because another paragraph is genuinely dated.
    # A scheduled-only source table also needs review, without removing rows.
    period_review = tuple(i.id for i in inspection.items if (
        source_period and source_period < requested and
        ((i.kind == "text" and i.id in uncertain and (not current or i.id in prior_outside_monthly)
          and not source_text_role(i))
         or (i.kind in ("text", "table") and i.id in prospective))))
    return StartingReportAnalysis(sites, relation, tuple(current), tuple(older), tuple(uncertain),
                                  source_period, period_review, tuple(prior_capital_notes), tuple(capital_captions.items()))


def _cover_photo_window(items):
    """The first cover section and its one immediately adjacent photo panel.

    Some reports put the title/logo and building photo in separate Word
    sections. Only an adjoining picture-only panel can extend the cover;
    Contents, report content and later unlabelled image pages cannot do so.
    """
    body = tuple(item for item in items if item.part == "word/document.xml" and item.position)
    cover = tuple(item for item in body if item.section in ("", "cover"))
    earliest = min((item.word_section for item in cover), default=None)
    if earliest is None:
        return (), 0
    # A contents heading closes the cover, not incidental prose such as
    # "The contents of this report are confidential." Allow a wrapped title.
    stop = min((item.position for item in body
                if item.section not in ("", "cover")
                or (item.kind == "text" and re.search(
                    r"^\s*(?:table\s+of\s+)?contents[ \t]*:?[ \t]*(?:\n|$)", item.text, re.I | re.M))),
               default=max((item.position for item in body), default=0) + 1)
    first = tuple(item for item in cover if item.word_section == earliest and item.position < stop)
    # An existing photograph or unassigned drawing on the first cover stays
    # authoritative. Do not promote another illustration when that art needs
    # a specific recovery of its own. Known branding is not an independent
    # photograph; its unresolved owner remains a separate review requirement.
    independent_art = any(item.kind in ("image", "unsupported")
                          and item.suggested_slot not in ("brand_logo", "client_logo")
                          and not is_logo_artwork(item) and not is_header_artwork(item) for item in first)
    following = tuple(item for item in cover if item.word_section == earliest + 1 and item.position < stop)
    photo_panel = (following and any(item.kind == "image" for item in following)
                   and all(item.kind == "image" or (item.kind == "text"
                           and len(item.text) <= 140 and re.search(r"\b(?:cover|photo(?:graph)?|exterior)\b", item.text, re.I))
                           for item in following))
    return ((earliest, earliest + 1) if not independent_art and photo_panel else (earliest,)), stop


def cover_photo_candidates(items, *, native_furniture_ids=()):
    """Only cover photographs, not logos, dividers or package leftovers."""
    from app.monthly_report_sections import small_artwork
    items = tuple(items)
    cover_sections, stop = _cover_photo_window(items)
    possible = tuple(item for item in items
                     if item.kind == "image" and item.id not in native_furniture_ids
                     and item.part == "word/document.xml"
                     and item.section in ("", "cover")
                     and not is_logo_artwork(item) and not is_header_artwork(item)
                     and not item.suggested_slot.startswith("divider_")
                     and not small_artwork(item))
    if not possible:
        return ()
    return tuple(item for item in possible if item.word_section in cover_sections and item.position < stop)


def cover_photo_choice_pending(items, plan, *, native_furniture_ids=()):
    """No automatic approval when a plausible source photo has no decision.

    Choosing an imported occurrence, an explicit No-photo receipt scoped to
    these exact candidates, or a deliberate replacement is sufficient. A
    template/whole-cover omission never claims to have recovered the photo.
    """
    if plan.get("omit"):
        return False
    candidates = cover_photo_candidates(items, native_furniture_ids=native_furniture_ids)
    if not candidates:
        return False
    identities = tuple(item.id for item in candidates)
    selected = [identity for identity in plan.get("selected", ())
                if plan.get("destinations", {}).get(identity) == "cover_photo"]
    if (len(selected) == 1 and selected[0] in identities
            and not plan.get("cover_photo_omitted")):
        return False
    if (plan.get("cover_photo_omitted")
            and tuple(plan.get("cover_photo_source_ids", ())) == identities
            and not selected):
        return False
    if (not plan.get("cover_photo_omitted")
            and any(slot == "cover_photo" for slot, _ in plan.get("new_assets", ()))):
        return False
    return True


def unresolved_cover_artwork(items, *, native_furniture_ids=()):
    """Visible cover rasters with neither a photo choice nor a known logo role.

    Later Contents art stays in its original Word section. Small artwork and
    non-logo header/footer graphics in the actual cover are not evidence of
    an empty or decorative image; keep their specific recovery reachable.
    """
    items = tuple(items)
    photo_ids = {item.id for item in cover_photo_candidates(items, native_furniture_ids=native_furniture_ids)}
    cover_sections, stop = _cover_photo_window(items)
    from app.monthly_report_static_branding import is_company_artwork_digest
    return tuple(item for item in items if item.kind == "image" and item.position
                 and item.id not in photo_ids
                 and item.suggested_slot not in ("brand_logo", "client_logo")
                 # ENFRA's own verified header logo/panel is page design.
                 and not (item.part.startswith(("word/header", "word/footer"))
                          and is_company_artwork_digest(item.image_digest))
                 and not item.suggested_slot.startswith("divider_")
                 and (item.part != "word/document.xml"
                      or (item.word_section in cover_sections and item.position < stop)))


def suggested_cover_photo(items, *, native_furniture_ids=()):
    """Default to a uniquely plausible large cover picture, never a logo.

    The user can replace the suggestion in the thumbnail gallery. A tie or
    missing size proof leaves the optional cover photo unset instead of
    guessing from arbitrary client artwork.
    """
    candidates = tuple(item for item in cover_photo_candidates(items, native_furniture_ids=native_furniture_ids)
                       if not item.image_width or not item.image_height
                       or 0.42 <= item.image_width / item.image_height <= 2.9)
    if not candidates:
        return None
    tagged = tuple(item for item in candidates if item.suggested_slot == "cover_photo")
    if len(tagged) == 1:
        return tagged[0]
    ranked = sorted(candidates, key=lambda item: item.image_width * item.image_height,
                    reverse=True)
    if len(ranked) == 1:
        return ranked[0]
    first, second = ranked[:2]
    area, runner_up = first.image_width * first.image_height, second.image_width * second.image_height
    return first if area > 40000 and area >= 1.6 * max(1, runner_up) else None


def reuse_identical_saved_cover(plan, section, inspection, path, existing_blocks, *, source_view=None, trusted_brand_refs=()):
    """Keep the existing cover only when each selected contribution matches.

    Unknown header art remains in the source and is not assigned or approved.
    No saved photo, logo, footer, source or prior user choice is overwritten.
    """
    import hashlib
    if (source_view is not None or not plan.get("automatic") or plan.get("omit")
            or plan.get("source_sha256") != inspection.sha256
            or plan.get("source_site_relation") != "same"
            or any(item.kind == "unsupported" for item in section.items)):
        return plan
    unknown = unresolved_cover_artwork(section.items)
    if not unknown or any(not is_header_artwork(item) for item in unknown):
        return plan
    if set(plan.get("questions", ())) != {"Other cover artwork has no confirmed photograph or logo role."}:
        return plan
    items = {item.id: item for item in section.items}
    selected = tuple(plan.get("selected", ()))
    if not selected or any(identity not in items for identity in selected):
        return plan
    destinations = plan.get("destinations", {})
    if sum(destinations.get(identity) == "cover_photo" for identity in selected) != 1:
        return plan
    try:
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != inspection.sha256:
                return plan
        from app.monthly_report_import import read_import_image
        # Another large body image might be an alternate photo, not decorative
        # furniture. Ignore it only when its normalized bytes exactly match an
        # already-selected current brand/client logo; otherwise keep review.
        chosen_photo = next(identity for identity in selected
                            if destinations.get(identity) == "cover_photo")
        candidates = cover_photo_candidates(section.items)
        if chosen_photo not in {item.id for item in candidates}:
            return plan
        logo_refs = {reference for key in ("brand_logo", "client_logo")
                     for block in (existing_blocks.get(key),)
                     if block is not None and block.source != "Omit"
                     for reference in block.asset_hashes[:1]}
        # Verified shared brand assets can identify an additional source logo,
        # even when the current report still contains an older logo. They never
        # replace or mutate that current report's saved branding here.
        trusted_used = set()
        for candidate in candidates:
            if candidate.id == chosen_photo:
                continue
            image = read_import_image(path, candidate, line_art=True, preserve_transparency=True)
            candidate_ref = hashlib.sha256(image.data).hexdigest() + "." + image.extension
            if candidate_ref not in logo_refs:
                if candidate_ref not in trusted_brand_refs:
                    return plan
                trusted_used.add(candidate_ref)
        for identity in selected:
            item, slot = items[identity], destinations.get(identity)
            current = existing_blocks.get(slot)
            if current is None or current.source == "Omit":
                return plan
            if item.kind == "image" and slot in {"cover_photo", "brand_logo", "client_logo"}:
                if not current.asset_hashes:
                    return plan
                image = read_import_image(path, item, line_art=slot != "cover_photo",
                                          preserve_transparency=slot in {"brand_logo", "client_logo"})
                reference = hashlib.sha256(image.data).hexdigest() + "." + image.extension
                if reference != current.asset_hashes[0]:
                    return plan
            elif item.kind == "text" and slot == "footer_text":
                if plan.get("texts", {}).get(identity, "").strip() != current.text.strip():
                    return plan
            else:
                return plan
    except (ValueError, OSError):
        return plan
    return {**plan, "action": "Leave this section out", "omit": True,
            "selected": [], "destinations": {}, "questions": (), "approved": True,
            "review_required": False,
            "automatic_identical_cover_reuse": True,
            "automatic_brand_identity_refs": tuple(sorted(trusted_used))}


def _older_picture_titles(items, older_items):
    """Map each older-dated picture title to the one picture in its paragraph.

    Matches the builder's own caption pairing: exactly one picture and one
    short single-line title in the same Word paragraph, with no price.
    """
    older = set(older_items)
    places = {}
    for item in items:
        places.setdefault((item.part, item.word_section, item.position), []).append(item)
    titles = {}
    for group in places.values():
        pictures = [i for i in group if i.kind == "image"]
        texts = [i for i in group if i.kind == "text"]
        if len(group) != 2 or len(pictures) != 1 or len(texts) != 1:
            continue
        text, picture = texts[0], pictures[0]
        line = text.text.strip()
        if (text.id not in older or picture.text.strip() or not line
                or "\n" in line or len(line) > 160 or contains_price(line)):
            continue
        titles[text.id] = picture.id
    return titles


# Limited standing diagram identifier, not natural-language claim detection.
# A free-form title, dates, article-led fragments and all sentences remain in
# the original even when Word styled them as captions. Extend the naming
# convention by explicit review, not a list of verbs presumed to be stale.
_STANDING_ART_IDENTIFIER = re.compile(
    r"(?:figure|photo(?:graph)?|diagram|schematic)\s+[1-9]\d{0,2}[a-z]?\s*[:.\-–]\s*"
    r"(?:(?:standing|existing|reference|original)\s+)?"
    r"(?:(?:blue|orange|green|red|electrical|mechanical|piping|controls|plant|"
    r"chiller|boiler|pump|panel|motor|equipment|asset)\s+){0,3}"
    r"(?:diagram|schematic|layout|elevation|detail|photo|photograph)"
    r"(?:\s+(?:id|tag)\s+[a-z]{1,6}-[0-9]{1,8})?", re.IGNORECASE)


def _capital_picture_captions(items):
    """Bind short, price-free labels to a single exact artwork occurrence.

    Shared paragraph is direct location evidence. A separate paragraph must
    explicitly use Word's Caption style and be immediately adjacent; anonymous
    prose beside a drawing does not qualify.
    """
    locations = {}
    for item in items:
        if item.part == "word/document.xml" and item.section == "capital":
            locations.setdefault((item.word_section, item.position), []).append(item)
    result = {}
    for location, group in locations.items():
        for item in group:
            line = item.text.strip()
            if (item.kind != "text" or len(line) > 160 or not _STANDING_ART_IDENTIFIER.fullmatch(line)
                    or source_text_role(item)):
                continue
            same = [part for part in group if part.kind == "image"]
            if len(group) == 2 and len(same) == 1:
                result[item.id] = same[0].id
            elif len(group) == 1 and item.note == "Native Capital artwork caption":
                word, row = location
                neighbors = [part for delta in (-1, 1) for part in locations.get((word, row + delta), ())
                             if part.kind == "image"]
                if len(neighbors) == 1:
                    result[item.id] = neighbors[0].id
    return result


_SINGLE_PICTURE_LABELS = {
    "org_chart": "organization chart",
    "business_hours_workflow": "daytime outage procedure",
    "after_hours_workflow": "after-hours outage procedure",
    "contact_matrix": "contact list",
    "cover_photo": "cover photo",
}


def _picture_fallback_slot(section, item):
    """The destination a section picture takes when it has no slot of its own."""
    slot = item.suggested_slot
    if section.key == "organization" and re.search(
            r"(?:^|[_-])contact[_-]matrix(?:[_.-]|$)",
            item.image_part.rsplit("/", 1)[-1].casefold()):
        return "contact_matrix"
    if not slot and section.key not in ("cover", "other", "proposals", "accounts_receivable"):
        from app.monthly_report_visual_preservation import VISUAL_SLOTS
        slot = VISUAL_SLOTS.get(section.key, "")
    return slot


def _heading_roles(columns):
    return {re.sub(r"[^a-z0-9]", "", re.sub(r"\s+\(\d+\)$", "", str(column)).casefold())
            for column in columns}


def _workflow_cover_sites(profile):
    """Recognize covers against the contract catalog, not only the target."""
    from app.monthly_report_private_build import private_contract_facilities

    known = {site.key: site for site in profile.facilities}
    if not known or len(known) != len(profile.facilities):
        raise ValueError("Workflow recognition requires unambiguous selected sites.")
    frozen = private_contract_facilities(profile)
    if frozen is None:
        from app.monthly_report_site_catalog import site_options
        from app import monthly_report_library as library
        candidates = (*site_options(profile.contract),
                      *(site for saved in library.list_profiles(profile.contract) for site in saved.facilities))
    else:
        # Private jobs must use the catalog frozen with the job, not refresh
        # the shared directory or a different user's current report state.
        candidates = frozen
    for site in candidates:
        names = {_words(name) for name in (site.title, *site.aliases) if _words(name)}
        overlaps = [prior for prior in known.values()
                    if names.intersection(_words(name) for name in (prior.title, *prior.aliases))]
        if len(overlaps) > 1:
            raise ValueError("Workflow recognition has ambiguous facility ownership.")
        if overlaps:
            prior = overlaps[0]
            if site.key in known and known[site.key] != prior:
                raise ValueError("Workflow recognition has conflicting facility identities.")
            prior_names = {_words(name) for name in (prior.title, *prior.aliases)}
            if (site.key != prior.key and _words(site.title) not in prior_names
                    and _words(prior.title) not in names):
                # Two distinct titles sharing only a third alias are not
                # proof that they represent the same facility.
                raise ValueError("Workflow recognition has ambiguous facility ownership.")
            known[prior.key] = replace(prior, aliases=tuple(dict.fromkeys(
                (*prior.aliases, *(name for name in (site.title, *site.aliases) if name != prior.title)))))
        elif site.key in known and known[site.key] != site:
            raise ValueError("Workflow recognition has conflicting facility identities.")
        else:
            known[site.key] = site
    owners = {}
    for site in known.values():
        for name in (site.title, *site.aliases):
            term = _words(name)
            if term and term in owners and owners[term] != site.key:
                raise ValueError("Workflow recognition has ambiguous facility ownership.")
            if term:
                owners[term] = site.key
    return tuple(known.values())


def _authorized_workflow_pictures(path, inspection, profile, source_view=None, *, verify=False, require_policy=True):
    """Recognize pictures only under a contract's explicit automatic-update policy."""
    if path is None or profile is None:
        return {}
    try:
        if source_view is not None:
            if source_view.original_inspection != inspection:
                return {}
            if verify:
                from app.monthly_report_operational_source import verify_inspection
                verify_inspection(path, inspection, source_view)
        from app.monthly_report_workflow_auto_policy import load
        if require_policy and not load(profile.contract).enabled:
            return {}
        # The source's actual cover must identify exactly the selected sites.
        expected = {facility.key for facility in profile.facilities}
        found = {facility.key for facility in source_sites(inspection, _workflow_cover_sites(profile))}
        if not expected or found != expected:
            return {}
        from app.monthly_report_workflow_picture_reader import recognize
        return recognize(path, inspection, verify=verify)
    except (ValueError, OSError):
        return {}  # An unavailable policy or OCR never replaces a default.


def automatic_workflow_selection(path, inspection, plans, profile, period, source_view=None, *, verify=False):
    """Return source-bound selected slots and their unambiguous report month.

    Selection is independent of freshness so a policy change or concurrent
    update between the import and publish steps cannot turn an automatic
    decision into an unrestricted manual save.
    """
    claimed = {identity: slot for plan in plans
               if plan.get("automatic") and not plan.get("omit")
               and plan.get("source_sha256") == inspection.sha256
               and plan.get("source_site_relation") == "same"
               for identity, slot in plan.get("automatic_workflow_pictures", {}).items()
               if identity in plan.get("selected", ()) and plan.get("destinations", {}).get(identity) == slot}
    selected = set(claimed.values())
    if not claimed:
        return set(), ""
    recognized = _authorized_workflow_pictures(path, inspection, profile, source_view,
                                               verify=verify, require_policy=False)
    if any(recognized.get(identity) != slot for identity, slot in claimed.items()):
        # Keep the automatic marker when source verification fails. Otherwise
        # a replaced source could turn an old automatic approval into a manual
        # publication during the final save.
        return selected, ""
    periods = cover_report_periods(inspection)
    if period is None or len(periods) != 1 or periods[0] > (period.year, period.month):
        return selected, ""
    year, month = periods[0]
    return selected, f"{year:04d}-{month:02d}"


def _fresh_automatic_workflow_pictures(path, inspection, plans, profile, period, source_view=None):
    """Only recognize a uniquely dated report newer than each saved default."""
    selected, source_period = automatic_workflow_selection(
        path, inspection, plans, profile, period, source_view, verify=True)
    if not selected or not source_period:
        return {}
    from app.monthly_report_workflow_auto_policy import load
    from app.monthly_report_workflow_standards import load_standards
    policy = load(profile.contract)
    if not policy.enabled:
        return {}
    saved = {entry.key: entry for entry in load_standards(profile.contract).workflows}
    return {identity: slot for identity, slot in
            _authorized_workflow_pictures(path, inspection, profile, source_view).items()
            if slot in selected and source_period > max(policy.baseline_period,
                saved[slot].source_period if slot in saved else "")}


def standing_asset_heading(text) -> bool:
    """The covered-asset tables' own titles, which stay the same each month.

    A caption with a count, a date or an item range describes one month's
    list and stays with the earlier report (#1780).
    """
    text = " ".join(str(text or "").split())
    return (0 < len(text) <= 120 and not re.search(r"[0-9.!?]\s*$|[0-9]", text)
            and bool(re.match(r"contract\s+asset\s+(?:list|end\s+of\s+useful\s+life)", text, re.I)))


def asset_list_columns(columns) -> bool:
    """A covered-asset list: an asset identifier or designation and life year."""
    from app.monthly_report_training_asset_scope import _asset_table
    from app.monthly_report_capital_replacement import _columns
    return bool(_asset_table(columns) or _columns(columns, ("asset", "year")))


def end_of_life_table(table) -> bool:
    """A covered-asset table: facility + asset + replacement timing, no recommendation."""
    roles = _heading_roles(table.columns)
    facility = bool(roles & {"facility", "facilityname", "site", "sitename"})
    asset = bool(roles & {"asset", "assetid", "equipmentid", "coveredasset", "equipment"})
    timing = bool(roles & {
        "expectedreplacementtiming", "replacementtiming", "expectedreplacement",
        "endofusefullife", "usefullifeend", "endoflife", "replacementyear",
        "expectedendoflife", "usefullife",
    })
    recommendation = bool(roles & {"recommendation", "recommendedaction", "capitalrecommendation"})
    return facility and asset and timing and not recommendation


def automatic_section_plans(inspection, analysis, *, preferred_logos=(), native_design=False, source_view=None,
                            native_art_review=None, source_path=None, profile=None, period=None):
    """Pre-fill recognizable content; ask only about unresolved source content.

    'approved' satisfies the existing import builder's structural validation.
    It does not mean the writer reviewed automatically routed pictures; that
    distinction is enforced by build_starting_import below.
    """
    from app.monthly_report_native_art_review import native_cover_furniture_ids
    furniture_ids = native_cover_furniture_ids(inspection.items) if source_view is not None else ()
    kept_native = set()
    if native_art_review is not None:
        if source_view is None or source_path is None or profile is None or period is None or analysis.site_relation not in ("same", "subset"):
            raise ValueError("Native artwork preservation requires a verified same-site or covered-site source and report scope.")
        from app.monthly_report_native_art_review import verify_native_art_review
        preserved = verify_native_art_review(source_path, source_view, profile, period, native_art_review)
        if preserved is not None:
            kept_native = {item.original_id for item in preserved.inventory.occurrences}
    known = {b.key for s in known_sections() for b in s.blocks} | {b.key for b in layout_blocks()}
    section_keys = {s.key for s in known_sections()}

    def resolved_slot(section, slot):
        return slot if slot in known else (default_slot(section.key) if section.key in section_keys else slot)

    def monthly_slot(section, slot):
        return resolved_slot(section, slot) in MONTHLY_CARRYOVER_BLOCKS

    single_picture = {b.key: b.type == "image_page" for s in known_sections() for b in s.blocks}
    # Appendix outage diagrams often sit outside every recognized section
    # (they land in cover/other) or under an appendix heading. The words
    # printed with a picture identify its page. Section reviews drop
    # heading/caption texts, so read them from the full inspection sequence.
    titles = read_titles(inspection.items)
    named_pages = titles.roles
    automatic_workflows = {}
    if analysis.site_relation == "same":
        automatic_workflows = _authorized_workflow_pictures(source_path, inspection, profile, source_view)
        for identity, slot in automatic_workflows.items():
            # An explicit Word caption always outranks a visual suggestion.
            named_pages.setdefault(identity, slot)
    if analysis.site_relation in ("same", "subset"):
        # A hand-made report often prints each title inside its picture instead.
        from app.monthly_report_workflow_picture_reader import printed_pages
        named_pages.update(printed_pages(source_path, inspection, titles, named_pages))

    def picture_slot(section, item):
        if item.id in named_pages:
            return named_pages[item.id]
        return _picture_fallback_slot(section, item)

    def explicit_chart_label(picture):
        return named_pages.get(picture.id) == "org_chart"

    result = {}
    for section in section_reviews(inspection, source_view=source_view):
        cover_default = suggested_cover_photo(section.items, native_furniture_ids=furniture_ids) if section.key == "cover" else None
        cover_unknown = {item.id for item in unresolved_cover_artwork(section.items, native_furniture_ids=furniture_ids)} if section.key == "cover" else set()
        cover_unknown -= set(named_pages)
        plan = {"key": section.key, "action": "Keep and review", "target": section.key,
                "omit": False, "selected": [], "texts": {}, "tables": {}, "destinations": {},
                "new_assets": [], "image_notes": {}, "automatic": True, "approved": True,
                "source_sha256": inspection.sha256, "source_site_relation": analysis.site_relation}
        if section.key == "cover" and native_art_review is not None:
            plan["native_art_review"] = native_art_review
        if analysis.site_relation not in ("same", "subset"):
            plan["unsupported_reviewed"] = True
        if analysis.site_relation == "subset":
            # The review and the build scope this source's contributions to
            # the sites it actually covers; the uncovered sites get nothing.
            plan["covered_sites"] = tuple(s.key for s in analysis.source_sites)
        questions = []
        auto_notes = []
        # A dated title typed in the same Word paragraph as its one picture
        # is that picture's caption (vendor, report type, date), not
        # last month's narrative. Keep it with the picture when the picture
        # itself is kept, so the writer updates a date rather than retyping
        # the whole caption. The period check still flags the old month.
        older_titles = {title: picture for title, picture
                        in _older_picture_titles(section.items, analysis.older_items).items()
                        if title not in titles.owners}
        if section.key == "capital":
            older_titles.update(analysis.prior_capital_captions)
        deferred_titles = {}
        # The contract's covered-asset list can follow this month's training
        # notes. From its title on, its title and tables are standing content
        # that carries into the new month beside fresh training (#1780).
        asset_list = False
        for item in section.items:
            if section.key == "training" and item.kind == "text" and standing_asset_heading(item.text):
                asset_list = True
            standing_table = None
            if asset_list and item.kind == "table":
                listed = table_without_prices(item)[0]
                if listed and asset_list_columns(listed.columns):
                    standing_table = listed
                else:
                    # Any other table ends the list; it is this month's work.
                    asset_list = False
            slot = item.suggested_slot
            if native_design and slot.startswith("divider_"):
                # Record the exact source image consumed by the native design.
                # Replaying it must not look like a new human omission.
                if item.kind == "image" and analysis.site_relation in ("same", "subset"):
                    plan.setdefault("automatic_divider_skips", {}).setdefault(slot, []).append(item.id)
                continue  # The pinned native master owns its page art, not monthly content.
            # Only exact, independently approved ENFRA page furniture may cross
            # sites. Client marks, unverified "brand logo" captions and native
            # divider pixels may carry source-site identity. The target's pinned
            # design remains its own contract-scoped owner.
            from app.monthly_report_static_branding import is_company_artwork_digest
            design = (item.kind == "image" and slot == "brand_logo"
                      and is_company_artwork_digest(item.image_digest))
            if analysis.site_relation not in ("same", "subset") and not design:
                # Different sites may reuse table headings, never their rows.
                if item.kind == "table" and section.key not in ("cover", "other"):
                    table, _ = table_without_prices(item)
                    if table:
                        plan["selected"].append(item.id)
                        plan["tables"][item.id] = replace(table, rows=())
                continue
            if slot in preferred_logos:
                # This is an automatic use of the report's current logo, not
                # an operator deselecting a source contribution. A verified
                # same-source receipt may retain only these exact image roles.
                if item.kind == "image" and slot in ("brand_logo", "client_logo"):
                    plan.setdefault("automatic_logo_skips", {}).setdefault(slot, []).append(item.id)
                continue
            if source_text_role(item) and section.key != "cover":
                plan.setdefault("content_role_required", []).append(item.id)
                questions.append("Review source instructions or example text.")
                continue
            if source_table_role(item):
                plan.setdefault("table_role_required", []).append(item.id)
                questions.append("Review source table instructions or examples.")
                continue
            if item.id in analysis.prior_capital_notes:
                # Do not stage it for edit or selection under standing table roles.
                plan.setdefault("prior_capital_notes", []).append(item.id)
                plan["prior_capital_source_period"] = analysis.source_period
                auto_notes.append("Capital renewal notes from the earlier starting report are not carried forward. "
                                  "The notes remain in the original; enter this month's updates in the report.")
                continue
            if item.id in older_titles or item.id in titles.owners:
                deferred_titles[item.id] = item
                continue
            if item.id in analysis.older_items and (
                    item.kind != "image" or section.key == "subcontractors"):
                # Subcontractor pictures beside the roster are an earlier
                # month's vendor report pages (see analyze_starting_report).
                # Old prose is not current-month work. Its photos are still
                # source artwork belonging to this exact section, however:
                # retain them with immutable source/month provenance so they
                # can be updated, rather than making every image disappear
                # merely because the uploaded report is from August.
                continue
            if section.key == "cover" and item.kind == "text" and slot != "footer_text":
                continue  # The target report already supplies its cover title/date.
            if (item.kind == "unsupported" and section.key == "cover"
                    and "brand_logo" in preferred_logos and "client_logo" in preferred_logos):
                # The cover design is not taken from the uploaded report: the
                # ENFRA logo comes from saved branding and the client logo from
                # the contract library. Drawings left behind need no review.
                plan["unsupported_reviewed"] = True
                plan["cover_art_left_behind"] = True
                continue
            if item.kind == "unsupported":
                # Never treat an unrendered source drawing as absent or as a
                # harmless omission. The section requires safe preservation or
                # a named replacement. Native artwork the inspector recognizes
                # as reusable design is filtered separately by section_reviews.
                from app.monthly_report_sections import monthly_unsupported_item
                if monthly_unsupported_item(item, section.key):
                    # Monthly artwork starts fresh and is never carried
                    # over, so it needs no preservation question. Artwork
                    # resolving to a standing slot (a section divider, the
                    # org chart) still blocks until preserved or replaced.
                    plan.setdefault("monthly_not_carried", []).append(item.id)
                    continue
                questions.append(
                    "A Word diagram or image in this section needs preservation. "
                    "Its original section is retained; prepare its complete "
                    "pages or provide a clear replacement before continuing."
                )
                continue
            if section.key == "other" and item.id not in named_pages:
                questions.append("Choose where the additional content belongs.")
                continue
            if item.id in named_pages:
                slot = named_pages[item.id]
                if not slot:
                    plan.setdefault("ambiguous_workflow_pictures", []).append(item.id)
                    questions.append("Choose which outage procedure this picture shows, or leave it out."
                                     if set(titles.pages[item.id]) <= set(WORKFLOW_PICTURES) else
                                     "Choose each organization picture's purpose, or leave it out.")
                    continue
            if item.kind == "image":
                if item.id in kept_native:
                    continue  # Exact reviewed native preservation, not a mapped or approved image asset.
                if analysis.site_relation in ("same", "subset") and item.id in cover_unknown:
                    questions.append("Other cover artwork has no confirmed photograph or logo role.")
                    continue
                if section.key == "organization" and item.id not in named_pages and re.search(
                        r"(?:^|[_-])contact[_-]matrix(?:[_.-]|$)",
                        item.image_part.rsplit("/", 1)[-1].casefold()):
                    # Authentic ENFRA reports can embed a picture captioned
                    # only in the *media filename*, e.g. contact_matrix_rev6.
                    # Otherwise the generic organization fallback incorrectly
                    # makes the contact page another org_chart image. Never
                    # infer membership from the filename: source-site checks
                    # have already run above. Photo privacy review remains open.
                    slot = "contact_matrix"
                if not slot and section.key not in ("cover", "other", "proposals", "accounts_receivable"):
                    # A source image inside a recognized Word report section
                    # belongs with that section's visual evidence even when
                    # its individual paragraph lacks a filename or caption.
                    # Quote/receivable images are excluded from this fallback:
                    # they can contain amounts only in pixels.
                    from app.monthly_report_visual_preservation import VISUAL_SLOTS
                    slot = VISUAL_SLOTS.get(section.key, "")
                if (section.key == "organization" and slot == "org_chart"
                        and not explicit_chart_label(item)):
                    # Placement and document order do not prove whether an
                    # unlabeled image is a chart, contact page, or procedure.
                    # In particular, never assign day/night by position.
                    if not small_artwork(item):
                        plan.setdefault("ambiguous_workflow_pictures", []).append(item.id)
                        questions.append("Choose each organization picture's purpose, or leave it out.")
                        continue
                colliders = tuple(
                    other for other in section.items
                    if other.kind == "image" and other.id not in kept_native
                    and not other.suggested_slot.startswith("divider_")
                    and not small_artwork(other)
                    and not (section.key == "organization" and slot == "org_chart"
                             and not explicit_chart_label(other))
                    and picture_slot(section, other) == slot)
                if (slot and section.key not in ("cover", "other")
                        and single_picture.get(slot) and len(colliders) > 1):
                    # Several pictures would all land on one single-picture
                    # page (e.g. both workflow charts on the org chart page).
                    # Only the best match may default to that page — an
                    # explicit analyzer suggestion first, then document order;
                    # the rest stay unassigned — and the question names the
                    # actual conflict instead of a generic unclear purpose.
                    best = next((o for o in colliders if o.suggested_slot == slot), colliders[0])
                    count = len(colliders)
                    # Zero-warning rule: the best match is already chosen, so
                    # this is a quiet note with a swap in the picture choices,
                    # not a question that blocks the review.
                    auto_notes.append(
                        ("Two pictures" if count == 2 else f"{count} pictures")
                        + " are set as "
                        + _SINGLE_PICTURE_LABELS.get(slot, slot.replace("_", " "))
                        + "; the first is used. You can swap it in the picture choices.")
                    if item.id != best.id:
                        continue
                if slot.startswith("divider_") and section.key not in ("cover", "other"):
                    # A section-title picture holds one image. Several pictures
                    # suggested for it must not all default there: the import
                    # merge rejects the whole report (#1275). The first keeps
                    # the slot; the rest wait for an explicit choice.
                    sharing = tuple(
                        other for other in section.items
                        if other.kind == "image" and other.id not in kept_native
                        and other.suggested_slot == slot and not small_artwork(other))
                    if len(sharing) > 1:
                        auto_notes.append(
                            ("Two pictures" if len(sharing) == 2 else f"{len(sharing)} pictures")
                            + " are set behind this section's title; the first is used. You can swap it in the picture choices.")
                        if item.id != sharing[0].id:
                            continue
                if section.key == "cover" and item.id not in named_pages and slot not in ("brand_logo", "client_logo"):
                    # Optional cover photo is one chosen image; even when
                    # several pictures exist the gallery does not need one
                    # approval radio for each unrelated logo/photo.
                    if cover_default is None or item.id != cover_default.id:
                        continue
                    slot = "cover_photo"
                elif small_artwork(item) and item.id not in named_pages:
                    continue
                if section.key != "cover" and (not slot or (slot in ("cover_photo", "brand_logo", "client_logo")
                                and sum(i.kind == "image" and i.suggested_slot == slot for i in section.items) > 1)):
                    if monthly_slot(section, slot):
                        # Monthly pictures start fresh and are never
                        # carried over, clear purpose or not.
                        plan.setdefault("monthly_not_carried", []).append(item.id)
                        plan["destinations"][item.id] = resolved_slot(section, slot)
                        continue
                    questions.append("A picture's purpose is not clear.")
                    continue
            if item.id in analysis.period_review_items:
                plan.setdefault("period_review_items", []).append(item.id)
                if not monthly_slot(section, slot):
                    questions.append("Check the reporting month for this work; the cover shows an earlier month.")
            if item.kind == "text" and contains_price(item.text):
                if monthly_slot(section, slot):
                    plan.setdefault("monthly_not_carried", []).append(item.id)
                    plan["destinations"][item.id] = resolved_slot(section, slot)
                    plan["texts"][item.id] = item.text
                    continue
                # Keep the priced text visible in the card so the operator
                # can edit the pricing out; it stays unselected until then.
                plan["texts"][item.id] = item.text
                questions.append("Remove pricing from the report text.")
                continue
            if item.kind == "table":
                table, _ = table_without_prices(item)
                if not table:
                    continue
                if section.key == "capital" and end_of_life_table(table):
                    # The covered-asset table is its own standing block,
                    # never a second capital-items table.
                    slot = "end_of_life"
                if section.key == "activity":
                    from app.monthly_report_annual_work_order_grid import (
                        annual_site_month_table, annual_grid_candidate, annual_grid_matches_profile)
                    annual = annual_site_month_table(item)
                    if annual_grid_candidate(item):
                        # Exact month headings do not prove the imported sites
                        # belong to the target report or the bands are sound.
                        # The grid is monthly work and never carries over, so
                        # an unverified grid needs no review question.
                        if annual is None or profile is None or not annual_grid_matches_profile(annual, profile):
                            plan.setdefault("monthly_not_carried", []).append(item.id)
                            plan["destinations"][item.id] = "work_orders"
                            continue
                        table = annual
                        slot = "work_orders"
                if table_has_pricing(table.columns, table.rows):
                    if monthly_slot(section, slot):
                        plan.setdefault("monthly_not_carried", []).append(item.id)
                        plan["destinations"][item.id] = resolved_slot(section, slot)
                        plan["tables"][item.id] = table
                        continue
                    questions.append("Check this table's pricing or column headings.")
                    continue
                if slot == "subcontractor_matrix" and item.merged_title_rows:
                    from app.monthly_report_vendor_groups import grouped_vendor_contacts
                    grouped_vendor = grouped_vendor_contacts(item)
                    if grouped_vendor is None:
                        questions.append("Review the vendor table's merged category labels and contact headings.")
                        continue
                    if table_has_pricing(grouped_vendor.columns, grouped_vendor.rows):
                        questions.append("Check the vendor table for pricing before including it.")
                        continue
                    table = grouped_vendor
                plan["tables"][item.id] = table
            if slot not in known:
                slot = default_slot(section.key)
            plan["destinations"][item.id] = slot
            if item.kind == "text":
                plan["texts"][item.id] = item.text
            if (asset_list and slot == "training_summary"
                    and (standing_table is not None or item.kind == "text" and standing_asset_heading(item.text))):
                plan["selected"].append(item.id)
                plan.setdefault("standing_asset_list", []).append(item.id)
            elif slot in MONTHLY_CARRYOVER_BLOCKS:
                # Hard rule: monthly work belongs to the starting report's
                # month and starts fresh. It is recorded so the card and
                # summary can name it, but it is never selected to populate
                # the new report.
                plan.setdefault("monthly_not_carried", []).append(item.id)
            else:
                plan["selected"].append(item.id)
        standing = plan.get("standing_asset_list")
        if standing:
            # A title carries only with the asset table it heads. A title whose
            # list was not carried would print alone (#1780).
            kinds = {item.id: item.kind for item in section.items}
            kept, pending = [], []
            for identity in (item.id for item in section.items if item.id in standing):
                if kinds[identity] == "table":
                    kept.extend((*pending, identity))
                    pending = []
                else:
                    pending.append(identity)
            for orphan in pending:
                plan["selected"].remove(orphan)
                plan.setdefault("monthly_not_carried", []).append(orphan)
            if kept:
                plan["standing_asset_list"] = kept
            else:
                plan.pop("standing_asset_list")
        if section.key == "capital" and analysis.prior_capital_captions:
            plan["prior_capital_captions"] = analysis.prior_capital_captions
        for title_id, picture_id in older_titles.items():
            title = deferred_titles.get(title_id)
            if title is None:
                continue  # Without its picture the title is old narrative.
            if picture_id in plan["selected"]:
                at = plan["selected"].index(picture_id) + 1
                plan["selected"].insert(at, title_id)
            elif picture_id in plan.get("monthly_not_carried", ()):
                # The picture is monthly work that starts fresh; its
                # caption stays recorded with it in the retained original.
                at = plan["monthly_not_carried"].index(picture_id) + 1
                plan["monthly_not_carried"].insert(at, title_id)
            else:
                continue
            plan["destinations"][title_id] = ("capital_renewal" if section.key == "capital"
                else plan["destinations"].get(picture_id) or default_slot(section.key))
            plan["texts"][title_id] = title.text
        keep_titles(plan, titles)
        plan["questions"] = tuple(dict.fromkeys(questions))
        plan["auto_notes"] = tuple(dict.fromkeys(auto_notes))
        plan["approved"] = not questions
        # A section that needed review — or that holds monthly work that
        # starts fresh — keeps its review card reachable after approval, so
        # choices can always be revisited.
        plan["review_required"] = bool(questions) or bool(auto_notes) or bool(plan.get("monthly_not_carried"))
        auto_pictures = {identity: slot for identity, slot in automatic_workflows.items()
                         if identity in plan["selected"] and plan["destinations"].get(identity) == slot}
        if auto_pictures:
            plan["automatic_workflow_pictures"] = auto_pictures
        result[section.key] = plan
    return result


def build_starting_import(path, inspection, plans, *, source_view=None, profile=None, period=None):
    """Build auto-routed content without forging a human picture approval."""
    if source_view is not None:
        from app.monthly_report_operational_source import verified_operation
        with verified_operation(path, source_view, inspection) as operation:
            return _build_starting_import(path, inspection, plans, source_view=operation.view, _operation=operation,
                                          profile=profile, period=period)
    return _build_starting_import(path, inspection, plans, profile=profile, period=period)


def is_standing_artwork(key):
    """Section divider pages and logos: design that does not change by month."""
    return key.startswith("divider_") or key in ("brand_logo", "client_logo")


def _last_months_report(inspection, period):
    """Whether the cover names exactly the month before the report being made."""
    if period is None:
        return False
    from app.monthly_report_period_roll import previous_period
    before = previous_period(period)
    return cover_report_periods(inspection) == ((before.year, before.month),)


def _build_starting_import(path, inspection, plans, *, source_view=None, _operation=None, profile=None, period=None):
    if source_view is not None:
        from app.monthly_report_operational_source import checked_operation
        checked_operation(path, source_view, _operation)
    plans = tuple(plans)
    if not all(p.get("approved") for p in plans):
        raise ValueError("Resolve the remaining starting-report questions before continuing.")
    from app.monthly_report_operational_source import operational_items
    items = operational_items(inspection, source_view)
    # Always validate source-bound roles on a direct or restored import build.
    # A stale decision cannot authorize an edited or replaced source item.
    for plan in plans:
        validate_role_reviews(plan, items, inspection.sha256)
        validate_table_role_reviews(plan, items, inspection.sha256)
    # Check before contribution filtering: Omit cannot erase its conflicting
    # preservation record or move an exact target into an inactive plan.
    for plan in plans:
        review = plan.get("native_art_review")
        if review is not None:
            if source_view is None or profile is None or period is None:
                raise ValueError("Native artwork preservation requires its verified source view and report scope.")
            from app.monthly_report_native_art_review import _verify_native_art_review
            context = _verify_native_art_review(path, source_view, profile, period, review)
            ids = {item.original_id for item in context.inventory.occurrences} if context else set()
            if plan.get("omit") or any(ids.intersection(other.get("selected", ())) for other in plans):
                raise ValueError("Native artwork preservation conflicts with this exact occurrence's omission or mapping.")
    # An approved automatic plan can still have skipped an ambiguous source
    # photograph. Both Starting Report routes must fail closed at the same
    # builder boundary, including when a UI widget was unmounted on rerun.
    # An explicit No-photo intent (even one with stale scope or conflicting
    # selection) goes to the stricter source/candidate validator below.
    from app.monthly_report_native_art_review import native_cover_furniture_ids
    cover = next((s for s in section_reviews(inspection, source_view=source_view)
                  if s.key == "cover"), None)
    furniture_ids = native_cover_furniture_ids(inspection.items) if source_view is not None else ()
    photo_choice_pending = cover is not None and any(
        plan.get("key") == "cover" and plan.get("automatic")
        and plan.get("source_site_relation") in ("same", "subset")
        and plan.get("source_sha256") == inspection.sha256
        and not plan.get("cover_photo_omitted")
        and cover_photo_choice_pending(cover.items, plan, native_furniture_ids=furniture_ids)
        for plan in plans)

    def photo_choice_refusal():
        return ValueError(
            "Choose a cover photograph from this Starting Report, or explicitly "
            "select No cover photograph before continuing. The original is unchanged.")

    def contributes(plan):
        # Monthly work recorded as not carried still contributes: the build
        # must see it so an all-monthly starting report yields a valid
        # fresh report instead of no sections at all.
        return not plan.get("omit") and bool(plan.get("selected") or plan.get("new_assets")
                                             or plan.get("preserved_assets") or plan.get("cover_photo_omitted")
                                             or plan.get("native_art_review") or plan.get("monthly_not_carried"))
    if not any(contributes(plan) for plan in plans):
        if photo_choice_pending:
            raise photo_choice_refusal()
        return MappedImport((), (), (), ()), ()
    # Unrelated/old sections intentionally carry no data. The original keeps
    # their unsupported objects, but they are not new target-site exceptions.
    active = tuple(p for p in plans if contributes(p))
    mapped, mappings = (build_section_import(path, inspection, active, profile=profile, period=period) if source_view is None else
                        _build_section_import(path, inspection, active, source_view=source_view, _operation=_operation,
                                              profile=profile, period=period))
    # Every refusal above and inside the section build keeps its own message;
    # only an import those checks accept then stops for the photo decision.
    if photo_choice_pending:
        raise photo_choice_refusal()
    # Forward only the exact source paragraphs this automatic prior-month
    # plan suppressed. Native output otherwise cannot distinguish those from
    # the author's intentional spacing or a currently reviewed historical note.
    from app.monthly_report_native_capital_rollover import omission_references
    suppressed_capital = omission_references(inspection, active, profile, period)
    last_months_report = _last_months_report(inspection, period)
    same_site_refs = {f"docx:{inspection.sha256}:{identity}" for p in active if p.get("automatic")
                      and p.get("source_sha256") == inspection.sha256
                      and p.get("source_site_relation") in ("same", "subset")
                      for identity in p.get("selected", ())}
    automatic_refs = {f"docx:{inspection.sha256}:{identity}" for p in active if p.get("automatic")
                      for identity in p.get("selected", ())}
    # A source-bound Word diagram screenshot was rendered, not human-certified
    # for pricing hidden inside image pixels. Treat its asset provenance like
    # every other automatic imported image, not as blanket visual approval.
    automatic_refs.update(
        f"docx:{inspection.sha256}:word-sections:{','.join(map(str, record['sections']))}:page:{record['page']}"
        for plan in active if plan.get("auto_native_diagrams")
        for record in plan.get("word_page_records", ())
    )
    # Word diagrams drawn from the same sites' report count as carried pictures too.
    same_site_refs.update(
        f"docx:{inspection.sha256}:word-sections:{','.join(map(str, record['sections']))}:page:{record['page']}"
        for plan in active if plan.get("auto_native_diagrams")
        and plan.get("source_sha256") == inspection.sha256
        and plan.get("source_site_relation") in ("same", "subset")
        for record in plan.get("word_page_records", ())
    )
    recognized = _fresh_automatic_workflow_pictures(path, inspection, active, profile, period, source_view)
    automatic_workflows = {
        (identity, slot) for plan in active
        if plan.get("automatic") and plan.get("source_sha256") == inspection.sha256
        and plan.get("source_site_relation") == "same"
        for identity, slot in recognized.items()
        if identity in plan.get("selected", ()) and plan.get("destinations", {}).get(identity) == slot
    }
    from app.monthly_report_asset_review import (
        asset_fingerprint,
        normalize_asset_reviews,
    )
    blocks = []
    for block in mapped.blocks:
        if suppressed_capital and block.key in {"capital_renewal", "end_of_life"}:
            block = replace(block, references=(*block.references, *suppressed_capital))
        if profile is not None and block.key == "thermal_capacity":
            from app.monthly_report_capacity import emphasize_imported_reference
            block = emphasize_imported_reference(profile, block, source_sha=inspection.sha256)
        block = normalize_asset_reviews(block)
        contexts = dict(block.asset_provenance)
        unreviewed = {asset_fingerprint(block, index) for index, ref in enumerate(block.asset_hashes)
                      if automatic_refs.intersection(contexts.get(ref, ()))}
        # A contract's opt-in is a standing decision for this narrowly proved
        # source and title. It never approves another picture in the report.
        approved = {asset_fingerprint(block, index) for index, ref in enumerate(block.asset_hashes)
                    if any(slot == block.key and f"docx:{inspection.sha256}:{identity}" in contexts.get(ref, ())
                           for identity, slot in automatic_workflows)}
        unreviewed.difference_update(approved)
        if last_months_report or is_standing_artwork(block.key):
            # Owner decisions: 31 Dec 2026, dividers and logos skip the
            # picture check; 1 Jan 2027, so does every picture carried from
            # last month's report for the same sites, as none holds a price
            # that matters. Another month's report keeps the check.
            unreviewed.difference_update(
                asset_fingerprint(block, index) for index, ref in enumerate(block.asset_hashes)
                if same_site_refs.intersection(contexts.get(ref, ())))
        if unreviewed:
            block = replace(block, client_reviewed_fingerprint="",
                            client_asset_reviews=tuple(v for v in block.client_asset_reviews if v not in unreviewed))
        if approved:
            automatic_assets = tuple((ref, inspection.sha256) for index, ref in enumerate(block.asset_hashes)
                                     if asset_fingerprint(block, index) in approved)
            block = replace(block, client_asset_reviews=tuple(dict.fromkeys((*block.client_asset_reviews, *approved))),
                            automatic_workflow_reviews=tuple(dict.fromkeys(
                                (*block.automatic_workflow_reviews, *automatic_assets))))
        blocks.append(block)
    # Standing "pending" status carries with the month updated (owner, 31 Dec 2026).
    from app.monthly_report_sections import _builtin_design
    from app.monthly_report_standing_status import imported_standing_blocks
    blocks = imported_standing_blocks(inspection, active, tuple(blocks), period,
                                      builtin=_builtin_design(profile))
    return replace(mapped, blocks=tuple(blocks)), mappings
