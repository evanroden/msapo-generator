"""Minimal native coverage view; no AI calls and no export admission changes."""
from dataclasses import replace
from hashlib import sha256
import streamlit as st

from app.monthly_report_extraction_coverage import (
    all_sources_summary, exclude_from_coverage, leave_rest_out, rest_left_out, source_coverage,
)


def render_coverage(draft, contents, prefix, blocks):
    """Display a truthful all-source count and one direct source-item route."""
    from app import monthly_report_sources as sources

    known = {content.source.id: content for content in contents}
    current = replace(draft, blocks=tuple(blocks.values()))
    summary_slot = st.empty()
    key = prefix + "_coverage_expanded"
    if current.sources and st.button("Hide extraction coverage" if st.session_state.get(key) else "Review extraction coverage",
                                     key=prefix + "_coverage_toggle"):
        st.session_state[key] = not st.session_state.get(key, False)
    expanded = bool(st.session_state.get(key, False))

    def ledger(state, source):
        try:
            size = sources._path(draft.profile, source.sha256, source.suffix).stat().st_size
        except (ValueError, OSError):
            size = None
        return source_coverage(state, source, known.get(source.id), byte_count=size, include_word_rows=expanded)

    def show(ledgers):
        summary = all_sources_summary(ledgers)
        file_word = "file" if summary['files'] == 1 else "files"
        summary_slot.caption(f"All sources · {summary['files']} {file_word} tracked · "
                   f"{summary['useful_items_added']} exact items matched · "
                   f"{summary['issues']} issues need review · "
                   f"{summary['files_limited']} files limited · "
                   f"{summary['pages_unread']} pages unread · "
                   f"{summary['compressed_files']} compressed files (originals kept)")

    ledgers = [ledger(current, source) for source in current.sources]
    show(ledgers)
    if not ledgers or not expanded:
        return draft
    st.caption("A file being accepted does not establish complete understanding. "
               "AI attempt/page coverage is not yet instrumented; unknown is not zero.")
    decided = _leave_files_out(current, known, ledgers, prefix)
    decided = _exclude_one(decided, known, ledgers, prefix)
    if decided is current:
        return draft
    # The number falls with the press itself, and not only after the refresh that follows it.
    before = {source.id: source for source in current.sources}
    for source in decided.sources:
        if source != before[source.id]:
            known[source.id] = _keep_source(prefix, known[source.id], source)
    show([ledger(decided, source) for source in decided.sources])
    st.session_state[prefix + "_period_editor_refresh"] = True
    return decided


def _leave_files_out(draft, known, ledgers, prefix):
    """One line for each file that holds more than this report shows, and one press that leaves all of it out."""
    from app.monthly_report_section_uploads import included_pages

    decided, attached = draft, included_pages({block.key: block for block in draft.blocks})
    for source, ledger in zip(draft.sources, ledgers):
        content = known.get(source.id)
        if content is None:
            continue
        left_out = None if ledger.by_page else rest_left_out(draft, source)
        pages = () if left_out else _undecided_pages(draft, source, content, attached)
        held = "" if left_out else _held(draft, ledger, content, pages)
        if not left_out and not held:
            continue
        line, press = st.columns([3, 1], vertical_alignment="center")
        line.write(source.filename + " · " + ("Everything not in this report is left out." if left_out
                                              else held + " not in this report."))
        if not press.button("Undo" if left_out else "Leave out", key=prefix + "_coverage_rest_" + source.id,
                            help=None if left_out else "What is already in the report stays there. The original file is kept."):
            continue
        try:
            decided = (_take_back(decided, source, content, left_out) if left_out else
                       _leave_out(decided, source, pages, by_page=ledger.by_page))
        except ValueError as exc:
            st.warning(str(exc))
    return decided


def _with_source(draft, source):
    return replace(draft, sources=tuple(source if item.id == source.id else item for item in draft.sources))


def _leave_out(draft, source, pages, *, by_page):
    """Leave out what a file holds beyond the report; a file without pages of its own also gets a line for its text."""
    from app.monthly_report_page_controls import leave_pages_out
    from app.monthly_report_source_rows import left_out_pages

    if not by_page:
        left_out = sorted(left_out_pages(source))
        draft = leave_rest_out(draft, source, before={
            "left_out": left_out, "ticked": sorted(set(pages) & set(source.selected_pages))} if pages or left_out else None)
    return _with_source(draft, leave_pages_out(source, pages)) if pages else draft


def _take_back(draft, source, content, left_out):
    """The file asks again, with its pictures as they were before the press."""
    from app.monthly_report_page_controls import take_pages_back
    from app.monthly_report_source_rows import left_out_pages
    from app.monthly_report_sources import image_numbers

    draft, before = leave_rest_out(draft, source, undo=True), left_out.get("before", {})
    pictures = set(image_numbers(content)) & left_out_pages(source) - set(before.get("left_out", ()))
    return _with_source(draft, take_pages_back(source, pictures, pictures & set(before.get("ticked", ())))) if pictures else draft


def _undecided_pages(draft, source, content, attached):
    """Pages and pictures of a file that are neither in the report or checked for it, nor left out of it."""
    from app.monthly_report_content_policy import page_allowed
    from app.monthly_report_source_rows import left_out_pages
    from app.monthly_report_sources import image_numbers

    left_out = left_out_pages(source)
    return tuple(number for number in image_numbers(content)
                 if number not in left_out and (source.id, number) not in attached
                 and not (number in source.selected_pages and page_allowed(source, number, profile=draft.profile)))


def _held(draft, ledger, content, pages):
    """What a file holds beyond the report, in words; nothing when all of it is decided."""
    from app.monthly_report_source_scope import source_uses

    still_open = [item for item in ledger.items if item.state == "review"]
    rows = sum(item.kind == "row" for item in still_open)
    if ledger.by_page:
        parts = ((len(pages), "original page"),)
    elif content.source.suffix in (".csv", ".xlsx"):
        parts = ((rows, "row"),) if rows else ((len({item.page for item in still_open}), "sheet"),)
    else:
        # A Word table is an item of its own text too. Its rows say more.
        other = {table.item_number for table in content.docx_tables}.union(pages)
        shown = [use[2] for use in source_uses(draft, content.source.id) if use[0] == "text" and isinstance(use[2], str)]
        passages = [number for number in {item.page for item in still_open if item.kind != "row"} - other
                    if not any(content.source.page_texts[number - 1].strip() in text for text in shown)]
        parts = ((len(passages), "passage"), (rows, "table row"), (len(pages), "picture"))
    words = [f"{number} {word}" + ("" if number == 1 else "s") for number, word in parts if number]
    return " and ".join(([", ".join(words[:-1])] if words[1:] else []) + words[-1:])


def _keep_source(prefix, content, source):
    """Keep a file's new page decisions where its own form and the other steps read them."""
    evidence = prefix + "_evidence"
    st.session_state[evidence] = tuple(replace(item, source=source) if item.source.id == source.id else item
                                       for item in st.session_state.get(evidence, ()))
    forms = st.session_state.get("_monthly_source_detail_forms")
    if isinstance(forms, dict):
        forms[source.id] = source
    return replace(content, source=source)


def _exclude_one(draft, known, ledgers, prefix):
    """Open one element of a file at its original, or leave it out with a reason of its own."""
    from app.monthly_report_source_manager_ui import open_source_review

    choices = [(ledger, item) for ledger in ledgers for item in ledger.items
               if item.state in ("review", "blocked")]
    if not choices:
        st.caption("No currently visible unresolved elements. This is not proof of semantic completeness.")
        return draft
    selection_key = prefix + "_coverage_selected"
    if len(choices) > 100:
        total_choices = len(choices)
        page = st.selectbox("Coverage page", range((total_choices + 99) // 100),
            format_func=lambda number: f"{number * 100 + 1}–{min((number + 1) * 100, total_choices)} of {total_choices}",
            key=prefix + "_coverage_page")
        choices = choices[page * 100:(page + 1) * 100]
        selection_key += "_" + str(page)
    selected = st.selectbox("Source item needing review", range(len(choices)),
        format_func=lambda number: (
            choices[number][0].filename + " · " + choices[number][1].item_id +
            " · " + choices[number][1].state),
        key=selection_key)
    ledger, item = choices[selected]
    st.caption(item.reason + (" · Destination: " + item.destination if item.destination else "")
               + (" · Original: " + item.location if item.location else ""))
    st.caption(f"{ledger.pages} pages/items · {ledger.tables if ledger.tables is not None else 'unknown'} parsed tables · "
               f"{ledger.rows if ledger.rows is not None else 'unknown'} rows · {ledger.images} visual candidates · "
               f"{ledger.facts} classified facts · {ledger.bytes if ledger.bytes is not None else 'unknown'} bytes")
    st.button("Open original item for review", key=prefix + "_coverage_go",
              on_click=open_source_review,
              args=(prefix, item.source_id, "page" if item.page else "site",
                    item.page if item.page else None))
    if item.state == "review":
        # A reason typed for a different item must not follow a new selection.
        item_key = sha256((item.source_id + item.item_id + item.digest).encode()).hexdigest()[:16]
        reason = st.text_input("Reason to exclude this item from completeness accounting",
                               key=prefix + "_coverage_reason_" + item_key, max_chars=300)
        if st.button("Record intentional exclusion", key=prefix + "_coverage_exclude_" + item_key):
            # Recompute against live state to prevent a stale selectbox click
            # silently excluding another item or bypassing report safeguards.
            current_item = next((entry for entry in source_coverage(
                draft, next(s for s in draft.sources if s.id == item.source_id),
                known.get(item.source_id)).items
                if entry.item_id == item.item_id and entry.digest == item.digest), None)
            if current_item is None:
                st.warning("The item changed. Select its current version.")
            else:
                try:
                    draft = exclude_from_coverage(draft, current_item, reason, content=known.get(item.source_id))
                except ValueError as exc:
                    st.warning(str(exc))
                else:
                    st.caption("Exclusion saved in this report only. Source and generation checks are unchanged.")
    return draft
