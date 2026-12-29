"""Streamlit workflow for employee reimbursement reports.

Receipts and mileage in; three artifacts out -- the completed official JDE
workbook, a combined PDF (form first, receipt pages after it), and an approval
email draft that already carries that PDF. The tool never sends anything: the
employee reviews the draft and sends it.

``app.web_ui.main`` is the only production caller. It imports
``render_expense_workflow`` and ``preserve_expense_draft_state`` from here, and
the import direction is one-way -- which is why the highlight helper shared with
the purchase-order page lives in ``app.ui_highlight`` instead of in ``web_ui``.

Three tests read this file's SOURCE TEXT, so an edit here can break the suite
with no behavioural change at all:

* ``tests/test_expense_draft_state.py`` regex-scans the whole module for every
  literal ``expense_*`` key the workflow removes from session state, and parses
  the exclusion tuple out of ``preserve_expense_draft_state``. Writing such a
  key inside a COMMENT registers as a real one and fails the test.
* ``tests/test_web_ui_app.py`` asserts on the source of
  ``render_expense_workflow`` (no blue information callouts; the approver
  typeahead arguments), ``_render_generated_package`` (same callout rule) and
  ``_render_ios_mail_share`` (the share must go through the declared
  first-party component, never a generic HTML embed).
* ``tests/test_expense_disclosure.py`` drives the real app and asserts that the
  step-2 collapse is placement-only.

Much of what looks odd here is a recorded reversal. Read before changing it:
docs/COMMIT_NOTES_2026-08-11_EXPENSE_EMAIL_ATTACHMENT_HANDOFF.md (the email
handoff invariants), docs/COMMIT_NOTES_2026-08-12_CORRECTNESS_AND_FAILURE_MODE_HARDENING.md
sections 4.1, 4.3 and 7.1 (the draft mirror, and why rebuilding it is wrong),
and docs/COMMIT_NOTES_2026-08-13_EXPENSE_DISCLOSURE_AND_NEEDS_YOU_HIGHLIGHT.md
(progressive disclosure and the needs-a-value highlight).
"""

from __future__ import annotations

import base64
import hashlib
import html
import mimetypes
import uuid
import time
from collections import Counter
from dataclasses import replace
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import streamlit as st

from app.status_copy import safe_status_detail
from app.field_help import field_with_help
import streamlit.components.v1 as components

from app import contracts
from app.content_cache import ContentDigests
from app.config import (
    account_director,
    director_config_problems,
    operator_today,
)
from app.eml_builder import (
    build_eml,
    build_mailto_url,
    build_plain_body,
)
from app.expense_report import (
    ALLOCATION_JOB,
    EXPENSE_SECTION_ENTERTAINMENT,
    EXPENSE_SECTION_MISC,
    MAX_MILEAGE_ITEMS,
    MAX_MISCELLANEOUS_ITEMS,
    ExpenseAllocation,
    ExpenseItem,
    ExpenseReportError,
    ExpensePackage,
    ExpenseReportDetails,
    MileageItem,
    allocation_problems,
    approval_cc,
    build_expense_package,
    email_attachment_size_warning,
    email_attachments_for_package,
    employee_signature_png,
    expense_report_signature,
    expense_report_warnings,
    irs_business_mileage_rate,
    is_same_person,
    parse_expense_amount,
    parse_mileage,
    receipt_preview_bytes as receipt_preview_bytes,
    total_reimbursement,
    validate_expense_report,
    usd_review_signature,
)
from app.expense_coding import HOME_BU, catalog, divisions_for, expense_jobs, scope_for
from app.memory import (
    _norm_email as _memory_norm_email,
    _requester_key as _memory_requester_key,
    expense_approvers,
    record_expense_profile,
    record_expense_coding,
    remembered_expense_coding,
    record_expense_approver,
    remembered_device_account_manager,
    remembered_expense_employee_number,
    remembered_expense_profile,
)
from app.receipt_analyzer import (
    ReceiptAnalysis,
    analyze_prepared_receipt,
    guess_employee_name,
    prepare_receipt_content,
)
from app.receipt_jobs import start_receipt
from app.api_retry import OPERATION_BUDGET_SECONDS
from app.ui_highlight import highlight_needed_fields
from app.upload_validation import RECEIPT_NEXT_STEP, receipt_upload_problem
from app.workspace_layout import workspace, workspace_section, workspace_columns
from app.reference_preview import discard_reference_scope, discard_reference_entry, render_reference


# These two strings ARE the workflow identity: they are the segmented-control
# option labels, the values stored in session_state["workflow_mode"], and the
# values web_ui.main compares against before routing. Changing either one
# strands every already-open browser session on a mode that no longer matches
# a branch -- which is the state that used to render the half-empty hybrid page
# (see the 2026-08-12 hardening notes, section 4.2).
EXPENSE_WORKFLOW = "Expense reimbursement"
PURCHASE_WORKFLOW = "Purchase order"

# Uploader whitelist. HEIC/HEIF/HIF are here because that is what an iPhone
# produces by default and this workflow is used from phones; app.ocr normalizes
# them before the vision call. Removing an entry does not merely hide a format
# -- Streamlit rejects the file at the browser with a generic message, so the
# operator sees "not allowed" with no explanation of what to convert it to.
_RECEIPT_TYPES = [
    "pdf",
    "png",
    "jpg",
    "jpeg",
    "webp",
    "tif",
    "tiff",
    "bmp",
    "heic",
    "heif",
    "hif",
]
# Per-file cap, enforced by the browser through st.file_uploader's
# max_upload_size (Streamlit >= 1.61, which requirements.txt pins for exactly
# this reason). That argument is in WHOLE MEGABYTES, hence the floor division
# at the call site -- a value chosen here that is not a whole number of MB is
# silently truncated downward, so keep this a clean multiple of 1024*1024.
_MAX_RECEIPT_BYTES = 15 * 1024 * 1024
# Aggregate cap across all receipts in one report. This one has no browser-side
# enforcement and must be checked by hand after de-duplication; the number is
# repeated verbatim in the operator-facing error below, so change both.
_MAX_REPORT_UPLOAD_BYTES = 60 * 1024 * 1024
# A sentinel option rather than selectbox(index=None). The job selectbox is
# re-seeded from session_state every rerun, and a None default cannot be
# distinguished from "the seed has not been written yet"; a sentinel string can
# be compared, restored through the draft mirror, and mapped back to "" at the
# one place that builds the ExpenseAllocation. allocation_problems() rejects ""
# because it is not in JOB_NUMBER_OPTIONS, so the placeholder blocks generation
# instead of quietly exporting a blank job number.
_JOB_PLACEHOLDER = "— Select the job number —"
_SECTION_LABELS = {
    EXPENSE_SECTION_MISC: "Miscellaneous",
    EXPENSE_SECTION_ENTERTAINMENT: "Entertainment",
}
_MAIL_LABELS = {
    "home": "Mail check to home address",
    "satellite": "Mail check to a satellite office",
}
# RRH coding defaults, taken from the approved Dane RRH report rather than
# invented. _RRH_DEFAULT_JOB must remain a member of
# job_numbers_for_contract("Rochester Regional Health") -- if it drifts out of
# that catalog the seeded value fails the membership guard in
# _render_job_allocation_fields, silently falls back to the placeholder, and
# every RRH receipt starts uncoded again.
_RRH_DEFAULT_JOB = "RRH-695400022-O&M"
# The RRH contract's active service year: year 1 ended and year 2 is current,
# so the proposed account/cost type is 02AMA (see _default_job_allocation).
_RRH_SERVICE_YEAR_DEFAULT = 2
# What the default used to be; a stored session still holding it follows the
# roll once, while a year the operator picks afterwards (even 1 again) stays.
_RRH_SERVICE_YEAR_PREVIOUS_DEFAULT = 1
# Account / Cost Type is the two-digit service year plus this suffix: year 1 is
# 01AMA, year 2 is 02AMA. The zero padding is load-bearing (JDE rejects "1AMA").
_RRH_ACCOUNT_COST_TYPE_SUFFIX = "AMA"
_RRH_DEFAULT_COST_CODE = "5490"
# These labels are both the selectbox options and the value persisted under
# "expense_email_destination". Each one names its attachment state on purpose:
# the 2026-08-11 handoff makes it an invariant that no route may be labelled as
# carrying the PDF unless it actually does. Renaming any of them also orphans
# the stored destination of every open session -- handled by the membership
# guard in _render_generated_package, which resets to the platform default.
_EMAIL_OUTLOOK_APP = "Outlook for Windows (PDF attached)"
_EMAIL_OUTLOOK_WEB = "Outlook on the web (PDF attached)"
_EMAIL_DEFAULT_APP = "Mail on iPhone / iPad (PDF attached)"
_EMAIL_DESTINATIONS = (
    _EMAIL_OUTLOOK_APP,
    _EMAIL_OUTLOOK_WEB,
    _EMAIL_DEFAULT_APP,
)
_IOS_MAIL_SHARE_FRONTEND = (
    Path(__file__).resolve().parent / "components" / "expense_ios_mail_share"
)
# Declared ONCE, at import time, and served from a filesystem path so Streamlit
# hosts it on the application's own origin. Both properties are load-bearing:
#
# * navigator.share()'s permissions-policy allowlist defaults to `self`, so the
#   generic inline-HTML embed helper -- which renders into a srcdoc iframe whose
#   origin is opaque ("null") -- is not a usable Web Share context on WebKit.
#   A desktop mock still "works" there, which is how this was shipped broken
#   once. tests/test_web_ui_app.py pins the declared-component route.
# * declare_component() with the same name twice raises, so this must stay at
#   module scope. Moving it inside the render function fails on the second
#   rerun, not the first.
_IOS_MAIL_SHARE_COMPONENT = components.declare_component(
    "expense_ios_mail_share",
    path=_IOS_MAIL_SHARE_FRONTEND,
)


def render_expense_workflow(browser_token: str, browser_timezone: str = "") -> None:
    """Render the complete receipt-to-email-draft workflow.

    Called once per rerun by ``app.web_ui.main`` when the workflow selector is
    on ``EXPENSE_WORKFLOW``. ``browser_token`` is the opaque device cookie and
    may legitimately be ``""`` -- device memory is a convenience and every
    lookup that uses it degrades to "nothing remembered", never to an error.
    ``browser_timezone`` is Streamlit's IANA timezone for the connected browser;
    it seeds the visible report date and falls back through ``EPC_TIMEZONE``
    when absent or invalid.

    Guarantees: it renders every step, and it never sends mail, writes to
    Smartsheet, or posts to JDE. It returns early only for an over-budget
    receipt set, after leaving the clear-and-start-over control on screen.

    Assumes it is the first thing to touch ``expense_*`` session keys this run:
    ``restore_expense_draft_state()`` has to re-inject the mirrored values
    BEFORE any widget below is instantiated, because a post-render write to a
    widget key is discarded (and, for the approver selectbox, also fires its
    on_change and clears the paired email). That ordering is the single most
    load-bearing line in this function.
    """
    restore_expense_draft_state()
    # One approver-memory context per browser session, not per generated
    # report. record_expense_approver() counts one use per context, so this is
    # what stops a dozen Streamlit reruns of the same report from inflating an
    # approver's use_count into a false "confirmed" ranking.
    report_memory_context = str(
        st.session_state.setdefault("expense_report_memory_context", uuid.uuid4().hex)
    )
    from app import form_pages
    pages = form_pages.Pages("expense")
    with workspace('expense', report_memory_context), pages.stack:
        st.title("Expense reimbursement")
        st.caption("Add receipts or mileage, review the details, then create the Excel form, PDF and approval email draft.")
        pages.navigation("top")
        pages.open("receipts")

        st.markdown(
            """
            <div class="step-header">
                <div class="step-num">1</div>
                <p class="step-title">Upload receipts</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        # The nonce is part of the uploader's widget KEY. Streamlit offers no way to
        # remove a file from a file_uploader programmatically, so "remove this
        # receipt" and "clear the report" both bump the nonce, which retires the old
        # widget and mounts an empty one. Reading it here (rather than deriving it
        # from the file list) keeps the key stable across ordinary reruns; a key
        # that changed every run would drop the operator's selection silently.
        uploader_nonce = int(st.session_state.get("expense_uploader_nonce", 0) or 0)
        uploads = field_with_help(st.file_uploader, 
            "Upload one image or PDF per receipt",
            type=None,
            accept_multiple_files=True,
            max_upload_size=_MAX_RECEIPT_BYTES // (1024 * 1024),
            key=f"expense_receipt_uploader_{uploader_nonce}",
            help="Upload images or PDFs that support this expense report. You can select several files, and each file may contain multiple pages.",
        )
        mirrored_uploads = list(st.session_state.get("expense_receipt_files", []) or [])
        current_uploads = []
        for upload in uploads or []:
            payload = upload.getvalue()
            rejection = receipt_upload_problem(upload.name, payload)
            if rejection:
                st.error("Upload a PDF or photo for the receipt. " + safe_status_detail(rejection))
            elif len(payload) > _MAX_RECEIPT_BYTES:
                st.error(
                    f"Reduce {safe_status_detail(upload.name)} below the 15 MB receipt limit. "
                    + RECEIPT_NEXT_STEP
                )
            else:
                current_uploads.append(
                    (upload.name, payload, upload.type or "application/octet-stream")
                )
        uploader_seen_key = f"expense_receipt_uploader_seen_{uploader_nonce}"
        previous_uploader_ids = st.session_state.get(uploader_seen_key, ())
        new_uploads = _new_receipt_uploads(previous_uploader_ids, current_uploads)
        st.session_state[uploader_seen_key] = tuple(
            _receipt_digest(payload)
            for _, payload, _ in current_uploads
        )
        if current_uploads:
            # Warn only about additions that appeared in the uploader THIS rerun.
            # Streamlit returns the full persistent selection after every unrelated
            # text/date/control edit, so comparing the entire current list with the
            # mirror labels every ordinary rerun as a duplicate re-selection.
            _, duplicate_names = _merge_receipt_sources(mirrored_uploads, new_uploads)
            # File-uploader values cannot be restored programmatically after that
            # widget is hidden by a workflow switch. Merge its current additions
            # into the bounded byte mirror so the restored files do not disappear
            # on the next ordinary rerun.
            upload_sources, _ = _merge_receipt_sources(
                mirrored_uploads,
                current_uploads,
            )
            st.session_state["expense_receipt_files"] = upload_sources
            st.session_state.pop("expense_restored_without_uploader", None)
        else:
            upload_sources = mirrored_uploads
            duplicate_names = []
            if upload_sources:
                st.session_state["expense_restored_without_uploader"] = True
                st.caption(
                    "Review the restored receipts. Add more files above, "
                    "remove one beside its preview, or clear the entire report."
                )
        unique_uploads, stored_duplicate_names = _unique_receipts(upload_sources or [])
        duplicate_names.extend(stored_duplicate_names)
        # Receipt identity is the SHA-256 of the bytes, not the filename. Two phone
        # photos named IMG_0001.jpg from different receipts are distinct; the same
        # receipt re-uploaded under a new name is not. Every per-receipt session key
        # below is derived from this id, so re-uploading an identical file
        # deliberately restores its already-reviewed fields instead of asking again.
        active_ids = {receipt_id for receipt_id, _, _ in unique_uploads}
        _clear_removed_receipts(active_ids)
        if duplicate_names:
            st.warning(
                "Use the existing receipt entries. Duplicate receipt files were ignored: "
                + safe_status_detail(", ".join(duplicate_names))
                + "."
            )
        if upload_sources:
            if field_with_help(st.button, 
                "Clear expense report and start over",
                key="expense_clear_report",
                help="Clear this in-progress report from the current browser. Use this to start a different report.",
            ):
                _reset_expense_report()
                st.rerun()
        # Ordering matters: the clear-and-start-over button is rendered ABOVE this
        # guard so an over-budget receipt set is still recoverable. Moving the size
        # check earlier returns before that button exists, and the operator is
        # stranded on a page whose only control is a file uploader that will refuse
        # everything -- with the offending bytes already parked in the mirror.
        total_upload_bytes = sum(len(data) for _, _, data in unique_uploads)
        if total_upload_bytes > _MAX_REPORT_UPLOAD_BYTES:
            st.error(
                "Remove or resize the largest receipts before continuing; the files total more than 60 MB."
            )
            for receipt_id, filename, payload in unique_uploads:
                if st.button(
                    f"Remove {filename} ({len(payload) / (1024 * 1024):.1f} MB)",
                    key=f"expense_remove_receipt_{receipt_id[:12]}",
                ):
                    _remove_receipt_from_draft(receipt_id)
                    st.rerun()
            return

        _content_digests().retain(payload for _, _, payload in unique_uploads)
        _advance_receipt_jobs(unique_uploads)
        analyses = {
            receipt_id: st.session_state.get(f"expense_receipt_analysis_{receipt_id}", ReceiptAnalysis())
            for receipt_id, _, _ in unique_uploads
        }
        if _unread_receipts(unique_uploads):
            _receipt_reading_progress()

        if unique_uploads:
            st.caption(
                f"Review {len(unique_uploads)} unique receipt"
                f"{'s' if len(unique_uploads) != 1 else ''}. "
                "Original uploads remain unchanged; compact copies are used only in the workbook."
            )
        else:
            st.caption(
                "Add business mileage below or upload receipts now; mileage-only reimbursement does not require a receipt."
            )

        pages.open("details")
        st.markdown(
            """
            <div class="step-header">
                <div class="step-num">2</div>
                <p class="step-title">Confirm report details</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        # No placeholder and no index=None: this control silently defaults to the
        # first contract. That is why it stays OUTSIDE the collapsible details panel
        # below (see the 2026-08-13 disclosure notes, section 2.3) -- hiding a
        # scoping control that defaults without saying so is the unknown-facility
        # hazard already fixed on the purchase-order side.
        configured_scopes, catalog_error = catalog()
        accounts = tuple(dict.fromkeys((*contracts.contract_names(),
                                       *(entry.account for entry in configured_scopes))))
        account = field_with_help(st.selectbox, 
            "Account / contract *",
            accounts,
            key="expense_account",
            help="Select the account for the expense report. This determines available job numbers and the approval route.",
        )
        divisions = divisions_for(account)
        division = ""
        if divisions:
            division_key = "expense_division_" + hashlib.sha256(account.encode()).hexdigest()[:10]
            if st.session_state.get(division_key) not in ("", *divisions):
                st.session_state[division_key] = ""
            division = st.selectbox(
                "Division to charge *", ("", *divisions), key=division_key,
                format_func=lambda value: value or "Choose a division",
            )
        if catalog_error:
            st.error("The Expense job catalog could not be loaded. Ask your administrator to correct it.")
        elif not expense_jobs(account, division):
            st.caption("Select the division to see its approved job numbers." if divisions and not division
                    else "No job numbers are mapped to this contract. Ask your administrator to confirm its Expense coding.")
        # Must run after the account selectbox (it needs the chosen account) and
        # before any detail widget below is instantiated, for the same
        # post-render-write reason given in this function's docstring.
        _seed_profile(browser_token, account, browser_timezone)
        for problem in director_config_problems(accounts):
            st.warning("Review the account-director setup before generating this expense report: "
                       + safe_status_detail(problem))
        _account_token_for_note = hashlib.sha256(account.encode("utf-8")).hexdigest()[:10]
        if account_director(account) is None and not str(
            st.session_state.get(f"expense_approver_name_{_account_token_for_note}", "") or ""
        ).strip():
            if expense_approvers(account):
                st.caption(
                    "Choose the ENFRA director over this contract below, not the contract "
                    "administrator. The list shows directors already used on this account."
                )
            else:
                st.caption(
                    "Enter the ENFRA director over this contract below, not the contract "
                    "administrator. The tool remembers it for this account once the report is generated."
                )
        # Every step-2 widget key is namespaced by this digest so switching accounts
        # gives a fresh, independently remembered set of details rather than
        # carrying one facility's approver into another's report. _seed_profile
        # recomputes the SAME expression internally; the two must stay identical or
        # the seeds land on keys no widget reads and the fields render blank with no
        # error. tests/test_expense_disclosure.py hardcodes this derivation too.
        account_token = hashlib.sha256(account.encode("utf-8")).hexdigest()[:10]
        home_bu_key = f"expense_employee_home_bu_code_{account_token}"
        # After _seed_profile (a remembered name always wins) and before the name
        # widget renders (a post-render write is discarded).
        _apply_receipt_name_guess(account_token, analyses.values())
        st.session_state[f"expense_employee_scope_name_{account_token}"] = _employee_name_key(
            st.session_state.get(f"expense_employee_name_{account_token}", "")
        )
        name_guess = str(
            st.session_state.get(f"expense_employee_name_guess_{account_token}", "") or ""
        )

        # Progressive disclosure, matching the purchase-order flow. Every field
        # below is still rendered exactly once and stays fully editable -- nothing
        # is removed and nothing becomes read-only. Only PLACEMENT changes: once the
        # account's confirmed history has supplied every detail, the block collapses
        # behind one line instead of presenting ten controls the operator does not
        # need to touch.
        #
        # Placement is decided from session_state BEFORE rendering, because a
        # widget's value does not exist until it renders. The account selector above
        # stays visible deliberately: it has no placeholder and silently defaults to
        # the first contract, so hiding it would repeat the unknown-facility hazard
        # already fixed on the purchase-order side.
        def _detail_unset(state_key: str) -> bool:
            return not str(st.session_state.get(state_key, "") or "").strip()

        _outstanding_details = sum(
            (
                _detail_unset(f"expense_employee_name_{account_token}"),
                # A name guessed from receipts and not yet changed keeps the panel
                # open: it has not been confirmed by the person it names.
                bool(name_guess)
                and str(
                    st.session_state.get(f"expense_employee_name_{account_token}", "") or ""
                ).strip()
                == name_guess,
                _detail_unset(f"expense_employee_number_{account_token}"),
                (not contracts.is_rrh(account) or bool(divisions)) and not HOME_BU.fullmatch(
                    str(st.session_state.get(home_bu_key, "") or "").strip()),
                _detail_unset(f"expense_approver_name_{account_token}"),
                _detail_unset(f"expense_approver_email_{account_token}"),
                _detail_unset(f"expense_manager_name_{account_token}"),
                _detail_unset(f"expense_manager_email_{account_token}"),
                (
                    st.session_state.get(f"expense_mail_destination_{account_token}")
                    == "satellite"
                    and _detail_unset(f"expense_satellite_office_{account_token}")
                ),
            )
        )
        # Highlight the specific fields still needing a value. The expense block is
        # not split into resolved/unresolved containers the way the purchase-order
        # page is, so the keys are named directly. Recomputed every rerun, so a
        # field stops being highlighted on the run after it is filled.
        _needs_value_keys = [
            key
            for key, missing in (
                (f"expense_employee_name_{account_token}",
                 _detail_unset(f"expense_employee_name_{account_token}")),
                (f"expense_employee_number_{account_token}",
                 _detail_unset(f"expense_employee_number_{account_token}")),
                (f"expense_approver_name_{account_token}",
                 _detail_unset(f"expense_approver_name_{account_token}")),
                (f"expense_approver_email_{account_token}",
                 _detail_unset(f"expense_approver_email_{account_token}")),
                (f"expense_manager_name_{account_token}",
                 _detail_unset(f"expense_manager_name_{account_token}")),
                (f"expense_manager_email_{account_token}",
                 _detail_unset(f"expense_manager_email_{account_token}")),
                (f"expense_satellite_office_{account_token}",
                 st.session_state.get(f"expense_mail_destination_{account_token}")
                 == "satellite"
                 and _detail_unset(f"expense_satellite_office_{account_token}")),
            )
            if missing
        ]
        # Safe to emit raw because account_token is hex: Streamlit rewrites anything
        # outside [A-Za-z0-9_-] to a hyphen when it builds the st-key- class, so a
        # key built from the account NAME instead would produce a selector matching
        # nothing -- no error, no highlight, nothing to notice in a green test run.
        # ui_highlight normalises defensively, but keep the token hex anyway.
        if _needs_value_keys:
            highlight_needed_fields(_needs_value_keys)

        if _outstanding_details:
            _details_panel = st.container()
        else:
            _details_panel = st.expander(
                "Report details \u2014 filled from this account's confirmed history",
                expanded=False,
            )

        with _details_panel:
            if not _outstanding_details:
                st.caption(
                    "Open this panel to review or change any detail the tool filled for you."
                )
            detail_columns = st.columns(2)
            with detail_columns[0]:
                employee_name_key = f"expense_employee_name_{account_token}"
                employee_number_key = f"expense_employee_number_{account_token}"
                employee_number_recall_key = (
                    f"expense_employee_number_recalled_for_{account_token}"
                )
                employee_name = st.text_input(
                    "Employee name *",
                    key=employee_name_key,
                    on_change=_recall_employee_number_for_name,
                    args=(
                        browser_token,
                        account,
                        employee_name_key,
                        employee_number_key,
                        employee_number_recall_key,
                    ),
                ).strip()
                if name_guess and employee_name == name_guess:
                    st.warning(
                        "Check and correct the Employee name before continuing; it was guessed "
                        "from a printed receipt name with low confidence."
                    )
                employee_number = field_with_help(st.text_input, 
                    "Employee number *",
                    key=employee_number_key,
                    help="Enter the employee identifier used on reimbursement records. A previously confirmed value may be prefilled for review.",
                    on_change=_clear_employee_number_recall,
                    args=(employee_number_recall_key,),
                ).strip()
                if st.session_state.get(employee_number_recall_key) == _employee_name_key(
                    employee_name
                ):
                    st.caption(
                        "Confirm the Employee number recalled from this employee's last confirmed report."
                    )
                if contracts.is_rrh(account) and not divisions:
                    employee_home_bu = _employee_home_business_unit(account)
                    home_bu_display_key = f"expense_employee_home_bu_display_{account_token}"
                    st.session_state[home_bu_display_key] = employee_home_bu
                    field_with_help(st.text_input, "Employee Home Business Unit",
                                    disabled=True, key=home_bu_display_key,
                                    help="The current RRH workflow uses this established code.")
                else:
                    employee_home_bu = st.text_input(
                        "Employee Home Business Unit *", key=home_bu_key, max_chars=12,
                    ).strip()
                    st.caption("Enter your employee JDE business unit, not the job or division this expense charges.")
                    if employee_home_bu and not HOME_BU.fullmatch(employee_home_bu):
                        st.warning("Use the JDE business unit code, without spaces or punctuation.")
            with detail_columns[1]:
                report_date = st.date_input(
                    "Report date *",
                    key=f"expense_report_date_{account_token}",
                    format="MM/DD/YYYY",
                )
                approver_name_key = f"expense_approver_name_{account_token}"
                approver_email_key = f"expense_approver_email_{account_token}"
                approver_recall_key = f"expense_approver_recalled_{account_token}"
                remembered_approvers = tuple(expense_approvers(account))
                current_approver = str(
                    st.session_state.get(approver_name_key, "") or ""
                ).strip()
                current_approver_email = str(
                    st.session_state.get(approver_email_key, "") or ""
                ).strip()
                fallback_key = f"expense_approver_fallback_{account_token}"
                fallback = st.session_state.get(fallback_key)
                if not (
                    isinstance(fallback, tuple)
                    and len(fallback) == 2
                    and all(isinstance(value, str) for value in fallback)
                ):
                    fallback = None
                if fallback is None and current_approver and current_approver_email:
                    fallback = (current_approver, current_approver_email)
                    st.session_state[fallback_key] = fallback
                # The CURRENT value is prepended, not merely offered. This selectbox
                # uses index=None with accept_new_options=True, so a name the
                # operator typed -- or the director seeded from config, which has
                # never been "confirmed" and so is absent from expense_approvers()
                # -- exists only in session_state. Building the option list from the
                # remembered pairs alone drops that value out of options on the very
                # next rerun and the field empties itself.
                approver_names, approver_identities, current_option = _approver_options(
                    current_approver,
                    current_approver_email,
                    remembered_approvers,
                    fallback,
                )
                if current_approver and current_option != current_approver:
                    st.session_state[approver_name_key] = current_option
                selected_approver_option = str(field_with_help(st.selectbox, 
                    "ENFRA account director *",
                    approver_names,
                    index=None,
                    key=approver_name_key,
                    placeholder="Type or select the account director",
                    accept_new_options=True,
                    filter_mode="fuzzy",
                    help="Choose the director responsible for approving this report, or enter their name. The approval draft is addressed to this person.",
                    on_change=_recall_approver_email,
                    args=(
                        approver_name_key,
                        approver_email_key,
                        approver_recall_key,
                        approver_identities,
                    ),
                ) or "").strip()
                selected_identity = approver_identities.get(selected_approver_option)
                approver_name = (
                    selected_identity[0]
                    if selected_identity is not None
                    else selected_approver_option
                )
                approver_email = st.text_input(
                    "ENFRA account director email *",
                    key=approver_email_key,
                    on_change=_clear_approver_recall,
                    args=(approver_recall_key,),
                ).strip()
                if st.session_state.get(approver_recall_key) == _approver_identity_key(
                    approver_name, approver_email
                ):
                    st.caption("Confirm the director email recalled from this account's confirmed history.")
                configured_director = account_director(account)
                if configured_director is not None and (
                    approver_name.casefold(), approver_email.casefold()
                ) == (
                    configured_director[0].casefold(),
                    configured_director[1].casefold(),
                ):
                    st.caption("Confirm this account's director from the routing setup.")

            manager_columns = st.columns(2)
            with manager_columns[0]:
                manager_name = field_with_help(st.text_input, 
                    "Your manager's name (Cc) *",
                    key=f"expense_manager_name_{account_token}",
                    help="Enter your manager's name. This person is copied on the approval email draft.",
                ).strip()
            with manager_columns[1]:
                manager_email = st.text_input(
                    "Your manager's email (Cc) *",
                    key=f"expense_manager_email_{account_token}",
                ).strip()

            mail_destination = st.radio(
                "Where should the reimbursement check be mailed? *",
                tuple(_MAIL_LABELS),
                format_func=lambda value: _MAIL_LABELS[value],
                horizontal=True,
                key=f"expense_mail_destination_{account_token}",
            )
            satellite_office = ""
            if mail_destination == "satellite":
                satellite_office = st.text_input(
                    "Satellite office *",
                    key=f"expense_satellite_office_{account_token}",
                ).strip()

            # Non-RRH accounts never see this control, so the default has to be a
            # real value rather than 0 or None: _default_job_allocation formats it
            # as "%02dAMA" for RRH only, but the variable is read unconditionally
            # below and a None here becomes a TypeError on a non-RRH account.
            service_year = _RRH_SERVICE_YEAR_DEFAULT
            if contracts.is_rrh(account) and not divisions:
                year_key = f"expense_service_year_{account_token}"
                migrated_key = f"{year_key}_sy02_migrated"
                if not st.session_state.get(migrated_key):
                    if st.session_state.get(
                        year_key, _RRH_SERVICE_YEAR_PREVIOUS_DEFAULT
                    ) == _RRH_SERVICE_YEAR_PREVIOUS_DEFAULT:
                        st.session_state[year_key] = _RRH_SERVICE_YEAR_DEFAULT
                    st.session_state[migrated_key] = True
                service_year = int(
                    field_with_help(st.selectbox, 
                        "RRH service year *",
                        tuple(range(1, 10)),
                        key=year_key,
                        help="Select the service year that applies to this expense. It determines the proposed cost type, which you can change.",
                    )
                )
                st.caption(
                    f"Review receipt coding: 695400022 · {service_year:02d}AMA · 5490. "
                    "Each receipt can be changed independently."
                )
        # Computed outside the panel because it feeds BOTH the receipt lines and the
        # mileage rows, which render further down regardless of whether the details
        # block collapsed. It is a seed, not a value: _seed_job_allocation only
        # applies it where the operator has not overridden the field.
        allocation_seed = _default_job_allocation(account, service_year, division=division)
        coding_scope = (browser_token, account, division, employee_name, employee_number,
                        service_year if contracts.is_rrh(account) and not divisions else None)
        if not name_guess or employee_name != name_guess:
            remembered_coding = remembered_expense_coding(*coding_scope)
        else:
            remembered_coding = ()
        if remembered_coding and remembered_coding[0] in expense_jobs(account, division):
            allocation_seed = ExpenseAllocation(
                kind=ALLOCATION_JOB, job_number=remembered_coding[0],
                account_cost_type=remembered_coding[1], cost_code_or_wo_type=remembered_coding[2],
            )
            st.caption("Review the coding remembered on this browser for this employee and charge context.")


        # employee_signature_confirmed is deliberately False here and replaced below
        # via dataclasses.replace once the checkbox has rendered. The details object
        # is needed earlier (for warnings and the signature preview name), and
        # ExpenseReportDetails is frozen, so this is a two-phase build rather than a
        # mutation. Do not "simplify" by moving construction after the checkbox --
        # employee_name is what decides whether the checkbox renders at all.
        details = ExpenseReportDetails(
            account=account,
            employee_name=employee_name,
            employee_number=employee_number,
            employee_home_bu=employee_home_bu,
            report_date=report_date,
            approver_name=approver_name,
            approver_email=approver_email,
            mail_destination=mail_destination,
            satellite_office=satellite_office,
            employee_signature_confirmed=False,
            manager_name=manager_name,
            manager_email=manager_email,
            division=division,
        )

        pages.open("review")
        st.markdown(
            """
            <div class="step-header">
                <div class="step-num">3</div>
                <p class="step-title">Review expenses and coding</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.caption("Check the amounts and job coding for each receipt or trip.")
        items: list[ExpenseItem] = []
        for index, (receipt_id, filename, file_bytes) in enumerate(unique_uploads, 1):
            with workspace_section('expense_receipt_' + receipt_id[:12], f'Receipt {index}'):
                receipt_items = _render_receipt(
                    index=index,
                    receipt_id=receipt_id,
                    filename=filename,
                    file_bytes=file_bytes,
                    analysis=analyses[receipt_id],
                    account=account,
                    allocation_seed=allocation_seed,
                    division=division,
                )
                items.extend(receipt_items)

        with workspace_section('expense_mileage', 'Mileage review'):
            mileage_editor, mileage_reference = workspace_columns('expense_mileage')
            with mileage_editor:
                mileage_items = _render_mileage_entries(
                    account=account,
                    account_token=account_token,
                    report_date=report_date,
                    allocation_seed=allocation_seed,
                    division=division,
                )
            with mileage_reference:
                from app.expense_report import mileage_reimbursement
                if mileage_items:
                    st.caption('Current trips and reimbursement')
                    for trip in mileage_items:
                        reimbursement = mileage_reimbursement(trip)
                        amount = f'${reimbursement:,.2f}' if reimbursement is not None else 'Enter a valid date and miles'
                        st.write(f'{trip.destination or "Destination needed"} · {trip.transaction_date or "Date needed"} · {amount}')
                        if trip.purpose:
                            st.caption("Review trip purpose: " + safe_status_detail(trip.purpose))

        total = total_reimbursement(items, mileage_items)
        summary_columns = st.columns(3)
        summary_columns[0].metric("Receipts", len(unique_uploads))
        summary_columns[1].metric("Mileage entries", len(mileage_items))
        summary_columns[2].metric("Total reimbursement", f"${total:,.2f}")

        review_warnings = expense_report_warnings(details, items, mileage_items)
        if review_warnings:
            st.warning(
                "Check these details before sending: "
                + "; ".join(warning.rstrip(". ") for warning in review_warnings)
                + "."
            )

        pages.open("generate")
        st.markdown(
            """
            <div class="step-header">
                <div class="step-num yellow">4</div>
                <p class="step-title">Generate the report and approval email</p>
            </div>
            """,
            unsafe_allow_html=True,
        )
        st.caption("Create the report and an email draft. Nothing is sent automatically.")

        signature_confirmed = False
        if employee_name:
            try:
                signature_preview = employee_signature_png(employee_name)
            except ExpenseReportError as exc:
                st.error("Check the Employee name before confirming the signature preview. "
                         + safe_status_detail(exc))
            else:
                confirmation_key = f"expense_signature_confirmed_{account_token}"
                confirmed_name_key = f"expense_signature_confirmed_name_{account_token}"
                # The employee attests to a signature image that is embedded at C66
                # of the form the approver receives. If the name changes after the
                # box was ticked, the tick must NOT carry over: it would otherwise
                # attest to a signature the operator never saw. The keys are
                # account-scoped and both survive a workflow switch through the
                # draft mirror, so this comparison stays meaningful across it.
                if (
                    st.session_state.get(confirmation_key)
                    and st.session_state.get(confirmed_name_key)
                    and st.session_state.get(confirmed_name_key) != employee_name
                ):
                    st.session_state[confirmation_key] = False
                signature_columns = st.columns([1, 2])
                with signature_columns[0]:
                    st.image(signature_preview, width=320)
                    st.caption(f"Confirm the printed name: {safe_status_detail(employee_name)}")
                with signature_columns[1]:
                    signature_confirmed = st.checkbox(
                        "I confirm this generated signature represents me and will "
                        "review it again before sending the Outlook draft.",
                        key=confirmation_key,
                    )
                    if signature_confirmed:
                        st.session_state[confirmed_name_key] = employee_name
        details = replace(
            details,
            employee_signature_confirmed=signature_confirmed,
        )
        problems = validate_expense_report(details, items, mileage_items, content_digests=_content_digests())
        if problems:
            st.warning(
                "Complete these details before generating: "
                + "; ".join(problem.rstrip(". ") for problem in problems)
                + "."
            )

        # Content fingerprint over every reviewed input INCLUDING the receipt bytes.
        # It is what stops a stale package from being downloaded after an edit: the
        # render gate at the bottom of this function compares it again, so an edited
        # report cannot hand the approver a PDF built from the previous values.
        # Weakening it to hash only the "important" fields silently reopens that.
        signature = expense_report_signature(details, items, mileage_items, content_digests=_content_digests())
        generated_signature = str(st.session_state.get("expense_generated_signature", ""))
        if generated_signature and generated_signature != signature:
            st.warning(
                "Generate again to refresh the files and email draft after your change."
            )

        reviewed_allocations = {row.allocation for row in (*items, *mileage_items)}
        remember_coding = False
        if browser_token and not problems and len(reviewed_allocations) == 1:
            remember_key = "expense_remember_job_coding_" + hashlib.sha256(
                repr(coding_scope[1:]).encode()).hexdigest()[:16]
            remember_coding = field_with_help(st.checkbox,
                "Remember this job and cost coding on this personal browser",
                key=remember_key,
                help="Do not enable this on a shared device. This is browser memory, not signed-in identity; it does not follow you to another browser or host.",
            )
        if st.button(
            "Generate expense report and email draft",
            type="primary",
            width="stretch",
            disabled=bool(problems),
            key="generate_expense_package",
        ):
            with st.spinner("Creating the Excel report, receipt packet, and email draft…"):
                # This handler covers WORKBOOK failure only, and discarding the
                # package is correct here because none was produced. A PDF renderer
                # outage is NOT handled here: build_expense_package catches it
                # internally and returns a package with pdf_bytes=None plus
                # pdf_error, which drives the Excel-only fallback below. Hoisting
                # the PDF conversion out to this level is the plausible-looking
                # wrong change -- it is exactly what used to happen, and it made the
                # Excel-only fallback unreachable by construction, throwing away
                # every receipt line, allocation and mileage row the operator had
                # entered. See the 2026-08-12 hardening notes, section 4.1.
                try:
                    package = build_expense_package(
                        details,
                        items,
                        mileage_items=mileage_items,
                    )
                except Exception as exc:
                    st.session_state["expense_generation_error"] = str(exc)[:500]
                    st.session_state.pop("expense_generated_package", None)
                    st.session_state.pop("expense_generated_eml", None)
                    st.session_state.pop("expense_generated_signature", None)
                else:
                    # A failed .eml build must not cost the operator the package:
                    # the error is recorded separately and the report is still
                    # stored, so the iPhone/iPad share route (which never touches
                    # this code) and both file downloads keep working. Raising or
                    # discarding here would turn an Outlook-only problem into total
                    # re-entry of the whole report.
                    eml_bytes = b""
                    email_error = ""
                    if package.pdf_bytes:
                        try:
                            eml_bytes = _build_expense_eml(details, package)
                        except Exception as exc:
                            email_error = str(exc)[:500]
                    st.session_state["expense_generated_package"] = package
                    st.session_state["expense_generated_eml"] = eml_bytes
                    st.session_state["expense_generated_signature"] = signature
                    if email_error:
                        st.session_state["expense_email_error"] = email_error
                    else:
                        st.session_state.pop("expense_email_error", None)
                    st.session_state.pop("expense_generation_error", None)
                    # Memory is written only on a SUCCESSFUL generation. A half-typed
                    # approver or a mis-selected job number never reaches the store,
                    # so the next report's prefill can only ever be a combination
                    # the operator actually carried through to a finished package.
                    if remember_coding:
                        reviewed = next(iter(reviewed_allocations))
                        if record_expense_coding(*coding_scope, (
                                reviewed.job_number, reviewed.account_cost_type, reviewed.cost_code_or_wo_type)):
                            st.caption("Saved this coding for the next report on this browser.")
                        else:
                            st.warning("The report was generated, but coding could not be remembered.")
                    _remember_profile(
                        browser_token=browser_token,
                        details=details,
                        approver_context_id=report_memory_context,
                        # First receipt line, else first mileage row, else the seed.
                        # Receipts win because a split receipt's first line is the
                        # one the operator most likely re-coded by hand; the seed is
                        # the last resort so the stored coding is never empty.
                        allocation=(
                            items[0].allocation
                            if items
                            else mileage_items[0].allocation
                            if mileage_items
                            else allocation_seed
                        ),
                    )

        generation_error = str(st.session_state.get("expense_generation_error", "") or "")
        if generation_error:
            st.error("Check the required report details, then generate the expense package again. "
                     "No package was created: " + safe_status_detail(generation_error))
        email_error = str(st.session_state.get("expense_email_error", "") or "")
        if email_error:
            st.error(
                "Use the iPhone/iPad share option to pass the generated PDF to Mail "
                "or Outlook, or generate the report again. The attached-PDF Outlook "
                "draft could not be created."
            )

        # Both halves of this gate are required. The isinstance check survives a
        # session restored across a deploy holding some other object under that key;
        # the fingerprint comparison is what suppresses a package built from values
        # the operator has since edited. Dropping either one lets a download button
        # appear that hands the approver the wrong document, with no visible symptom
        # -- the file name and the page look identical either way.
        package = st.session_state.get("expense_generated_package")
        if (
            isinstance(package, ExpensePackage)
            and not problems
            and st.session_state.get("expense_generated_signature") == signature
        ):
            with workspace_section('expense_packet', 'Generated expense packet'):
                handoff, packet_reference = workspace_columns('expense_packet')
                with handoff:
                    _render_generated_package(
                        details=details,
                        package=package,
                        eml_bytes=st.session_state.get("expense_generated_eml", b""),
                    )
                with packet_reference:
                    if package.pdf_bytes:
                        render_reference(key='expense_packet', owner_scope=report_memory_context,
                                         title='Generated expense packet', raw=package.pdf_bytes,
                                         filename=package.basename + '.pdf')
        pages.close()
        pages.navigation("bottom")


def _unread_receipts(receipts):
    return [
        source for source in receipts
        if f"expense_receipt_analysis_{source[0]}" not in st.session_state
        and f"expense_receipt_error_{source[0]}" not in st.session_state
    ]


def _advance_receipt_jobs(receipts) -> bool:
    """Only the UI thread publishes results, and only for still-active sources."""
    jobs = st.session_state.setdefault("expense_analysis_jobs", {})
    active = {source[0] for source in receipts}
    changed = False
    for receipt_id, (future, started) in list(jobs.items()):
        if receipt_id not in active:
            future.cancel()
            jobs.pop(receipt_id)
        elif future.done():
            try:
                st.session_state[f"expense_receipt_analysis_{receipt_id}"] = future.result()
            except Exception as exc:
                st.session_state[f"expense_receipt_error_{receipt_id}"] = str(exc)[:400]
            jobs.pop(receipt_id)
            changed = True
        elif time.monotonic() - started > OPERATION_BUDGET_SECONDS:
            # The HTTP timeout bounds the still-running request. Discard its
            # eventual result; users can finish manually without waiting for it.
            future.cancel()
            jobs.pop(receipt_id)
            st.session_state[f"expense_receipt_error_{receipt_id}"] = "Automatic reading timed out."
            changed = True
    for receipt_id, filename, payload in _unread_receipts(receipts):
        if receipt_id in jobs:
            continue
        try:
            future = start_receipt(
                lambda: prepare_receipt_content(payload, filename),
                analyze_prepared_receipt,
            )
        except Exception as exc:
            st.session_state[f"expense_receipt_error_{receipt_id}"] = str(exc)[:400]
            changed = True
            continue
        if future is None:
            break
        jobs[receipt_id] = (future, time.monotonic())
        # Fast completions need no polling round trip. No waiting on slow I/O.
        if future.done():
            try:
                st.session_state[f"expense_receipt_analysis_{receipt_id}"] = future.result()
            except Exception as exc:
                st.session_state[f"expense_receipt_error_{receipt_id}"] = str(exc)[:400]
            jobs.pop(receipt_id)
            changed = True
    return changed


@st.fragment(run_every=1.0)
def _receipt_reading_progress() -> None:
    receipts, _ = _unique_receipts(st.session_state.get("expense_receipt_files", []))
    if _advance_receipt_jobs(receipts):
        st.rerun()
    unread = _unread_receipts(receipts)
    if unread:
        st.caption(
            f"Enter or correct report details while {len(unread)} remaining receipt(s) "
            "are being read automatically, or stop reading below."
        )
        if st.button("Stop automatic reading; enter details manually"):
            jobs = st.session_state.get("expense_analysis_jobs", {})
            for receipt_id, _, _ in unread:
                job = jobs.pop(receipt_id, None)
                if job:
                    job[0].cancel()
                st.session_state[f"expense_receipt_error_{receipt_id}"] = "Automatic reading stopped."
            st.rerun()


def _render_receipt(
    *,
    index: int,
    receipt_id: str,
    filename: str,
    file_bytes: bytes,
    analysis: ReceiptAnalysis,
    account: str,
    allocation_seed: ExpenseAllocation,
    division: str = "",
) -> list[ExpenseItem]:
    """Render one receipt card and return its reimbursement lines.

    Returns one ``ExpenseItem`` normally, or ``line_count`` items when the
    operator has split the receipt. Every returned item shares
    ``source_receipt_id`` and carries the same ``file_bytes``, which is what
    lets the workbook attach the image exactly once; ``receipt_id`` is suffixed
    per line so the lines stay individually addressable.

    Returns items even when they are incomplete -- validation is the caller's
    job, and a partially filled line must still round-trip through the widgets.
    """
    # 12 hex characters of the content hash. Short enough to keep widget keys
    # readable, long enough that two receipts in one report will not collide.
    # It is a PREFIX of receipt_id on purpose: _clear_removed_receipts matches
    # on either form, so both the token-keyed fields and the receipt_id-keyed
    # analysis/preview entries are removed by the same pass.
    token = receipt_id[:12]
    _seed_receipt_fields(token, analysis)
    error_key = f"expense_receipt_error_{receipt_id}"
    automatic_error = str(st.session_state.get(error_key, "") or "")

    merchant_key = f"expense_merchant_{token}"
    date_key = f"expense_date_{token}"
    amount_key = f"expense_amount_{token}"
    selected_item_indices, calculated_item_amount = _sync_detected_item_amount(
        token,
        analysis,
        amount_key,
    )

    title_amount = str(st.session_state.get(amount_key, "") or "").strip()
    title_merchant = str(st.session_state.get(merchant_key, "") or "").strip()
    title = f"Receipt {index} · {title_merchant or Path(filename).name}"
    if title_amount:
        title += f" · ${title_amount.lstrip('$')}"
    # html.escape on BOTH interpolations is mandatory, not stylistic: the title
    # carries the merchant name read off the receipt by the model, and filename
    # is chosen by whoever took the photo. This block is emitted with
    # unsafe_allow_html, so an unescaped apostrophe or angle bracket in a
    # merchant name would break the card's markup at best.
    st.markdown(
        f'<div class="request-summary"><strong>{html.escape(title)}</strong>'
        f'<span class="request-summary-detail">{html.escape(filename)}</span></div>',
        unsafe_allow_html=True,
    )

    fields_column, preview_column = workspace_columns('expense_receipt_' + token)
    with preview_column:
        render_reference(key='expense_receipt_' + token,
                         owner_scope=str(st.session_state.get("expense_report_memory_context", "")),
                         title=f'Original receipt {index}', raw=file_bytes, filename=filename)
    items: list[ExpenseItem] = []
    with fields_column:
        if st.button(
            "Remove this receipt",
            key=f"expense_remove_receipt_{token}",
            width="stretch",
        ):
            _remove_receipt_from_draft(receipt_id)
            st.rerun()
        if automatic_error:
            st.warning(
                "Enter the required receipt fields below, or try reading this receipt again; "
                "automatic reading was unsuccessful."
            )
            if st.button("Try reading this receipt again", key=f"retry_receipt_{token}"):
                st.session_state.pop(error_key, None)
                st.session_state.pop(f"expense_receipt_analysis_{receipt_id}", None)
                st.rerun()
        elif analysis.confidence in {"low", "medium"}:
            st.warning(f"Verify every receipt value; automatic reading confidence is {analysis.confidence}.")
        if analysis.review_notes:
            for note in analysis.review_notes:
                st.caption("Check this receipt: " + safe_status_detail(note))
        for charge_note in _receipt_charge_notes(analysis):
            st.caption("Review charges: " + safe_status_detail(charge_note))
        merchant = field_with_help(st.text_input, 
            "Merchant",
            key=merchant_key,
            help="Enter the merchant printed on the receipt. This helps identify the original receipt during review.",
        ).strip()
        # value=None is passed ONLY on the first render, and only when nothing
        # has been seeded. st.date_input defaults to TODAY when value is
        # omitted, which would silently stamp every unread receipt with the
        # current date and make a required field look answered. Passing value=
        # alongside an existing session value is a Streamlit warning and loses
        # the operator's edit, hence the conditional rather than an unconditional
        # value=st.session_state.get(...).
        date_kwargs = {"key": date_key, "format": "MM/DD/YYYY"}
        if date_key not in st.session_state:
            date_kwargs["value"] = None
        transaction_date = st.date_input("Transaction date *", **date_kwargs)
        _render_detected_receipt_items(
            token=token,
            analysis=analysis,
            selected_indices=selected_item_indices,
            calculated_amount=calculated_item_amount,
            amount_key=amount_key,
        )
        if _tax_split_amounts(analysis) is not None:
            if st.button("Split out tax", key=f"expense_tax_split_{token}"):
                _apply_receipt_tax_split(token, analysis, account, division)
        split_receipt = field_with_help(st.toggle, 
            "Split this receipt into multiple reimbursement lines",
            key=f"expense_split_{token}",
            help="Turn this on when receipt items have different purposes or coding. The receipt image is still attached only once.",
        )
        line_count = 1
        if split_receipt:
            line_count = int(
                field_with_help(st.number_input, 
                    "Number of reimbursement lines",
                    min_value=2,
                    max_value=MAX_MISCELLANEOUS_ITEMS,
                    value=2,
                    step=1,
                    key=f"expense_split_count_{token}",
                    help="Enter one line for each distinct reimbursable purpose or coding combination. Leave nonbusiness items out.",
                )
            )
            st.caption(
                "Enter only the applicable amount on each line. Replace the "
                "first line's full-receipt prefill and do not enter nonbusiness items."
            )

        # Line 1 reuses the bare token so the un-split receipt and the first line
        # of a split receipt are THE SAME widget keys. That is what makes the
        # split toggle non-destructive in both directions: turning it on keeps
        # the amount and description already entered, and turning it off keeps
        # line 1 rather than resetting to the automatic prefill. It also means
        # the detected-item sync below writes to line 1, which is intended.
        for line_index in range(1, line_count + 1):
            line_token = token if line_index == 1 else f"{token}_line_{line_index}"
            if line_index > 1:
                _seed_additional_receipt_line_fields(line_token)
            line_description_key = f"expense_description_{line_token}"
            line_amount_key = f"expense_amount_{line_token}"
            line_section_key = f"expense_section_{line_token}"
            line_contact_key = f"expense_contact_{line_token}"
            if line_count > 1:
                st.markdown(f"**Reimbursement line {line_index}**")
            if line_index == 1 and analysis.receipt_type and analysis.suggested_description:
                st.caption(
                    f"Check the suggested description ({safe_status_detail(analysis.receipt_type)}): "
                    f"{safe_status_detail(analysis.suggested_description)}"
                )
            description = field_with_help(st.text_input, 
                "Description / business purpose *",
                key=line_description_key,
                help="Describe why this expense was needed for work. If the receipt is split, describe only this line.",
            ).strip()
            amount = field_with_help(st.text_input, 
                "Reimbursable amount *",
                key=line_amount_key,
                help="Enter the business-reimbursable portion for this line, including relevant tax or tip. Correct the detected amount if needed.",
            ).strip()
            if line_index == 1:
                suggestion = _receipt_section_suggestion(analysis)
                if suggestion:
                    st.caption("Review the suggested expense section: " + safe_status_detail(suggestion))
                if (
                    suggestion
                    and st.session_state.get(line_section_key) != analysis.expense_section_guess
                    and st.button(
                        f"Use suggested {_SECTION_LABELS[analysis.expense_section_guess]} section",
                        key=f"expense_accept_section_{token}",
                    )
                ):
                    st.session_state[line_section_key] = analysis.expense_section_guess
                    _mark_receipt_section_edited(line_token)
            section = field_with_help(st.segmented_control, 
                "Expense section *",
                tuple(_SECTION_LABELS),
                format_func=lambda value: _SECTION_LABELS[value],
                selection_mode="single",
                required=True,
                key=line_section_key,
                on_change=_mark_receipt_section_edited,
                args=(line_token,),
                help="Choose the reimbursement section that matches the expense. Some sections require a contact and business purpose.",
            )
            contact_name = ""
            if section == EXPENSE_SECTION_ENTERTAINMENT:
                contact_name = st.text_input(
                    "Entertainment contact name *",
                    key=line_contact_key,
                ).strip()

            st.markdown("**JDE coding for this reimbursement line**")
            allocation = _render_job_allocation_fields(
                prefix=_receipt_coding_prefix(line_token, account, division),
                account=account,
                seed=allocation_seed,
                division=division,
            )
            items.append(
                ExpenseItem(
                    receipt_id=f"{receipt_id}:{line_index}",
                    source_receipt_id=receipt_id,
                    filename=filename,
                    file_bytes=file_bytes,
                    transaction_date=transaction_date,
                    description=description,
                    amount=amount,
                    section=section,
                    allocation=allocation,
                    merchant_name=merchant,
                    contact_name=contact_name,
                    source_currency=analysis.currency,
                )
            )
        foreign = _foreign_receipt(analysis)
        reviews = tuple(usd_review_signature(item) for item in items) if foreign else ()
        review_key = ('expense_usd_review_' + token + '_' +
                      hashlib.sha256(repr(reviews).encode()).hexdigest()[:24]) if foreign else ""
        _retire_changed_usd_review(token, review_key)
        if foreign:
            valid_amounts = all(parse_expense_amount(item.amount) is not None for item in items)
            approved = field_with_help(st.checkbox, 
                "I entered the approved U.S.-dollar amounts for this receipt",
                key=review_key, disabled=not valid_amounts,
                help="Confirm that all entered reimbursement amounts are in approved U.S. dollars. Convert foreign-currency charges before confirming.")
            if approved and valid_amounts:
                items = [replace(item, usd_review_fingerprint=review) for item, review in zip(items, reviews)]
                st.caption(f"Use the approved U.S.-dollar amounts entered for this {analysis.currency} receipt.")
            else:
                st.error(f"Enter approved U.S.-dollar amounts on each reimbursement line and confirm them above. "
                         f"The receipt currency appears to be {analysis.currency}.")

    for line_index, item in enumerate(items, 1):
        receipt_problems = _receipt_visible_problems(index, item, expense_jobs(account, division))
        if receipt_problems:
            line_label = (
                f"Receipt {index}, line {line_index}"
                if len(items) > 1
                else f"Receipt {index}"
            )
            st.warning(
                f"Complete the details for {line_label}: "
                + "; ".join(receipt_problems)
                + "."
            )

    # Split lines only. A single line legitimately exceeds the tool-read total
    # (tip written in by hand, a total the reader mis-scanned), so warning there
    # would train the operator to ignore the message. Strictly greater-than:
    # splitting a receipt into lines that sum to exactly the total is the normal
    # case and must stay silent.
    analyzed_total = parse_expense_amount(analysis.total_amount)
    reviewed_total = sum(
        (parse_expense_amount(item.amount) or 0 for item in items),
        0,
    )
    if (
        len(items) > 1 and not _foreign_receipt(analysis)
        and analyzed_total is not None and reviewed_total > analyzed_total
    ):
        st.warning(
            f"Verify the receipt and split-line amounts before generating. "
            f"The split lines total ${reviewed_total:,.2f}, which exceeds the "
            f"tool-read receipt total of ${analyzed_total:,.2f}."
        )
    return items


def _retire_changed_usd_review(token: str, review_key: str) -> None:
    """Retain only a continuously current receipt approval, including its mirror.

    A prior fingerprint may return after an amount/date/currency change. The
    additive draft mirror must not resurrect its old checked widget. A change
    (including a transition to ordinary USD) retires all prior review keys
    for this receipt, without touching other receipts or descriptive fields.
    """
    marker = f"expense_usd_review_active_{token}"
    if st.session_state.get(marker) == review_key:
        return
    prefix = f"expense_usd_review_{token}_"
    snapshot = dict(st.session_state.get("expense_draft_snapshot", {}) or {})
    for key in list(st.session_state):
        if key.startswith(prefix):
            st.session_state.pop(key, None)
    for key in list(snapshot):
        if key.startswith(prefix):
            snapshot.pop(key, None)
    st.session_state["expense_draft_snapshot"] = snapshot
    st.session_state[marker] = review_key


def _detected_item_entries(
    token: str,
    analysis: ReceiptAnalysis,
) -> list[tuple[int, str]]:
    """Return stable checkbox keys for the current detected item list.

    The key embeds a digest of position, description and amount, so re-reading
    the same receipt reproduces exactly the same keys and the operator's
    unchecked personal items survive a rerun. If a retry produces a DIFFERENT
    item list, the keys change and every item starts checked again -- which is
    the safe direction: a stale unchecked box against a re-read receipt would
    quietly drop a reimbursable line with the box appearing to say otherwise.

    The index is inside the digest so two identical rows on one receipt (two
    coffees at the same price) get distinct keys instead of sharing one
    checkbox.
    """
    entries: list[tuple[int, str]] = []
    for index, item in enumerate(analysis.line_items):
        digest = hashlib.sha256(
            f"{index}\0{item.description}\0{item.amount}".encode("utf-8")
        ).hexdigest()[:12]
        entries.append((index, f"expense_item_selected_{token}_{digest}"))
    return entries


def _selected_receipt_item_amount(
    analysis: ReceiptAnalysis,
    selected_indices: set[int],
) -> str:
    """Allocate the final charged total across the selected purchased items.

    When the receipt has tax, tip, discounts, or fees outside its item lines,
    proportional allocation makes all-selected equal the final charged total
    while a partial selection receives a fair share of those adjustments.

    Returns "" when nothing is selected or the result rounds to zero, which the
    caller treats as "no automatic amount" rather than as $0.00.

    ROUNDING IS ONE-SIDED ON PURPOSE. Each call quantizes independently with
    ROUND_HALF_UP, so selecting subsets one at a time can total a cent more than
    the charged total; the caller only ever writes ONE line's amount from this,
    and the split-line total check downstream catches a genuine overclaim. Do
    not "fix" it with a largest-remainder pass -- that needs the whole selection
    set at once and this function is called per-render for a single amount.

    Assumes item amounts and the charged total come from the same receipt read.
    An item list with no parseable amounts yields "" rather than dividing by
    zero: item_total > 0 guards the proportional branch, and a receipt whose
    total is missing falls back to the plain sum of selected items.
    """
    indexed_amounts = [
        (index, amount)
        for index, item in enumerate(analysis.line_items)
        if (amount := parse_expense_amount(item.amount)) is not None
    ]
    selected_amount = sum(
        (amount for index, amount in indexed_amounts if index in selected_indices),
        Decimal("0"),
    )
    if selected_amount <= 0:
        return ""
    item_total = sum((amount for _, amount in indexed_amounts), Decimal("0"))
    charged_total = parse_expense_amount(analysis.total_amount)
    calculated = selected_amount
    if charged_total is not None and item_total > 0:
        calculated = charged_total * selected_amount / item_total
    calculated = calculated.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{calculated:.2f}" if calculated > 0 else ""


def _foreign_receipt(analysis: ReceiptAnalysis) -> bool:
    """Known non-USD values cannot be treated as reimbursement dollars."""
    return bool(analysis.currency and analysis.currency != "USD")


def _receipt_charge_notes(analysis: ReceiptAnalysis) -> tuple[str, ...]:
    """Read-only reconciliation of detected prices to the charged total.

    Missing purchased-item rows are NOT treated as a zero-dollar receipt.
    The displayed remainder is never silently added to a reimbursement line;
    the reviewed charged total remains the source of that line's prefill.
    """
    prefix = f"{analysis.currency} " if _foreign_receipt(analysis) else "$"
    notes: list[str] = []
    items_total = sum(
        (parse_expense_amount(item.amount) or Decimal("0") for item in analysis.line_items),
        Decimal("0"),
    )
    if analysis.line_items:
        notes.append(f"Detected items: {prefix}{items_total:,.2f}")
    tax = parse_expense_amount(analysis.tax_amount) or Decimal("0")
    tip = parse_expense_amount(analysis.tip_amount) or Decimal("0")
    service = parse_expense_amount(analysis.service_charge) or Decimal("0")
    if tax:
        notes.append(f"Tax printed on receipt: {prefix}{tax:,.2f}")
    if tip:
        notes.append(f"Includes a {prefix}{tip:,.2f} tip")
    if service:
        notes.append(f"Includes a {prefix}{service:,.2f} service charge")
    total = parse_expense_amount(analysis.total_amount)
    if total is not None:
        difference = total - items_total - tax - tip - service
        if difference > 0:
            notes.append(f"Not itemised: {prefix}{difference:,.2f}")
        elif difference < 0:
            notes.append(
                f"Check receipt amounts: listed charges exceed the final total "
                f"by {prefix}{-difference:,.2f}"
            )
        notes.append(f"Final charged total: {prefix}{total:,.2f}")
    return tuple(notes)


def _receipt_section_suggestion(analysis: ReceiptAnalysis) -> str:
    """Keep recognised purchase types separate from the two official sections."""
    if not analysis.receipt_type and analysis.expense_section_guess != EXPENSE_SECTION_ENTERTAINMENT:
        return ""
    section = _SECTION_LABELS.get(analysis.expense_section_guess, "Miscellaneous")
    suggestion = f"Suggested: {analysis.receipt_type or 'Receipt'} · {section}"
    if analysis.expense_section_guess == EXPENSE_SECTION_ENTERTAINMENT:
        if analysis.expense_section_reason:
            suggestion += f" — {analysis.expense_section_reason}"
        else:
            suggestion += " — verify the entertainment purpose and contact"
    return suggestion


def _tax_split_amounts(analysis: ReceiptAnalysis) -> tuple[Decimal, Decimal] | None:
    """Return exact before-tax and tax amounts, never an invented conversion."""
    if _foreign_receipt(analysis):
        return None
    total = parse_expense_amount(analysis.total_amount)
    tax = parse_expense_amount(analysis.tax_amount)
    if total is None or tax is None or tax >= total:
        return None
    return total - tax, tax


def _apply_receipt_tax_split(token: str, analysis: ReceiptAnalysis, account: str = "", division: str = "") -> bool:
    """One click fills the existing two-line split with exact, editable amounts.

    Reuses the first line's reviewed section and JDE coding on the new tax line;
    the standard model, validation and over-allocation check remain unchanged.
    """
    amounts = _tax_split_amounts(analysis)
    if amounts is None:
        return False
    before_tax, tax = amounts
    first_description = str(
        st.session_state.get(f"expense_description_{token}", "") or ""
    ).strip()
    st.session_state[f"expense_split_{token}"] = True
    st.session_state[f"expense_split_count_{token}"] = 2
    st.session_state[f"expense_amount_{token}"] = f"{before_tax:.2f}"
    st.session_state[f"expense_description_{token}"] = (
        f"{first_description} (before tax)" if first_description
        else "Purchases before tax"
    )[:240]
    second = f"{token}_line_2"
    st.session_state[f"expense_amount_{second}"] = f"{tax:.2f}"
    st.session_state[f"expense_description_{second}"] = (
        f"Sales tax on {first_description}" if first_description else "Sales tax"
    )[:240]
    st.session_state[f"expense_section_{second}"] = st.session_state.get(
        f"expense_section_{token}", EXPENSE_SECTION_MISC
    )
    st.session_state[f"expense_contact_{second}"] = st.session_state.get(
        f"expense_contact_{token}", ""
    )
    st.session_state[f"expense_section_edited_{second}"] = True
    first_prefix = _receipt_coding_prefix(token, account, division)
    second_prefix = _receipt_coding_prefix(second, account, division)
    for suffix in (
        "job_number", "account_cost_type", "cost_code",
        "prior_default_job_number", "prior_default_account_cost_type",
        "prior_default_cost_code",
    ):
        source = f"{first_prefix}_{suffix}"
        if source in st.session_state:
            st.session_state[f"{second_prefix}_{suffix}"] = st.session_state[source]
    return True


def _sync_detected_item_amount(
    token: str,
    analysis: ReceiptAnalysis,
    amount_key: str,
) -> tuple[set[int], str]:
    """Update the editable amount only when detected-item selection changes.

    Returns the selected indices and the calculated amount so the renderer can
    describe the state without recomputing it. Writes ``amount_key`` at most
    once per rerun and MUST be called before that widget is instantiated.

    A single-item (or unitemized) receipt returns immediately with an empty
    selection: the item checkboxes are not rendered in that case, so treating
    the sole item as "selected" would let this overwrite an amount the operator
    typed with the model's total on every rerun.
    """
    if len(analysis.line_items) < 2 or _foreign_receipt(analysis):
        return set(), ""
    entries = _detected_item_entries(token, analysis)
    selected = {
        index
        for index, checkbox_key in entries
        if bool(st.session_state.get(checkbox_key, True))
    }
    calculated = _selected_receipt_item_amount(analysis, selected)
    fingerprint = hashlib.sha256(
        repr(
            (
                analysis.total_amount,
                tuple(
                    (item.description, item.amount)
                    for item in analysis.line_items
                ),
                tuple(sorted(selected)),
            )
        ).encode("utf-8")
    ).hexdigest()
    # The fingerprint is what separates "the operator changed the selection"
    # from "this is just another rerun". Without it the calculated value would
    # be written back on every rerun and a hand-typed correction -- for tax,
    # tip, a currency conversion, or a misread line -- could never survive a
    # keystroke anywhere else on the page. The fingerprint covers the analysis
    # as well as the selection so a re-read receipt also counts as a change.
    fingerprint_key = f"expense_item_selection_fingerprint_{token}"
    prior_fingerprint = st.session_state.get(fingerprint_key)
    current_amount = str(st.session_state.get(amount_key, "") or "").strip()
    if prior_fingerprint is None:
        # First sight of this receipt. _seed_receipt_fields has already put the
        # model's whole-receipt total in the field; replacing it with the
        # all-items-selected figure is the same number for a clean receipt and
        # the corrected one when the reader also found non-item charges. Any
        # OTHER pre-existing value is the operator's (restored from the draft
        # mirror after a workflow switch) and is left alone.
        if not current_amount or current_amount == analysis.total_amount:
            st.session_state[amount_key] = calculated
    elif prior_fingerprint != fingerprint:
        # A deliberate item-selection change supersedes the prior automatic or
        # manual amount; the resulting field remains editable afterward.
        st.session_state[amount_key] = calculated
    st.session_state[fingerprint_key] = fingerprint
    return selected, calculated


def _render_detected_receipt_items(
    *,
    token: str,
    analysis: ReceiptAnalysis,
    selected_indices: set[int],
    calculated_amount: str,
    amount_key: str,
) -> None:
    """Render item-level reimbursement choices for an itemized receipt.

    Renders nothing for a receipt with fewer than two detected items. The
    threshold must match ``_sync_detected_item_amount``'s exactly: rendering
    checkboxes the sync function ignores would give the operator a control that
    silently does nothing, and syncing without rendering would move the amount
    with no visible cause.
    """
    if len(analysis.line_items) < 2 or _foreign_receipt(analysis):
        return
    st.markdown("**Select the reimbursable receipt items**")
    st.caption(
        "Uncheck personal or ineligible items. The amount updates automatically."
    )
    for index, checkbox_key in _detected_item_entries(token, analysis):
        item = analysis.line_items[index]
        st.checkbox(
            f"{index + 1}. {item.description} — ${item.amount}",
            value=True,
            key=checkbox_key,
        )

    if not selected_indices:
        st.warning(
            "No items selected. Select an eligible item, add a missed purchase manually, "
            "or remove this receipt."
        )
        return
    selected_count = len(selected_indices)
    current_amount = str(st.session_state.get(amount_key, "") or "").strip()
    allocation_note = (
        " Tax, tip, discounts, and fees are prorated."
        if parse_expense_amount(analysis.total_amount) is not None
        else ""
    )
    if current_amount and current_amount != calculated_amount:
        st.caption(
            f"Review the selection: Selected {selected_count} of {len(analysis.line_items)} items; "
            f"calculated amount ${calculated_amount}. Your edited amount is "
            f"preserved until the selection changes.{allocation_note}"
        )
    else:
        st.caption(
            f"Review the selection: Selected {selected_count} of {len(analysis.line_items)} items; "
            f"reimbursable amount ${calculated_amount}.{allocation_note}"
        )


def _coding_scope(account, division):
    return hashlib.sha256(repr((account, division)).encode()).hexdigest()[:12]


def _receipt_coding_prefix(token, account, division):
    base = f"expense_receipt_allocation_{token}"
    if not account or (contracts.is_rrh(account) and not division):
        return base
    return base + "_scope_" + _coding_scope(account, division)


def _set_travel_coding(prefix, kind, code):
    st.session_state[prefix + "_account_cost_type"] = kind
    st.session_state[prefix + "_cost_code"] = code


def _clear_job_specific_codes(prefix):
    _set_travel_coding(prefix, "", "")


def _render_job_allocation_fields(
    *,
    prefix: str,
    account: str,
    seed: ExpenseAllocation,
    division: str = "",
) -> ExpenseAllocation:
    """Render the three JDE coding fields for one line and return them.

    ``prefix`` namespaces the widget keys and must be unique per reimbursement
    line and per mileage row -- two lines sharing a prefix share one set of
    controls and silently receive identical coding.

    Returns an ``ExpenseAllocation`` with ``job_number=""`` while the sentinel
    option is showing, which ``allocation_problems`` rejects. It never returns a
    guessed job number.
    """
    _seed_job_allocation(prefix, seed)
    options = expense_jobs(account, division)
    scope = scope_for(account, division)
    labels = {job.identifier: job for job in scope.jobs} if scope else {}
    selectable = (_JOB_PLACEHOLDER, *options)
    # Membership guard, not defensive noise. The job catalog is filtered by
    # ACCOUNT while these keys are namespaced by receipt, so switching the
    # account leaves a stored job number that no longer appears in the options
    # tuple -- and st.selectbox with a session value outside its options is an
    # error, taking the whole page down mid-report. Falling back to the sentinel
    # forces a re-pick, which is the correct outcome: a job number from the
    # previous facility must not silently ride along on the new account.
    if st.session_state.get(f"{prefix}_job_number") not in selectable:
        st.session_state[f"{prefix}_job_number"] = _JOB_PLACEHOLDER
        _clear_job_specific_codes(prefix)

    coding_columns = st.columns(3)
    with coding_columns[0]:
        selected = field_with_help(st.selectbox, 
            "Job number *",
            selectable,
            key=f"{prefix}_job_number",
            format_func=lambda option: f"{option} · {labels[option].label}" if option in labels else option,
            on_change=_clear_job_specific_codes if scope else None,
            args=(prefix,) if scope else None,
            help="Choose the job number to charge for this expense. The exact identifier goes on the reimbursement form.",
        )
    approved_job = labels.get(selected)
    if approved_job and approved_job.travel_code:
        st.caption("Use this only if the line is eligible for this job’s travel coding.")
        st.button("Use approved travel coding",
                  key=prefix + "_use_travel",
                  on_click=_set_travel_coding,
                  args=(prefix, approved_job.travel_type, approved_job.travel_code))
    with coding_columns[1]:
        account_cost_type = st.text_input(
            "Account / cost type *",
            key=f"{prefix}_account_cost_type",
        ).strip()
    with coding_columns[2]:
        cost_code = st.text_input(
            "Cost code *",
            key=f"{prefix}_cost_code",
        ).strip()
    return ExpenseAllocation(
        kind=ALLOCATION_JOB,
        job_number="" if selected == _JOB_PLACEHOLDER else selected,
        account_cost_type=account_cost_type,
        cost_code_or_wo_type=cost_code,
    )


def _render_mileage_entries(
    *,
    account: str,
    account_token: str,
    report_date: date,
    allocation_seed: ExpenseAllocation,
    division: str = "",
) -> list[MileageItem]:
    """Render the optional mileage block and return its rows.

    Returns ``[]`` when the toggle is off -- mileage is genuinely optional and a
    receipts-only report is the common case. Rows are returned even when
    incomplete; the caller validates. Keys are namespaced by ``account_token``
    and row index, so changing the account starts a clean mileage block rather
    than re-coding the previous facility's trips.
    """
    st.markdown("#### Mileage")
    include_mileage = st.toggle(
        "Include reimbursable business mileage",
        key=f"expense_include_mileage_{account_token}",
    )
    if not include_mileage:
        return []
    entry_count = int(
        st.number_input(
            "Number of mileage entries",
            min_value=1,
            max_value=MAX_MILEAGE_ITEMS,
            value=1,
            step=1,
            key=f"expense_mileage_count_{account_token}",
        )
    )
    entries: list[MileageItem] = []
    for index in range(1, entry_count + 1):
        prefix = f"expense_mileage_{account_token}_{index}"
        # Track-the-default protocol. The travel date follows the report date
        # while the operator has not touched it, and stops following the instant
        # they set it to anything else. The shadow key records what was last
        # offered as a default, which is the only way to distinguish "still the
        # default" from "the operator deliberately typed today's date". Without
        # it, either the row freezes on the first report date (wrong for a
        # corrected report date) or it overwrites a real travel date on every
        # rerun -- and the second failure is invisible until the form is read.
        prior_default = st.session_state.get(f"{prefix}_default_date")
        if (
            f"{prefix}_date" not in st.session_state
            or st.session_state.get(f"{prefix}_date") == prior_default
        ):
            st.session_state[f"{prefix}_date"] = report_date
        st.session_state[f"{prefix}_default_date"] = report_date

        st.markdown(
            f'<div class="request-summary"><strong>Mileage {index}</strong></div>',
            unsafe_allow_html=True,
        )
        date_column, miles_column = st.columns(2)
        with date_column:
            travel_date = st.date_input(
                "Travel date *",
                key=f"{prefix}_date",
                format="MM/DD/YYYY",
            )
        with miles_column:
            miles = st.number_input(
                "Business miles *",
                min_value=0.0,
                max_value=100000.0,
                step=0.1,
                format="%.2f",
                key=f"{prefix}_miles",
            )
        purpose_column, destination_column = st.columns(2)
        with purpose_column:
            purpose = st.text_input(
                "Mileage business purpose *",
                key=f"{prefix}_purpose",
            ).strip()
        with destination_column:
            destination = st.text_input(
                "Destination *",
                key=f"{prefix}_destination",
            ).strip()

        # Rates are selected by TRAVEL date, not report date -- the IRS changed
        # the business rate mid-year in 2026, so a June trip claimed in August
        # must still pay the June rate. A date outside every configured band
        # (including one past the last configured year end) yields None, and
        # this refuses rather than guessing: an invented rate on a reimbursement
        # form is a payroll error nobody would catch downstream.
        rate = irs_business_mileage_rate(travel_date)
        if travel_date is None:
            st.error("Enter the travel date to calculate mileage reimbursement.")
        elif rate is None:
            # Keep the real travel date: it sets both the rate and the date on
            # the report, so the only correct action is adding the published rate.
            st.error(
                "Keep the actual travel date and ask the app administrator to add "
                f"the published IRS business-mileage rate for {travel_date:%Y-%m-%d}; "
                "no rate is configured for that date yet."
            )
        else:
            reimbursement = (parse_mileage(miles) or 0) * rate
            st.caption(
                f"Review the IRS business rate: ${rate} per mile · "
                f"Calculated reimbursement: ${reimbursement:,.2f}"
            )
        allocation = _render_job_allocation_fields(
            prefix=f"{prefix}_allocation" + ("_" + _coding_scope(account, division) if division else ""),
            account=account,
            seed=allocation_seed,
            division=division,
        )
        entry = MileageItem(
            entry_id=f"{account_token}-{index}",
            transaction_date=travel_date,
            purpose=purpose,
            destination=destination,
            miles=miles,
            allocation=allocation,
        )
        visible = _mileage_visible_problems(index, entry, expense_jobs(account, division))
        if visible:
            st.warning("Complete this mileage entry: " + "; ".join(visible) + ".")
        entries.append(entry)
    return entries


def _default_job_allocation(account: str, service_year: int, *, division: str = "") -> ExpenseAllocation:
    """Return the starting JDE coding for one account, never a guess.

    RRH gets the full verified triple. Every other account gets a job number
    only when the catalog leaves exactly ONE possibility -- with two or more,
    picking the first would be a coin flip that renders as a confidently
    pre-filled field, and the operator has no cue that it was invented. Blank
    means blank on purpose: allocation_problems blocks generation until it is
    answered.
    """
    if contracts.is_rrh(account) and not divisions_for(account):
        return ExpenseAllocation(
            kind=ALLOCATION_JOB,
            job_number=_RRH_DEFAULT_JOB,
            account_cost_type=(
                f"{service_year:02d}{_RRH_ACCOUNT_COST_TYPE_SUFFIX}"
            ),
            cost_code_or_wo_type=_RRH_DEFAULT_COST_CODE,
        )
    options = expense_jobs(account, division)
    return ExpenseAllocation(
        kind=ALLOCATION_JOB,
        job_number=options[0] if len(options) == 1 else "",
    )


def _employee_home_business_unit(account: str) -> str:
    # The approved Dane RRH report is authoritative: RRH employees use home
    # business unit 695 even though the user-facing account name is RRH.
    return "695" if contracts.is_rrh(account) else ""


def _employee_name_key(name: object) -> str:
    """Normalize a person's name for equality only -- never for display.

    Collapses runs of whitespace and casefolds, so "  dane  EXAMPLE " and "Dane
    Example" are the same person. Used to pair a remembered employee number or
    approver email with the name currently in the field; comparing raw strings
    there means a stray trailing space silently loses the recall.
    """
    # Delegates to memory's key so the two can never drift apart: a remembered
    # employee number or approver email pairs with the field only when both
    # sides normalize identically (Unicode form, invisible characters, spacing).
    return _memory_requester_key(str(name or ""))


def _employee_detail_defaults(profile):
    home_bu = profile.get("employee_home_bu", "").strip()
    destination = profile.get("mail_destination")
    return {
        "employee_home_bu_code": home_bu if HOME_BU.fullmatch(home_bu) else "",
        "manager_name": profile.get("manager_name", ""),
        "manager_email": profile.get("manager_email", ""),
        "mail_destination": destination if destination in _MAIL_LABELS else "home",
        "satellite_office": profile.get("satellite_office", ""),
    }


def _reset_employee_coding(account_token, identity=""):
    """Discard the old filer's coding from live widgets and the draft mirror.

    A signature confirmation for the incoming identity survives: the filer
    attested to their own signature, and the render's name comparison
    already revokes a confirmation made for anyone else. Revoking it here
    too would silently unconfirm a filer whose name merely settled after
    they ticked the box (the keyboard journey's Generate stayed disabled).
    """
    snapshot = dict(st.session_state.get("expense_draft_snapshot", {}) or {})
    mileage = f"expense_mileage_{account_token}_"
    confirmed_name = st.session_state.get(
        f"expense_signature_confirmed_name_{account_token}", "")
    signature = set() if identity and _employee_name_key(confirmed_name) == identity else {
        f"expense_signature_confirmed_{account_token}",
        f"expense_signature_confirmed_name_{account_token}"}
    for key in set(st.session_state.keys()) | set(snapshot):
        if (key.startswith(("expense_receipt_allocation_", "expense_remember_job_coding_"))
                or (key.startswith(mileage) and "_allocation" in key)
                or key in signature):
            st.session_state.pop(key, None)
            snapshot.pop(key, None)
    st.session_state["expense_draft_snapshot"] = snapshot


def _recall_employee_number_for_name(
    browser_token: str,
    account: str,
    employee_name_key: str,
    employee_number_key: str,
    recall_marker_key: str,
) -> None:
    """Replace a stale number when the employee identity changes.

    Runs as the employee-name widget's ``on_change``, i.e. BEFORE the next
    render, which is the only point where writing the employee-number widget
    key is legal. Moving this logic inline into the render pass would be a
    post-render write and would be discarded.
    """
    employee_name = str(st.session_state.get(employee_name_key, "") or "")
    account_token = hashlib.sha256(account.encode("utf-8")).hexdigest()[:10]
    identity = _employee_name_key(employee_name)
    previous = st.session_state.get(f"expense_employee_scope_name_{account_token}", "")
    if previous == identity:
        return
    remembered = remembered_expense_employee_number(browser_token, account, employee_name)
    profile = remembered_expense_profile(browser_token, account)
    if (not identity or _employee_name_key(profile.get("employee_name")) != identity
            or not remembered or profile.get("employee_number") != remembered):
        profile = {}
    if previous:
        _reset_employee_coding(account_token, identity)
    for field, value in _employee_detail_defaults(profile).items():
        st.session_state[f"expense_{field}_{account_token}"] = value
    # A number belongs to one employee. Leaving the prior employee's value in
    # place when the name changes is a more dangerous default than a blank.
    st.session_state[employee_number_key] = remembered
    if remembered:
        st.session_state[recall_marker_key] = _employee_name_key(employee_name)
    else:
        st.session_state.pop(recall_marker_key, None)


def _clear_employee_number_recall(recall_marker_key: str) -> None:
    """Stop labeling a number as recalled after the operator edits it."""
    st.session_state.pop(recall_marker_key, None)


def _approver_identity_key(name: str, email: str) -> str:
    return f"{_employee_name_key(name)}\0{_memory_norm_email(str(email or ''))}"


def _approver_options(
    current_value: str,
    current_email: str,
    remembered: tuple[tuple[str, str], ...],
    fallback: tuple[str, str] | None,
) -> tuple[tuple[str, ...], dict[str, tuple[str, str]], str]:
    """Build unambiguous options while retaining typed and seeded identities."""
    identities: list[tuple[str, str]] = []
    seen_identities: set[str] = set()
    for raw_name, raw_email in (*remembered, *((fallback,) if fallback else ())):
        name = " ".join(str(raw_name or "").split())
        email = str(raw_email or "").strip().lower()
        identity_key = _approver_identity_key(name, email)
        if name and email and identity_key not in seen_identities:
            seen_identities.add(identity_key)
            identities.append((name, email))

    name_counts: dict[str, int] = {}
    for name, _email in identities:
        key = _employee_name_key(name)
        name_counts[key] = name_counts.get(key, 0) + 1

    by_option: dict[str, tuple[str, str]] = {}
    option_for_identity: dict[str, str] = {}
    for name, email in identities:
        option = (
            f"{name} — {email}"
            if name_counts[_employee_name_key(name)] > 1
            else name
        )
        by_option[option] = (name, email)
        option_for_identity[_approver_identity_key(name, email)] = option

    cleaned_current = " ".join(str(current_value or "").split())
    if cleaned_current in by_option:
        current_option = cleaned_current
    else:
        current_option = option_for_identity.get(
            _approver_identity_key(cleaned_current, current_email),
            cleaned_current,
        )
        if cleaned_current and current_option == cleaned_current:
            by_option[current_option] = (
                cleaned_current,
                str(current_email or "").strip().lower(),
            )

    options: list[str] = []
    for option in (current_option, *by_option):
        if option and option not in options:
            options.append(option)
    return tuple(options), by_option, current_option


def _recall_approver_email(
    approver_name_key: str,
    approver_email_key: str,
    recall_marker_key: str,
    identities: dict[str, tuple[str, str]],
) -> None:
    """Fill the paired email or clear a stale one when the name changes.

    Name and email are ONE identity. Sending a report to the previous
    approver's address under a newly chosen name is the failure this prevents,
    so an unrecognised name blanks the email rather than leaving it.

    Seeded identities are included alongside confirmed history, so re-selecting
    the configured RRH approver restores its paired email as well.
    """
    selected = str(st.session_state.get(approver_name_key, "") or "")
    identity = identities.get(selected)
    if identity is not None:
        name, email = identity
        st.session_state[approver_email_key] = email
        st.session_state[recall_marker_key] = _approver_identity_key(name, email)
        return
    st.session_state[approver_email_key] = ""
    st.session_state.pop(recall_marker_key, None)


def _clear_approver_recall(recall_marker_key: str) -> None:
    """Stop labeling an approver email as recalled after a manual edit."""
    st.session_state.pop(recall_marker_key, None)


def _apply_receipt_name_guess(account_token: str, analyses) -> None:
    """Pre-fill an EMPTY employee name from the receipts, at most once.

    For first-time filers only in effect: anyone who has filed before gets their
    remembered name from _seed_profile, so the field is not empty. The receipt
    name is low confidence (a colleague may have paid; a card slip abbreviates),
    so the caller shows a check-this warning while the guess stands unchanged.

    The marker key records the decision: the guess itself once applied, or ""
    when a guess arrived but the filer already had a name. Either way it is
    never re-applied, so a name the filer clears or corrects stays theirs.
    """
    name_key = f"expense_employee_name_{account_token}"
    guess_key = f"expense_employee_name_guess_{account_token}"
    if guess_key in st.session_state:
        return
    guess = guess_employee_name(analyses)
    if not guess:
        return
    if str(st.session_state.get(name_key, "") or "").strip():
        st.session_state[guess_key] = ""
        return
    st.session_state[name_key] = guess
    st.session_state[guess_key] = guess


def _seed_profile(
    browser_token: str, account: str, browser_timezone: str = ""
) -> dict[str, str]:
    """Seed this account's step-2 fields from device memory, once per account.

    Assumes it is called before any of those widgets renders. ``browser_timezone``
    controls only the editable date default for a newly seeded account. Returns
    the raw remembered profile; the return value is currently unused by the
    caller and is kept because it is the only accessor that already holds it.

    Every write goes through ``setdefault``, so a value the operator has already
    typed -- or one restored from the draft mirror after a workflow switch -- is
    never overwritten. Memory is a convenience: an unavailable store yields an
    empty profile and the fields simply render blank.
    """
    profile = remembered_expense_profile(browser_token, account)
    # Must match the derivation in render_expense_workflow exactly; see the
    # comment there. Duplicated rather than passed in so this function can be
    # called with an account alone.
    account_token = hashlib.sha256(account.encode("utf-8")).hexdigest()[:10]
    # Guarded by a marker, not by "are the fields empty". Re-seeding whenever a
    # field looks empty would make a field the operator deliberately CLEARED
    # refill itself on the next rerun -- unclearable, with no error.
    seed_key = f"expense_profile_seeded_{account_token}"
    if not st.session_state.get(seed_key):
        employee_name = profile.get("employee_name") or remembered_device_account_manager(
            browser_token, account
        )
        # The account's configured ENFRA director is ACCOUNT POLICY and
        # outranks the director this device remembers. Remembered-first would
        # mean a change to the configured director only ever reached devices
        # that had never filed: everyone else would keep defaulting to whoever
        # approved last time.
        #
        # A remembered approver is used only when it was confirmed under
        # director routing (approver_role == "director"). Rows from before
        # 2026-09-28 hold the contract ADMINISTRATOR, who is no longer the
        # recipient; seeding one would quietly keep sending to the wrong
        # person. Taken as a PAIR either way -- a name from one source beside
        # an email from another would address one person's report to another.
        director = account_director(account)
        if director is not None:
            seeded_approver = director
        elif profile.get("approver_role") == "director":
            seeded_approver = (
                profile.get("approver_name", ""),
                profile.get("approver_email", ""),
            )
        else:
            # No configured director and none on this device: fall back to
            # what this ACCOUNT has learned from filed reports, but only when
            # exactly one director has ever been confirmed for it. With two or
            # more the right one is a choice, so the list offers them instead.
            learned = expense_approvers(account)
            seeded_approver = learned[0] if len(learned) == 1 else ("", "")
        actual_name = st.session_state.get(f"expense_employee_name_{account_token}", employee_name)
        matches_name = bool(_employee_name_key(actual_name)) and (
            _employee_name_key(actual_name) == _employee_name_key(profile.get("employee_name"))
        )
        profile_number = profile.get("employee_number", "") if matches_name else ""
        actual_number = st.session_state.get(f"expense_employee_number_{account_token}", profile_number)
        employee_profile = profile if profile_number and actual_number == profile_number else {}
        defaults = {
            f"expense_employee_name_{account_token}": employee_name,
            f"expense_employee_number_{account_token}": profile_number,
            f"expense_report_date_{account_token}": operator_today(browser_timezone),
            f"expense_approver_name_{account_token}": seeded_approver[0],
            f"expense_approver_email_{account_token}": seeded_approver[1],
            **{f"expense_{field}_{account_token}": value
               for field, value in _employee_detail_defaults(employee_profile).items()},
        }
        for key, value in defaults.items():
            st.session_state.setdefault(key, value)
        if employee_profile:
            st.session_state.setdefault(
                f"expense_employee_number_recalled_for_{account_token}",
                _employee_name_key(actual_name),
            )
        st.session_state[seed_key] = True
    return profile


def _mark_receipt_section_edited(token: str) -> None:
    # An explicit selection, including a return to Miscellaneous, takes priority
    # over a delayed model suggestion. The scalar draft mirror preserves this
    # flag when workflow switching removes the corresponding widget.
    key = f"expense_section_{token}"
    remembered = f"expense_section_last_valid_{token}"
    selected = st.session_state.get(key)
    if selected is None:
        # A required segmented control cannot be intentionally cleared. If an
        # earlier edit reaches the server before this control hydrates, its
        # initial browser state can later arrive as None. Restore only the
        # exact valid value already held for this receipt line; never guess.
        prior = st.session_state.get(remembered)
        if not isinstance(prior, str) or prior not in _SECTION_LABELS:
            # A browser that spans an upgrade may have the established draft
            # mirror but not yet have rendered the new per-line memory key.
            snapshot = st.session_state.get("expense_draft_snapshot", {})
            prior = snapshot.get(key) if isinstance(snapshot, dict) else None
        if isinstance(prior, str) and prior in _SECTION_LABELS:
            st.session_state[key] = prior
            st.session_state[remembered] = prior
        return
    if isinstance(selected, str) and selected in _SECTION_LABELS:
        st.session_state[remembered] = selected
        st.session_state[f"expense_section_edited_{token}"] = True


def _remember_receipt_section(token: str) -> None:
    key = f"expense_section_{token}"
    selected = st.session_state.get(key)
    if isinstance(selected, str) and selected in _SECTION_LABELS:
        st.session_state[f"expense_section_last_valid_{token}"] = selected
        # Reassert the exact delivered value before mounting this required
        # widget. A partially rendered browser must receive its current value,
        # not an empty initial selection from an interrupted earlier render.
        st.session_state[key] = selected


def _seed_receipt_fields(token: str, analysis: ReceiptAnalysis) -> None:
    """Seed one receipt's fields: blanks first, then the model's reading.

    Two passes on purpose. The blank pass gives every widget a defined starting
    value so the fields render even for a receipt that could not be read. The
    AI pass then fills only keys that are still empty and only from non-empty
    values, and marks itself done, so a re-read (or an ordinary rerun) can never
    overwrite something the operator typed. The section starts at Miscellaneous;
    a delayed suggestion may replace that default only before an explicit choice.

    Note the transaction date is seeded ONLY in the AI pass -- there is no blank
    default for it, because a date widget with no session value is what lets the
    caller pass ``value=None`` and leave the field visibly unanswered.
    """
    defaults = {
        f"expense_merchant_{token}": "",
        f"expense_description_{token}": "",
        f"expense_amount_{token}": "",
        f"expense_section_{token}": EXPENSE_SECTION_MISC,
        f"expense_contact_{token}": "",
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value
    seeded_key = f"expense_ai_seeded_{token}"
    if not st.session_state.get(seeded_key) and any(
        (
            analysis.merchant_name,
            analysis.transaction_date,
            analysis.total_amount,
            analysis.suggested_description,
            analysis.expense_section_guess == EXPENSE_SECTION_ENTERTAINMENT,
        )
    ):
        ai_values = {
            f"expense_merchant_{token}": analysis.merchant_name,
            f"expense_date_{token}": analysis.transaction_date,
            f"expense_description_{token}": analysis.suggested_description,
            # The printed foreign total is not an approved USD amount. Leave
            # this blank for manual entry, including when analysis arrives
            # after the widgets render; never replace a manually entered USD
            # amount with an unconverted total or selected-item calculation.
            f"expense_amount_{token}": "" if _foreign_receipt(analysis) else analysis.total_amount,
        }
        for key, value in ai_values.items():
            if value not in {None, ""} and st.session_state.get(key) in {None, ""}:
                st.session_state[key] = value
        section_key = f"expense_section_{token}"
        if (
            not st.session_state.get(f"expense_section_edited_{token}")
            and st.session_state.get(section_key) == EXPENSE_SECTION_MISC
            and analysis.expense_section_guess in _SECTION_LABELS
        ):
            st.session_state[section_key] = analysis.expense_section_guess
        st.session_state[seeded_key] = True
    _remember_receipt_section(token)


def _seed_additional_receipt_line_fields(line_token: str) -> None:
    """Seed a split line without copying the receipt-wide AI total.

    Lines 2..n start EMPTY. Copying the receipt total onto each line would give
    a plausible-looking prefill that double-claims the receipt if the operator
    accepts it -- the reason line 1 carries the prefill and the caption tells
    the operator to replace it.
    """
    defaults = {
        f"expense_description_{line_token}": "",
        f"expense_amount_{line_token}": "",
        f"expense_section_{line_token}": EXPENSE_SECTION_MISC,
        f"expense_contact_{line_token}": "",
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)
    _remember_receipt_section(line_token)


def _seed_job_allocation(prefix: str, seed: ExpenseAllocation) -> None:
    """Refresh changing defaults without overwriting a manual receipt edit.

    Same track-the-default protocol as the mileage travel date: a shadow
    ``_prior_default_*`` key records what was last offered, so a field still
    holding the previous default follows a new one (switching RRH service year
    from 1 to 2 moves every untouched Account / Cost Type to 02AMA) while a
    field the operator typed over stays put.

    Plain ``setdefault`` is the tempting simplification and is WRONG here: the
    service year and the account can both change after these keys exist, and
    setdefault would freeze every receipt on the first account's coding with no
    indication that the displayed value no longer matches the selected year.
    """
    defaults = {
        "job_number": seed.job_number or _JOB_PLACEHOLDER,
        "account_cost_type": seed.account_cost_type,
        "cost_code": seed.cost_code_or_wo_type,
    }
    previous_job = st.session_state.get(f"{prefix}_job_number")
    if (previous_job not in (None, "", _JOB_PLACEHOLDER)
            and previous_job == st.session_state.get(f"{prefix}_prior_default_job_number")
            and previous_job != defaults["job_number"]):
        # A replacement default job is not approval to retain the old job's
        # manually entered cost components.
        _clear_job_specific_codes(prefix)
    for suffix, value in defaults.items():
        key = f"{prefix}_{suffix}"
        prior_key = f"{prefix}_prior_default_{suffix}"
        prior_default = st.session_state.get(prior_key)
        if key not in st.session_state or st.session_state.get(key) == prior_default:
            st.session_state[key] = value
        st.session_state[prior_key] = value


def _remember_profile(
    *,
    browser_token: str,
    details: ExpenseReportDetails,
    approver_context_id: str,
    allocation: ExpenseAllocation,
) -> None:
    """Record the confirmed profile and approver after a successful generation.

    The profile is scoped to (device, account) and the director to the account,
    so one contract's director can never be offered on another's report.
    Both stores swallow their own failures -- memory is a convenience and must
    never take down a report the operator has already generated.
    """
    record_expense_profile(
        device_token=browser_token,
        account=details.account,
        values={
            "employee_name": details.employee_name,
            "employee_number": details.employee_number,
            "employee_home_bu": details.employee_home_bu,
            "approver_name": details.approver_name,
            "approver_email": details.approver_email,
            # Marks this row's approver as a DIRECTOR; _seed_profile ignores
            # remembered approvers without it (pre-2026-09-28 administrators).
            "approver_role": "director",
            "manager_name": details.manager_name,
            "manager_email": details.manager_email,
            "mail_destination": details.mail_destination,
            "satellite_office": details.satellite_office,
            "allocation_kind": allocation.kind,
            "job_number": allocation.job_number,
            "service_center": allocation.service_center,
            "account_cost_type": allocation.account_cost_type,
            "cost_code_or_wo_type": allocation.cost_code_or_wo_type,
            "work_order_number": allocation.work_order_number,
            "company_number": allocation.company_number,
            "department_number": allocation.department_number,
            "ou_number": allocation.ou_number,
            "gl_account_number": allocation.gl_account_number,
        },
    )
    record_expense_approver(
        account=details.account,
        approver_name=details.approver_name,
        approver_email=details.approver_email,
        context_id=approver_context_id,
    )


def _approval_cc(details: ExpenseReportDetails) -> tuple[str, str] | None:
    """The Cc for this report's approval email -- the filer's manager -- or None.

    Derived from the report details at send time rather than stored as its own
    field, so it stays correct when the employee or manager fields change after
    the page first rendered. The policy lives in expense_report.approval_cc.
    """
    return approval_cc(details)


def _approval_routing_note(details: ExpenseReportDetails) -> tuple[str, str]:
    """(caption, warning) describing who the approval email goes to.

    Shown beside the send action so the operator can see To and Cc before
    sending, and -- when the Cc is deliberately left off -- WHY. The warning is
    currently always empty: an unusable manager address is a validation error,
    so no package exists to send in that case. The pair is kept so the send step
    has one place to surface a routing problem.
    """
    director = details.approver_name or details.approver_email
    cc = _approval_cc(details)
    if cc is not None:
        return (
            f"Approval email goes to {director} (account director), with "
            f"{cc[0] or cc[1]} (your manager) on Cc.",
            "",
        )
    if is_same_person(details.employee_name, details.manager_name, details.manager_email):
        return (
            f"Approval email goes to {director} (account director). No Cc: the "
            "manager entered is you.",
            "",
        )
    manager_email = str(details.manager_email or "").strip().casefold()
    if manager_email and manager_email == str(
        details.approver_email or ""
    ).strip().casefold():
        return (
            f"Approval email goes to {director} (account director), who is also "
            "your manager.",
            "",
        )
    return f"Approval email goes to {director} (account director).", ""


def _build_expense_eml(details: ExpenseReportDetails, package: ExpensePackage) -> bytes:
    """Build the unsent Outlook draft carrying the combined PDF.

    Raises ``ExpenseReportError`` when there is no PDF: an .eml that promises an
    attachment and carries none is worse than no draft at all, and the caller
    turns the exception into a visible message while keeping the package.

    ``email_attachments_for_package`` returns the PDF ONLY. Do not add
    ``workbook_bytes`` -- the editable Excel is deliberately not part of the
    submission (2026-08-11 handoff, invariants 1 and 2).

    The subject and greeting here are duplicated in
    ``_expense_email_subject_and_body`` for the iOS route. They must stay
    identical: the destination is allowed to change the delivery mechanism, not
    the business content the approver reads.
    """
    if not package.pdf_bytes:
        raise ExpenseReportError(
            "The PDF is unavailable, so an approval email draft was not created."
        )
    subject = f"{details.employee_name} expense report - {details.report_date:%Y-%m-%d}"
    bullets = [
        ("Employee", details.employee_name),
        ("Account", details.account),
        (
            "Report date",
            f"{details.report_date:%B} {details.report_date.day}, {details.report_date:%Y}",
        ),
        ("Receipts", str(package.receipt_count)),
        ("Mileage entries", str(package.mileage_count)),
        ("Total reimbursement", f"${package.total:,.2f}"),
    ]
    first_name = details.approver_name.split()[0] if details.approver_name.split() else ""
    greeting = (
        f"Good afternoon, {first_name}. Please review and approve the attached expense report."
        if first_name
        else "Good afternoon. Please review and approve the attached expense report."
    )
    cc = _approval_cc(details)
    return build_eml(
        to=details.approver_email,
        subject=subject,
        bullets=bullets,
        attachments=email_attachments_for_package(package),
        greeting=greeting,
        cc=cc[1] if cc else "",
    )


def _render_trip_date_note(package: ExpensePackage) -> None:
    """The form's formulas follow corrected miles, but not a corrected trip date."""
    if package.mileage_count:
        st.caption(
            "Wrong trip date? Change it on this page and generate the report again. "
            "Excel keeps the mileage rate of the old date."
        )


def _render_generated_package(
    *,
    details: ExpenseReportDetails,
    package: ExpensePackage,
    eml_bytes: bytes,
) -> None:
    """Render the completed package: one primary email action, then extras.

    Exactly ONE primary completion action is on screen at a time -- the Outlook
    draft download or the iOS share component, never both. The Excel workbook,
    the raw PDF and the attachment-free mailto link stay inside the collapsed
    expander so they never compete with it.

    Assumes the caller has already checked that this package matches the current
    content fingerprint. Degrades to Excel-only when the PDF is missing, which
    is why the early-return branch below still renders a download.
    """
    # PDF-less degradation. The renderer is the one dependency that fails for
    # environmental reasons (LibreOffice timeout on a receipt-heavy workbook, an
    # unreachable Gotenberg), and when it does the operator must still leave
    # with the completed workbook rather than re-entering the whole report. No
    # email route is offered here on purpose -- every one of them claims to
    # carry the PDF.
    if not package.pdf_bytes:
        st.warning("PDF unavailable. Download Excel and export it to PDF before sending."
                   + (" " + safe_status_detail(package.pdf_error) if package.pdf_error else ""))
        st.download_button(
            "Download completed Excel report",
            data=package.workbook_bytes,
            file_name=f"{package.basename}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            on_click="ignore",
            width="stretch",
        )
        _render_trip_date_note(package)
        return

    st.success("Report ready. Review the PDF before sending.")
    size_warning = email_attachment_size_warning(package)
    if size_warning:
        st.warning("Check the PDF attachment size before emailing: " + safe_status_detail(size_warning))

    subject, body = _expense_email_subject_and_body(details, package)
    cc = _approval_cc(details)
    cc_email = cc[1] if cc else ""
    routing_caption, routing_warning = _approval_routing_note(details)
    if routing_warning:
        st.warning("Check the approval email recipients: " + safe_status_detail(routing_warning))
    st.caption("Review the approval email recipients: " + safe_status_detail(routing_caption))
    preferred_destination = _preferred_email_destination(
        _request_user_agent(),
        _request_platform_hint(),
    )
    # Detection picks the DEFAULT only; the selector stays visible so a
    # misdetected browser is one click from the right route. The membership test
    # also repairs a session holding a destination label from an older release
    # -- a session value outside the options tuple is a selectbox error, which
    # would take the page down at the last step of a finished report.
    destination_key = "expense_email_destination"
    if st.session_state.get(destination_key) not in _EMAIL_DESTINATIONS:
        st.session_state[destination_key] = preferred_destination
    destination = field_with_help(st.selectbox, 
        "Open approval email in",
        _EMAIL_DESTINATIONS,
        key=destination_key,
        help="Choose the application used to open the prepared approval email. Review and send the draft yourself; nothing is sent automatically.",
    )

    if destination in {_EMAIL_OUTLOOK_APP, _EMAIL_OUTLOOK_WEB}:
        if eml_bytes:
            destination_name = (
                "Outlook on the web"
                if destination == _EMAIL_OUTLOOK_WEB
                else "Outlook"
            )
            st.download_button(
                f"Open approval email in {destination_name}",
                data=eml_bytes,
                file_name=f"{package.basename}_Approval_Email.eml",
                mime="message/rfc822",
                type="primary",
                # on_click="ignore" suppresses the rerun a download button
                # normally triggers. Without it the script re-executes the
                # moment the operator takes the draft, the generated-package
                # block re-renders, and the button they just pressed jumps or
                # disappears under the cursor on slower devices.
                on_click="ignore",
                width="stretch",
            )
            if destination == _EMAIL_OUTLOOK_WEB:
                st.caption(
                    "Review and send the draft; the combined PDF is already attached. If it does "
                    "not open automatically, drag the downloaded email draft file "
                    "onto Outlook on the web's reading pane."
                )
            else:
                st.caption(
                    "Open the saved email draft in Outlook if the browser downloads it; "
                    "the combined PDF is already attached."
                )
        else:
            st.warning(
                "Generate the report again or use the iPhone/iPad share option; "
                "the Outlook draft is unavailable."
            )
    else:
        _render_ios_mail_share(
            to=details.approver_email,
            cc=cc_email,
            subject=subject,
            body=body,
            attachments=email_attachments_for_package(package),
        )

    with st.expander("Other file and email options", expanded=False):
        download_columns = st.columns(2)
        with download_columns[0]:
            st.download_button(
                "Download completed Excel report",
                data=package.workbook_bytes,
                file_name=f"{package.basename}.xlsx",
                mime=(
                    "application/vnd.openxmlformats-officedocument."
                    "spreadsheetml.sheet"
                ),
                width="stretch",
            )
        with download_columns[1]:
            st.download_button(
                "Download combined PDF packet",
                data=package.pdf_bytes,
                file_name=f"{package.basename}.pdf",
                mime="application/pdf",
                width="stretch",
            )
        st.caption(
            "Export the edited Excel workbook to PDF and send that PDF instead if you "
            "make changes. Excel is optional and is not attached to the approval email."
        )
        _render_trip_date_note(package)
        st.link_button(
            "Open a new email without attachments ↗",
            build_mailto_url(
                to=details.approver_email,
                subject=subject,
                body=body,
                cc=cc_email,
            ),
            width="stretch",
        )


def _render_ios_mail_share(
    *,
    to: str,
    subject: str,
    body: str,
    attachments: list[tuple[str, bytes]],
    cc: str = "",
) -> None:
    """Pass the completed PDF to an iOS/iPadOS mail app through Web Share.

    The component owns the whole action, including its own disabled state when
    ``navigator.canShare({files})`` is false. No Streamlit download or link
    button may be rendered beside it -- a second primary control here is the
    "two main buttons" report in the handoff notes, and it is pinned by
    tests/test_web_ui_app.py.

    Web Share cannot populate a recipient, so the frontend copies the approver
    address to the clipboard (or displays it) in the same user gesture. The
    clipboard holds one string, so a Cc cannot travel the same way: it is SHOWN
    in the status line for the employee to add, which is the platform's limit
    rather than a choice. Nothing
    may be awaited before ``navigator.share()``: the transient user activation
    expires and the sheet silently refuses to open.
    """
    _IOS_MAIL_SHARE_COMPONENT(
        **_ios_mail_share_payload(
            to=to, cc=cc, subject=subject, body=body, attachments=attachments
        ),
        # A starting iframe height, refined by the frontend's
        # streamlit:setFrameHeight message. It must stay large enough to show
        # the 48px button plus its status line: a height of 0 renders a
        # perfectly valid but INVISIBLE iframe with no error anywhere -- the
        # same shape of bug that once disabled every device-memory feature in
        # this application for the life of a deployment.
        height=112,
        key="expense_ios_mail_share",
        # Keeps the iframe in the tab order, so the share button is reachable
        # from an external keyboard on an iPad.
        tab_index=0,
    )


def _ios_mail_share_payload(
    *,
    to: str,
    subject: str,
    body: str,
    attachments: list[tuple[str, bytes]],
    cc: str = "",
) -> dict[str, object]:
    """Serialize an attachment-bearing iOS share request for the component.

    Values cross as STRUCTURED component arguments, never as interpolated HTML;
    the frontend rebuilds each file with atob + Blob + File and writes text with
    textContent. That boundary is what keeps a merchant name read off a receipt
    from becoming executable markup.

    Base64 inflates the PDF by about a third in transient browser memory. Do not
    also stash the payload in a DOM attribute, a log line, or another session
    key -- iPadOS is the constrained target here.
    """
    return {
        "to": to,
        "cc": cc,
        "subject": subject,
        "body": body,
        "files": [
            {
                "name": name,
                "mime": (
                    mimetypes.guess_type(name)[0]
                    or "application/octet-stream"
                ),
                "b64": base64.b64encode(data).decode("ascii"),
            }
            for name, data in attachments
        ],
    }


def _expense_email_subject_and_body(
    details: ExpenseReportDetails,
    package: ExpensePackage,
) -> tuple[str, str]:
    """Return the shared subject/body used by web and local compose links.

    Used by the iOS share sheet and by the attachment-free mailto fallback, so
    both non-Outlook routes read identically.

    The subject and greeting are duplicated from ``_build_expense_eml`` and MUST
    match it; the bodies deliberately differ (this one is short because a share
    sheet and a mailto URL both truncate, while the .eml carries the full bullet
    list). Consolidating the two into one helper is the obvious refactor and is
    safe only if it preserves that asymmetry.
    """
    subject = f"{details.employee_name} expense report - {details.report_date:%Y-%m-%d}"
    first_name = details.approver_name.split()[0] if details.approver_name.split() else ""
    greeting = (
        f"Good afternoon, {first_name}. Please review and approve the attached expense report."
        if first_name
        else "Good afternoon. Please review and approve the attached expense report."
    )
    body = build_plain_body(
        [
            ("Employee", details.employee_name),
            ("Account", details.account),
            ("Total reimbursement", f"${package.total:,.2f}"),
        ],
        greeting=greeting,
    )
    return subject, body


def _preferred_email_destination(user_agent: str, platform_hint: str = "") -> str:
    """Choose the least-friction email route without hiding alternatives.

    Only picks a DEFAULT. Every destination stays selectable, so a wrong guess
    costs one click and never blocks the report. Pure function of the two
    header strings; ``tests/test_web_ui_app.py`` pins the three identities.
    """
    identity = f"{platform_hint} {user_agent}".casefold()
    if (
        "iphone" in identity
        or "ipad" in identity
        # iPadOS in "Request Desktop Website" mode -- the default since iPadOS
        # 13 -- reports itself as Macintosh and keeps only the Mobile token.
        # Without this clause every iPad defaults to the Outlook .eml route,
        # which on iPadOS lands in Files instead of opening a draft.
        or ("macintosh" in identity and "mobile" in identity)
        or "ios" in identity
    ):
        return _EMAIL_DEFAULT_APP
    # Same value as the fallback below, kept as an explicit branch so the
    # Windows intent is readable and a future non-Outlook default cannot be
    # introduced by editing only the fallback.
    if "windows" in identity:
        return _EMAIL_OUTLOOK_APP
    # The attached-PDF draft is the safest default when browser identity is
    # unavailable (including Streamlit's test runner).
    return _EMAIL_OUTLOOK_APP


def _request_header(name: str) -> str:
    """Read one request header, or "" when there is no request context.

    Both lookups are needed: header-name casing is not guaranteed across
    Streamlit versions and proxies. The broad except covers running outside a
    script run (AppTest, a bare import) where ``st.context`` raises -- header
    sniffing only picks a default destination, so failing to "" is correct and
    must never propagate.
    """
    try:
        headers = st.context.headers
        return str(headers.get(name) or headers.get(name.casefold()) or "")
    except Exception:
        return ""


def _request_user_agent() -> str:
    return _request_header("User-Agent")


def _request_platform_hint() -> str:
    return _request_header("Sec-CH-UA-Platform")


def _content_digests() -> ContentDigests:
    cache = st.session_state.get("expense_content_digests")
    if not isinstance(cache, ContentDigests):
        cache = ContentDigests()
        st.session_state["expense_content_digests"] = cache
    return cache


def _receipt_digest(payload: bytes) -> str:
    return _content_digests().digest(payload).hex()


def _unique_receipts(uploads) -> tuple[list[tuple[str, str, bytes]], list[str]]:
    """De-duplicate receipts by content hash, preserving first-seen order.

    Returns ``([(receipt_id, filename, payload)], [duplicate filenames])``.
    Order is the guarantee that matters: receipt numbering, widget keys and the
    order of pages in the combined PDF all follow this list, so re-sorting it
    would renumber a report the operator is halfway through reviewing.

    Accepts either mirrored ``(filename, payload, mime)`` tuples or Streamlit
    ``UploadedFile`` objects. Production only ever passes tuples today; the
    object branch is retained because the mirror is populated from uploader
    objects one step earlier and the two shapes have been swapped before.
    """
    unique: list[tuple[str, str, bytes]] = []
    duplicates: list[str] = []
    seen: set[str] = set()
    for upload in uploads:
        if isinstance(upload, tuple):
            filename, payload, _mime_type = upload
        else:
            filename, payload = upload.name, upload.getvalue()
        receipt_id = _receipt_digest(payload)
        if receipt_id in seen:
            duplicates.append(filename)
            continue
        seen.add(receipt_id)
        unique.append((receipt_id, filename, payload))
    return unique, duplicates


def _merge_receipt_sources(*groups) -> tuple[list[tuple[str, bytes, str]], list[str]]:
    """Merge uploader additions into the receipt mirror without byte growth.

    Returns ``(merged, dropped_names)``. The second element is what makes a
    re-selected file explainable: this function silently discarded duplicates
    and the caller computed its warning from the current batch ALONE, so
    re-picking a receipt already in the report did nothing and said nothing. The
    only feedback was that its preview happened to already be on screen, which
    tells the operator nothing about the file they just chose.

    Earlier groups win, so the caller passes the existing mirror first and the
    uploader's current batch second: re-selecting a file already in the report
    keeps the stored copy and its reviewed fields rather than replacing it.

    Note the element order here is ``(filename, payload, mime)`` -- the MIRROR
    shape -- while ``_unique_receipts`` returns ``(receipt_id, filename,
    payload)``. The two are not interchangeable, and swapping them silently
    hashes a filename instead of the bytes.
    """
    merged: list[tuple[str, bytes, str]] = []
    dropped: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for upload in group:
            if isinstance(upload, tuple):
                filename, payload, mime_type = upload
            else:
                filename = upload.name
                payload = upload.getvalue()
                mime_type = upload.type or "application/octet-stream"
            receipt_id = _receipt_digest(payload)
            if receipt_id in seen:
                # Report the name the operator just picked, not the stored one:
                # the same bytes may have been saved under a different filename,
                # and the operator is looking for the file THEY chose.
                dropped.append(filename)
                continue
            seen.add(receipt_id)
            merged.append((filename, payload, mime_type))
    return merged, dropped


def _new_receipt_uploads(
    previous_receipt_ids: object,
    current_uploads: list[tuple[str, bytes, str]],
) -> list[tuple[str, bytes, str]]:
    """Return only uploader entries added since its previous rendered value.

    ``file_uploader`` returns its complete selection on every Streamlit rerun.
    A multiset comparison is required: set subtraction would miss a second copy
    of the same bytes added under another filename, which is exactly the
    duplicate event the warning is intended to explain.
    """
    if not isinstance(previous_receipt_ids, (list, tuple)):
        previous_receipt_ids = ()
    remaining = Counter(
        value for value in previous_receipt_ids if isinstance(value, str)
    )
    additions: list[tuple[str, bytes, str]] = []
    for upload in current_uploads:
        receipt_id = _receipt_digest(upload[1])
        if remaining[receipt_id]:
            remaining[receipt_id] -= 1
        else:
            additions.append(upload)
    return additions


def _remove_receipt_from_draft(receipt_id: str) -> None:
    """Remove one mirrored source and clear the uploader's stale file list.

    Bumping the uploader nonce is not optional bookkeeping: Streamlit's
    file_uploader has no API for dropping one file, so the widget would keep
    handing back the removed receipt on the next rerun and it would reappear.
    Rotating the key retires that widget entirely; the mirror is what carries
    the remaining receipts across.

    The generated package is dropped here as well. Its content fingerprint no
    longer matches, and leaving it would put a stale PDF -- one still containing
    the removed receipt -- behind a download button that looks current.
    """
    job = st.session_state.get("expense_analysis_jobs", {}).pop(receipt_id, None)
    if job:
        job[0].cancel()
    retained = []
    removed = False
    for filename, payload, mime_type in list(
        st.session_state.get("expense_receipt_files", []) or []
    ):
        if _receipt_digest(payload) != receipt_id:
            retained.append((filename, payload, mime_type))
        else:
            removed = True
    st.session_state["expense_receipt_files"] = retained
    if removed:
        _discard_removed_receipt_previews((receipt_id,))
    st.session_state["expense_uploader_nonce"] = int(
        st.session_state.get("expense_uploader_nonce", 0) or 0
    ) + 1
    st.session_state.pop("expense_generated_package", None)
    st.session_state.pop("expense_generated_eml", None)
    st.session_state.pop("expense_generated_signature", None)


def _discard_removed_receipt_previews(receipt_ids) -> None:
    owner_scope = st.session_state.get("expense_report_memory_context")
    if owner_scope is None:
        return
    for receipt_id in receipt_ids:
        discard_reference_entry(str(owner_scope), 'expense_receipt_' + receipt_id[:12],
                                fingerprint=receipt_id)
    # The previous generated packet contains the removed receipt too and is
    # already invalidated by the report mutation. Individual retained receipt
    # previews, including equal originals in another draft, remain available.
    discard_reference_entry(str(owner_scope), 'expense_packet')


def _clear_removed_receipts(active_ids: set[str]) -> None:
    """Garbage-collect the per-receipt state of receipts no longer present.

    Cleaning the DRAFT SNAPSHOT as well as the live session is the half that is
    easy to miss and load-bearing. ``restore_expense_draft_state`` re-injects
    the snapshot with ``setdefault`` on every rerun, so a receipt's merchant,
    amount and coding removed only from the live session would be resurrected
    on the very next run -- and, because the receipt is gone, they would attach
    themselves to whatever receipt later lands on the same key.

    The static guard in tests/test_expense_draft_state.py cannot help here: it
    only sees keys removed by a literal name, and these are computed. This
    function IS the compensating control for that blind spot.

    Iterates over ``list(...)`` of both mappings because both are mutated inside
    the loop.
    """
    prior = set(st.session_state.get("expense_active_receipt_ids", set()) or set())
    removed = prior - active_ids
    for receipt_id in removed:
        token = receipt_id[:12]
        for key in list(st.session_state):
            # Two key shapes per receipt: the analysis/preview entries carry the
            # full content hash, the field widgets carry its 12-character
            # prefix. Both have to match or half the receipt's state survives.
            #
            # Parenthesised deliberately. `and` binds tighter than `or`, so
            # without these the expense_ prefix guarded the TOKEN branch only
            # and the full-hash branch could pop any key in session state.
            # Harmless in practice -- a 64-hex content hash appears in no other
            # key -- but the guard now says what it always meant, so a future
            # change to receipt_id's shape cannot turn a latent trap live.
            if (receipt_id in key or token in key) and key.startswith("expense_"):
                st.session_state.pop(key, None)
        snapshot = dict(st.session_state.get("expense_draft_snapshot", {}) or {})
        for key in list(snapshot):
            if (receipt_id in key or token in key) and key.startswith("expense_"):
                snapshot.pop(key, None)
        if snapshot:
            st.session_state["expense_draft_snapshot"] = snapshot
        else:
            st.session_state.pop("expense_draft_snapshot", None)
    st.session_state["expense_active_receipt_ids"] = set(active_ids)
    if removed:
        _discard_removed_receipt_previews(removed)
        st.session_state.pop("expense_generated_package", None)
        st.session_state.pop("expense_generated_eml", None)
        st.session_state.pop("expense_generated_signature", None)


def preserve_expense_draft_state() -> None:
    """Mirror primitive widget values before another workflow hides them.

    Streamlit deletes widget keys for widgets that do not render. The top-level
    workflow switch therefore needs a non-widget mirror just like the PO routing
    controls do. Uploaded bytes have their own bounded mirror and are excluded.
    """
    # The mirror must only ever hold values the OPERATOR entered. Transient UI
    # state that handler code pops (errors, "recalled from history" captions)
    # must never be mirrored: setdefault() in restore_expense_draft_state would
    # put it straight back, so a one-off failure message became permanent and
    # sat next to a subsequently-good package forever.
    #
    # The mirror is only ever ADDED to, never rebuilt from the live session.
    # Rebuilding was tried and is unsafe: there is no reliable "the expense
    # widgets rendered on the previous run" signal. workflow_mode is updated
    # before the rerun (so it is already "expense" on the run that switches in,
    # before any widget exists), and a completion marker still breaks when the
    # operator visits pages/2_Smartsheet_PO.py — that page renders no expense
    # widgets, so Streamlit collects them while the marker still reads true, and
    # the rebuild would wipe a half-finished report.
    #
    # Correctness therefore rests on the exclusion list below covering every
    # transient key, which is enforced statically by
    # tests/test_expense_draft_state.py::test_every_popped_expense_key_is_excluded.
    snapshot = dict(st.session_state.get("expense_draft_snapshot", {}) or {})
    excluded_fragments = (
        "receipt_uploader",
        "receipt_files",
        "receipt_analysis",
        "receipt_error",
        "preview_",
        "generated_",
        "draft_snapshot",
        "active_receipt_ids",
        "clear_report",
        "generate_expense_package",
        "_use_travel",
        "remove_receipt",
        "retry_receipt",
        # Transient, handler-popped state — never operator input:
        "_error",
        "_recalled",
        "restored_without_uploader",
    )
    # STALE COMMENT WARNING -- the paragraph immediately below describes the
    # conditional-rebuild design that was implemented and then REVERTED (see the
    # 2026-08-12 hardening notes, section 7.1, and the second paragraph at the
    # top of this function). No rebuild happens here: the loop is purely
    # additive, and `_expense_workflow_rendered`, the signal that paragraph
    # assumes, exists nowhere in this module. Read it as history, not as a
    # description of the code, and do not "restore" the behaviour it describes.
    #
    # If the expense workflow rendered on the previous run then every one of its
    # widget keys is currently present, so the live session IS the truth and the
    # snapshot can be rebuilt from scratch. That drops any key popped since the
    # last mirror. When another workflow was showing we must NOT rebuild:
    # Streamlit has already deleted the un-rendered expense widgets, and the
    # stale snapshot is precisely what restores them.
    #
    # The isinstance filter is the second half of the bound on this mirror.
    # Receipt bytes, ReceiptAnalysis objects and the generated ExpensePackage
    # are all excluded by type as well as by name, so the snapshot can never
    # become a second full-size copy of the uploaded receipts. `date` is in the
    # tuple for the report/transaction/travel dates; `bool` is covered by `int`.
    for key, value in list(st.session_state.items()):
        if not key.startswith("expense_") or any(
            fragment in key for fragment in excluded_fragments
        ):
            continue
        if isinstance(value, (str, int, float, bool, date, type(None))):
            snapshot[key] = value
    if snapshot:
        st.session_state["expense_draft_snapshot"] = snapshot


def restore_expense_draft_state() -> None:
    """Restore mirrored expense values before their widgets are instantiated.

    ``setdefault``, never assignment: a live value always beats the mirror, so
    a stale snapshot entry can never overwrite something the operator has just
    typed. This is also why the mirror must exclude transient state -- anything
    in the snapshot is re-injected here on EVERY rerun and therefore cannot be
    dismissed (2026-08-12 hardening notes, section 4.3).

    Must be the first thing ``render_expense_workflow`` does. Called after any
    expense widget has rendered, the writes land on already-instantiated keys
    and are discarded with no error.
    """
    snapshot = st.session_state.get("expense_draft_snapshot", {})
    # Defends against a session restored across a deploy that stored something
    # other than a dict under this key; iterating that would raise on the first
    # line of the workflow and leave the page blank.
    if not isinstance(snapshot, dict):
        return
    for key, value in snapshot.items():
        st.session_state.setdefault(key, value)


def _reset_expense_report() -> None:
    """Clear only expense-workflow state and rotate the uploader widget.

    The ``expense_`` prefix is the entire scoping rule, which is why every key
    this workflow owns carries it: an in-progress purchase order, the device
    cookie and the workflow selector all live in the same session and must
    survive this. The draft snapshot is inside the prefix and is cleared too --
    leaving it behind would let the restore pass rebuild the report that was
    just discarded.
    """
    # Read the nonce BEFORE the purge, then re-seed it afterwards. The purge
    # removes the counter along with everything else, so recomputing it later
    # would restart at 1 and reuse a widget key this session has already used --
    # which resurrects the retired uploader's file list.
    next_nonce = int(st.session_state.get("expense_uploader_nonce", 0) or 0) + 1
    owner_scope = st.session_state.get("expense_report_memory_context")
    if owner_scope:
        discard_reference_scope(str(owner_scope))
    for future, _ in st.session_state.get("expense_analysis_jobs", {}).values():
        future.cancel()
    for key in list(st.session_state):
        if key.startswith("expense_"):
            st.session_state.pop(key, None)
    st.session_state["expense_uploader_nonce"] = next_nonce


def _receipt_visible_problems(index: int, item: ExpenseItem, allowed_jobs=None) -> list[str]:
    """Return this receipt line's outstanding fields, phrased for its own card.

    A subset of what ``validate_expense_report`` blocks on, rendered beside the
    receipt it belongs to so the operator does not have to map a message at the
    bottom of the page back to one of a dozen cards. It is a DISPLAY helper: the
    authoritative gate is still the validation call in the caller, and this list
    being empty never implies the report is generatable.
    """
    problems: list[str] = []
    if item.transaction_date is None:
        problems.append("transaction date")
    if not item.description:
        problems.append("description / business purpose")
    if parse_expense_amount(item.amount) is None:
        problems.append("reimbursable amount")
    if item.section == EXPENSE_SECTION_ENTERTAINMENT and not item.contact_name:
        problems.append("entertainment contact name")
    # allocation_problems prefixes each message with "Receipt N: ". The prefix
    # is passed anyway (rather than omitted) so the label is validated the same
    # way it is in the report-wide list, then stripped here because this warning
    # already sits under the card that names the receipt. dict.fromkeys
    # de-duplicates while preserving order -- a split receipt can raise the same
    # coding problem on several lines and repeating it reads like several
    # distinct faults.
    problems.extend(
        problem.split(": ", 1)[-1]
        for problem in allocation_problems(item.allocation, prefix=f"Receipt {index}", allowed_job_numbers=allowed_jobs)
    )
    return list(dict.fromkeys(problems))


def _mileage_visible_problems(index: int, item: MileageItem, allowed_jobs=None) -> list[str]:
    """Return this mileage row's outstanding fields, phrased for its own card.

    Same display-only contract as ``_receipt_visible_problems``. It also reports
    a missing IRS rate, because that one is an environment problem the operator
    cannot fix by typing -- surfacing it beside the row is what stops it being
    mistaken for a bad travel date.
    """
    problems: list[str] = []
    if item.transaction_date is None:
        problems.append("travel date")
    if not item.purpose:
        problems.append("business purpose")
    if not item.destination:
        problems.append("destination")
    if parse_mileage(item.miles) is None:
        problems.append("business miles")
    if item.transaction_date and irs_business_mileage_rate(item.transaction_date) is None:
        problems.append("configured IRS mileage rate")
    problems.extend(
        problem.split(": ", 1)[-1]
        for problem in allocation_problems(item.allocation, prefix=f"Mileage {index}", allowed_job_numbers=allowed_jobs)
    )
    return list(dict.fromkeys(problems))
