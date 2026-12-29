"""Explicit publication and reuse beside the existing chart and contact page editors."""
from dataclasses import asdict
import streamlit as st
from app import monthly_report_org_chart_defaults as charts
from app.monthly_report_editor import _signature
from app.monthly_report_ui_text import literal


_NAMES={'org_chart':'chart','contact_matrix':'contact page'}


def _queue(key, request):
    st.session_state[key]=request


def _publish_reasons(draft,checked,confirm):
    """Name every unmet publishing precondition; empty means publishable."""
    name=_NAMES[checked.key]
    reasons=[]
    if draft.synthetic:
        reasons.append(f'Demonstration reports cannot publish {name} defaults. Publish from a real contract report.')
    if not confirm:
        reasons.append('Check the confirmation above to enable publishing.')
    if not charts.eligible(checked,checked.key):
        named=len(reasons)
        if checked.source=='Omit':
            reasons.append(f'Include this {name} in the report before publishing it.')
        elif checked.ai_written or checked.ai_paragraphs:
            reasons.append(f'AI-written {name} content cannot be published as a contract default.')
        elif checked.asset_hashes and checked.org_nodes:
            reasons.append('Choose either editable positions or one reviewed chart picture, not both.')
        elif not checked.asset_hashes and not checked.org_nodes:
            reasons.append('Add chart positions or a reviewed chart picture first.' if name=='chart'
                           else f'Add a {name} picture first.')
        else:
            from app.monthly_report_asset_review import pending_asset_indexes
            pending=pending_asset_indexes(checked)
            if pending:
                reasons.append(f'Review every {name} picture first ({len(pending)} still need review).')
            elif checked.org_nodes:
                from app.monthly_report_visuals import org_chart_problem, validate_org
                problem=org_chart_problem(checked.org_nodes)
                if problem:
                    reasons.append(problem)
                else:
                    try:
                        validate_org(checked.org_nodes)
                    except ValueError as exc:
                        reasons.append(str(exc))
        if len(reasons)==named:
            reasons.append(f'Review this {name} before publishing it.')
    elif not charts.source_pages_allowed(checked,draft.sources,draft.profile):
        reasons.append(f"Some {name} pages come from sources that are not approved for this report's sites. Review the source pages first.")
    return reasons


def render_chart_defaults(draft,block,assets,prefix):
    """The contract's saved organization chart, or its saved contact page, beside that part's editor."""
    from app.monthly_report_guided import _rich_text_scope
    key,name=block.key,_NAMES[block.key]
    scope=_signature((asdict(draft.profile),draft.period.key,draft.prepared_by,_rich_text_scope(prefix)))
    panel=prefix+('_chart_defaults_' if key=='org_chart' else '_'+key+'_defaults_')
    root=panel+scope
    request_key=panel+'request'
    explicit=False
    try:
        state=charts.load_defaults(draft.profile.contract,key)
        request=st.session_state.pop(request_key,None)
        if request:
            if request.get('scope')!=scope or request.get('fingerprint')!=block.fingerprint:
                raise ValueError(f'This report or {name} changed. Review it before trying again.')
            if request['action']=='use':
                block=charts.use_default(draft,block,assets,expected_revision=request['revision'],expected_fingerprint=request['fingerprint'],key=key)
                explicit=True
                st.success(f'Saved {name} applied to this report only.')
            elif request['action']=='save':
                state=charts.save_default(draft,block,assets,scope=request['target'],expected_revision=request['revision'],expected_fingerprint=request['fingerprint'],confirmed=True,key=key)
                st.success(f'{name.capitalize()} saved for future reports. Existing reports are unchanged.')
            else:
                raise ValueError(f'Review the {name} action again.')
    except (ValueError,OSError) as exc:
        st.warning(literal(exc))
        return block,explicit
    with st.expander(f'Saved {name}s for future reports'):
        st.caption('Contract: '+literal(draft.profile.contract)+f'. An approved {name} is saved for all sites and future reports when this report is saved.')
        item=charts.selected_default(draft.profile,state)
        if item:
            st.caption(('Site override' if item.site_key else 'Contract default')+f' · saved version {state.revision}')
        else:
            st.caption(f'No saved {name} for this scope.')
        receipt={'scope':scope,'revision':state.revision,'fingerprint':block.fingerprint}
        token=_signature(receipt)
        if item:
            st.button(f'Use saved {name} in this report',key=root+'_use_'+token,
                on_click=_queue,args=(request_key,dict(receipt,action='use')))
        target='contract'
        confirm=st.checkbox(f'Make this reviewed {name} available to all sites and future reports in this contract',key=root+'_confirm_'+token+'_'+target)
        checked=charts.refresh_asset_source_context(block,draft.sources)
        reasons=_publish_reasons(draft,checked,confirm)
        st.button(f'Publish {name} default',key=root+'_save_'+token+'_'+target,
            disabled=bool(reasons),
            on_click=_queue,args=(request_key,dict(receipt,action='save',target=target)))
        for reason in reasons:
            st.caption(reason)
    return block,explicit
