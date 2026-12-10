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
            // The date field's own controls (Clear value) act on the field; blurring
            // first would reopen its calendar and swallow the next click.
            if (!target?.closest || inPopover(target) || target.closest('[data-testid="stDateInput"]')) return;
            if (!target.closest('button,[role="button"]')) return;
            const input = focusedDate();
            if (input && input !== target) input.blur();
        };
        const onCalendarMouseDown = event => {
            // The native click selects the day. Don't let mouse focus move to
            // the day node that selection removes: its disappearance would
            // leave focus on the body, and Clear's native refocus would reopen
            // the calendar. Keyboard navigation still focuses the days normally.
            if (event.button !== 0 || !focusedDate()) return;
            const day = event.target?.closest?.('[role="gridcell"]');
            if (day?.closest?.('[data-baseweb="calendar"]')) event.preventDefault();
        };
        const onInputClick = event => {
            // With focus retained after a mouse day pick, a plain click no
            // longer fires focus, and the native calendar opens only on focus.
            // Re-fire focus so a click still opens the calendar.
            const input = dateInput(event.target);
            if (!input || input.tagName !== 'INPUT') return;
            if (doc.activeElement !== input || doc.querySelector?.('[data-baseweb="calendar"]')) return;
            input.blur();
            input.focus();
        };
        const onKeyDown = event => {
            if (event.key !== 'Enter' || event.isComposing) return;
            const input = dateInput(event.target);
            if (!input || input.tagName !== 'INPUT') return;
            // After the native Enter handling has run.
            queueMicrotask(() => { if (doc.activeElement === input) input.blur(); });
        };
        // An open calendar sits above the form and swallows the first click
        // meant for a button. Once a full date is typed, the calendar has no
        // choice left to make: blur commits the typed value and dismisses it,
        // so the next click lands where it was aimed.
        const completeDate = /^\d{4}-\d{2}-\d{2}$/;
        const onInput = event => {
            if (event.isComposing) return;
            const input = dateInput(event.target);
            if (!input || input.tagName !== 'INPUT' || !completeDate.test(input.value || '')) return;
            if (!doc.querySelector?.('[data-baseweb="calendar"]')) return;
            queueMicrotask(() => { if (doc.activeElement === input) input.blur(); });
        };
        const options = {capture: true, passive: true};
        doc.addEventListener('pointerdown', onPointerDown, options);
        doc.addEventListener('mousedown', onPointerDown, options);
        doc.addEventListener('mousedown', onCalendarMouseDown, true);
        doc.addEventListener('click', onInputClick, true);
        doc.addEventListener('keydown', onKeyDown, options);
        doc.addEventListener('input', onInput, options);
        return () => {
            doc.removeEventListener('pointerdown', onPointerDown, options);
            doc.removeEventListener('mousedown', onPointerDown, options);
            doc.removeEventListener('mousedown', onCalendarMouseDown, true);
            doc.removeEventListener('click', onInputClick, true);
            doc.removeEventListener('keydown', onKeyDown, options);
            doc.removeEventListener('input', onInput, options);
        };
    },
};
