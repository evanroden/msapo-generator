"""Pure pre-flight checks; the same gate protects UI and direct generation."""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, replace
from datetime import date

from app.monthly_report_content_policy import (
    schema_price_columns,
    table_has_payment_instructions,
    table_has_pricing,
)
from app.monthly_report_model import (
    PLACEHOLDER_PHRASES,
    ReportDraft,
    fold_continuation_tables,
    included_sections,
    layout_blocks,
    used_block_keys,
    used_source_ids,
)
from app.monthly_report_page_reference import page_identity
from app.monthly_report_financial_policy import (
    financial_output_gate, is_ar_upload_destination, may_show_billed_amounts, OUTPUT_PAYMENT_BLOCK,
    OUTPUT_PRICE_BLOCK, OUTPUT_UNREADABLE_BLOCK, OUTPUT_VENDOR_BLOCK,
)


@dataclass(frozen=True)
class ReportCheck:
    code: str
    message: str
    blocking: bool
    block_key: str = ""
    targets: tuple = ()


def placeholder_matches(text: str) -> tuple[str, ...]:
    return tuple(phrase for phrase in PLACEHOLDER_PHRASES if re.search(
        r"(?<!\w)" + r"\s+".join(re.escape(w) for w in phrase.split()) + r"(?!\w)", text, re.IGNORECASE,
    ))


_MONTHS = {name.casefold(): i for i in range(1, 13) for name in (calendar.month_name[i], calendar.month_abbr[i])}
_MONTHS["sept"] = 9  # Widely used four-letter September abbreviation.
_MONTH_RE = re.compile(
    r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True))
    + r")\b\.?(?:\s+\d{1,2}(?!\d)(?:st|nd|rd|th)?[,]?)?(?:\s+(\d{4}))?", re.IGNORECASE,
)
_DATE_RE = re.compile(r"\b(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})/(\d{1,2})/(\d{2,4}))\b")
# Recognize MM/YYYY only as a complete token, never the middle of a full date,
# part number, decimal, path, or hyphenated purchase-order identifier.
_MONTH_YEAR_RE = re.compile(
    r"(?<![\w/\\.-])(?P<month>\d{1,2})/(?P<year>(?:19|20|21)\d{2})(?![\w/\\-]|\.\d)"
)


def _clearly_future_follow_up(text: str, start: int, end: int, *, source_year: int,
                              source_month: int, target_year: int, target_month: int) -> bool:
    """Do not mislabel explicitly future tasks as work in the wrong month.

    Only future month references in the same short clause with a clear planning
    qualifier are exempt. Earlier completed work stays reviewable, even when
    a later sentence mentions a follow-up.
    """
    if (source_year, source_month) <= (target_year, target_month):
        return False
    before = re.split(r"[.?!\n;]", text[max(0, start - 100):start])[-1]
    after = re.split(r"[.?!\n;]", text[end:end + 100])[0]
    context = before + " " + after
    if re.search(r"\b(?:completed|performed|occurred|finished|was done)\b", context, re.I):
        return False
    return bool(re.search(
        r"\b(?:future|follow[- ]?up|next\s+month|plan(?:ned)?|schedul\w*|"
        r"expected|upcoming|to\s+be\s+done|will\s+(?:check|inspect|return))\b",
        context, re.I))


STANDING_PERIOD_KEYS = frozenset({
    "proposals", "capital_renewal", "end_of_life", "accounts_receivable", "accounts_receivable_notes",
    "accounts_receivable_pdf",
    "rfi_matrix", "thermal_capacity", "contact_matrix", "subcontractor_matrix"})


def stale_period_mentions(text: str, year: int, month: int) -> tuple[str, ...]:
    findings = []
    for match in _MONTH_RE.finditer(text):
        if match[1].casefold() in ("may", "march") and not re.search(r"\d", match[0]):
            continue
        # Historical wording is exempt only immediately before this reference.
        # "Since July. June activity" must still warn about the second sentence.
        if re.search(r"\bsince\s+$", text[max(0, match.start() - 12):match.start()], re.IGNORECASE):
            continue
        observed_month = _MONTHS[match[1].casefold()]
        observed_year = int(match[2]) if match[2] else year
        if (observed_year, observed_month) != (year, month) and not _clearly_future_follow_up(
                text, match.start(), match.end(), source_year=observed_year,
                source_month=observed_month, target_year=year, target_month=month):
            findings.append(match[0])
    for match in _DATE_RE.finditer(text):
        parts = match.groups()
        yyyy, mm, dd = (parts[:3] if parts[0] else (parts[5], parts[3], parts[4]))
        try:
            value = date(int(yyyy) + (2000 if len(yyyy) == 2 else 0), int(mm), int(dd))
        except ValueError:
            findings.append(match[0])
            continue
        if (value.year, value.month) != (year, month) and not _clearly_future_follow_up(
                text, match.start(), match.end(), source_year=value.year,
                source_month=value.month, target_year=year, target_month=month):
            findings.append(match[0])
    for match in _MONTH_YEAR_RE.finditer(text):
        observed_month, observed_year = int(match["month"]), int(match["year"])
        if not 1 <= observed_month <= 12:
            findings.append(match[0])
            continue
        if re.search(r"\bsince\s+$", text[max(0, match.start() - 12):match.start()], re.I):
            continue
        if (observed_year, observed_month) != (year, month) and not _clearly_future_follow_up(
                text, match.start(), match.end(), source_year=observed_year,
                source_month=observed_month, target_year=year, target_month=month):
            findings.append(match[0])
    return tuple(dict.fromkeys(findings))


def _annual_work_order_month_cells(key, table):
    """Exempt only exact annual month-header cells, never operational dates.

    The source-bound site/month grid has twelve recognized headings. Original
    half-year WO Received/Closed grids retain their own independent eight/six
    row shape below. Other tables remain subject to ordinary date review.
    """
    if key == "work_orders":
        from app.monthly_report_annual_work_order_grid import annual_header_cells
        cells = annual_header_cells(table)
        if cells:
            return cells
    rows = (table.columns, *table.rows)
    if key != "work_orders" or len(rows) not in (6, 8) or any(len(row) != 7 for row in rows):
        return frozenset()
    bands = (((0, "wo received", 1), (2, "", 7), (4, "closed", 1), (6, "", 7))
             if len(rows) == 8 else
             ((0, "wo received", 1), (1, "", 7), (3, "closed", 1), (4, "", 7)))
    for index, label, first in bands:
        row = rows[index]
        # Word wraps the measure heading across lines; compare its words
        # without rewriting saved cells or relaxing the required label.
        if " ".join(row[0].split()).casefold() != label:
            return frozenset()
        # Full names/abbreviations and one terminal period are labels. Years,
        # day numbers, prose, ranges and mixed values must not qualify.
        months = tuple(_MONTHS.get(cell.strip().removesuffix(".").casefold()) for cell in row[1:])
        if months != tuple(range(first, first + 6)):
            return frozenset()
    return frozenset((index, column) for index, _, _ in bands for column in range(1, 7))


def _table_money(key, columns, rows, *, work_orders=False):
    """Findings for bank details and amounts that this table may not carry."""
    if not is_ar_upload_destination(key) and table_has_payment_instructions(columns, rows):
        yield ReportCheck("pricing", OUTPUT_PAYMENT_BLOCK, True, key)
    decision = financial_output_gate(
        table_pricing=table_has_pricing(columns, rows, work_orders=work_orders, destination=key),
        table=(columns, rows), destination=key)
    if not decision.allowed:
        yield ReportCheck("pricing", "Remove pricing or clarify ambiguous total rows in the client table."
                          if decision.reason == OUTPUT_PRICE_BLOCK else decision.reason, True, key)


def preflight(draft: ReportDraft, estimated_bytes: int = 0) -> tuple[ReportCheck, ...]:
    from app.monthly_report_capital_replacement import check_binding as capital_binding, carried_unverified
    capital_problem = capital_binding(draft)
    capital_unverified = carried_unverified(draft)
    from app.monthly_report_text_cleanup import clean_draft
    draft, _ = clean_draft(draft)  # template leftovers and bad characters never warn
    from app.monthly_report_asset_site_scope import asset_scope_issues, scope_asset_tables_to_report
    asset_site_problems = asset_scope_issues(draft)
    draft = scope_asset_tables_to_report(draft)  # other campuses' asset rows never warn either
    from app.monthly_report_followups import without_pending_proposal_pictures
    unfiltered_draft = draft
    draft = without_pending_proposal_pictures(draft)  # pending pictures never warn either
    checks = []
    from app.monthly_report_source_scope import INCIDENT_EXCERPT_STALE, invalid_incident_excerpt
    if incident := invalid_incident_excerpt(draft):
        checks.append(ReportCheck("incident_excerpt_source",
            INCIDENT_EXCERPT_STALE,
            True, incident))
    if capital_problem:
        checks.append(ReportCheck("capital_replacement_source", capital_problem, True, "end_of_life"))
    if capital_unverified:
        checks.append(ReportCheck("capital_replacement_unverified",
            "Some replacement timings have not been checked against reviewed replacement evidence for this report.",
            False, "end_of_life"))
    for problem in asset_site_problems:
        checks.append(ReportCheck("asset_site_scope", problem, True, "end_of_life"))
    from app.monthly_report_receivable_intake import check_review_binding
    receivable_problem = check_review_binding(draft)
    if receivable_problem is not None:
        checks.append(ReportCheck("receivable_source", receivable_problem,
                                  True, "accounts_receivable"))
    from app.monthly_report_rolling_workflow import check_binding as check_grid_binding
    grid_problem = check_grid_binding(draft)
    if grid_problem is not None:
        checks.append(ReportCheck("work_order_grid_source", grid_problem,
                                  True, "work_orders"))
    from app.monthly_report_maintenance_workflow import check_binding as check_maintenance_binding
    maintenance_problem = check_maintenance_binding(draft)
    if maintenance_problem is not None:
        checks.append(ReportCheck("maintenance_source", maintenance_problem,
                                  True, "service_calls"))
    from app.monthly_report_inspection_review import binding_problem as inspection_binding_problem
    inspection_problem = inspection_binding_problem(draft)
    if inspection_problem is not None:
        checks.append(ReportCheck("inspection_source", inspection_problem[0], True, inspection_problem[1]))
    from app.monthly_report_designs import is_master
    native_master = is_master(draft.profile)
    sections = included_sections(draft.sections)
    if not draft.prepared_by.strip():
        checks.append(ReportCheck("prepared_by", "Enter who prepared this report.", True))
    if not sections:
        checks.append(ReportCheck("sections", "Include at least one section.", True))
    if len({s.key for s in draft.sections}) != len(draft.sections):
        checks.append(ReportCheck("duplicate_sections", "Section identities must be unique.", True))
    keys = [b.key for b in draft.blocks]
    if len(set(keys)) != len(keys):
        checks.append(ReportCheck("duplicate_blocks", "Block identities must be unique.", True))
    blocks = {b.key: b for b in draft.blocks}
    from app.monthly_report_workflow_uploads import WORKFLOW_KEYS
    for key in sorted(WORKFLOW_KEYS & used_block_keys(draft)):
        block = blocks.get(key)
        if block and block.source != 'Omit' and block.org_nodes:
            checks.append(ReportCheck('workflow_artwork',
                'Replace the editable workflow with screenshots or a PDF supplied by the asset manager.', True, key))
    # Names and contract labels are identifiers, not evidence that work happened
    # on a date. Keep price/placeholder checks but omit month review for these.
    texts = [("report_identity", draft.profile.title), ("report_identity", draft.prepared_by),
             ("footer", draft.address_line)]
    texts.extend(("report_identity", f.title) for f in draft.profile.facilities)
    texts.append(("report_identity", draft.profile.contract))
    from app.monthly_report_followups import problems, report_text, followup_limit_message, output_followups
    limit = followup_limit_message(draft)
    if limit:
        for category, key in (("issue", "equipment_issues"), ("proposal", "proposals")):
            if any(item.category == category for item in output_followups(draft)):
                checks.append(ReportCheck("follow_up_limit", limit, True, key))
    followup_keys = [item.key for item in draft.follow_ups]
    if len(followup_keys) != len(set(followup_keys)):
        checks.append(ReportCheck("follow_up_identity", "Open the issue/proposal editor to repair colliding row identities before generating.", True))
    from app.monthly_report_followups import problem_details
    from app.monthly_report_followup_navigation import followup_target
    for item in draft.follow_ups:
        section_key = "issues" if item.category == "issue" else "proposals"
        # Whole-section omission is a reversible report choice, not an edit
        # to each carried item. A preserved item outside this output cannot
        # block generation or contribute stale text/date warnings. Invalid
        # categories, unchosen sections and duplicate IDs still fail closed.
        explicitly_omitted = (item.category in {"issue", "proposal"}
                              and section_key in draft.omitted_sections
                              and any(s.key == section_key and not s.included
                                      for s in draft.sections))
        if explicitly_omitted or (item.category == "proposal"
                                  and (not item.included or item.carryover_candidate)):
            # Keep excluded proposal identities for reimport matching, but do
            # not demand review of content that the user left out of output.
            # Re-inclusion still requires the normal decision confirmation.
            continue
        for problem in problem_details(item, draft):
            checks.append(ReportCheck("follow_up", problem.message, True, item.key,
                                      (followup_target(draft, item, problem.reason),)))
        if item.included:
            if section_key not in {s.key for s in sections}:
                message = ("Include the Proposals section or explicitly leave this proposal out." if item.category == "proposal"
                           else "Include the section containing carried work, or explicitly resolve and remove the item.")
                checks.append(ReportCheck("follow_up_section", message, True, item.key))
            texts.append((section_key, report_text(item)))
    from app.monthly_report_structured_uploads import changed_proposal_rows
    for block in draft.blocks:
        if block.key != "proposals" or block.source == "Omit":
            continue
        if "proposals" in draft.omitted_sections and not any(
                s.key == "proposals" and s.included for s in draft.sections):
            continue
        for _identity, _row in changed_proposal_rows(block):
            checks.append(ReportCheck(
                "proposal_row_review",
                "Confirm this proposal's decision and whether it belongs in this report.",
                True, "proposals"))
    for block in draft.blocks:
        if block.key in used_block_keys(draft) and block.source != "Omit":
            from app.monthly_report_setup import carried_period
            prior_period = carried_period(block, draft.period)
            if prior_period:
                checks.append(ReportCheck("carried_period", f"This content was last confirmed for {prior_period.label}. Update it or confirm it is correct for {draft.period.label} before including it.", True, block.key))
            from app.monthly_report_ai_correction_targets import paragraph_target, unsupported_number_indexes
            if block.ai_written and (block.ai_evidence_fingerprint or block.ai_paragraphs):
                from app.monthly_report_ai import ai_references, evidence_fingerprint
                if not block.ai_evidence_fingerprint or block.ai_evidence_fingerprint != evidence_fingerprint(draft.sources, ai_references(block)):
                    checks.append(ReportCheck("ai_evidence", "Evidence changed or a source is missing. Refresh and review the AI draft before generating.", True, block.key,
                        tuple(paragraph_target(draft,block,n,"evidence") for n in range(len(block.ai_paragraphs)))))
            if any("Unsupported number" in flag for paragraph in block.ai_paragraphs for flag in paragraph.flags):
                checks.append(ReportCheck("ai_number", "Correct unsupported numerical statements in the AI draft.", True, block.key,
                    tuple(paragraph_target(draft,block,n,"number") for n in unsupported_number_indexes(block,draft.sources))))
            if block.ai_paragraphs:
                from app.monthly_report_ai import fact_date_problems
                wanted={identity for paragraph in block.ai_paragraphs for identity in paragraph.fact_ids}
                details=fact_date_problems((fact for source in draft.sources for fact in source.facts
                                           if fact.id in wanted),draft.sources)
                grouped={}
                for detail in details:
                    targets=grouped.setdefault(detail.message,[])
                    targets.extend(paragraph_target(draft,block,n,"date",fact_id=detail.fact_id,
                        source_id=detail.source_id,page=detail.page)
                        for n,paragraph in enumerate(block.ai_paragraphs) if detail.fact_id in paragraph.fact_ids)
                checks.extend(ReportCheck("ai_date",message,True,block.key,tuple(targets))
                              for message,targets in grouped.items())
            if block.org_nodes:
                if block.asset_hashes:
                    checks.append(ReportCheck("org_chart", "Choose the editable chart or the uploaded chart, not both in the same chart item.", True, block.key))
                from app.monthly_report_visuals import validate_org
                try:
                    validate_org(block.org_nodes)
                except ValueError as exc:
                    checks.append(ReportCheck("org_chart", str(exc), True, block.key))
                texts.extend((block.key, value) for node in block.org_nodes for value in (node.name, node.role, node.team))
            if type(block.photos_per_page) is not int or not 1 <= block.photos_per_page <= 6:
                checks.append(ReportCheck("photo_layout", "Choose between 1 and 6 photos per page.", True, block.key))
            from app.monthly_report_correction_targets import picture_target
            from app.monthly_report_asset_review import deferred_picture_names, pending_asset_indexes
            pending_pictures = pending_asset_indexes(block, draft.sources)
            if pending_pictures:
                deferred_names = deferred_picture_names(block, draft.sources)
                ordinary = len(pending_pictures) - len(deferred_names)
                parts = []
                if ordinary:
                    parts.append(f"Check {ordinary} new or changed picture{'s' if ordinary != 1 else ''} in {block.key.replace('_', ' ')} for relevance and visible pricing before including them.")
                if deferred_names:
                    shown = '; '.join(deferred_names[:3])
                    if len(deferred_names) > 3:
                        shown += f'; and {len(deferred_names) - 3} more'
                    parts.append(f"{shown} left for correction; resolve in the Correction controls in the picture review — approve, replace, or remove — before generating.")
                checks.append(ReportCheck("client_pages", ' '.join(parts), True, block.key,
                    tuple(picture_target(draft, block, n) for n in pending_pictures)))
            if block.asset_hashes:
                from app.monthly_report_asset_review import asset_context
                source_index = {s.id: s for s in draft.sources}
                image_references = {reference for n in range(len(block.asset_hashes)) for reference in asset_context(block, n)}
                for reference in block.references:
                    parts = reference.split(":")
                    source = source_index.get(parts[0])
                    if source is None and reference in image_references and len(parts) == 3 and parts[1].isdigit():
                        checks.append(ReportCheck("client_source_missing", "The original source for an included picture is missing. Restore its source file or replace/remove the picture before generating.", True, block.key,
                            tuple(picture_target(draft, block, n)
                                  for n in range(len(block.asset_hashes))
                                  if reference in asset_context(block, n))))
                    identity = page_identity(reference)
                    if source and reference in image_references and identity is not None:
                        page = identity[1]
                        page_captions = tuple(block.asset_captions[index] if index < len(block.asset_captions) else ""
                                              for index in range(len(block.asset_hashes))
                                              if reference in asset_context(block, index))
                        decision = financial_output_gate(
                            source=source, page=page, profile=draft.profile,
                            destination=block.key, output_captions=page_captions)
                        from app.monthly_report_source_scope import page_site_conflicts
                        if 1 <= page <= len(source.page_texts) and page_site_conflicts(
                                source.page_texts[page - 1], draft.profile):
                            # A whole-file site correction never overrides a
                            # page's own site label; warning acknowledgement
                            # cannot waive a wrong-site page into output.
                            targets = tuple(picture_target(draft, block, n, source=source, page=page)
                                            for n in range(len(block.asset_hashes))
                                            if reference in asset_context(block, n))
                            checks.append(ReportCheck("source_facility",
                                f"Page {page} of {source.filename} names a site outside this report's selected sites. Leave that page out or remove its linked content.",
                                True, block.key, targets))
                        from app.monthly_report_source_details import page_service_period_conflict
                        if (1 <= page <= len(source.page_texts)
                                and page_service_period_conflict(source.page_texts[page - 1], draft.period, block.key)):
                            targets = tuple(picture_target(draft, block, n, source=source, page=page)
                                            for n in range(len(block.asset_hashes))
                                            if reference in asset_context(block, n))
                            checks.append(ReportCheck("source_page_period",
                                f"Page {page} of {source.filename} contains a service date outside the report month. Leave the page out or use a separately reviewed in-month item.",
                                True, block.key, targets))
                        if page not in source.selected_pages or not decision.allowed:
                            from app.monthly_report_mbcx_financial_pages import has_financial_page_review
                            targets = tuple(picture_target(draft, block, n, source=source, page=page)
                                            for n in range(len(block.asset_hashes))
                                            if reference in asset_context(block, n))
                            checks.append(ReportCheck("financial_page" if has_financial_page_review(source, page) else "client_source_page", f"Remove or review page {page} of {source.filename} in this section. Its current selection is not approved for the client report.", True, block.key, targets))
                            # Section preview intentionally tolerates incomplete
                            # ordinary page selection, never detected prices or
                            # an unreadable source raster without page review.
                            if decision.reason in (OUTPUT_PAYMENT_BLOCK, OUTPUT_PRICE_BLOCK,
                                                   OUTPUT_UNREADABLE_BLOCK, OUTPUT_VENDOR_BLOCK):
                                checks.append(ReportCheck("pricing", decision.reason,
                                                          True, block.key, targets))
                        # A blank page can only reach here through a deliberate include
                        # receipt (#1245). That choice stands; no "prints blank" warning
                        # (zero-warning rule, 8 Dec). Undeliberate blank pages are already
                        # excluded at routing.
            for table in block.extra_tables:
                month_labels = _annual_work_order_month_cells(block.key, table)
                texts.extend((block.key, cell, None, (r, c) in month_labels)
                             for r, row in enumerate((table.columns, *table.rows))
                             for c, cell in enumerate(row))
                if not may_show_billed_amounts(block.key) and any(
                        any(i < len(r) and r[i].strip() for r in table.rows)
                        for i in schema_price_columns(table.columns, table.rows)):
                    checks.append(ReportCheck("pricing", "Remove pricing columns from the client report.", True, block.key))
            # Pricing values are judged on the rendered (folded) schema: a
            # headerless continuation row inherits its header table's headings
            # when rendered, so a bare numeric cell under a pricing heading is
            # a price even though the fragment alone carries no schema (#1270).
            for table in fold_continuation_tables(block.extra_tables):
                checks.extend(_table_money(block.key, table.columns, table.rows))
    layout_keys = {spec.key for spec in layout_blocks()} & used_block_keys(draft)
    for block in draft.blocks:
        if block.key in layout_keys and block.source != "Omit":
            texts.append((block.key, block.text, block))
            from app.monthly_report_correction_targets import picture_target
            texts.extend((block.key, caption, None, False,
                          (picture_target(draft, block, index),))
                         for index, caption in enumerate(block.asset_captions)
                         if index < len(block.asset_hashes))
            if not block.reviewed:
                from app.monthly_report_ai_correction_targets import paragraph_target
                checks.append(ReportCheck("review", f"Review the AI draft: {block.key}.", True, block.key,
                    tuple(paragraph_target(draft, block, n, "review")
                          for n in range(len(block.ai_paragraphs)))))
            if block.pending_library_save:
                checks.append(ReportCheck("library_save", f"Confirm the library replacement for {block.key}, or choose Replace once.", True, block.key))
    for section in sections:
        if not section.title.strip():
            checks.append(ReportCheck("title", "Enter a title for every included section.", True, section.key))
        texts.append((section.key, section.title))
        carried = [item for item in draft.follow_ups if item.included and ("issues" if item.category == "issue" else "proposals") == section.key]
        has_content = bool(carried)
        for spec in section.blocks:
            block = blocks.get(spec.key)
            has_extra_tables = bool(block and any(any(c.strip() for row in t.rows for c in row) for t in block.extra_tables))
            present = bool(block and block.source != "Omit" and (
                block.text.strip() or block.asset_hashes or block.org_nodes or has_extra_tables or any(any(c.strip() for c in row) for row in block.rows)
            ))
            if spec.key == "equipment_issues" and carried:
                present = True
            if present and spec.type in ("image_page", "image_grid", "pdf_pages"):
                present = bool(block.asset_hashes or block.org_nodes or has_extra_tables or (block.source == "Stock text" and spec.stock_text_keys))
            if present and spec.type in ("table", "work_order_grid"):
                present = bool(block.rows or has_extra_tables or block.asset_hashes or (block.source == "Stock text" and spec.stock_text_keys))
            has_content |= present
            # Native ENFRA pages remain included when this month has no data.
            # Empty or explicit pending content must not force fabricated facts.
            if spec.required and not present and not native_master and section.key != "proposals":
                from app.monthly_report_contact_layout import satisfies as contact_layout_satisfies
                if not contact_layout_satisfies(draft, section, spec):
                    checks.append(ReportCheck("required", f"Resolve required block: {spec.key}.", True, spec.key))
            if block and block.source not in spec.allowed_sources:
                checks.append(ReportCheck("source", f"Unsupported source for {spec.key}.", True, spec.key))
            if block and block.pending_library_save:
                checks.append(ReportCheck("library_save", f"Confirm the library replacement for {spec.key}, or choose Replace once.", True, spec.key))
            # Even an incomplete optional image can carry a visible caption.
            # Scan all included text, rather than only fully resolved payloads.
            if block and block.source != "Omit":
                if not block.reviewed:
                    from app.monthly_report_ai_correction_targets import paragraph_target
                    checks.append(ReportCheck("review", f"Review the AI draft: {spec.key}.", True, spec.key,
                        tuple(paragraph_target(draft, block, n, "review")
                              for n in range(len(block.ai_paragraphs)))))
                texts.append((spec.key, block.text, block))
                # Include an immutable occurrence receipt when the problem
                # is in a caption, not the adjacent narrative/table. Same
                # image bytes and identical captions remain distinct targets.
                from app.monthly_report_correction_targets import picture_target
                texts.extend((spec.key, caption, None, False,
                              (picture_target(draft, block, index),))
                             for index, caption in enumerate(block.asset_captions)
                             if index < len(block.asset_hashes))
                texts.extend((spec.key, cell) for row in block.rows for cell in row)
                if block.rows:
                    checks.extend(_table_money(spec.key, tuple(c.title for c in spec.columns), block.rows,
                                               work_orders=spec.type == "work_order_grid"))
                    texts.extend((spec.key, col.title) for col in spec.columns)
                    if not may_show_billed_amounts(spec.key) and any(
                            any(i < len(r) and r[i].strip() for r in block.rows)
                            for i in schema_price_columns(tuple(c.title for c in spec.columns), block.rows,
                                                          kinds=tuple(c.type for c in spec.columns))):
                        checks.append(ReportCheck("pricing", "Remove pricing columns from the client report.", True, spec.key))
        if not has_content and section.key != "proposals":
            # Included Proposals with nothing current intentionally prints
            # "None" (owner decision 2026-12-29), so it is not empty output.
            checks.append(ReportCheck("empty", f"{section.title} is included but empty.", False, section.key))
    for item in texts:
        key, text = item[:2]
        narrative = item[2] if len(item) >= 3 else None
        structural_month = len(item) >= 4 and bool(item[3])
        correction_targets = item[4] if len(item) >= 5 else ()
        # Word renderers split VT/FF and record separators into paragraphs.
        # Only reject characters that reach the XML writer unchanged.
        invalid = sorted(set(re.findall(r"[\x00-\x08\x0e-\x1b\x1f\ud800-\udfff\ufffe\uffff]", text)))
        if invalid:
            codes = ", ".join(f"U+{ord(character):04X}" for character in invalid)
            checks.append(ReportCheck(
                "text_character",
                f"Remove unsupported text characters ({codes}) from {key.replace('_', ' ')} before creating the report.",
                True, key, correction_targets))
        # Only Accounts Receivable may name amounts: what ENFRA bills the client (#458).
        financial = financial_output_gate(text=text, destination=key)
        if not financial.allowed:
            message = (f"Remove pricing from {key.replace('_', ' ')}. Client reports cannot contain prices."
                       if financial.reason == OUTPUT_PRICE_BLOCK else financial.reason)
            checks.append(ReportCheck("pricing", message, True, key, correction_targets))
        # Phone numbers and emails in report text are allowed everywhere: the
        # report is shared between the contractor and the client and needs them.
        phrases = placeholder_matches(text)
        if phrases:
            checks.append(ReportCheck("placeholder", f"Remove template instructions from {key}: {', '.join(phrases)}.", True, key, correction_targets))
        # Standing lists (proposals, capital, receivables, RFIs) carry across months with
        # their own dates; those dates are not period mistakes and never warn.
        if key != "report_identity" and key not in STANDING_PERIOD_KEYS and not structural_month:
            if narrative is not None:
                from app.monthly_report_period_items import apply_exclusions, unresolved_mentions
                stale = unresolved_mentions(narrative, draft.period, draft.sources)
                if apply_exclusions(narrative, draft.period).text != narrative.text:
                    checks.append(ReportCheck("period_removed", "Previously excluded dated wording reappeared. Resolve that exact item before generating.", True, key))
            else:
                stale = stale_period_mentions(text, draft.period.year, draft.period.month)
            if stale:
                checks.append(ReportCheck("period", f"Check period references in {key}: {', '.join(stale)}.", False, key))
    names = {name.strip().casefold() for facility in draft.profile.facilities for name in (facility.key, facility.title, *facility.aliases)}
    included_sources = used_source_ids(draft)
    missing_sources = included_sources - {source.id for source in draft.sources}
    for source_id in sorted(missing_sources):
        # Removing the intake record cannot authorize content that still cites
        # that original. Keep the content recoverable and point to its editor.
        block = next((block for block in draft.blocks if source_id in used_source_ids(
            replace(draft, blocks=(block,), follow_ups=()))), None)
        follow_up = next((item for item in draft.follow_ups if source_id in used_source_ids(
            replace(draft, blocks=(), follow_ups=(item,)))), None)
        key = block.key if block else follow_up.key if follow_up else ""
        from app.monthly_report_correction_targets import CorrectionTarget, report_identity
        # The original is gone, so it has no valid source hash/revision to
        # approve. This receipt is navigation-only and names its missing ID;
        # a same-name re-upload never inherits its source permission.
        missing_target = CorrectionTarget(report_identity(draft), source_id=source_id)
        checks.append(ReportCheck("source_missing",
            "An included item refers to a source file that is no longer in this draft. "
            "Restore the original source file or remove its linked report content.", True, key,
            (missing_target,)))
    from app.monthly_report_correction_targets import source_target
    from app.monthly_report_sources import source_reference
    from app.ocr import SUPPORTED_IMAGE_SUFFIXES
    issue_page_refs = {ref for issue in draft.follow_ups
                       if issue.category == "issue" and issue.included
                       for ref in issue.references}
    # Date acknowledgement also applies to a genuinely reviewed issue PDF/
    # image page, even if general source-page inclusion was left off. Unreviewed
    # legacy citations and non-image imports must not gain a new date ritual.
    issue_page_sources = {
        source.id for source in draft.sources
        if source.suffix == ".pdf" or source.suffix in SUPPORTED_IMAGE_SUFFIXES
        if any(1 <= n <= len(source.page_texts)
               and source_reference(source, n) in issue_page_refs
               for n, _ in source.client_page_reviews)
    }
    from app.monthly_report_sources import _native_site_evidence
    for source in draft.sources:
        facility = source.facility.strip().casefold()
        primary = _native_site_evidence(source, draft.profile) if source.id in included_sources else None
        primary_outside = bool(primary and primary.strip().casefold().replace("’", "'") not in
                               {name.replace("’", "'") for name in names})
        foreign_included = bool(facility and facility not in names and source.id in included_sources)
        from app.monthly_report_source_scope import included_scope_valid, mapped_cmms_scope_problem
        cmms_problem = mapped_cmms_scope_problem(draft, source) if source.id in included_sources else ""
        unknown_included = ((not facility or source.scope_review) and source.id in included_sources
                            and not included_scope_valid(draft, source))
        if primary_outside:
            checks.append(ReportCheck("source_facility",
                f"{source.filename} names {primary} outside this report's selected sites. "
                "Remove the linked content or open the report for the correct site.",
                True, source.id, (source_target(draft, source),)))
        elif foreign_included:
            checks.append(ReportCheck("source_facility",
                f"{source.filename} is marked for {source.facility}, outside this report's selected sites. "
                "Correct its source details or remove the linked content.", True, source.id,(source_target(draft,source),)))
        elif cmms_problem:
            checks.append(ReportCheck("source_facility", cmms_problem, True, source.id,
                                      (source_target(draft, source),)))
        elif unknown_included:
            checks.append(ReportCheck("source_facility",
                f"Establish the site scope of {source.filename} before including its content. "
                "Choose the exact sites in its source details, or remove the linked content.", True, source.id,(source_target(draft,source),)))
        # Classification and intake selections do not remove already-included
        # text/tables. They must not bypass the required foreign-site check.
        if (source.classification == "Reference only" or not source.selected_pages) and source.id not in issue_page_sources:
            continue
        from app.monthly_report_source_scope import contribution_dates_bound
        # Verified row/totals dates already bind every included use to this
        # report. Only the file-date ritual is redundant; keep all site gates.
        if not contribution_dates_bound(draft, source):
            from app.monthly_report_source_details import date_in_period
            if not source.service_date and date_in_period(source, draft.period) is True:
                pass  # the title page names this report's month
            elif source.service_date:
                try:
                    value = date.fromisoformat(source.service_date)
                    valid_period = draft.period.start <= value <= draft.period.end
                except ValueError:
                    valid_period = False
                if not valid_period:
                    checks.append(ReportCheck("source_period", f"Check uploaded source date: {source.filename} ({source.service_date}).", False, source.id,(source_target(draft,source),)))
            else:
                checks.append(ReportCheck("source_date_unknown", f"Confirm the reporting date for {source.filename}; no date has been established.", False, source.id,(source_target(draft,source),)))
        if ((not facility or facility not in names) and not foreign_included and not unknown_included
                and not (source.id in included_sources and included_scope_valid(draft, source))):
            checks.append(ReportCheck("source_facility", f"Check uploaded source facility: {source.filename} ({source.facility or 'not established'}).", False, source.id,(source_target(draft,source),)))
    from app.monthly_report_layout_checks import layout_checks
    checks.extend(layout_checks(draft))
    if draft is not unfiltered_draft:
        # Filtering pending pictures changed those blocks' fingerprints;
        # bind correction targets back to the original block and picture
        # occurrence the Review UI holds, or their links go stale.
        from dataclasses import replace as _replace
        from app.monthly_report_asset_instances import asset_instances
        from app.monthly_report_correction_targets import picture_target
        from app.monthly_report_followups import pending_proposal_picture_count
        originals = {block.key: block for block in unfiltered_draft.blocks
                     if pending_proposal_picture_count(block)}
        filtered = {block.key: block for block in draft.blocks
                    if block.key in originals}
        def _rebind(target):
            block = originals.get(getattr(target, "block_key", ""))
            if block is None or not getattr(target, "occurrence", ""):
                return target
            # Legacy occurrence keys embed the picture index, so they
            # differ after filtering; map by filtered position instead.
            matches = [n + pending_proposal_picture_count(block)
                       for n, item in enumerate(
                           asset_instances(filtered[block.key]))
                       if item.key == target.occurrence
                       and item.asset == target.asset]
            if len(matches) != 1 or matches[0] >= len(block.asset_hashes):
                return target
            source = next((s for s in unfiltered_draft.sources
                           if s.id == target.source_id), None)
            return picture_target(unfiltered_draft, block, matches[0],
                                  source=source, page=target.page)
        checks = [_replace(check, targets=tuple(
            _rebind(target) for target in check.targets))
            if check.targets else check for check in checks]
    # Same issue can be reached through the cover and a repeated section
    # binding. Preserve distinct fields/messages but show each exact concern once.
    return tuple(dict.fromkeys(checks))
