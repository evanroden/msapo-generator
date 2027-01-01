import base64
import pytest
from concurrent.futures import Future
import inspect
from pathlib import Path
from datetime import date
from decimal import Decimal
from io import BytesIO

from dotenv import dotenv_values
from PIL import Image
from streamlit.testing.v1 import AppTest

import app.config as config
import app.expense_ui as expense_ui
import app.web_ui as web_ui
from app.expense_report import ExpensePackage, _IRS_BUSINESS_MILEAGE_RATES
from app.quote_analyzer import QuoteAnalysis
from app.receipt_analyzer import ReceiptAnalysis, ReceiptLineItem
from tests.conftest import requires_libreoffice
from synthetic_quote import load_synthetic_quote, build_analysis


ROOT = Path(__file__).parents[1]


def _configure_smartsheet(monkeypatch):
    # UI assertions use deterministic completed jobs; pending/concurrent jobs
    # have dedicated lifecycle tests in test_review_remediation_2026_09_10.
    def immediate(prepare, read):
        future = Future()
        future.set_result(read(prepare()))
        return future
    monkeypatch.setattr(expense_ui, "start_receipt", immediate)
    values = dotenv_values(ROOT / ".env.example")
    for key, value in values.items():
        if value is not None:
            monkeypatch.setenv(key, value)
    # app.config is imported during test collection, before this per-test
    # environment is installed. Mirror the deployment's director map into the
    # UI module so AppTest exercises the configured default instead of a blank.
    directors, problems = config._parse_account_directors(
        values["EXPENSE_ACCOUNT_DIRECTORS_JSON"]
    )
    assert not problems
    monkeypatch.setattr(
        expense_ui,
        "account_director",
        lambda account: directors.get(config._account_match_key(account)),
    )


@requires_libreoffice
def test_synthetic_rrh_quick_path_generates_two_files_and_native_new_tab_link(
    monkeypatch,
):
    """Covers the full quick path INCLUDING the MSAPO render, so it needs a real
    LibreOffice. Guarded rather than mocked: mocking the renderer here would have
    hidden the profile-contention bug that this path actually hit in production.
    CI installs the filters, so this always runs where it counts."""
    _configure_smartsheet(monkeypatch)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    assert not app.exception
    load_synthetic_quote(app)
    assert not app.exception
    assert [item.label for item in app.expander] == [
        "Review scope, inclusions, and exclusions",
        "Change a value the tool already filled",
        "About",
    ]
    assert next(b for b in app.button if b.label == "Generate both files and Smartsheet link").disabled

    next(field for field in app.text_input
         if field.label == "Your name (Requester / Asset Manager) *").set_value(
             "Synthetic Asset Manager").run()
    assert not next(b for b in app.button if b.label == "Generate both files and Smartsheet link").disabled
    next(b for b in app.button if b.label == "Generate both files and Smartsheet link").click().run()

    assert not app.exception
    assert len(app.get("download_button")) == 2
    links = app.get("link_button")
    assert len(links) == 1
    assert links[0].label == "Open Smartsheet in a new tab ↗"
    assert "REQUESTER=Synthetic%20Asset%20Manager" in links[0].url
    assert "DESCRIPTION%20OF%20WORK=Chiller%20Repair" in links[0].url
    assert "ASSET%20ID=EEA-CH-1-CSHC" in links[0].url
    assert "DISPATCH%20WO%20TO%20SERVICE%20CENTER%3F=NA" in links[0].url


def test_scope_draft_is_an_editable_text_field(monkeypatch):
    _configure_smartsheet(monkeypatch)
    captured = {}

    def fake_msapo_pdf(**kwargs):
        captured.update(kwargs)
        return b"%PDF-1.7\nsynthetic edited scope"

    monkeypatch.setattr(web_ui, "build_msapo_pdf", fake_msapo_pdf)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    load_synthetic_quote(app)

    assert not app.exception
    scope_fields = [
        field
        for field in app.expander[0].text_area
        if field.label == "Scope of Work"
    ]
    assert len(scope_fields) == 1
    assert "Isolate and drain absorption chiller CH-1" in scope_fields[0].value

    scope_fields[0].set_value(
        "Edited scope: replace the failed chiller component and recommission."
    ).run()

    assert not app.exception
    edited = [
        field
        for field in app.expander[0].text_area
        if field.label == "Scope of Work"
    ]
    assert edited[0].value.startswith("Edited scope:")
    next(
        field for field in app.text_input
        if field.label == "Your name (Requester / Asset Manager) *"
    ).set_value("Synthetic Asset Manager").run()
    next(
        field for field in app.text_input if field.label == "Vendor name *"
    ).set_value("Reviewed Vendor LLC").run()
    generate = next(
        button for button in app.button
        if button.label == "Generate both files and Smartsheet link"
    )
    assert not generate.disabled
    generate.click().run()

    assert captured["scope"].startswith("Edited scope:")
    assert captured["facility_display"] == "Clifton Springs Hospital & Clinic"
    assert captured["facility_address_display"] == (
        "2 Coulter Rd, Clifton Springs, NY 14432"
    )
    assert captured["vendor_display"] == "Reviewed Vendor LLC"


def test_expense_employee_number_is_recalled_when_employee_name_changes(monkeypatch):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(
        expense_ui,
        "remembered_expense_employee_number",
        lambda _device, account, name: (
            "TEST-4242"
            if account == "Rochester Regional Health"
            and " ".join(name.split()).casefold() == "dane example"
            else ""
        ),
    )

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    employee_name = next(
        field for field in app.text_input if field.label == "Employee name *"
    )
    employee_name.set_value("Dane Example").run()

    employee_number = next(
        field for field in app.text_input if field.label == "Employee number *"
    )
    assert employee_number.value == "TEST-4242"
    assert any(
        "recalled from this employee's last confirmed report" in caption.value
        for caption in app.caption
    )

    employee_name = next(
        field for field in app.text_input if field.label == "Employee name *"
    )
    employee_name.set_value("Unknown Employee").run()
    employee_number = next(
        field for field in app.text_input if field.label == "Employee number *"
    )
    assert employee_number.value == ""


def test_expense_approver_name_suggestions_fill_the_paired_email(monkeypatch):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(
        expense_ui,
        "expense_approvers",
        lambda account: (
            [
                ("Remembered Administrator", "remembered@example.invalid"),
                ("Second Administrator", "second@example.invalid"),
            ]
            if account == "Rochester Regional Health"
            else []
        ),
    )

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    approver = next(
        field
        for field in app.selectbox
        if field.label == "ENFRA account director *"
    )
    assert "Remembered Administrator" in approver.options
    assert "Second Administrator" in approver.options

    approver.set_value("Remembered Administrator").run()
    email = next(
        field
        for field in app.text_input
        if field.label == "ENFRA account director email *"
    )
    assert email.value == "remembered@example.invalid"
    assert any(
        "Confirm the director email recalled from this account's confirmed history"
        in caption.value
        for caption in app.caption
    )

    approver = next(
        field
        for field in app.selectbox
        if field.label == "ENFRA account director *"
    )
    assert "RRH Test Director" in approver.options
    approver.set_value("RRH Test Director").run()
    email = next(
        field
        for field in app.text_input
        if field.label == "ENFRA account director email *"
    )
    assert email.value == "rrh.director@example.invalid"


def test_same_name_approvers_are_labeled_and_recalled_by_email(monkeypatch):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(
        expense_ui,
        "expense_approvers",
        lambda _account: [
            ("Alex Smith", "alex.one@example.invalid"),
            ("Alex Smith", "alex.two@example.invalid"),
        ],
    )

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    approver = next(
        field
        for field in app.selectbox
        if field.label == "ENFRA account director *"
    )
    first = "Alex Smith — alex.one@example.invalid"
    second = "Alex Smith — alex.two@example.invalid"
    assert first in approver.options
    assert second in approver.options

    approver.set_value(second).run()
    email = next(
        field
        for field in app.text_input
        if field.label == "ENFRA account director email *"
    )
    assert email.value == "alex.two@example.invalid"


def test_expense_approver_control_supports_typeahead_and_new_names():
    source = inspect.getsource(expense_ui.render_expense_workflow)

    assert 'placeholder="Type or select the account director"' in source
    assert "accept_new_options=True" in source
    assert 'filter_mode="fuzzy"' in source


def test_workflow_selector_css_uses_high_contrast_active_and_idle_states():
    css = web_ui.CUSTOM_CSS
    active = css.split(
        '.st-key-workflow_mode button[role="radio"][aria-checked="true"] {', 1
    )[1].split("}", 1)[0]
    idle = css.split(
        '.st-key-workflow_mode button[role="radio"][aria-checked="false"] {', 1
    )[1].split("}", 1)[0]

    assert "background: var(--enfra-ocean) !important" in active
    assert "color: #FFFFFF !important" in active
    assert "background: #FFFFFF !important" in idle
    assert "color: var(--enfra-ocean) !important" in idle
    assert 'button[kind="segmented_controlActive"]' not in css


def test_workflow_selector_css_has_ipad_safe_touch_and_layout_rules():
    css = web_ui.CUSTOM_CSS
    group = css.split(
        '\n    .st-key-workflow_mode div[role="radiogroup"] {', 1
    )[1].split("}", 1)[0]
    button = css.split(
        '\n    .st-key-workflow_mode button[role="radio"] {', 1
    )[1].split("}", 1)[0]

    assert "grid-template-columns: repeat(3, minmax(0, 1fr)) !important" in group
    phone = css.split("@media (max-width: 540px)", 1)[1].split("}", 1)[0]
    assert "grid-template-columns: repeat(3, minmax(0, 1fr)) !important" in phone
    assert "width: 100% !important" in group
    assert "box-sizing: border-box !important" in group
    assert "min-height: 52px !important" in button
    assert "box-sizing: border-box !important" in button
    assert "touch-action: manipulation" in button
    assert "-webkit-tap-highlight-color: transparent" in button
    assert "@media (hover: hover) and (pointer: fine)" in css
    assert 'div[data-testid="stCheckbox"] label { min-height: 44px; }' in css


def test_primary_email_actions_use_brand_contrast_for_links_and_downloads():
    css = web_ui.CUSTOM_CSS

    assert '[data-testid="stDownloadButton"] button[kind="primary"]' in css
    assert '[data-testid="stLinkButton"] a[kind="primary"]' in css
    assert "color: var(--enfra-ocean)" in css


def test_expense_email_destination_defaults_are_platform_appropriate():
    assert expense_ui._preferred_email_destination(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/140"
    ) == "Outlook for Windows (PDF attached)"
    assert expense_ui._preferred_email_destination(
        "Mozilla/5.0 (iPad; CPU OS 18_6 like Mac OS X) Mobile/15E148"
    ) == "Mail on iPhone / iPad (PDF attached)"
    # iPadOS desktop-site mode commonly identifies itself as Macintosh while
    # retaining the Mobile token.
    assert expense_ui._preferred_email_destination(
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15) Mobile/15E148"
    ) == "Mail on iPhone / iPad (PDF attached)"


def test_ios_mail_share_embeds_the_pdf_and_message_for_web_share():
    payload = expense_ui._ios_mail_share_payload(
        to="approver@example.invalid",
        subject="Expense report & receipts",
        body="Good afternoon.\n\n- Total: $31.25\n",
        attachments=[("expense.pdf", b"%PDF-direct-share")],
    )
    source = (
        expense_ui._IOS_MAIL_SHARE_FRONTEND / "index.html"
    ).read_text(encoding="utf-8")
    renderer = inspect.getsource(expense_ui._render_ios_mail_share)

    assert payload["to"] == "approver@example.invalid"
    assert payload["subject"] == "Expense report & receipts"
    assert payload["body"].endswith("- Total: $31.25\n")
    assert payload["files"][0]["name"] == "expense.pdf"
    assert payload["files"][0]["mime"] == "application/pdf"
    assert base64.b64decode(payload["files"][0]["b64"]) == b"%PDF-direct-share"
    assert "navigator.canShare({files})" in source
    assert "await navigator.share" in source
    assert "files: current.files" in source
    assert 'document.execCommand("copy")' in source
    assert "PDF attached" in source
    assert "streamlit:componentReady" in source
    assert "streamlit:setFrameHeight" in source
    assert "_IOS_MAIL_SHARE_COMPONENT" in renderer
    assert "components.html" not in renderer
    assert "event.source !== window.parent" in source


def test_about_has_no_synthetic_quote_button(monkeypatch):
    """The hosted site has no test mode: no sample quote can replace a draft."""
    _configure_smartsheet(monkeypatch)

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    assert not app.exception
    assert not any("synthetic" in item.label.casefold() for item in app.button)
    assert "Running code:" in " ".join(item.value for item in app.expander[-1].caption)
    assert app.title[0].value == "Purchase order"
    assert not any('<p class="brand-kicker">' in item.value for item in app.markdown)


def test_unresolved_fields_are_visible_stable_and_not_in_correction_panel(
    monkeypatch,
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(
        web_ui,
        "analyze_quote",
        lambda _text: QuoteAnalysis(
            scope_of_work="Repair unidentified equipment.",
            purchase_route_guess="materials_purchase",
            request_type_guess="PO",
            tax_status="unclear",
        ),
    )
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    app.radio[0].set_value("Paste text").run()
    app.text_area[0].set_value("Quote without usable routing fields").run()

    assert not app.exception
    assert any(
        'class="tax-alert" role="alert"' in item.value
        and "No tax was found" in item.value
        for item in app.markdown
    )
    unresolved_labels = {
        "PO/CO amount — final total including every fee and tax *",
        "Vendor name *",
        "Vendor representative name *",
        "Vendor representative email *",
        "Short description (20 characters maximum) *",
    }
    assert unresolved_labels <= {item.label for item in app.text_input}
    assert not unresolved_labels & {
        item.label for item in app.expander[1].text_input
    }

    app.text_input[0].set_value("123.45").run()

    assert unresolved_labels <= {item.label for item in app.text_input}
    assert not unresolved_labels & {
        item.label for item in app.expander[1].text_input
    }
    warnings = [item.value for item in app.warning]
    assert not any("all-in PO/CO amount" in message for message in warnings)
    assert not any(".." in message for message in warnings)


def test_missing_rrh_work_category_requires_an_explicit_selection(monkeypatch):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(
        web_ui,
        "analyze_quote",
        lambda _text: QuoteAnalysis(
            vendor_name="Category Test Vendor",
            project_description="Test repair",
            facility_name="Clifton Springs Hospital & Clinic",
            facility_address="2 Coulter Rd, Clifton Springs, NY 14432",
            scope_of_work="Repair configured equipment.",
            contact_name="Vendor Contact",
            contact_email="contact@example.invalid",
            total_amount="$100.00",
            purchase_route_guess="materials_purchase",
            request_type_guess="PO",
            work_category=None,
            tax_status="included",
        ),
    )
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    app.radio[0].set_value("Paste text").run()
    app.text_area[0].set_value("Clifton Springs category test quote").run()

    category = next(
        field for field in app.selectbox if field.label == "Work category *"
    )
    assert category.value == web_ui.CATEGORY_PLACEHOLDER
    assert any("choose the work category" in warning.value for warning in app.warning)
    generate = next(
        button
        for button in app.button
        if button.label == "Generate both files and Smartsheet link"
    )
    assert generate.disabled


@pytest.mark.parametrize("rejected_contact", [False, True])
def test_vendor_representative_is_filled_from_account_vendor_memory(monkeypatch, rejected_contact):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setattr(
        web_ui,
        "analyze_quote",
        lambda _text: QuoteAnalysis(
            vendor_name="Trane",
            project_description="Repair steam boiler B-1.",
            facility_name="St. Mary's Medical Campus",
            facility_address="89 Genesee St, Rochester, NY 14611",
            scope_of_work="Repair steam boiler B-1.",
            inclusions=["Labor"],
            exclusions=["Unquoted work"],
            contact_name="Evan Roden" if rejected_contact else None,
            contact_email="requester@example.invalid" if rejected_contact else None,
            total_amount="$1,819.80",
            short_description="Boiler Repair",
            work_category="repairs",
            asset_reference="B-1",
            purchase_route_guess="onsite_labor",
            request_type_guess="PO",
            tax_status="included",
        ),
    )
    monkeypatch.setattr(
        web_ui,
        "remembered_vendor_contact",
        lambda contract, vendor, **_kwargs: (
            "Test Representative",
            "representative@example.invalid",
        ),
    )
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    app.radio[0].set_value("Paste text").run()
    app.text_area[0].set_value("Trane boiler B-1 quote for St. Mary's").run()

    assert not app.exception
    correction_values = {
        item.label: item.value for item in app.expander[1].text_input
    }
    assert correction_values["Vendor representative name *"] == (
        "Test Representative"
    )
    assert correction_values["Vendor representative email *"] == (
        "representative@example.invalid"
    )
    assert any(
        "filled from prior requests" in item.value for item in app.caption
    )


def test_expense_workflow_generates_excel_pdf_and_attached_email_draft(
    monkeypatch, tmp_path
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(expense_ui, "prepare_receipt_content", lambda *_: [])
    monkeypatch.setattr(
        expense_ui,
        "analyze_prepared_receipt",
        lambda *_args: ReceiptAnalysis(
            merchant_name="Test Parking",
            transaction_date=date(2026, 8, 10),
            total_amount="31.25",
            suggested_description="Business parking",
            confidence="high",
        ),
    )
    monkeypatch.setattr(
        expense_ui,
        "build_expense_package",
        lambda _details, _items, **_kwargs: ExpensePackage(
            basename="expense-test",
            workbook_bytes=b"xlsx-test",
            pdf_bytes=b"%PDF-test",
            total=Decimal("31.25"),
            receipt_count=1,
        ),
    )
    image = Image.new("RGB", (120, 220), "white")
    buffer = BytesIO()
    image.save(buffer, format="JPEG")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "parking.jpg", buffer.getvalue(), "image/jpeg"
    ).run()

    def text_field(label):
        return next(field for field in app.text_input if field.label == label)

    text_field("Employee name *").set_value("Synthetic Employee").run()
    text_field("Employee number *").set_value("TEST-1001").run()
    text_field("Your manager's name (Cc) *").set_value("Synthetic Manager").run()
    text_field("Your manager's email (Cc) *").set_value("manager@example.invalid").run()
    assert text_field("Employee Home Business Unit").value == "695"
    assert text_field("Employee Home Business Unit").disabled

    # Switching workflows hides every expense widget for one rerun. The plain
    # draft mirror must retain both the uploads and typed fields.
    app.segmented_control[0].set_value("Purchase order").run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    assert not app.exception
    assert text_field("Employee name *").value == "Synthetic Employee"
    assert text_field("Merchant").value == "Test Parking"

    assert next(
        field for field in app.selectbox if field.label == "Job number *"
    ).value == "RRH-695400022-O&M"
    assert text_field("Account / cost type *").value == "02AMA"
    assert text_field("Cost code *").value == "5490"
    next(
        box for box in app.checkbox if box.label.startswith("I confirm this generated")
    ).set_value(True).run()

    generate = next(
        button
        for button in app.button
        if button.label == "Generate expense report and email draft"
    )
    assert not generate.disabled
    generate.click().run()

    assert not app.exception
    email_destination = next(
        field for field in app.selectbox if field.label == "Open approval email in"
    )
    assert email_destination.value == "Outlook for Windows (PDF attached)"
    assert [button.label for button in app.get("download_button")] == [
        "Open approval email in Outlook",
        "Download completed Excel report",
        "Download combined PDF packet",
    ]
    other_options = next(
        expander
        for expander in app.expander
        if expander.label == "Other file and email options"
    )
    assert not other_options.proto.expanded
    assert [button.label for button in other_options.download_button] == [
        "Download completed Excel report",
        "Download combined PDF packet",
    ]
    assert [button.label for button in other_options.get("link_button")] == [
        "Open a new email without attachments ↗"
    ]

    email_destination.set_value("Outlook on the web (PDF attached)").run()
    web_draft = next(
        button
        for button in app.get("download_button")
        if button.label == "Open approval email in Outlook on the web"
    )
    assert web_draft.label.endswith("Outlook on the web")
    assert any(
        "combined PDF is already attached" in caption.value
        and "Outlook on the web" in caption.value
        for caption in app.caption
    )

    email_destination = next(
        field for field in app.selectbox if field.label == "Open approval email in"
    )
    email_destination.set_value("Mail on iPhone / iPad (PDF attached)").run()
    assert not any(
        button.label.startswith("Open approval email")
        for button in app.get("download_button")
    )
    assert not any(
        link.label.startswith("Open approval email")
        for link in app.get("link_button")
    )


def test_ordinary_expense_edits_do_not_report_persistent_uploads_as_duplicates(
    monkeypatch, tmp_path
):
    """The uploader returns its full selection on every rerun. Editing a report
    field must not be described as re-selecting the already mirrored receipt."""
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(expense_ui, "prepare_receipt_content", lambda *_: [])
    monkeypatch.setattr(
        expense_ui,
        "analyze_prepared_receipt",
        lambda *_args: ReceiptAnalysis(
            merchant_name="Test Parking",
            transaction_date=date(2026, 8, 25),
            total_amount="31.25",
            suggested_description="Business parking",
            confidence="high",
        ),
    )
    image = Image.new("RGB", (120, 220), "white")
    buffer = BytesIO()
    image.save(buffer, format="JPEG")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "parking.jpg", buffer.getvalue(), "image/jpeg"
    ).run()

    assert not any("Duplicate receipt" in item.value for item in app.warning)
    employee = next(
        field for field in app.text_input if field.label == "Employee name *"
    )
    employee.set_value("Synthetic Employee").run()

    assert not any("Duplicate receipt" in item.value for item in app.warning)
    assert not app.exception


def test_primary_workflows_do_not_use_blue_information_callouts():
    assert "st.info(" not in inspect.getsource(expense_ui.render_expense_workflow)
    assert "st.info(" not in inspect.getsource(expense_ui._render_generated_package)
    assert "st.info(" not in inspect.getsource(web_ui.main)


def test_itemized_receipt_selection_recalculates_reimbursable_amount(
    monkeypatch, tmp_path
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(expense_ui, "prepare_receipt_content", lambda *_: [])
    monkeypatch.setattr(
        expense_ui,
        "analyze_prepared_receipt",
        lambda *_args: ReceiptAnalysis(
            merchant_name="Synthetic Store",
            transaction_date=date(2026, 8, 10),
            total_amount="33.00",
            tax_amount="3.00",
            suggested_description="Business supplies",
            confidence="high",
            line_items=(
                ReceiptLineItem("Business notebook", "20.00"),
                ReceiptLineItem("Personal snack", "10.00"),
            ),
        ),
    )
    image = Image.new("RGB", (180, 280), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "itemized.png", buffer.getvalue(), "image/png"
    ).run()

    def amount_field():
        return next(
            field
            for field in app.text_input
            if field.label == "Reimbursable amount *"
        )

    assert amount_field().value == "33.00"
    personal_item = next(
        box for box in app.checkbox if "Personal snack — $10.00" in box.label
    )
    personal_item.set_value(False).run()

    # The $3 final-total adjustment is allocated in proportion to selected
    # purchased items: $20 / $30 × $33 = $22.
    assert amount_field().value == "22.00"
    assert any(
        "Review the selection: Selected 1 of 2 items; reimbursable amount $22.00" in caption.value
        for caption in app.caption
    )

    amount_field().set_value("21.50").run()
    next(
        field for field in app.text_input if field.label == "Merchant"
    ).set_value("Synthetic Store corrected").run()
    assert amount_field().value == "21.50"

    personal_item = next(
        box for box in app.checkbox if "Personal snack — $10.00" in box.label
    )
    personal_item.set_value(True).run()
    assert amount_field().value == "33.00"


def test_selected_receipt_item_amount_handles_missing_total_and_empty_selection():
    analysis = ReceiptAnalysis(
        line_items=(
            ReceiptLineItem("Parking", "12.00"),
            ReceiptLineItem("Toll", "4.25"),
        )
    )

    assert expense_ui._selected_receipt_item_amount(analysis, {1}) == "4.25"
    assert expense_ui._selected_receipt_item_amount(analysis, set()) == ""

    taxed = ReceiptAnalysis(
        total_amount="10.00",
        line_items=(
            ReceiptLineItem("Item A", "3.00"),
            ReceiptLineItem("Item B", "3.00"),
            ReceiptLineItem("Item C", "3.00"),
        ),
    )
    assert expense_ui._selected_receipt_item_amount(taxed, {0}) == "3.33"
    assert expense_ui._selected_receipt_item_amount(taxed, {0, 1, 2}) == "10.00"


def test_expense_receipt_can_split_into_independently_editable_lines(
    monkeypatch, tmp_path
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    captured = {}
    monkeypatch.setattr(expense_ui, "prepare_receipt_content", lambda *_: [])
    monkeypatch.setattr(
        expense_ui,
        "analyze_prepared_receipt",
        lambda *_args: ReceiptAnalysis(
            merchant_name="Synthetic Market",
            transaction_date=date(2026, 8, 10),
            total_amount="68.99",
            suggested_description="Full receipt",
            confidence="high",
        ),
    )

    def fake_package(details, items, *, mileage_items):
        captured["details"] = details
        captured["items"] = items
        captured["mileage"] = mileage_items
        return ExpensePackage(
            basename="split-test",
            workbook_bytes=b"xlsx-test",
            pdf_bytes=b"%PDF-test",
            total=Decimal("35.00"),
            receipt_count=1,
        )

    monkeypatch.setattr(expense_ui, "build_expense_package", fake_package)
    image = Image.new("RGB", (240, 360), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "market.png", buffer.getvalue(), "image/png"
    ).run()

    def text_fields(label):
        return [field for field in app.text_input if field.label == label]

    text_fields("Employee name *")[0].set_value("Synthetic Employee").run()
    text_fields("Employee number *")[0].set_value("TEST-1001").run()
    text_fields("Your manager's name (Cc) *")[0].set_value("Synthetic Manager").run()
    text_fields("Your manager's email (Cc) *")[0].set_value("manager@example.invalid").run()
    next(
        toggle for toggle in app.toggle
        if toggle.label == "Split this receipt into multiple reimbursement lines"
    ).set_value(True).run()

    descriptions = text_fields("Description / business purpose *")
    amounts = text_fields("Reimbursable amount *")
    assert len(descriptions) == 2
    assert len(amounts) == 2
    amounts[0].set_value("20.00").run()
    text_fields("Description / business purpose *")[1].set_value(
        "Office supplies"
    ).run()
    text_fields("Reimbursable amount *")[1].set_value("15.00").run()
    assert [field.value for field in text_fields("Account / cost type *")] == [
        "02AMA",
        "02AMA",
    ]
    assert [field.value for field in text_fields("Cost code *")] == [
        "5490",
        "5490",
    ]

    next(
        box for box in app.checkbox if box.label.startswith("I confirm this generated")
    ).set_value(True).run()
    generate = next(
        button for button in app.button
        if button.label == "Generate expense report and email draft"
    )
    assert not generate.disabled
    generate.click().run()

    assert not app.exception
    assert len(captured["items"]) == 2
    assert captured["items"][0].receipt_id != captured["items"][1].receipt_id
    assert (
        captured["items"][0].source_receipt_id
        == captured["items"][1].source_receipt_id
    )
    assert [item.amount for item in captured["items"]] == ["20.00", "15.00"]


def test_restored_receipts_merge_new_uploads_and_remove_individually(
    monkeypatch, tmp_path
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(expense_ui, "prepare_receipt_content", lambda *_: [])
    monkeypatch.setattr(
        expense_ui,
        "analyze_prepared_receipt",
        lambda *_args: ReceiptAnalysis(
            merchant_name="Synthetic Merchant",
            transaction_date=date(2026, 8, 10),
            total_amount="31.25",
            suggested_description="Business purchase",
            confidence="high",
        ),
    )

    first = BytesIO()
    Image.new("RGB", (120, 220), "white").save(first, format="JPEG")
    second = BytesIO()
    Image.new("RGB", (121, 220), "ivory").save(second, format="JPEG")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "first.jpg", first.getvalue(), "image/jpeg"
    ).run()

    app.segmented_control[0].set_value("Purchase order").run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "second.jpg", second.getvalue(), "image/jpeg"
    ).run()

    remove_buttons = [
        button for button in app.button if button.label == "Remove this receipt"
    ]
    assert len(remove_buttons) == 2

    next(
        field for field in app.text_input if field.label == "Employee name *"
    ).set_value("Synthetic Employee").run()
    assert len(
        [button for button in app.button if button.label == "Remove this receipt"]
    ) == 2

    next(
        button for button in app.button if button.label == "Remove this receipt"
    ).click().run()
    assert not app.exception
    assert len(
        [button for button in app.button if button.label == "Remove this receipt"]
    ) == 1


def test_rrh_service_year_rolls_to_two_and_explicit_year_one_sticks(
    monkeypatch, tmp_path
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    image = Image.new("RGB", (120, 220), "white")
    buffer = BytesIO()
    image.save(buffer, format="JPEG")

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "parking.jpg", buffer.getvalue(), "image/jpeg"
    ).run()

    def year_box():
        return next(field for field in app.selectbox if field.label == "RRH service year *")

    def cost_type():
        return next(field for field in app.text_input if field.label == "Account / cost type *")

    # The service-year roll makes 02AMA the proposed coding out of the box.
    assert year_box().value == 2
    assert cost_type().value == "02AMA"

    # A deliberate pick of year 1 (a late prior-year receipt) survives reruns:
    # the roll migration runs once, it does not fight the operator.
    year_box().set_value(1).run()
    assert cost_type().value == "01AMA"
    app.run()
    assert year_box().value == 1
    assert cost_type().value == "01AMA"


def test_rrh_mileage_only_flow_uses_service_year_defaults_and_job_columns(
    monkeypatch, tmp_path
):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    captured = {}

    def fake_package(details, items, *, mileage_items):
        captured["details"] = details
        captured["items"] = items
        captured["mileage"] = mileage_items
        return ExpensePackage(
            basename="mileage-test",
            workbook_bytes=b"xlsx-test",
            pdf_bytes=b"%PDF-test",
            total=Decimal("22.80"),
            receipt_count=0,
            mileage_count=1,
        )

    monkeypatch.setattr(expense_ui, "build_expense_package", fake_package)

    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()

    def text_field(label):
        return next(field for field in app.text_input if field.label == label)

    text_field("Employee name *").set_value("Synthetic Employee").run()
    text_field("Employee number *").set_value("TEST-1001").run()
    text_field("Your manager's name (Cc) *").set_value("Synthetic Manager").run()
    text_field("Your manager's email (Cc) *").set_value("manager@example.invalid").run()
    next(
        toggle for toggle in app.toggle
        if toggle.label == "Include reimbursable business mileage"
    ).set_value(True).run()
    # The form starts with today. In a new year today has no rate until the IRS
    # rate is added, and the form refuses it, so use the last day that has one.
    next(
        field for field in app.date_input if field.label == "Travel date *"
    ).set_value(min(date.today(), max(through for _, through, _ in _IRS_BUSINESS_MILEAGE_RATES))).run()
    next(
        field for field in app.number_input if field.label == "Business miles *"
    ).set_value(30.0).run()
    text_field("Mileage business purpose *").set_value("RRH site visit").run()
    text_field("Destination *").set_value("UMMC").run()

    service_year = next(
        field for field in app.selectbox if field.label == "RRH service year *"
    )
    service_year.set_value(2).run()
    assert text_field("Account / cost type *").value == "02AMA"
    assert text_field("Cost code *").value == "5490"
    assert next(
        field for field in app.selectbox if field.label == "Job number *"
    ).value == "RRH-695400022-O&M"
    assert not any(field.label == "Allocation type *" for field in app.selectbox)
    assert not any("Work-order" in field.label for field in app.text_input)
    assert not any(field.label == "Company number *" for field in app.text_input)

    next(
        box for box in app.checkbox if box.label.startswith("I confirm this generated")
    ).set_value(True).run()
    generate = next(
        button for button in app.button
        if button.label == "Generate expense report and email draft"
    )
    assert not generate.disabled
    generate.click().run()

    assert not app.exception
    assert captured["items"] == []
    assert captured["details"].employee_home_bu == "695"
    assert captured["details"].approver_email == "rrh.director@example.invalid"
    assert len(captured["mileage"]) == 1
    assert captured["mileage"][0].allocation.account_cost_type == "02AMA"
    assert captured["mileage"][0].allocation.cost_code_or_wo_type == "5490"


def test_workflow_selector_cannot_be_deselected_into_an_empty_state():
    """A single-select segmented_control defaults to required=False, which lets
    the operator DESELECT the active segment. Deselecting yielded None, which is
    neither workflow, so the expense report silently vanished and the Purchase
    Order page rendered with no segment highlighted -- trivially triggered by
    double-tapping the segment on a phone."""
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()

    control = app.segmented_control[0]
    assert control.proto.required is True

    control.set_value("Expense reimbursement").run()
    assert app.session_state["workflow_mode"] == "Expense reimbursement"


def test_unrecognized_workflow_mode_falls_back_to_the_purchase_order_page():
    """Defence in depth: even if a stale or hand-set session value is not a
    known workflow, the page must resolve to a real one rather than rendering a
    half-empty hybrid."""
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20)
    app.session_state["workflow_mode"] = None
    app.run()

    assert not app.exception


def test_touch_devices_get_single_tap_caret_placement_on_fields():
    """One tap must place the caret in a text field on a touch device.

    Without touch-action, WebKit holds the first tap while it watches for a
    second (double-tap-to-zoom). On a text field that is indistinguishable from
    the tap being ignored: the field shows a tap highlight but no caret or
    keyboard until the operator taps again. Both flows are used from an iPad, so
    this is the difference between usable and not.

    The rule already existed on the workflow selector buttons and was never
    applied to the inputs; this pins it so it cannot be dropped again.
    """
    from app.web_ui import CUSTOM_CSS

    coarse = CUSTOM_CSS.split("@media (pointer: coarse)", 1)
    assert len(coarse) == 2, "the coarse-pointer block disappeared"
    block = coarse[1]

    assert "touch-action: manipulation" in block, (
        "text fields have no touch-action rule for touch devices"
    )
    # The rule has to cover the real input elements, not only buttons.
    for selector in ("input", "textarea", 'div[data-baseweb="input"]'):
        assert selector in block, f"{selector} missing from the touch rules"


def test_workflow_browser_titles_follow_active_mode_and_new_session_route():
    """The browser tab identifies the chosen workflow without adding a control."""
    from app.web_ui import (_browser_workflow_title, PURCHASE_WORKFLOW,
                            EXPENSE_WORKFLOW, MONTHLY_REPORT_WORKFLOW)
    pages = {
        PURCHASE_WORKFLOW: "Purchase order · ENFRA Process Control",
        EXPENSE_WORKFLOW: "Expense reimbursement · ENFRA Process Control",
        MONTHLY_REPORT_WORKFLOW: "Monthly report · ENFRA Process Control",
    }
    assert len(set(pages.values())) == 3
    for mode, expected in pages.items():
        assert _browser_workflow_title(mode, "purchase") == expected
    assert _browser_workflow_title(None, "monthly") == pages[MONTHLY_REPORT_WORKFLOW]
    assert _browser_workflow_title(None, "expense") == pages[EXPENSE_WORKFLOW]
    assert _browser_workflow_title(None, "unrecognized") == pages[PURCHASE_WORKFLOW]
    assert _browser_workflow_title("stale value", "monthly") == pages[MONTHLY_REPORT_WORKFLOW]
    assert _browser_workflow_title(PURCHASE_WORKFLOW, "purchase", "isolated") == pages[MONTHLY_REPORT_WORKFLOW]
    assert _browser_workflow_title(PURCHASE_WORKFLOW, "monthly", "isolated") == pages[PURCHASE_WORKFLOW]

def test_native_enter_hint_is_hidden_and_all_workflow_tabs_share_one_underline():
    from app.web_ui import CUSTOM_CSS

    assert '[data-testid="InputInstructions"] {' in CUSTOM_CSS
    hint_style = CUSTOM_CSS.split('[data-testid="InputInstructions"] {', 1)[1].split("}", 1)[0]
    assert "display: none !important;" in hint_style

    shared_rule = CUSTOM_CSS.split(
        "/* All three routes share a single selected-tab underline. */", 1
    )[1].split("}", 1)[0]
    assert '.st-key-workflow_mode button[role="radio"][aria-checked="true"]' in shared_rule
    assert '[data-testid="stTabs"] button[role="tab"][aria-selected="true"]' in shared_rule
    assert "box-shadow: inset 0 -4px 0 var(--enfra-yellow) !important;" in shared_rule


def test_text_widgets_in_each_workflow_keep_values_after_rerun(monkeypatch, tmp_path):
    """Server-side edit persistence is a prerequisite for the native blur behavior."""
    _configure_smartsheet(monkeypatch)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    load_synthetic_quote(app)
    purchase_field = next(
        field for field in app.text_input if field.label == "Your name (Requester / Asset Manager) *"
    )
    purchase_field.set_value("Synthetic Requester").run()
    assert next(
        field for field in app.text_input if field.label == "Your name (Requester / Asset Manager) *"
    ).value == "Synthetic Requester"

    app.segmented_control[0].set_value("Expense reimbursement").run()
    expense_field = next(
        field for field in app.text_input if field.label == "Employee name *"
    )
    expense_field.set_value("Synthetic Employee").run()
    assert next(
        field for field in app.text_input if field.label == "Employee name *"
    ).value == "Synthetic Employee"

    # Reuse the existing isolated monthly-report fixture rather than writing
    # into shared report history.
    from tests.test_monthly_report_ui import monthly

    report = monthly(monkeypatch, tmp_path)
    author = next(field for field in report.text_input if field.label == "Prepared by")
    author.set_value("Synthetic Preparer").run()
    assert next(
        field for field in report.text_input if field.label == "Prepared by"
    ).value == "Synthetic Preparer"
    assert not report.exception

def test_expense_receipt_mirror_keeps_source_names_without_numeric_prefixes(monkeypatch):
    """Re-selecting identical bytes preserves the first filename verbatim."""
    import hashlib

    monkeypatch.setattr(
        expense_ui, "_receipt_digest",
        lambda payload: hashlib.sha256(payload).hexdigest(),
    )
    samples = [
        ("receipt-fuel.png", b"synthetic receipt A", "image/png"),
        ("receipt-parking.png", b"synthetic receipt B", "image/png"),
    ]
    merged, duplicate_names = expense_ui._merge_receipt_sources(samples, samples)
    assert merged == samples
    assert duplicate_names == ["receipt-fuel.png", "receipt-parking.png"]

    # The PO source is likewise retained using UploadedFile.name; neither path
    # prepends a sequence number. Live browser upload testing is separate.
    source = inspect.getsource(web_ui._render_purchase_workflow)
    assert 'st.session_state["uploaded_file_name"] = uploaded.name' in source


def _synthetic_word_quote():
    from docx import Document

    document = Document()
    document.add_paragraph("Synthetic repair work quote for test equipment.")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Scope"
    table.cell(0, 1).text = "Replace the synthetic valve."
    table.cell(1, 0).text = "Job"
    table.cell(1, 1).text = "TEST-100"
    document.add_paragraph("End of synthetic quote.")
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def test_unsupported_quote_upload_shows_action_without_mime(monkeypatch):
    _configure_smartsheet(monkeypatch)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    assert not app.exception
    app.file_uploader[0].upload(
        "quote.xlsx", b"PK\x03\x04pretend spreadsheet",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ).run()
    assert not app.exception
    messages = [item.value for collection in (app.error, app.caption, app.warning)
                for item in collection]
    assert any("Excel files can't be read here" in str(value) for value in messages)
    assert any("paste its text" in str(value) for value in messages)
    assert not any("application/" in str(value) for value in messages)
    assert not any(item.label == "Generate both files and Smartsheet link"
                   and not item.disabled for item in app.button)


def test_docx_quote_is_analyzed_in_order_and_original_is_attached(monkeypatch):
    from app.ocr import extract_text_from_docx
    from app.po_context import _active_quote_attachment
    from app.smartsheet import preflight_attachments

    _configure_smartsheet(monkeypatch)
    source = _synthetic_word_quote()
    captured = []

    def fake_analyzer(text):
        captured.append(text)
        return QuoteAnalysis(
            vendor_name="Synthetic Supplier",
            scope_of_work="Replace the synthetic valve.",
            project_description="Test equipment repair.",
            purchase_route_guess="materials_purchase",
            request_type_guess="PO",
            tax_status="unclear",
        )

    monkeypatch.setattr(web_ui, "analyze_quote", fake_analyzer)
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.file_uploader[0].upload(
        "synthetic-quote.docx", source,
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ).run()
    assert not app.exception
    expected = extract_text_from_docx(source)
    assert captured == [expected]
    assert expected.index("Synthetic repair") < expected.index("Scope")
    assert expected.index("Scope") < expected.index("Replace the synthetic valve.")
    assert expected.index("Job") < expected.index("TEST-100")
    assert expected.index("TEST-100") < expected.index("End of synthetic")
    quote_state = {
        key: app.session_state[key]
        for key in (
            "quote_source", "uploaded_file_bytes", "uploaded_file_name",
            "extracted_text", "extract_hash",
        )
    }
    attachment, problems = _active_quote_attachment(
        quote_state, app.session_state["quote_text"]
    )
    assert problems == []
    assert attachment == ("synthetic-quote.docx", source)
    assert not preflight_attachments((attachment, ("Scope.pdf", b"%PDF-1.7\nsynthetic")))
    assert app.session_state["uploaded_file_bytes"] == source


def test_quote_upload_invalid_word_and_size_have_plain_steps():
    from app.smartsheet import MAX_ATTACHMENT_BYTES
    from app.upload_validation import quote_upload_problem

    old_word = quote_upload_problem("old.doc", b"\xd0\xcf\x11\xe0")
    bad_word = quote_upload_problem("bad.docx", b"PK\x03\x04not-a-zip")
    large = quote_upload_problem("too-big.pdf", b"%PDF-1.7" + b"x" * MAX_ATTACHMENT_BYTES)
    assert ".doc files can't be read here" in old_word
    assert "unreadable or protected" in bad_word
    assert "30 MB attachment limit" in large
    assert all("paste its text" in text for text in (old_word, bad_word, large))
    assert all("application/" not in text for text in (old_word, bad_word, large))


def test_expense_docx_receipt_shows_plain_instructions(monkeypatch, tmp_path):
    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_DATA_DIR", str(tmp_path))
    app = AppTest.from_file(ROOT / "run_web.py", default_timeout=20).run()
    app.segmented_control[0].set_value("Expense reimbursement").run()
    app.file_uploader[0].upload(
        "receipt.docx", _synthetic_word_quote(),
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ).run()
    assert not app.exception
    messages = [item.value for collection in (app.error, app.caption, app.warning)
                for item in collection]
    assert any("Word documents cannot be used as receipts" in str(value)
               for value in messages)
    assert any("PDF or photo" in str(value) for value in messages)
    assert not any("application/" in str(value) for value in messages)


def test_paged_quote_keeps_next_off_until_the_current_quote_is_ready(monkeypatch):
    """Next and the page list follow the current source, not a prior analysis."""
    from app.workflow_state import PASTE_MODE

    _configure_smartsheet(monkeypatch)
    monkeypatch.setenv("EPC_FORM_PAGES", "1")
    monkeypatch.setattr(web_ui, "_render_footer", lambda *args, **kwargs: None)
    calls = []

    def analyzer(text):
        calls.append(text)
        if len(calls) == 2:
            raise RuntimeError("synthetic analysis failure")
        return build_analysis()

    monkeypatch.setattr(web_ui, "analyze_quote", analyzer)
    ui = AppTest.from_file(ROOT / "run_web.py", default_timeout=35).run()
    next_key = "form_page_next_purchase_top"
    picker_key = "form_page_select_purchase_top"
    assert not ui.exception
    assert ui.button(key=next_key).disabled and ui.selectbox(key=picker_key).disabled
    assert any(message.value == "Add a quote to turn on Next." for message in ui.info)

    next(w for w in ui.radio if PASTE_MODE in w.options).set_value(PASTE_MODE).run()
    ui.text_area(key="pasted_quote_text").set_value("Synthetic pump inspection quote.").run()
    assert not ui.exception
    assert not ui.button(key=next_key).disabled and not ui.selectbox(key=picker_key).disabled
    assert any(message.value == "Quote ready. Tap Next to review the scope." for message in ui.success)
    ui.button(key=next_key).click().run()
    assert ui.selectbox(key=picker_key).value == "scope"
    ui.button(key="form_page_back_purchase_top").click().run()
    assert ui.selectbox(key=picker_key).value == "quote"

    stale_request = "form_page_request_purchase"
    ui.session_state[stale_request] = "scope"
    replacement = "Synthetic replacement pump quote."
    ui.text_area(key="pasted_quote_text").set_value(replacement).run()
    assert not ui.exception
    assert ui.selectbox(key=picker_key).value == "quote"
    assert ui.button(key=next_key).disabled and ui.selectbox(key=picker_key).disabled
    assert stale_request not in ui.session_state
    assert not any(message.value.startswith("Quote ready.") for message in ui.success)
    assert any(message.value.startswith("The quote is not ready.") for message in ui.warning)

    next(b for b in ui.button if b.label == "Try analyzing this quote again").click().run()
    assert not ui.exception
    assert not ui.button(key=next_key).disabled and not ui.selectbox(key=picker_key).disabled
    ui.selectbox(key=picker_key).set_value("scope").run()
    assert ui.selectbox(key=picker_key).value == "scope"
    assert calls == ["Synthetic pump inspection quote.", replacement, replacement]
