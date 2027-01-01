"""Read a report's own file again when a person adds it once more and some of its pages stayed unread at first.

The pages that could be read keep their text, so wording taken from them stays as it is. A page somebody already
decided on keeps what they saw, and a detail somebody entered keeps their words.
"""
from dataclasses import replace

from app.monthly_report_model import ReportSource

_SUGGESTED = ("classification", "confidence", "vendor", "service_date", "service_month", "facility", "work_order", "tags",
              "actions", "findings", "recommendations", "follow_ups", "quotes", "out_of_limit")
_READING = ("page_texts", "pdf_text_blocks", "needs_vision", "notices")


def readable_again(contents, blocks):
    """Ids of the files of which the report holds no more than wording of single pages.

    Rows, pictures and accepted wording are bound to the reading of the file they were taken from, also while
    their section is left out.
    """
    from app.monthly_report_source_scope import accepted_sources
    bound = set()
    for block in blocks.values():
        references = [reference for paragraph in block.ai_paragraphs for reference in paragraph.references]
        references += [table.reference for table in block.extra_tables]
        references += [reference for _, links in block.asset_provenance for reference in links]
        if block.rows or block.extra_tables or block.asset_hashes or block.org_nodes:
            references += block.references
        bound |= {reference.split(":")[0] for reference in references} | accepted_sources(block.references)
    return frozenset(content.source.id for content in contents) - bound


def _suggested(source, reading, profile):
    """This file with what the app itself reads from these pages, without anything a person entered."""
    from app.monthly_report_sources import suggest_facts
    return suggest_facts(ReportSource(source.id, source.filename, source.sha256, source.suffix, **reading), profile)


def with_read_pages(known, fresh, profile):
    """The report's copy of a file with the pages that only the fresh reading could read, or None without such a page."""
    from app.monthly_report_content_policy import suggested_pages
    from app.monthly_report_pdf_reader import unread_pages
    from app.monthly_report_source_readiness import noted_page
    from app.monthly_report_source_scope import keep_sites

    old, new = known.source, fresh.source
    if old.financial_source_review or old.financial_page_reviews:
        return None
    decided = {number for decisions in (old.client_page_reviews, old.client_page_include_overrides, old.client_page_exclusions)
               for number, _ in decisions}
    read = unread_pages(old.notices) - unread_pages(new.notices) - decided
    if not read or len(old.page_texts) != len(new.page_texts):
        return None

    def merged(before, after, page):
        """Every item comes from the reading that its page comes from. Items of no page stay first."""
        return tuple(sorted([item for item in before if page(item) not in read] + [item for item in after if page(item) in read],
                            key=lambda item: page(item) or 0))

    def first(item):
        return item[0]

    reading = {
        "page_texts": tuple((new if number in read else old).page_texts[number - 1]
                            for number in range(1, len(old.page_texts) + 1)),
        "pdf_text_blocks": merged(old.pdf_text_blocks, new.pdf_text_blocks, first),
        "needs_vision": merged(old.needs_vision, new.needs_vision, int),
        "notices": merged(old.notices, new.notices, lambda note: noted_page(note, len(old.page_texts)))}
    before = _suggested(old, {name: getattr(old, name) for name in _READING}, profile)
    after = _suggested(old, reading, profile)
    details = {name: getattr(after, name) for name in _SUGGESTED if getattr(old, name) == getattr(before, name)}
    if old.scope_review:
        details.pop("facility", None)
    source = replace(old, **{**reading, "notices": after.notices}, **details)
    source = replace(source, selected_pages=tuple(sorted({*old.selected_pages, *read & set(suggested_pages(source))})))
    return replace(known, source=keep_sites(old, source, profile), ocr_spans=merged(known.ocr_spans, fresh.ocr_spans, first))
