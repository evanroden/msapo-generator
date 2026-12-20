/* Protect the old Monthly page after the native picker commits a selection.
   The text in the combobox is a search until a native option is activated. */
if (!globalThis.ENFRAMonthlyPagedGuard) {
    const states = new WeakMap();
    const mark = '[data-epc-monthly-surface][data-epc-monthly-label]';
    const reject = '[data-epc-monthly-page-rejected]';
    const pager = '.st-key-monthly_page_navigation_top';
    const fresh = node => !node.closest('[data-stale=true], [data-epc-retired-monthly]');
    const navSelector = ':scope > [data-testid="stLayoutWrapper"]:has(> ' + pager + ')';
    const pendingAttr = 'data-epc-monthly-page-pending';
    // Keep the pending native choice across a Streamlit redraw of the same
    // report, even if the workspace container is replaced. Do not share it
    // across report identities or independent workflows.
    function install(root) {
        const app = root.closest('[data-testid="stMainBlockContainer"]') || root;
        const scope = root._epcWorkspace?.identity;
        let state = states.get(app);
        if (!state || state.scope !== scope) {
            state = {scope};
            states.set(app, state);
        }
        let disposed = false, pressed = null;
        const owned = new Set();
        function release() {
            root.removeAttribute(pendingAttr);
            for (const node of owned) node.removeAttribute('inert');
            owned.clear();
        }
        const rejection = () => [...app.querySelectorAll(reject)].find(fresh)?.dataset.epcMonthlyPageRejected;
        const surface = () => [...root.querySelectorAll(mark)].find(fresh);
        const picker = () => root.querySelector(pager + ' input[aria-label="Report page"]');
        const observeRejection = new MutationObserver(sync);
        function sync() {
            if (disposed || !root.isConnected || root.hasAttribute('data-epc-retired-monthly')) {
                release();
                return;
            }
            const request = state.request;
            if (!request) { observeRejection.disconnect(); release(); return; }
            const input = picker(), marker = surface(), rejected = rejection();
            if ((marker && marker.dataset.epcMonthlySurface !== request.page) ||
                    (rejected && request.rejected !== rejected)) state.request = null;
            if (state.request && !request.committed && input?.getAttribute('aria-expanded') === 'false' &&
                    input.value === request.label) request.committed = true;
            if (!state.request) observeRejection.disconnect();
            const nav = root.querySelector(navSelector);
            if (!state.request?.committed || !nav) { release(); return; }
            if (!root.hasAttribute(pendingAttr)) root.setAttribute(pendingAttr, '');
            const current = new Set();
            for (let node = nav.nextElementSibling; node; node = node.nextElementSibling) {
                current.add(node);
                if (!node.hasAttribute('inert')) { node.setAttribute('inert', ''); owned.add(node); }
            }
            for (const node of owned) if (!current.has(node)) {node.removeAttribute('inert'); owned.delete(node);}
        }
        function optionFor(input, option) {
            const list = option?.closest('[role=listbox]');
            return option?.matches('[role=option]:not([aria-disabled=true])') && list?.id &&
                list.id === input?.getAttribute('aria-controls') ? option : null;
        }
        function requestOption(option) {
            const marker = surface() || root.querySelector(mark);
            const label = option?.textContent.trim();
            if (!marker || !label || label === marker.dataset.epcMonthlyLabel || state.request?.committed) return;
            state.request = {page:marker.dataset.epcMonthlySurface, label, rejected:rejection(), committed:false};
            observeRejection.observe(app,{childList:true,subtree:true,attributes:true,
                attributeFilter:['data-epc-monthly-page-rejected','data-stale']});
            sync();
        }
        function observeInput(event) {
            if (!event.isTrusted || disposed || root.hasAttribute('data-epc-retired-monthly')) return;
            const input = picker();
            const option = optionFor(input, event.target?.closest?.('[role=option]'));
            if (event.type === 'pointerdown') {
                pressed = option && {option,id:event.pointerId};
                if (state.request && !state.request.committed) {state.request = null; sync();}
            } else if (event.type === 'pointercancel') {
                pressed = null;
            } else if (event.type === 'pointerup') {
                if (pressed?.option === option && pressed.id === event.pointerId) requestOption(option);
                pressed = null;
            } else if (event.type === 'click') {
                if (option) requestOption(option);
            } else if (event.type === 'keydown' && event.target === input) {
                if (state.request && !state.request.committed) {state.request = null; sync();}
                if (event.key === 'Enter' && !event.isComposing) {
                    const key = input.getAttribute('aria-activedescendant');
                    const highlighted = key && document.getElementById(key);
                    requestOption(optionFor(input, highlighted));
                }
            }
        }
        const events = ['pointerdown', 'pointerup', 'pointercancel', 'click', 'keydown'];
        const observer = new MutationObserver(sync);
        observer.observe(root, {childList:true, subtree:true, attributes:true,
            attributeFilter:['value','aria-expanded','data-stale','data-epc-monthly-surface',
                'data-epc-monthly-label','data-epc-retired-monthly']});
        if (state.request) observeRejection.observe(app,{childList:true,subtree:true,attributes:true,
            attributeFilter:['data-epc-monthly-page-rejected','data-stale']});
        for (const event of events) document.addEventListener(event,observeInput,true);
        sync();
        return () => {
            disposed = true;
            observer.disconnect();
            observeRejection.disconnect();
            for (const event of events) document.removeEventListener(event,observeInput,true);
            release();
        };
    }
    globalThis.ENFRAMonthlyPagedGuard = {install};
}
