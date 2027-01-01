"""Read-only, source-bound evidence for the single Monthly file workspace.

A card describes existing source/status decisions; it cannot approve a source,
infer a site/date, start a reader, or replace a native correction control.
"""
from dataclasses import dataclass
from datetime import date

from app.monthly_report_section_uploads import SECTION_UPLOADS
from app.monthly_report_source_details import source_date, source_month
from app.monthly_report_source_scope import sites_text


@dataclass(frozen=True)
class SourceCardEvidence:
    source_type: str
    site: str
    month: str
    destination: str
    contribution: str
    warning: str


def source_card_evidence(source, status, draft):
    """Display only recorded metadata and the existing authoritative status."""
    when = source_date(source.service_date)
    site = source.facility.strip() if source.facility else ""
    if not site:
        site = sites_text(source, draft.profile) if source.scope_review else "Not established"
    titles = {spec.key: section.title
              for section in draft.sections for spec in section.blocks}
    destinations = tuple(dict.fromkeys(
        titles.get(key, SECTION_UPLOADS[key][0] if key in SECTION_UPLOADS
                   else key.replace("_", " ").capitalize())
        for key in status.destinations))
    return SourceCardEvidence(
        source_type=(source.classification or "Unclassified") + " (" +
                    (source.suffix.lstrip(".").upper() or "FILE") + ")",
        site=site,
        month=(when.strftime("%B %Y") if when else
               date(*month, 1).strftime("%B %Y") if (month := source_month(source)) else "Not established"),
        destination=", ".join(destinations) if destinations else "Not included",
        contribution=status.summary or "Not included",
        warning=status.reason if status.needs_correction else "",
    )


def batch_summary(cards, *, include_attention=True):
    """One look at what was read: file counts by type, where they went, what needs details.

    Built only from the same card evidence shown per file, so the summary can
    never disagree with a card or claim a destination the status did not give.
    """
    cards = tuple(cards)
    if not cards:
        return ()
    groups = {}
    for card in cards:
        kind = card.source_type.rsplit(" (", 1)[0]
        entry = groups.setdefault(kind, [0, []])
        entry[0] += 1
        for place in card.destination.split(", "):
            if place not in entry[1]:
                entry[1].append(place)
    lines = []
    for kind, (count, places) in groups.items():
        lines.append(f"{kind}: {count} {'file' if count == 1 else 'files'} → " + ", ".join(places))
    attention = sum(bool(card.warning) for card in cards)
    if attention and include_attention:
        lines.append(f"{attention} {'file needs' if attention == 1 else 'files need'} details")
    return tuple(lines)
