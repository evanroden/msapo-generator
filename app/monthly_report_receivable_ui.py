"""One native Accounts Receivable intake from the shared Manage source files owner.

The original CSV/XLSX is ingested and retained by that existing owner.
Selecting rows here never imports another file, approves a financial output,
or writes client monetary columns. All choices remain report-scoped.
"""
import hashlib
import json
import streamlit as st

from app.monthly_report_correction_targets import report_identity
from app.monthly_report_receivable_intake import (
    EDITABLE, _RECEIPT_LINK, _digest, check_review_binding, decoded,
    editable_rows, inspect_content, prepare_review,
)
from app.monthly_report_receivable_schema import MAPPABLE_ROLES
from app.monthly_report_model import display_sections


def render_receivable_statement_upload(draft, blocks, prefix):
    """Reviewed AR statement PDF pages: print as uploaded and carry monthly (#458).

    The upload field's pages are client-facing as reviewed, amounts included
    (owner decision, 9 December 2026). They stay attached across month rolls
    until the operator clears the section, matching the carried statement on
    file. Originals remain unchanged in the shared source store.
    """
    from dataclasses import replace

    from app.monthly_report_upload_ui import render_section_uploads
    from app.monthly_report_guided import _apply_prepared, _keep_missing_sources

    def field(key, default):
        # Same contract as the guided editor's field helper: returns the key.
        if key not in st.session_state:
            st.session_state[key] = default
        return key

    st.caption(
        "Upload the Accounts Receivable statement PDF and check its pages. "
        "Checked pages print in the client report as uploaded, amounts included, "
        "and stay attached each month until cleared.")
    sources, additions, incoming_specs = render_section_uploads(
        draft.profile, draft.period, prefix, field, "accounts_receivable_pdf",
        blocks=blocks, sections=draft.sections)
    draft = replace(draft, sources=_keep_missing_sources(prefix, sources))
    if additions:
        draft, blocks = _apply_prepared(draft, blocks, additions, incoming_specs, prefix)
    return draft, blocks



def receivable_section_heading(draft):
    """The editor's identity is the same included section as TOC and Word.

    Do not assume optional Accounts Receivable is always Section 10: saved
    designs can omit preceding sections. Missing/duplicate AR keys must not
    assert any specific section number.
    """
    selected = tuple(section for section in display_sections(draft)
                     if section.key == "accounts_receivable")
    if len(selected) != 1:
        return "Accounts Receivable (not uniquely included)"
    section = selected[0]
    kind = "Appendix" if section.appendix else "Section"
    return f"{kind} {section.number} — {section.title}"


def saved_review_for_editor(draft, current, content, number, review):
    """Hydrate only the exact current, still-valid source/period receipt.

    Internal corrections are defaults, never new source evidence or client
    financial permission. If the block/source is stale, do not replay edits.
    """
    originals = [block for block in draft.blocks if block.key == "accounts_receivable"]
    if (len(originals) != 1 or originals[0] != current or current.source == "Omit"):
        return None
    refs = [ref for ref in current.references if ref.startswith(_RECEIPT_LINK)]
    if len(refs) != 1:
        return None
    candidates = []
    for raw in draft.source_row_reviews:
        try:
            receipt = decoded(raw)
        except ValueError:
            continue
        if (_RECEIPT_LINK + _digest(receipt) == refs[0]
                and receipt["report"] == report_identity(draft)
                and receipt["period"] == draft.period.key
                and receipt["source_id"] == content.source.id
                and receipt["source_sha256"] == content.source.sha256
                and receipt["table_number"] == number
                and receipt["table_reference"] == review.table_reference
                and receipt["table_fingerprint"] == review.fingerprint):
            candidates.append(receipt)
    if len(candidates) != 1 or check_review_binding(draft) is not None:
        return None
    if [row["reference"] for row in candidates[0]["rows"]] != [
            row.reference for row in review.rows]:
        return None
    return candidates[0]


def reviewed_editor_defaults(review, receipt):
    rows = editable_rows(review)
    if receipt is not None:
        for row, saved in zip(rows, receipt["rows"]):
            row.update(saved["corrections"])
    return rows


def render_receivable_intake(draft, blocks, prefix):
    draft, blocks = render_receivable_statement_upload(draft, blocks, prefix)
    key = prefix + "_receivables"
    section_label = receivable_section_heading(draft)
    st.caption(
        section_label + " · Open invoices and AR Aging · internal review. Amounts, payments, credits "
        "and balances are visible here only. The client report contains an "
        "invoice-status view without monetary figures; it is not a complete "
        "AR Aging statement."
    )
    current = blocks.get("accounts_receivable")
    if current is not None and current.rows:
        st.caption(f"Current {section_label} invoice status rows: {len(current.rows)}")
    contents = tuple(content for content in st.session_state.get(prefix + "_evidence", ())
                     if content.source.suffix in (".csv", ".xlsx") and
                     len([source for source in draft.sources
                          if source.id == content.source.id and source == content.source]) == 1)
    if not contents:
        st.info("Read a CSV/XLSX invoice export in Manage source files, then return here. "
                "Missing saved originals are never replaced by a filename match.")
        return draft, blocks
    candidates = [(content, n) for content in contents
                  for n in range(1, len(content.tables) + 1)]
    options = tuple((content.source.id, number) for content, number in candidates)
    if len(options) != len(set(options)):
        st.warning("An invoice source occurs more than once. Correct the source identity.")
        return draft, blocks
    by_key = {(content.source.id, number): content for content, number in candidates}
    def label(value):
        content = by_key[value]
        return (content.source.filename + " · " + content.source.sha256[:12] +
                " · sheet/table " + str(value[1]) +
                " (" + content.tables[value[1] - 1].name + ")")
    # Saving invoice rows must not open or close this panel.
    from app.monthly_report_source_expander import seeded_disclosure
    review_expanded, _ = seeded_disclosure(
        st.session_state, key + "_review_disclosure_seed", key,
        not bool(current and current.rows))
    with st.expander("Review an existing invoice source", expanded=review_expanded,
                     key=key + "_review_disclosure"):
        choice = st.selectbox("Source invoice sheet", options, format_func=label,
                              key=key + "_source")
        content, number = by_key[choice], choice[1]
        try:
            review = inspect_content(draft, content, number)
        except (ValueError, OSError) as exc:
            st.warning(str(exc))
            return draft, blocks
        if not review.rows:
            st.caption("This source sheet contains no invoice rows.")
            return draft, blocks
        # A standard export needs no mapping interaction. Unknown or
        # competing headings expose an explicit, report-scoped fallback.
        initial = review
        saved_original = saved_review_for_editor(draft, current, content, number, initial)
        previous_mapping = {
            int(index): role for index, role in
            (saved_original.get("role_overrides", {}) if saved_original else {}).items()
        }
        required = {"invoice_id", "invoice_date", "balance"}
        needs_mapping = (bool(review.duplicate_roles or review.unknown_columns) or
                         not required <= {col.candidate_role for col in review.columns})
        overrides = {}
        if needs_mapping:
            # Streamlit does not allow an expander inside another expander.
            # Optional mapping stays behind a single native checkbox.
            show_mapping = st.checkbox(
                "Map nonstandard invoice columns",
                value=bool(previous_mapping or review.duplicate_roles or
                           not required <= {c.candidate_role for c in review.columns}),
                key=key + "_map_show_" + _digest((
                    report_identity(draft), content.source.fingerprint, number))[:20])
            if show_mapping:
                st.caption("Assign one source column per role. Unknown headings stay internal "
                           "unless explicitly assigned. This is not monetary-output approval.")
                options = ("", *MAPPABLE_ROLES)
                for column in initial.columns:
                    default = previous_mapping.get(column.index, column.candidate_role)
                    selected = st.selectbox(
                        str(column.index + 1) + ". " + column.heading,
                        options,
                        index=options.index(default) if default in options else 0,
                        format_func=lambda role: role or "Unmapped",
                        key=key + "_role_" + _digest((
                            report_identity(draft), content.source.fingerprint,
                            number, column.index))[:20])
                    if selected != column.candidate_role:
                        overrides[column.index] = selected
        elif previous_mapping:
            # A prior mapped receipt is restored even if the source headings
            # happen to become recognized in a future version.
            overrides = previous_mapping
        try:
            review = inspect_content(draft, content, number,
                                     role_overrides=overrides)
        except (ValueError, OSError) as exc:
            st.warning(str(exc))
            return draft, blocks
        labels = {column.candidate_role for column in review.columns}
        if review.duplicate_roles or not required <= labels:
            st.warning("Resolve competing columns and map one Invoice #, "
                       "Invoice Date and Amount Due. No imported data was changed.")
            st.table([{"Source header": column.heading,
                       "Candidate role": column.candidate_role or "Unmapped"}
                      for column in review.columns])
            return draft, blocks
        if review.unknown_columns:
            st.caption("Unmapped source columns remain in the original and internal receipt; "
                       "they do not become client-report fields.")
        st.caption("Source rows " + str(len(review.rows)) +
                   " · exact table fingerprint " + review.fingerprint[:12] +
                   ". Dates use YYYY-MM-DD (or validated XLSX serials); unknown/ambiguous dates stay explicit.")
        st.table([{"Source heading": col.heading, "Candidate field": col.candidate_role or "Unmapped",
                   "Internal monetary": "Yes" if col.policy_controlled else "No"}
                  for col in review.columns])
        st.caption("Original invoice cells (internal review only, including unapproved amounts):")
        unique_headers = [str(column.index + 1) + ". " + column.heading
                          for column in review.columns]
        st.dataframe([dict(zip(unique_headers, row.cells)) for row in review.rows],
                     hide_index=True, width="stretch")
        st.caption("Edit the review fields below when the original is ambiguous. "
                   "Invoice dates determine aging; due dates are informational. "
                   "Signed credits reduce a balance only when the entire source "
                   "invoice/payment/credit/balance tuple reconciles. Raw cells remain "
                   "unchanged; missing money is never zero.")
        saved = saved_review_for_editor(draft, current, content, number, review)
        # Source metadata, report owner, original table and prior receipt are
        # all part of the editor identity. A previous month cannot replay a
        # native data-editor delta even when invoice IDs and bytes match.
        stamp = hashlib.sha256(json.dumps((
            report_identity(draft), content.source.fingerprint, review.fingerprint,
            sorted(overrides.items()),
            _RECEIPT_LINK + _digest(saved) if saved else "new-review"),
            ensure_ascii=False).encode()).hexdigest()[:24]
        if saved:
            st.caption("Saved review: as of " + saved["as_of"] +
                       " · corrections remain editable. Original cells above are unchanged.")
        elif current is not None and any(ref.startswith(_RECEIPT_LINK) for ref in current.references):
            st.warning("The previous invoice review does not match this report, source or table. "
                       "Recheck the original rows and enter a new as-of date; no approval was reused.")
        with st.form(key + "_review_" + stamp):
            as_of = st.text_input("Aging as of report-month end (YYYY-MM-DD)",
                                  value=saved["as_of"] if saved else draft.period.end.isoformat(),
                                  help="New reviews age by invoice date at report-month end. "
                                       "Existing saved reviews preserve their prior rules.")
            roles = {
                "customer_invoice": "Customer-billable / CCJ invoice (internal amounts)",
                "vendor_invoice": "Vendor invoice (internal only; no client totals)",
                "contract": "Contract source (internal review; no automatic output grant)",
                "enfra_client_report": "ENFRA report intended for client (no automatic output grant)",
                "unverified": "Source audience not established (no financial output)",
            }
            source_kind = st.selectbox(
                "Exact source category", list(roles),
                index=list(roles).index(saved["source_kind"]) if saved else 0,
                format_func=roles.get)
            editor = st.data_editor(reviewed_editor_defaults(review, saved),
                                    num_rows="fixed", key=key + "_rows_" + stamp,
                                    hide_index=True, width="stretch")
            if current is not None and current.rows:
                overwrite = st.checkbox(f"Replace the existing {section_label} status rows with this reviewed source")
            else:
                overwrite = True
            confirmed = st.checkbox(
                "I checked every invoice row and the as-of date against the original source; "
                "amounts are internal only and no client monetary output is approved"
            )
            submitted = st.form_submit_button("Apply reviewed invoice statuses")
        if not submitted:
            return draft, blocks
        if not confirmed or not overwrite:
            st.warning("Confirm each source row and the replacement choice before applying.")
            return draft, blocks
        if not isinstance(editor, list) or len(editor) != len(review.rows):
            st.error("The native row editor changed shape; nothing was applied.")
            return draft, blocks
        corrections = {}
        for row, presented in zip(review.rows, editor):
            if (not isinstance(presented, dict) or
                    presented.get("Source row") != row.position):
                st.error("A source row identity changed; no invoice statuses were applied.")
                return draft, blocks
            fields = {column.candidate_role: row.cells[column.index]
                      for column in review.columns
                      if column.candidate_role and column.candidate_role != "aging_bucket"}
            corrections[row.reference] = {
                role: value for role in EDITABLE
                if (value := presented.get(role, "")) != fields.get(role, "")}
        try:
            revised, new_block = prepare_review(
                draft, content, number, as_of=as_of,
                edited=corrections, source_kind=source_kind, confirmed=True,
                role_overrides=overrides)
        except (ValueError, OSError) as exc:
            st.error(str(exc))
            st.caption(f"No source, financial amount, or prior {section_label} row was changed.")
            return draft, blocks
        blocks["accounts_receivable"] = new_block
        st.session_state[prefix + "_period_editor_refresh"] = True
        st.success(f"Reviewed invoice statuses applied to {section_label}. "
                   "Monetary amounts remain internal and are not authorized for client export.")
        return revised, blocks
