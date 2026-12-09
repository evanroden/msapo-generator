"""Explicit publication and reuse beside the existing chart editor."""
from dataclasses import asdict
import streamlit as st
from app import monthly_report_org_chart_defaults as charts
from app.monthly_report_editor import _signature
from app.monthly_report_ui_text import literal


def _queue(key, request):
    st.session_state[key]=request


def _publish_reasons(draft,checked,confirm):
    """Name every unmet publishing precondition; empty means publishable."""
    reasons=[]
    if draft.synthetic:
        reasons.append('Demonstration reports cannot publish chart defaults. Publish from a real contract report.')
    if not confirm:
        reasons.append('Check the confirmation above to enable publishing.')
    if not charts.eligible(checked):
        named=len(reasons)
        if checked.source=='Omit':
            reasons.append('Include this chart in the report before publishing it.')
        elif checked.ai_written or checked.ai_paragraphs:
            reasons.append('AI-written chart content cannot be published as a contract default.')
        elif checked.asset_hashes and checked.org_nodes:
            reasons.append('Choose either editable positions or one reviewed chart picture, not both.')
        elif not checked.asset_hashes and not checked.org_nodes:
            reasons.append('Add chart positions or a reviewed chart picture first.')
        else:
            from app.monthly_report_asset_review import pending_asset_indexes
            pending=pending_asset_indexes(checked)
            if pending:
                reasons.append(f'Review every chart picture first ({len(pending)} still need review).')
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
            reasons.append('Review this chart before publishing it.')
    elif not charts.source_pages_allowed(checked,draft.sources,draft.profile):
        reasons.append("Some chart pages come from sources that are not approved for this report's sites. Review the source pages first.")
    return reasons


def render_chart_defaults(draft,block,assets,prefix):
    from app.monthly_report_guided import _rich_text_scope
    scope=_signature((asdict(draft.profile),draft.period.key,draft.prepared_by,_rich_text_scope(prefix)))
    root=prefix+'_chart_defaults_'+scope
    request_key=prefix+'_chart_defaults_request'
    explicit=False
    try:
        state=charts.load_defaults(draft.profile.contract)
        request=st.session_state.pop(request_key,None)
        if request:
            if request.get('scope')!=scope or request.get('fingerprint')!=block.fingerprint:
                raise ValueError('This report or chart changed. Review it before trying again.')
            if request['action']=='use':
                block=charts.use_default(draft,block,assets,expected_revision=request['revision'],expected_fingerprint=request['fingerprint'])
                explicit=True
                st.success('Saved chart applied to this report only.')
            elif request['action']=='save':
                state=charts.save_default(draft,block,assets,scope=request['target'],expected_revision=request['revision'],expected_fingerprint=request['fingerprint'],confirmed=True)
                st.success('Chart saved for future reports. Existing reports are unchanged.')
            else:
                raise ValueError('Review the chart action again.')
    except (ValueError,OSError) as exc:
        st.warning(literal(exc))
        return block,explicit
    with st.expander('Saved charts for future reports'):
        st.caption('Contract: '+literal(draft.profile.contract)+'. Publishing is separate from saving this report.')
        item=charts.selected_default(draft.profile,state)
        if item:
            st.caption(('Site override' if item.site_key else 'Contract default')+f' · saved version {state.revision}')
        else:
            st.caption('No saved chart for this scope.')
        receipt={'scope':scope,'revision':state.revision,'fingerprint':block.fingerprint}
        token=_signature(receipt)
        if item:
            st.button('Use saved chart in this report',key=root+'_use_'+token,
                on_click=_queue,args=(request_key,dict(receipt,action='use')))
        options=['contract']+(['site'] if len(draft.profile.facilities)==1 else [])
        target=st.radio('Publish for',options,format_func=lambda v:'All sites in this contract' if v=='contract' else 'This site only',key=root+'_target')
        confirm=st.checkbox('Make this reviewed chart available to future reports in this scope',key=root+'_confirm_'+token+'_'+target)
        checked=charts.refresh_asset_source_context(block,draft.sources)
        reasons=_publish_reasons(draft,checked,confirm)
        st.button('Publish chart default',key=root+'_save_'+token+'_'+target,
            disabled=bool(reasons),
            on_click=_queue,args=(request_key,dict(receipt,action='save',target=target)))
        for reason in reasons:
            st.caption(reason)
    return block,explicit
