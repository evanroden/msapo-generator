import ast
from pathlib import Path


ROOT = Path(__file__).parents[1]
WEB_UI = ROOT / "app" / "web_ui.py"


def _functions(tree: ast.AST) -> dict[str, ast.FunctionDef]:
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
    }


def _named_call_lines(function: ast.FunctionDef, name: str) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == name
    ]


def test_main_has_one_final_generation_route_and_no_separate_submit_or_email_route():
    source = WEB_UI.read_text(encoding="utf-8")
    tree = ast.parse(source)
    functions = _functions(tree)
    main = functions["main"]
    # The adaptive container delegates to the same single PO renderer. Guard
    # both the route and the entire file so an extra submission/handoff path
    # cannot hide in a different helper after this structural refactor.
    assert len(_named_call_lines(main, "_render_purchase_workflow")) == 1
    assert len(_named_call_lines(functions["_render_purchase_workflow"], "render_inline_smartsheet_handoff")) == 1
    assert len(_named_call_lines(tree, "render_inline_smartsheet_handoff")) == 1
    assert source.count('"Generate both files and Smartsheet link"') == 1
    assert "Prepare Smartsheet submission" not in source
    assert "Generate Scope/Inclusions/Exclusions PDF" not in source
    assert "step-num mint\">5" not in source
    assert "st.switch_page" not in source
    assert "build_eml" not in source
    assert "Use email backup" not in source
    assert "Outlook" not in source
    assert "Apple Mail" not in source


def test_three_step_screen_combines_review_and_po_details_in_interaction_order():
    source = WEB_UI.read_text(encoding="utf-8")
    labels = (
        "Provide the vendor quote",
        "Review and complete the request",
        "Generate files and open Smartsheet",
    )
    positions = [source.index(label) for label in labels]
    assert positions == sorted(positions)
    assert source.count('class="step-num') == 3
    assert "Review the extracted work" not in source
    assert "Confirm the PO details" not in source


def test_main_generates_exactly_the_quote_and_msapo_pdf_from_one_action():
    source = WEB_UI.read_text(encoding="utf-8")

    # Contract administration reversed the earlier policy and now requires the
    # full MSAPO agreement form rather than the simplified scope sheet, so the
    # single generation call is build_msapo_pdf. The former guard here asserted
    # "generate_msapo" was absent -- that guard encoded the superseded policy
    # and would now fail the requirement it was written to protect.
    assert source.count("build_msapo_pdf(") == 1
    assert source.count("build_scope_pdf(") == 0
    assert "unchanged quote" in source
    assert "scope_pdf_bytes" in source
    assert "uploaded_file_bytes" in source
    assert "convert_docx" not in source
    assert "download_button(" not in source


def test_streamlined_controls_guess_and_remember_without_obsolete_buttons():
    source = WEB_UI.read_text(encoding="utf-8")

    assert "purchase_route_guess" in source
    assert "infer_purchase_route(" in source
    assert "guess_asset_uid(" in source
    assert "request_type_guess" in source
    assert "remembered_device_account_manager(" in source
    assert "record_device_account_manager(" in source
    assert "total_confirmed" not in source
    assert "forget_device_requester" not in source
    assert "Forget requester" not in source
    assert "max_chars=20" in source
    assert '"Change a value the tool already filled"' in source
    assert "Unresolved questions stay visible above it" in source
    assert "with questions if needs.routing else corrections" in source
    assert "with questions if needs.asset else corrections" in source
    assert "with questions if needs.contact_name else corrections" in source
    assert "with questions if needs.contact_email else corrections" in source
    assert "Add an optional vendor contact or Smartsheet note" not in source
    assert "remembered_vendor_contact(" in source
    assert "record_vendor_contact(" in source
    assert 'type="compact"' in source
    assert "disabled=bool(draft_problems)" in source
    assert "st.session_state.get(asset_state_key) not in options" in source
    assert source.index("Change a value the tool already filled") < source.index(
        "Your name (Requester / Asset Manager) *"
    )


def test_quote_source_and_retry_flow_fail_closed_without_stale_analysis():
    source = WEB_UI.read_text(encoding="utf-8")

    assert "QUOTE_INPUT_MODES" in source
    assert "choose_quote_text(" in source
    assert "clear_active_analysis(" in source
    assert "max_upload_size=MAX_ATTACHMENT_BYTES" in source
    assert "extraction_error_hash" in source
    assert "Try reading this file again" in source
    assert "analysis_error_signature" in source
    assert "Try analyzing this quote again" in source
    assert "st.tabs(" not in source
    workflow = _functions(ast.parse(source))["_render_purchase_workflow"]
    workflow_source = ast.get_source_segment(source, workflow)
    assert workflow_source is not None
    # Retry and validation should not terminate this editor. The earlier
    # account gate must still stop rendering if identity cannot be verified.
    assert "st.stop()" not in workflow_source


def test_inline_handoff_shows_two_downloads_link_and_only_hidden_copy_fallback():
    inline_path = ROOT / "app" / "smartsheet_inline.py"
    inline = inline_path.read_text(encoding="utf-8")
    tree = ast.parse(inline)
    helper = _functions(tree)["render_inline_smartsheet_handoff"]
    helper_source = ast.get_source_segment(inline, helper)

    assert helper_source is not None
    assert "render_prefilled_link(prefilled.url)" in helper_source
    assert "render_manual_handoff(" in helper_source
    assert '"Troubleshooting: show manual field values"' in helper_source
    assert "expanded=bool(prefilled.skipped)" in helper_source
    assert helper_source.index("if prefilled.skipped:") < helper_source.index(
        "render_prefilled_link(prefilled.url)"
    )
    assert ".download_button(" in helper_source
    assert "len(renamed_files) != 2" in helper_source
    assert "record_device_requester(" not in helper_source
    assert "build_prefilled_form_url(fields, config)" in helper_source
    assert "prefill_enabled(config)" in helper_source
    assert "prefilled.missing_required" in helper_source
    assert "st.switch_page" not in inline
    assert "st.checkbox" not in helper_source
    assert "email backup" not in helper_source.lower()


def test_inline_handoff_contains_recent_login_retry_and_upload_reminders():
    inline = (ROOT / "app" / "smartsheet_inline.py").read_text(encoding="utf-8")

    assert inline.count("attach the original quote and MSAPO form PDF") == 1
    assert "then submit in Smartsheet" in inline
    troubleshooting = inline.split('"Troubleshooting: show manual field values"', 1)[1]
    assert "Sign in to Smartsheet and use the link again" in troubleshooting
    assert "File Explorer" in troubleshooting
    assert "iPhone/iPad" in troubleshooting
    assert "Check the downloaded filename" not in inline


def test_legacy_destination_is_non_submitting_compatibility_notice():
    page = (ROOT / "pages" / "2_Smartsheet_PO.py").read_text(encoding="utf-8")
    assert "compatibility page" in page.lower()
    assert "Return to Purchase Order Process Control" in page
    assert "render_inline_smartsheet_handoff" not in page
    assert "submit_po" not in page


def test_prefilled_link_uses_native_new_tab_control_and_manual_fallback_is_sandboxed():
    component = (ROOT / "app" / "smartsheet_ui.py").read_text(encoding="utf-8")
    assert 'link_label: str = "Open Smartsheet form ↗"' in component
    assert 'link_label: str = "Open Smartsheet in a new tab ↗"' in component
    assert 'referrerpolicy="no-referrer"' in component
    assert component.count("st.link_button(") == 1
    assert 'type="primary"' in component
    assert 'width="stretch"' in component
    assert component.count("st.iframe(") == 1
    assert "components.html(" not in component


def test_enfra_brand_and_responsive_mobile_controls_are_present():
    source = WEB_UI.read_text(encoding="utf-8")
    config = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")

    assert 'st.title("Purchase order")' in source
    assert '<p class="brand-kicker">ENFRA WORKFLOW</p>' not in source
    for color in ("#092B24", "#557F7F", "#D3E7E0", "#D3CCC4", "#D6EF4B"):
        assert color in source
    assert "font-family: Arial" in source
    assert "@media (max-width: 640px)" in source
    assert "@media (pointer: coarse)" in source
    assert "font-size: 16px !important" in source
    assert 'input, textarea, [role="combobox"]' in source
    assert "min-height: 44px" in source
    from app.web_ui import CUSTOM_CSS
    assert "safe-area-inset-left" in CUSTOM_CSS
    assert 'primaryColor = "#D6EF4B"' in config
    assert 'secondaryBackgroundColor = "#D3E7E0"' in config
    assert 'textColor = "#092B24"' in config


def test_tax_warning_is_prominent_but_not_a_confirmation_control():
    source = WEB_UI.read_text(encoding="utf-8")

    assert 'class="tax-alert" role="alert"' in source
    assert "tax_alert_message(" in source
    assert "TAX CHECK" in source
    assert "total_confirmed" not in source
    assert "quote includes taxes" not in source.lower()


def test_streamlit_runtime_security_controls_are_not_contradictory():
    config = (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8")

    assert "enableCORS = true" in config
    assert "enableCORS = false" not in config
    assert "enableXsrfProtection = true" in config


def test_render_blueprint_maps_every_populated_field_under_exact_live_labels():
    source = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert 'SMARTSHEET_URL_PREFILL_ENABLED\n        value: "true"' in source
    for mapping in (
        '"request_type":"REQUEST TYPE"',
        '"requester_name":"REQUESTER"',
        '"job_number":"JOB NUMBER"',
        '"site_location":"SITE NUMBER / LOCATION"',
        '"cost_code":"COST CODE"',
        '"object_account":"OBJECT ACCOUNT"',
        '"agreement_type":"AGREEMENT TYPE FOR PO"',
        '"original_po_number":"ORIGINAL PO NUMBER"',
        '"total":"PO/CO AMOUNT"',
        '"vendor":"VENDOR NAME"',
        '"contact_name":"VENDOR CONTACT NAME"',
        '"contact_email":"VENDOR CONTACT EMAIL"',
        '"description_of_work":"DESCRIPTION OF WORK"',
        '"asset_id":"ASSET ID"',
        '"dispatch_service_center":"DISPATCH WO TO SERVICE CENTER?"',
        '"instructions":"ADDITIONAL INFORMATION IF NEEDED"',
    ):
        assert mapping in source

    for forbidden in (
        "leave_request_completed",
        "po_number",
        "work_order_number",
        "send_copy_email",
    ):
        assert f'"{forbidden}":' not in source
    assert "ORIGIONAL PO NUMBER" not in source
