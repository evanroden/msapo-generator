// A typed date reaches Streamlit only when its input blurs. Clicking a button
// right after typing can run the click before that change is delivered, so the
// date is dropped. Blur the focused date input first, on button pointerdown and
// on Enter, so the change fires before the click handler. Generic for every
// date input; it reads and writes no values.
globalThis.ENFRADateCommit = {
    install(doc) {
        const dateInput = node => node?.closest?.('[data-testid="stDateInput"]') ? node : null;
        const focusedDate = () => {
            const active = doc.activeElement;
            return active && active.tagName === 'INPUT' ? dateInput(active) : null;
        };
        const inPopover = node => !!node?.closest?.('[data-baseweb="calendar"],[data-baseweb="popover"]');
        const onPointerDown = event => {
            const target = event.target;
            if (!target?.closest || inPopover(target)) return;
            if (!target.closest('button,[role="button"]')) return;
            const input = focusedDate();
            if (input && input !== target) input.blur();
        };
        const onKeyDown = event => {
            if (event.key !== 'Enter' || event.isComposing) return;
            const input = dateInput(event.target);
            if (!input || input.tagName !== 'INPUT') return;
            // After the native Enter handling has run.
            queueMicrotask(() => { if (doc.activeElement === input) input.blur(); });
        };
        const options = {capture: true, passive: true};
        doc.addEventListener('pointerdown', onPointerDown, options);
        doc.addEventListener('mousedown', onPointerDown, options);
        doc.addEventListener('keydown', onKeyDown, options);
        return () => {
            doc.removeEventListener('pointerdown', onPointerDown, options);
            doc.removeEventListener('mousedown', onPointerDown, options);
            doc.removeEventListener('keydown', onKeyDown, options);
        };
    },
};
