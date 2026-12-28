"""Explicit contract-default actions beside the existing report procedure editor."""
from dataclasses import asdict, replace

import streamlit as st

from app import monthly_report_workflow_standards as workflows
from app.monthly_report_editor import _signature
from app.monthly_report_ui_text import literal


def _queue(key, request):
    st.session_state[key] = request


def _save_reasons(draft, block):
    """Name every unmet contract-default precondition; empty means saveable."""
    reasons = []
    if draft.synthetic:
        reasons.append("Demonstration reports cannot save contract defaults. Save from a real contract report.")
    checked = workflows.refresh_asset_source_context(block, draft.sources)
    if not workflows._eligible(checked):
        named = len(reasons)
        if checked.source == "Omit":
            reasons.append("Include this procedure in the report before saving it as the contract default.")
        elif checked.ai_written or checked.ai_paragraphs:
            reasons.append("AI-written procedure content cannot be saved as a contract default.")
        elif not checked.asset_hashes:
            reasons.append("Upload the procedure pictures above first.")
        else:
            from app.monthly_report_asset_review import pending_asset_indexes
            pending = pending_asset_indexes(checked)
            if pending:
                reasons.append(f"Review every procedure picture first ({len(pending)} still need review).")
        if len(reasons) == named:
            reasons.append("Review this procedure before saving it as the contract default.")
    elif not workflows.source_pages_allowed(block, draft.sources, draft.profile):
        reasons.append("Some procedure pages come from sources that are not approved for this report's sites. Review the source pages first.")
    return reasons


def render_contract_procedure(draft, block, assets, prefix):
    """Return (report block, explicit inclusion); passive rendering never saves."""
    from app.monthly_report_guided import _rich_text_scope
    scope = _signature((asdict(draft.profile), draft.period.key, _rich_text_scope(prefix)))
    root = prefix + "_contract_procedure_" + block.key + "_" + scope
    request_key = prefix + "_contract_procedure_request"
    request = st.session_state.pop(request_key, None)
    explicit = False
    try:
        state = workflows.load_standards(draft.profile.contract)
        if request:
            if (request.get("scope") != scope or request.get("key") != block.key
                    or request.get("fingerprint") != block.fingerprint):
                raise ValueError("This report or procedure changed. Review the current pages before trying again.")
            action = request.get("action")
            if action == "save":
                values = {value.key: value for value in draft.blocks}
                values[block.key] = block
                state = workflows.save_standard(replace(draft, blocks=tuple(values.values())), block, assets,
                    expected_revision=request["revision"], expected_fingerprint=request["fingerprint"], confirmed=True)
                st.success("Contract default saved. Other contracts and saved report versions are unchanged.")
            elif action == "use":
                block = workflows.use_standard(draft, block, assets,
                    expected_revision=request["revision"], expected_fingerprint=request["fingerprint"])
                explicit = True
                st.success("Contract procedure included in this report. Notes and contacts are unchanged.")
            elif action == "adopt":
                state = workflows.adopt_legacy(draft, block.key,
                    expected_revision=request["revision"],
                    expected_legacy_fingerprint=request["legacy_fingerprint"], confirmed=True,
                    expected_legacy_receipt=request.get("legacy_receipt"))
                st.success("Legacy procedure adopted for this contract only. Existing report pages are unchanged.")
            elif action == "recover":
                if draft.synthetic or request.get("draft") != draft.fingerprint:
                    raise ValueError("This report changed. Review the earlier procedure again.")
                from app.monthly_report_workflow_recovery import save_candidate
                state = save_candidate(draft.profile.contract, block.key, request.get("candidate"),
                    actor=draft.prepared_by, expected_revision=request.get("revision"))
                try:
                    # Use precisely the version just saved. A competing
                    # contract update cannot silently supply other pictures.
                    block = workflows.use_standard(draft, block, assets,
                        expected_revision=state.revision, expected_fingerprint=request["fingerprint"])
                except (ValueError, OSError) as exc:
                    st.warning("The earlier procedure was saved as a contract default, but could not be added "
                               "to this report. " + literal(exc))
                    state = workflows.load_standards(draft.profile.contract)
                else:
                    explicit = True
                    st.session_state.pop(root + "_earlier_search", None)
                    st.session_state.pop(root + "_earlier_choice", None)
                    st.success("Procedure added to this report and saved as a contract default. "
                               "Notes and contacts are unchanged.")
            elif action == "automatic":
                from app.monthly_report_workflow_auto_policy import set_enabled
                policy = set_enabled(draft.profile.contract, request.get("enabled"),
                                     actor=draft.prepared_by, expected_revision=request.get("policy_revision"),
                                     confirmed=True, baseline_period=draft.period.key)
                st.success("Automatic updates " + ("enabled" if policy.enabled else "paused") + " for this contract.")
            else:
                raise ValueError("Review the current procedure action again.")
    except (ValueError, OSError) as exc:
        st.warning(literal(exc))
        # Show a freshly loaded state after a stale-version action, but do not
        # automatically retry the rejected action or rewrite the report.
        try:
            state = workflows.load_standards(draft.profile.contract)
        except (ValueError, OSError):
            return block, explicit

    item = next((item for item in state.workflows if item.key == block.key), None)
    st.caption("Contract: " + literal(draft.profile.contract))
    if item:
        st.caption(f"Saved default · version {state.revision} · source "
                   + literal(item.origin_profile) + " · " + literal(item.saved_at.split("T")[0]))
    else:
        st.caption("No approved default for this contract. Upload and review its procedure above.")
    if block.asset_hashes:
        st.caption("Times shown in a procedure are for reference only. This tool does not check them.")
    st.caption("Saving a shared report can fill a missing default with reviewed pictures. "
               "Use Replace contract default to change an existing one for future reports.")
    receipt = {"scope": scope, "key": block.key, "fingerprint": block.fingerprint,
               "revision": state.revision}
    identity = _signature(receipt)
    if block.key == "business_hours_workflow" and not draft.synthetic:
        try:
            from app.monthly_report_workflow_auto_policy import load as load_auto_policy
            policy = load_auto_policy(draft.profile.contract)
            st.caption("Automatic updates from matching starting reports: " + ("On" if policy.enabled else "Off"))
            st.button("Pause automatic workflow updates" if policy.enabled else "Enable automatic workflow updates",
                      key=root + "_automatic_" + str(policy.revision),
                      help="Recognize explicitly titled daytime and after-hours diagrams in a matching starting report and save updates for this contract.",
                      on_click=_queue, args=(request_key, dict(receipt, action="automatic",
                          enabled=not policy.enabled, policy_revision=policy.revision)))
        except (ValueError, OSError) as exc:
            st.warning("Automatic workflow settings are unavailable: " + literal(exc))
    if item:
        st.button("Use contract default in this report", key=root + "_use_" + identity,
                  help="Replace only this procedure's pictures. Keep report notes, contacts and other sections.",
                  on_click=_queue, args=(request_key, dict(receipt, action="use")))
    reasons = _save_reasons(draft, block)
    st.button("Replace contract default" if item else "Save as contract default",
              key=root + "_save_" + identity,
              disabled=bool(reasons),
              help="Publish these reviewed procedure pictures only for this contract. Existing reports stay pinned.",
              on_click=_queue, args=(request_key, dict(receipt, action="save")))
    for reason in reasons:
        st.caption(reason)
    if not draft.synthetic:
        from app.monthly_report_workflow_recovery_ui import render_recovery
        render_recovery(draft, block, state.revision, bool(item), root,
                        request_key=request_key, scope=scope)
    if not item and not draft.synthetic:
        try:
            legacy = workflows.legacy_candidate(draft.profile.contract, block.key)
            if legacy:
                with st.expander("Review legacy procedure for this contract"):
                    st.caption("Recorded source contract: " + literal(legacy.origin_contract)
                               + " · profile: " + literal(legacy.origin_profile))
                    st.caption("Review this saved artifact for this contract before adopting. Historical pinned procedures "
                               "do not retain original source-page links; adoption does not validate that lost history. "
                               "The legacy original and saved reports remain unchanged.")
                    legacy_receipt = workflows.legacy_review_receipt(legacy)
                    review_key = root + "_legacy_" + legacy_receipt
                    if st.button("Preview legacy procedure", key=review_key + "_preview"):
                        st.session_state[review_key] = True
                    if st.session_state.get(review_key):
                        refs = legacy.block.asset_hashes
                        page = (int(st.number_input("Legacy procedure page", min_value=1, max_value=len(refs),
                                                     value=1, key=review_key + "_page")) - 1 if len(refs) > 1 else 0)
                        st.image(workflows.read_asset(refs[page]), width="stretch",
                                 caption=f"Legacy procedure · page {page + 1} of {len(refs)}")
                    st.button("Adopt legacy procedure for this contract", key=review_key + "_adopt_" + identity,
                              disabled=not st.session_state.get(review_key),
                              on_click=_queue, args=(request_key, dict(receipt, action="adopt",
                                  legacy_fingerprint=legacy.block.fingerprint, legacy_receipt=legacy_receipt)))
        except (ValueError, OSError) as exc:
            st.warning("Legacy procedure is unavailable; existing originals were retained. " + literal(exc))
    return block, explicit
