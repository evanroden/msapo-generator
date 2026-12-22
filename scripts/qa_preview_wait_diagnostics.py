"""Bounded, read-only browser evidence for the synthetic preview journey.

The synthetic harness invokes this only after an existing assertion fails.
Never collect report fields, fingerprints, DOM text, URLs, or source bytes.
Counts are exact when their corresponding ``*_truncated`` flag is false and
their owning panel was identified; otherwise they are lower bounds or the
panel is unavailable. An incomplete preview scan makes its panel state
unavailable. Oversized layouts are not parsed and are marked truncated.
"""

# The preview renderer uses an open shadow root. Restrict the traversal to the
# existing Activity pair and report booleans/counts rather than document data.
SCRIPT = r"""oldGeneration => {
    const MAX_NODES = 4096, MAX_IMAGES = 1024, MAX_PAGES = 1024, MAX_LAYOUT = 262144;
    // TreeWalker avoids materializing a full NodeList before enforcing the
    // budget. Each of the three scans has its own limit. A callback can stop
    // early after seeing one more item than its count cap.
    const scan = (root, visit, shadows = false) => {
        if (!root) return false;
        let inspected = 0;
        const walkers = [document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT)];
        while (walkers.length) {
            const node = walkers[walkers.length - 1].nextNode();
            if (!node) { walkers.pop(); continue; }
            if (++inspected > MAX_NODES || visit(node) === false) return true;
            if (shadows && node.shadowRoot)
                walkers.push(document.createTreeWalker(node.shadowRoot, NodeFilter.SHOW_ELEMENT));
        }
        return false;
    };
    const app = document.querySelector('[data-testid="stApp"]');
    const pair = document.querySelector('.st-key-epc_pair_monthly_activity');
    const workspace = pair?.closest('[class*="st-key-epc_workspace_"]') || null;
    let markerCount = 0, firstActivity = false;
    const markerTruncated = scan(workspace, node => {
        if (node.matches('[data-epc-monthly-surface]') && !node.closest('[data-stale="true"]')) {
            if (++markerCount === 1) firstActivity = node.dataset.epcMonthlySurface === 'activity';
            if (markerCount > 3) return false;
        }
    });
    let panelCount = 0, firstPanel = null;
    const truncated = scan(pair, node => {
        if (node.matches('.report-preview')) {
            if (++panelCount === 1) firstPanel = node;
            if (panelCount > 2) return false;
        }
    }, true);
    const panel = panelCount === 1 && !truncated ? firstPanel : null;
    const state = panel?._previewState || {};
    let layout = null;
    const layoutTruncated = typeof state.layout === 'string' && state.layout.length > MAX_LAYOUT;
    try {
        if (!layoutTruncated) {
            const parsed = JSON.parse(state.layout);
            if (Array.isArray(parsed) && parsed.length === 5 && Array.isArray(parsed[2]) &&
                typeof parsed[3] === 'boolean' && typeof parsed[4] === 'boolean') layout = parsed;
        }
    } catch (_) {}
    const gate = app && window.__enfraPreviewNativeEditGates?.get(app);
    const run = app?.getAttribute('data-test-script-state');
    const count = value => Number.isSafeInteger(value) && value >= 0 ? Math.min(value, 1000000) : null;
    const countTruncated = value => Number.isSafeInteger(value) && value > 1000000;
    let images = 0, decoded = 0, status = '', statusSeen = false, statusTruncated = false;
    const contentsTruncated = scan(panel, node => {
        if (!statusSeen && node.matches('.report-preview-status')) {
            statusSeen = true;
            const first = node.firstChild;
            if (first?.nodeType === Node.TEXT_NODE) {
                status = (first.data || '').slice(0, 128);
                statusTruncated = first.data.length > 128 || Boolean(first.nextSibling);
            } else statusTruncated = Boolean(first);
        }
        if (node.matches('img')) {
            if (++images > MAX_IMAGES) return false;
            if (node.complete && node.naturalWidth > 0) decoded++;
        }
    });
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
        active_marker_count: Math.min(markerCount, 3),
        marker_count_truncated: markerTruncated,
        activity_owns_surface: !markerTruncated && markerCount === 1 && firstActivity,
        preview_panel_count: Math.min(panelCount, 2),
        scan_truncated: truncated,
        preview_count_truncated: truncated,
        preview_visible: visible,
        layout_valid: Boolean(layout),
        generation_changed: layout && oldGeneration != null ? layout[0] !== oldGeneration : null,
        ticket_present: layout ? Boolean(layout[1]) : null,
        page_count: layout ? Math.min(layout[2].length, MAX_PAGES) : null,
        page_count_truncated: layout ? layout[2].length > MAX_PAGES : false,
        layout_truncated: layoutTruncated,
        ready: layout ? layout[3] : null,
        stale: layout ? layout[4] : null,
        status: statusKind,
        status_truncated: statusTruncated || contentsTruncated,
        images: Math.min(images, MAX_IMAGES),
        decoded_images: decoded,
        images_truncated: contentsTruncated,
        component_active: typeof panel?._previewCleanup === 'function',
        poll_sequence: count(state.pollSequence),
        poll_sequence_truncated: countTruncated(state.pollSequence),
        viewport_attempts: count(state.requestAttempts),
        viewport_attempts_truncated: countTruncated(state.requestAttempts),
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
