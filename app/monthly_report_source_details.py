"""Explicit source metadata corrections; original bytes and page decisions stay intact."""
from dataclasses import replace
from datetime import date

KEEP_FACILITY = "__keep_source_facility__"


def source_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def facility_choice(source, profile):
    """Map only a unique exact title/key/alias; never infer a site from a filename."""
    value = source.facility.strip().casefold()
    if not value:
        from app.monthly_report_source_scope import (
            CONTRACT_ARTWORK, MULTIPLE_FACILITIES, source_review,
        )
        scope = source_review(source)
        if scope:
            return CONTRACT_ARTWORK if scope.get("kind") == "contract_artwork" else MULTIPLE_FACILITIES
        return ""
    matches = [site.key for site in profile.facilities
               if value in {name.strip().casefold() for name in
                            (site.key, site.title, *site.aliases)}]
    return matches[0] if len(matches) == 1 else KEEP_FACILITY


def detail_problems(source, profile, period, *, in_report=False, draft=None):
    """Short, read-only reasons to expose a saved source's correction route."""
    if not in_report and (source.classification == "Reference only" or not source.selected_pages):
        return ()
    problems = []
    when = source_date(source.service_date)
    if when is None:
        problems.append("date unreadable" if source.service_date else "date unknown")
    elif not period.start <= when <= period.end:
        problems.append("date outside this report month")
    site = facility_choice(source, profile)
    if not site:
        from app.monthly_report_source_scope import included_scope_valid
        if not (in_report and draft is not None and draft.profile == profile and draft.period == period
                and included_scope_valid(draft, source)):
            problems.append("site unknown")
    elif site == KEEP_FACILITY:
        problems.append("site does not match this report")
    elif source.scope_review:
        from app.monthly_report_source_scope import reviewed_scope
        if reviewed_scope(source, profile) is None:
            problems.append("source scope changed; review its sites")
    return tuple(problems)


def correct_source_details(source, profile, chosen_date, chosen_facility, *, chosen_facilities=(), artwork_keys=()):
    """Apply an explicit correction without relabeling a source or approving its pages."""
    if chosen_date is not None and type(chosen_date) is not date:
        raise ValueError("Choose one source date, or leave the date unknown.")
    sites = {site.key: site for site in profile.facilities}
    from app.monthly_report_source_scope import CONTRACT_ARTWORK, MULTIPLE_FACILITIES, correct_scope
    if chosen_facility in (MULTIPLE_FACILITIES, CONTRACT_ARTWORK):
        updated = replace(source, service_date=chosen_date.isoformat() if chosen_date else "",
                          facility="", scope_review="")
        return correct_scope(updated, profile, chosen_facilities,
                             contract_artwork=chosen_facility == CONTRACT_ARTWORK, artwork_keys=artwork_keys)
    if chosen_facility == KEEP_FACILITY:
        facility = source.facility
    elif chosen_facility == "":
        facility = ""
    elif chosen_facility in sites:
        facility = sites[chosen_facility].key
    else:
        raise ValueError("Choose an exact site from this report, or keep the source identity unresolved.")
    updated = replace(source, service_date=chosen_date.isoformat() if chosen_date else "",
                      facility=facility, scope_review="")
    return correct_scope(updated, profile, (chosen_facility,)) if chosen_facility in sites else updated


def _words(value):
    import re
    return " ".join(re.findall(r"[a-z0-9]+", (value or "").casefold()))


def suggest_sites(source, facilities):
    """Sites a source's file name or text names, as a pre-ticked suggestion.

    Matches whole saved names, keys and aliases ignoring case and punctuation,
    plus the initials of a multi-word site name (USH for Unity Specialty
    Hospital): in the file name in any case, in the text only in capitals.
    A suggestion is never saved; the person still confirms it.
    """
    import re
    known = {_words(n) for f in facilities for n in (f.title, f.key, *f.aliases)} - {""}
    labeled = re.finditer(r"(?im)^[ \t]*(?:site|facility|location|property|campus|hospital)[ \t]*[:=][ \t]*([^\r\n]{1,160})",
                          "\n".join(source.page_texts))
    # A labeled site this report does not have means conflicting evidence:
    # suggest nothing and keep the site decision required.
    if any(_words(match[1]) not in known for match in labeled):
        return ()
    name_words = " " + _words(source.filename.rsplit(".", 1)[0]) + " "
    text = "\n".join(source.page_texts)[:30_000]
    text_words = " " + _words(text) + " "
    hits = []
    for site in facilities:
        terms = {_words(n) for n in (site.title, site.key, *site.aliases)} - {""}
        found = [t for t in terms if " " + t + " " in name_words or " " + t + " " in text_words]
        words = [w for w in re.findall(r"[A-Za-z0-9]+", site.title) if w[0].isalpha()]
        initials = "".join(w[0] for w in words).upper() if len(words) >= 3 else ""
        if initials and (" " + initials.casefold() + " " in name_words
                         or re.search(r"(?<![A-Za-z0-9])" + initials + r"(?![A-Za-z0-9])", text)):
            found.append(initials.casefold())
        hits.extend((site, t) for t in found)
    # A short alias inside another matched site's longer name does not count.
    return tuple({site.key: site for site, term in hits
                  if not any(other.key != site.key and term != longer
                             and " " + term + " " in " " + longer + " "
                             for other, longer in hits)}.values())
