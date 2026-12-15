/* Paged Monthly editor (monthly_report_paged_editor.py) and the paged Purchase
   order and Expense forms (form_pages.py). Installed once.
   1. A "#report-section-<key>" link to a section that is not the open page
      presses that page's hidden native button, so review and help links
      still reach their section.
   2. When the server opens a new page it renders a one-time marker; the
      editor scroll returns to the top so the new page starts at its title.
   Nothing observes the page between navigations: a short check starts only
   after a page control is used, so ordinary reruns pay nothing. */
if (!globalThis.ENFRAMonthlyPageJump) {
    const monthlyRoots = '.st-key-epc_workspace_monthly';
    function claimWorkspace(app, candidate, serial) {
        const prior = app._epcPagedMonthlyOwner;
        if (prior?.node?.isConnected && prior.node !== candidate && prior.serial > serial) {
            candidate.setAttribute('data-epc-retired-monthly', '');
            return false;
        }
        app._epcPagedMonthlyOwner = {node:candidate, serial};
        candidate.removeAttribute('data-epc-retired-monthly');
        for (const root of app.querySelectorAll(monthlyRoots)) {
            if (root === candidate) continue;
            root.setAttribute('data-epc-retired-monthly', '');
            // Stop the parked browser adapter observing scroll/preview work.
            root._epcWorkspace?.cleanup?.();
        }
        return true;
    }
    globalThis.ENFRAMonthlyPageJump = {claimWorkspace};
    const current = node => !node.closest('[data-stale="true"], [inert], [data-epc-retired-monthly]');
    let opened = '';
    let timer = 0;
    let destination = '';
    let priorNonce = '';
    const pageMarker = () => [...document.querySelectorAll('[data-epc-page-open]')].find(current);
    const currentAnchor = id => [...document.querySelectorAll('[id="' + id + '"]')]
        .filter(current);
    const settle = () => {
        const marker = pageMarker();
        const nonce = marker?.dataset?.epcPageOpen || '';
        if (!nonce || nonce === opened || nonce === priorNonce || marker.closest('[data-stale="true"]')) return false;
        const targets = destination ? currentAnchor(destination) : [];
        if (destination && targets.length !== 1) return false;
        opened = nonce;
        const scrollport = marker.closest('[data-testid="stMain"]');
        if (marker.closest('.st-key-epc_workspace_monthly')) {
            // Setup and the active editor are separate surfaces. Keep the new
            // editor at the top of the working viewport, not below setup.
            const workspace = marker.closest('.st-key-epc_workspace_monthly');
            workspace.scrollIntoView({block:'start',behavior:'instant'});
        } else {
            if (scrollport) scrollport.scrollTop = 0;
            globalThis.scrollTo?.(0, 0);
        }
        if (targets.length === 1) {
            targets[0].setAttribute('tabindex', '-1');
            targets[0].focus({preventScroll:true});
            targets[0].scrollIntoView({block:'start',behavior:'instant'});
        }
        destination = '';
        return true;
    };
    const watch = (anchor = '') => {
        destination = anchor;
        // A picker click can happen while its previous page marker is still
        // mounted. Scrolling on that old marker moves the open option list.
        priorNonce = pageMarker()?.dataset?.epcPageOpen || '';
        clearInterval(timer);
        let checks = 0;
        timer = setInterval(() => {
            if (settle() || ++checks > 150) { clearInterval(timer); destination = ''; }
        }, 100);
    };
    const pageControl = target => target?.closest?.(
        '[class*="st-key-monthly_page_navigation_"], .st-key-monthly_workflow_actions, [class*="st-key-form_page_navigation_"], ' +
        '[role="listbox"], [role="option"]');
    document.addEventListener('keydown', event => {
        if (event.key === 'Enter' && pageControl(event.target)) watch();
    }, true);
    document.addEventListener('click', event => {
        if (pageControl(event.target)) watch();
        if (event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
        const link = event.target?.closest?.('a[href^="#report-section-"], a[href="#monthly-step-sources"], a[href="#monthly-step-sections"], a[href="#report-review"]');
        if (!link) return;
        const href = link.getAttribute('href') || '';
        const anchor = href.slice(1);
        const match = /^#report-section-([a-z_]+)$/.exec(href);
        const key = match?.[1] || ({'monthly-step-sources':'sources',
            'monthly-step-sections':'cover','report-review':'report_review'})[anchor];
        if (!key || (anchor !== "monthly-step-sections" && currentAnchor(anchor).length)) return;
        // The source manager reuses the Review href for a Water-page return.
        // Do not replace that distinct local return path.
        if (link.classList.contains('enfra-source-review-return') &&
            link.textContent.trim().toLowerCase() !== 'return to review') return;
        const buttons = [...document.querySelectorAll('.st-key-monthly_page_jump_' + key + ' button')]
            .filter(current);
        const button = buttons.length === 1 ? buttons[0] : null;
        if (!button || button.disabled) return;
        event.preventDefault();
        event.stopPropagation();
        watch(anchor === 'monthly-step-sections' ? '' : anchor);
        button.click();
    }, true);
}
