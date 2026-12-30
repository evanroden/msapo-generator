// Streamlit takes typed text when its field is left. While the connection is
// down every field is disabled, and a field that loses its focus that way may
// never hand over what was typed just before: a one-line or number field then
// shows the new value while the server keeps the old one, even after the next
// press. Keep such a field pending, and once it can be used again repeat its
// own "left the field" event, so the text goes out over the new connection.
// Generic for every typed field; it reads and writes no values.
if (!globalThis.ENFRAPendingText) {
    const typed = '[data-testid="stTextInput"] input,[data-testid="stTextArea"] textarea,' +
        '[data-testid="stNumberInput"] input';
    // Outlives a redraw of the workspace that owns the listeners below.
    let pending = null;
    globalThis.ENFRAPendingText = {
        install(doc) {
            const usable = new MutationObserver(deliver);
            const connectionDown = () => {
                const state = doc.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-connection-state');
                return Boolean(state) && state !== 'CONNECTED';
            };
            function keep(field) {
                usable.disconnect();
                pending = field;
                if (field) usable.observe(field, {attributes:true, attributeFilter:['disabled']});
            }
            function deliver() {
                const field = pending;
                if (!field || field.disabled) return;
                if (!field.isConnected) { keep(null); return; }
                // A browser that kept the focus here still sends the real event
                // when the reader leaves; only a field left meanwhile needs it.
                if (doc.activeElement === field) return;
                keep(null);
                field.dispatchEvent(new FocusEvent('focusout', {bubbles:true}));
            }
            const onInput = event => {
                if (event.target !== pending && event.target?.matches?.(typed)) keep(event.target);
            };
            const onFocusOut = event => {
                if (event.target !== pending) return;
                if (!pending.disabled) keep(null); // left normally: Streamlit takes the text now
                // Taken now, the text would only be noted in the browser: the
                // message to the server is dropped and nothing repeats it.
                else if (connectionDown()) event.stopPropagation();
            };
            doc.addEventListener('input', onInput, true);
            doc.addEventListener('focusout', onFocusOut, true);
            keep(pending);
            deliver(); // it may have become usable while no listener was there
            return () => {
                usable.disconnect();
                doc.removeEventListener('input', onInput, true);
                doc.removeEventListener('focusout', onFocusOut, true);
            };
        },
    };
}
