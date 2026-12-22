"""Bounded, read-only browser evidence for the synthetic preview journey.

The synthetic harness invokes this only after an existing assertion fails.
Never collect report fields, fingerprints, DOM text, URLs, or source bytes.
"""

# The preview renderer uses an open shadow root. Restrict the traversal to the
# existing Activity pair and report booleans/counts rather than document data.
SCRIPT = r"""oldGeneration => {
    let inspected = 0, truncated = false;
    const deep = (root, selector) => {
        if (!root || truncated) return [];
        const result = [...root.querySelectorAll(selector)].slice(0, 2);
        for (const node of root.querySelectorAll('*')) {
            if (++inspected > 4096) { truncated = true; break; }
            if (node.shadowRoot) result.push(...deep(node.shadowRoot, selector));
            if (result.length > 1) return result.slice(0, 2);
        }
        return result;
    };
    const app = document.querySelector('[data-testid="stApp"]');
    const pair = document.querySelector('.st-key-epc_pair_monthly_activity');
    const workspace = pair?.closest('[class*="st-key-epc_workspace_"]') || null;
    const markers = workspace ? [...workspace.querySelectorAll('[data-epc-monthly-surface]')]
        .filter(node => !node.closest('[data-stale="true"]')) : [];
    const panels = deep(pair, '.report-preview');
    const panel = panels.length === 1 && !truncated ? panels[0] : null;
    const state = panel?._previewState || {};
    let layout = null;
    try {
        const parsed = JSON.parse(state.layout);
        if (Array.isArray(parsed) && parsed.length === 5 && Array.isArray(parsed[2]) &&
            typeof parsed[3] === 'boolean' && typeof parsed[4] === 'boolean') layout = parsed;
    } catch (_) {}
    const gate = app && window.__enfraPreviewNativeEditGates?.get(app);
    const run = app?.getAttribute('data-test-script-state');
    const count = value => Number.isSafeInteger(value) && value >= 0 ? Math.min(value, 1000000) : null;
    const images = panel ? [...panel.querySelectorAll('img')] : [];
    const status = panel?.querySelector('.report-preview-status')?.textContent || '';
    const statusKind = /^Current · [1-9]/.test(status) ? 'current' :
        status.startsWith('Showing older preview') ? 'older' :
        status.startsWith('Waiting for capacity') ? 'capacity_wait' :
        status.startsWith('Updating preview') ? 'updating' :
        status.startsWith('Preview unavailable') ? 'unavailable' :
        status.startsWith('Preview request interrupted') ? 'interrupted' :
        status ? 'other' : 'empty';
    const box = panel?.getBoundingClientRect();
    const visible = Boolean(box && box.width > 0 && box.height > 0 &&
        box.right > 0 && box.bottom > 0 && box.left < innerWidth && box.top < innerHeight);
    return {
        available: true,
        app_mounted: Boolean(app),
        app_run_state: ['running', 'notRunning', 'compilationError'].includes(run) ? run : 'unknown',
        document_visible: document.visibilityState === 'visible',
        activity_pair_mounted: Boolean(pair),
        workspace_mounted: Boolean(workspace),
        active_marker_count: Math.min(markers.length, 3),
        activity_owns_surface: markers.length === 1 && markers[0].dataset.epcMonthlySurface === 'activity',
        preview_panel_count: panels.length,
        scan_truncated: truncated,
        preview_visible: visible,
        layout_valid: Boolean(layout),
        generation_changed: layout && oldGeneration != null ? layout[0] !== oldGeneration : null,
        ticket_present: layout ? Boolean(layout[1]) : null,
        page_count: layout ? layout[2].length : null,
        ready: layout ? layout[3] : null,
        stale: layout ? layout[4] : null,
        status: statusKind,
        images: images.length,
        decoded_images: images.filter(image => image.complete && image.naturalWidth > 0).length,
        component_active: typeof panel?._previewCleanup === 'function',
        poll_sequence: count(state.pollSequence),
        viewport_attempts: count(state.requestAttempts),
        viewport_failed: Boolean(state.requestFailed),
        gate_present: Boolean(gate),
        gate_pending: gate ? Boolean(gate.pending) : null,
        gate_blocks_all: gate ? Boolean(gate.blockAll) : null,
        gate_matches_pair: gate ? gate.scopePair === pair : null,
        full_render_advanced: gate && gate.before && workspace?.dataset.epcFullRender
            ? gate.before !== workspace.dataset.epcFullRender : null,
    };
}"""


def capture_preview_wait(page, previous_generation=None):
    """Capture once at failure without changing the page or masking its error."""
    try:
        return page.evaluate(SCRIPT, previous_generation)
    except Exception:
        return {"available": False}
