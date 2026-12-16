"""Generate new artifacts from one already-readable immutable shared version.

This is not restoration and does not reuse a live editor or its draft assets.
The caller is the existing shared history surface. It must finish its existing
access gates and select a version there before rendering these controls.
"""
from hashlib import sha256
from secrets import token_urlsafe

from app import monthly_report_library as library
from app.monthly_report_checks import preflight
from app.monthly_report_docx import generate_report


def scope(draft):
    return (draft.profile.contract, draft.profile.key,
            tuple(sorted(site.key for site in draft.profile.facilities)), draft.period.key)


def render_candidate(draft):
    """Freeze the same report projection used by the ordinary generator."""
    from app.monthly_report_text_cleanup import clean_draft
    from app.monthly_report_asset_site_scope import scope_asset_tables_to_report
    return scope_asset_tables_to_report(clean_draft(draft)[0])


def export_reviewed_snapshot(current, saved, *, acknowledged_fingerprint='', owner):
    """Use exact saved content and verified library assets; never save or adopt it."""
    if not current.prepared_by.strip() or type(saved.revision) is not int or saved.revision < 1:
        raise ValueError('Open an available version in shared report history first.')
    if not owner or scope(current) != scope(saved.draft):
        raise ValueError('That saved version belongs to different report sites or month.')
    d = saved.draft
    contract, key, _, _ = scope(d)

    def require_current_version():
        try:
            found = library.load_snapshot_version(contract, key, d.period, saved.revision)
        except (ValueError, OSError) as exc:
            raise ValueError('The saved version is unavailable. Select it again before exporting.') from exc
        if found != saved:
            raise ValueError('The saved version changed. Select it again before exporting.')

    require_current_version()
    blockers = [item.message for item in preflight(d) if item.blocking]
    if blockers:
        raise ValueError(' '.join(blockers))
    candidate = render_candidate(d)
    package = generate_report(
        candidate, acknowledged_fingerprint=acknowledged_fingerprint, reuse_owner=owner,
        asset_loader=lambda ref: library.read_asset(contract, key, ref),
    )
    require_current_version()
    return package


def _retire(st, active, *, keep_active=False):
    if active is None:
        return
    from app.monthly_report_output_ui import discard_current_session_pdf_preview
    prefix, session_scope = active[:2]
    discard_current_session_pdf_preview(prefix, session_scope)
    st.session_state.pop(prefix + '_package', None)
    st.session_state.pop(prefix + '_last_created_output', None)
    if not keep_active and st.session_state.get('_monthly_private_export_active') == active:
        st.session_state.pop('_monthly_private_export_active', None)


def retire_inactive_export(st, *, selected=None):
    active = st.session_state.get('_monthly_private_export_active')
    if active and active[2] != selected:
        _retire(st, active)


def prepare_private_export(st, current, saved, prefix):
    if scope(current) != scope(saved.draft):
        retire_inactive_export(st)
        return None
    identity = (scope(saved.draft), saved.revision, saved.draft.fingerprint)
    retire_inactive_export(st, selected=identity)
    active = st.session_state.get('_monthly_private_export_active')
    if active is None:
        active = (prefix + '_private_export', token_urlsafe(24), identity)
        st.session_state['_monthly_private_export_active'] = active
    return active


def render_private_export(st, current, saved, active):
    # Late callbacks must not retake the scope after another version is selected.
    if active is None or st.session_state.get('_monthly_private_export_active') != active:
        return
    identity = (scope(saved.draft), saved.revision, saved.draft.fingerprint)
    if active[2] != identity or scope(current) != scope(saved.draft) or not current.prepared_by.strip():
        return
    from app.monthly_report_output_ui import (MAX_INLINE_FINAL_PDF_BYTES,
        render_current_session_pdf_preview, replace_current_session_pdf_package)
    try:
        d = render_candidate(saved.draft)
    except (ValueError, OSError) as exc:
        st.error(str(exc))
        return
    output_prefix, owner = active[:2]
    with st.expander('Export this saved version without saving'):
        st.caption('Creates new Word and PDF files from this saved version. Does not restore it, change the open draft, or save a new shared version.')
        checks = list(preflight(saved.draft))
        for check in preflight(d):
            if check not in checks:
                checks.append(check)
        for check in checks:
            (st.error if check.blocking else st.warning)(check.message)
        warnings_ok = (not any(not check.blocking for check in checks) or
                       st.checkbox('I checked these warnings for this saved version', key=owner + '_warnings'))
        if st.button('Create private Word and PDF', key=owner + '_create',
                     disabled=not warnings_ok or any(check.blocking for check in checks)):
            if st.session_state.get('_monthly_private_export_active') != active:
                return
            _retire(st, active, keep_active=True)
            try:
                package = export_reviewed_snapshot(current, saved,
                    acknowledged_fingerprint=d.fingerprint, owner=owner)
                if st.session_state.get('_monthly_private_export_active') != active:
                    return  # A later selection retired this run while it was rendering.
                if package.fingerprint != d.fingerprint:
                    raise ValueError('The saved version needs to be reviewed again before it can be exported.')
                replace_current_session_pdf_package(output_prefix, owner, package)
            except (ValueError, OSError) as exc:
                st.error(str(exc))
        package = st.session_state.get(output_prefix + '_package')
        if package is not None and package.fingerprint == d.fingerprint:
            st.download_button('Download private Word', package.docx, package.docx_name,
                mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                key=owner + '_word', on_click='ignore')
            if package.pdf:
                st.download_button('Download private PDF', package.pdf, package.pdf_name,
                    mime='application/pdf', key=owner + '_pdf', on_click='ignore')
                st.caption('PDF SHA-256: ' + sha256(package.pdf).hexdigest())
                if len(package.pdf) <= MAX_INLINE_FINAL_PDF_BYTES:
                    render_current_session_pdf_preview(package, d, output_prefix, session_scope=owner,
                                                       heading='Final PDF · selected saved version')
                else:
                    st.caption('This PDF exceeds the exact in-app preview limit. Download opens the full PDF.')
            elif package.pdf_error:
                st.warning(package.pdf_error)
