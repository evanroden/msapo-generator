/* Keep the last Monthly page visible while its native save/navigation finishes.
   This guards presentation only; the server remains the owner of edits. */
if (!globalThis.ENFRAMonthlyPagedGuard) {
    function install(root) {
        let disposed = false, frame = null, lastLabel = '';
        const owned = new Set();
        function release() {
            for (const node of owned) node.removeAttribute('inert');
            owned.clear();
        }
        function sync() {
            frame = null;
            if (disposed || !root.isConnected || root.hasAttribute('data-epc-retired-monthly')) {
                release();
                return;
            }
            const markers = [...root.querySelectorAll('[data-epc-monthly-surface][data-epc-monthly-label]')];
            const marker = markers.find(node => !node.closest('[data-stale=true]')) || markers[markers.length - 1];
            if (marker) lastLabel = marker.dataset.epcMonthlyLabel || lastLabel;
            const picker = root.querySelector('.st-key-monthly_page_navigation_top input[aria-label="Report page"]');
            const nav = root.querySelector(':scope > [data-testid="stLayoutWrapper"]:has(> .st-key-monthly_page_navigation_top)');
            const busy = lastLabel && picker && nav && picker.value && picker.value !== lastLabel;
            if (!busy) { release(); return; }
            const current = new Set();
            for (let node = nav.nextElementSibling; node; node = node.nextElementSibling) {
                current.add(node);
                if (!node.hasAttribute('inert')) { node.setAttribute('inert', ''); owned.add(node); }
            }
            for (const node of owned) if (!current.has(node)) {node.removeAttribute('inert'); owned.delete(node);}
        }
        function schedule() {
            if (!disposed && frame === null) frame = requestAnimationFrame(sync);
        }
        const observer = new MutationObserver(schedule);
        observer.observe(root, {childList:true, subtree:true, attributes:true,
            attributeFilter:['value', 'data-stale', 'data-epc-monthly-label', 'data-epc-retired-monthly']});
        root.addEventListener('input', schedule, true);
        root.addEventListener('change', schedule, true);
        schedule();
        return () => {
            disposed = true;
            observer.disconnect();
            root.removeEventListener('input', schedule, true);
            root.removeEventListener('change', schedule, true);
            if (frame !== null) cancelAnimationFrame(frame);
            release();
        };
    }
    globalThis.ENFRAMonthlyPagedGuard = {install};
}
