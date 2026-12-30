export default function(component) {
    const {data} = component;
    const rootSelector = '.st-key-epc_workspace_' + CSS.escape(data.workflow);
    const root = data.pagedSerial
        ? component.parentElement?.closest(rootSelector)
        : document.querySelector(rootSelector);
    if (!root) return;
    const geometry = globalThis.ENFRAWorkspaceGeometry;
    if (!geometry) return;
    const scrollport = root.closest('[data-testid="stMain"]');
    const app = root.closest('[data-testid="stMainBlockContainer"]');
    if (!scrollport || !app) return; // locked-version adapter fails to normal flow
    if (data.pagedSerial && !globalThis.ENFRAMonthlyPageJump?.claimWorkspace?.(app, root, data.pagedSerial)) return;
    const state = root._epcWorkspace || (root._epcWorkspace = {});
    // A data rerender may retain the focused native toolbar. Transfer its
    // controller synchronously; do not leave an enabled control unbound until
    // the next measurement. Terminal/unmount cleanup never requests transfer.
    const retained = state.cleanup?.({identity:data.identity,root,app,scrollport,
        nav:data.navigationKey ? document.querySelector('.st-key-' + CSS.escape(data.navigationKey)) : null});
    if (state.identity !== data.identity) {
        state.identity = data.identity;
        state.active = null;
        state.mode = null;
        state.compactPositions = new WeakMap();
        state.reviewNavigation = false;
        state.explicitReview = false;
        state.navigationActive = null;
        state.navigationJump = null;
        state.navigationRequest = null;
        state.navigationIntent = null;
        state.navigationReturn = null;
        state.sourceReviewReturn = null;
    }
    globalThis.ENFRAWorkspaceNavigation?.land(state, data.landing);
    let frame = null, focusFrame = null, focusClearUntil = 0, disposed = false, pairs = [], lastGeometry = '';
    const subscriptions = [];
    if (data.workflow === 'monthly' && data.pagedSerial && globalThis.ENFRAMonthlyPagedGuard)
        subscriptions.push(globalThis.ENFRAMonthlyPagedGuard.install(root));
    if (state.landingRequest) {
        const cancelLanding = event => {
            if (event.isTrusted) globalThis.ENFRAWorkspaceNavigation?.cancelLanding(state);
        };
        for (const type of ['pointerdown', 'keydown', 'wheel', 'touchstart']) {
            document.addEventListener(type, cancelLanding, {capture:true, passive:true});
            subscriptions.push(() => document.removeEventListener(type, cancelLanding, {capture:true}));
        }
    }
    const noteInput = event => globalThis.ENFRAWorkspaceNavigation?.noteInput(state, event);
    for (const type of ['pointerdown', 'keydown', 'wheel', 'touchstart', 'touchmove', 'touchend', 'touchcancel']) {
        document.addEventListener(type, noteInput, {capture:true, passive:true});
        subscriptions.push(() => document.removeEventListener(type, noteInput, {capture:true}));
    }
    const escapeCancel = event => globalThis.ENFRAWorkspaceNavigation?.escapeCancelsEditor(state, event);
    document.addEventListener('keydown', escapeCancel, {capture:true});
    subscriptions.push(() => document.removeEventListener('keydown', escapeCancel, {capture:true}));
    const cancelFocusClear = () => {focusClearUntil = 0;};
    for (const type of ['pointerdown','keydown','wheel','touchstart']) {
        document.addEventListener(type,cancelFocusClear,{capture:true,passive:true});
        subscriptions.push(() => document.removeEventListener(type,cancelFocusClear,{capture:true}));
    }
    if (globalThis.ENFRADateCommit)
        subscriptions.push(globalThis.ENFRADateCommit.install(document));
    if (globalThis.ENFRAPendingText)
        subscriptions.push(globalThis.ENFRAPendingText.install(document));
    const controlsOwner = {};
    if (data.workflow === 'monthly' && globalThis.ENFRASourceReviewNavigation)
        subscriptions.push(globalThis.ENFRASourceReviewNavigation.install(app, state));
    // Apply the first layout class only inside measure(), after any native
    // pointer/key gesture already in progress has delivered its click.
    // This stamp changes only on a real top-level Python workspace render.
    // Layout measurement, preview fragments and viewport changes do not change
    // it. The reference viewer uses this as an acknowledgment of native edits.
    root.dataset.epcFullRender = data.fullRender || '';
    let nav = retained?.nav || null, navigation = retained?.navigation || null;
    let reviewTarget = null, reviewChain = [];
    navigation?.resume(schedule);
    const chrome = document.querySelector('[data-testid="stHeader"]');
    // An empty span can change the hash without giving a keyboard user the
    // prerequisite field. Handle only this owned Monthly correction link and
    // only when its unique native field exists. No value, input event, business
    // state or framework node is changed; modifier-click keeps browser behavior.
    function focusPreparedBy(event) {
        if (data.workflow !== 'monthly' || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
        const link = event.target?.closest?.('a');
        if (!link || !app.contains(link) || root.hasAttribute('data-epc-retired-monthly')) return;
        if (data.pagedSerial && link.matches('a.enfra-picture-correction-link[data-epc-preparer-correction]')) {
            event.preventDefault();
            // The paged Review has no scrolling toolbar to dispatch exact
            // native warnings. Prepared by is already mounted above the pager.
            // Other section owners still need their own navigation path.
            const adapter = globalThis.ENFRAPictureCorrections;
            const exact = adapter?.resolve(app, link, state.identity);
            const ownsReview = () => app._epcPagedMonthlyOwner?.node === root &&
                root.querySelector('[data-epc-monthly-surface=report_review]') &&
                app.contains(link) && !link.closest('[data-epc-retired-monthly]');
            if (!ownsReview() || !exact?.marker.parentElement?.querySelector('#report-prepared-by') ||
                !exact.field.matches('input[aria-label="Prepared by"]')) return;
            adapter.reveal(app, link, state.identity, () => !disposed && ownsReview());
            return;
        }
        if (!root.contains(link) || link.getAttribute('href') !== '#report-prepared-by' ||
            !app.querySelector('#report-prepared-by')) return;
        const fields = app.querySelectorAll('input[aria-label="Prepared by"]');
        if (fields.length !== 1 || fields[0].disabled || !fields[0].getClientRects().length) return;
        event.preventDefault();
        const field = fields[0];
        const url = new URL(window.location.href);
        url.hash = 'report-prepared-by';
        window.history.replaceState(window.history.state, '', url);
        if (focusFrame !== null) cancelAnimationFrame(focusFrame);
        focusFrame = requestAnimationFrame(() => {
            focusFrame = null;
            if (disposed || !field.isConnected) return;
            field.focus({preventScroll:true});
            field.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
        });
    }
    const preparerLinkOwner = data.pagedSerial ? app : root;
    preparerLinkOwner.addEventListener('click', focusPreparedBy);
    subscriptions.push(() => preparerLinkOwner.removeEventListener('click', focusPreparedBy));
    const safe = document.createElement('div');
    safe.style.cssText = 'position:fixed;visibility:hidden;pointer-events:none;padding:env(safe-area-inset-top) env(safe-area-inset-right) env(safe-area-inset-bottom) env(safe-area-inset-left)';
    root.append(safe);
    const rect = node => {
        const r = node.getBoundingClientRect();
        return {x:r.x, y:r.y, width:r.width, height:r.height};
    };
    function listen(target, type, listener = schedule) {
        if (!target?.addEventListener) return;
        target.addEventListener(type, listener, {passive:true});
        subscriptions.push(() => target.removeEventListener(type, listener));
    }
    function findNav() {
        return data.navigationKey ? document.querySelector('.st-key-' + CSS.escape(data.navigationKey)) : null;
    }
    function externalReview() {
        if (!data.navigationKey) return null;
        const matches = Array.from(app.querySelectorAll('#report-review'));
        return matches.length === 1 && matches[0].isConnected && !root.contains(matches[0]) ? matches[0] : null;
    }
    function observeMutations() {
        mutation.disconnect();
        mutation.observe(root, {childList:true,subtree:true,attributes:true,attributeFilter:['data-token','data-stale','open','inert']});
        if (data.navigationKey) mutation.observe(app, {childList:true,subtree:true});
        // Only the owned external Review's readiness attributes are watched.
        // Ancestors own Streamlit's stale flag; descendants affect fresh().
        for (const node of reviewChain)
            mutation.observe(node, {attributes:true,subtree:node===reviewTarget,attributeFilter:node===reviewTarget ? ['data-stale','open','inert'] : ['data-stale']});
    }
    function discoverReview() {
        const target = externalReview(), chain = [];
        for (let node=target; node && node!==app; node=node.parentElement) chain.push(node);
        if (target===reviewTarget && chain.length===reviewChain.length && chain.every((node,index)=>node===reviewChain[index])) return;
        reviewTarget=target;reviewChain=chain;observeMutations();
    }
    function addControls(pair, reference, title, row, editor) {
        // Keep the action under its own heading/errors, immediately before
        // the working row. Prepending it to the pair made it read as the prior
        // section's action on narrow screens. Move only our own control group.
        let before = row;
        while (before?.parentElement && before.parentElement !== pair) before = before.parentElement;
        if (before?.parentElement !== pair) return;
        let open = pair.querySelector('.epc-compact-open');
        if (!open) {
            const controls = document.createElement('div');
            controls.className = 'epc-preview-controls';
            open = document.createElement('button');
            open.type = 'button'; open.className = 'epc-compact-open';
            open.textContent = 'View preview'; open.setAttribute('aria-expanded', 'false');
            controls.append(open); pair.insertBefore(controls, before);
        } else if (open.parentElement.nextElementSibling !== before) {
            const focused = document.activeElement === open;
            pair.insertBefore(open.parentElement, before);
            if (focused) open.focus({preventScroll:true});
        }
        const positions = state.compactPositions || (state.compactPositions = new WeakMap());
        let position = positions.get(pair);
        if (!position) {position = {}; positions.set(pair,position);}
        position.editor = editor;
        function capture(target) {
            const owner = state.ownsScroll ? root : scrollport;
            const scrolls = [];
            let node = target || editor || pair;
            while (node) {
                scrolls.push({node,top:node.scrollTop || 0,left:node.scrollLeft || 0});
                if (node === scrollport) break;
                node = node.parentElement;
            }
            return {target,scrolls,top:target ? target.getBoundingClientRect().top-owner.getBoundingClientRect().top : null};
        }
        if (position.owner !== controlsOwner) {
            position.owner = controlsOwner;
            const remember = event => {
                const target = event.target;
                if (position.editor?.contains(target) && target.matches?.('input,textarea,select,[contenteditable="true"],[role="textbox"],[role="combobox"]')) {
                    // Reaching the section's preview action may require
                    // scrolling away from a long editor before it blurs.
                    const bounds = (state.ownsScroll ? root : scrollport).getBoundingClientRect();
                    const field = target.getBoundingClientRect();
                    if (event.type === 'focusout' && (field.bottom <= bounds.top || field.top >= bounds.bottom)) return;
                    position.edit = capture(target);
                }
            };
            pair.addEventListener('focusin',remember);
            pair.addEventListener('focusout',remember);
            pair.addEventListener('input',remember);
            subscriptions.push(() => {pair.removeEventListener('focusin',remember);pair.removeEventListener('focusout',remember);pair.removeEventListener('input',remember);});
        }
        open.onpointerdown = () => {
            // Before the browser focuses View preview, retain the focused
            // field's latest inner scroll without disturbing native input.
            const target = document.activeElement;
            if (editor?.contains(target) && target === position.edit?.target) {
                const bounds = (state.ownsScroll ? root : scrollport).getBoundingClientRect();
                const field = target.getBoundingClientRect();
                if (field.bottom > bounds.top && field.top < bounds.bottom) position.edit = capture(target);
            }
        };
        open.onclick = event => {
            const prior = position.edit;
            position.return = prior?.target?.isConnected && editor?.contains(prior.target) ? prior : capture(null);
            pair.dataset.epcPreviewOpen = 'true'; open.setAttribute('aria-expanded', 'true');
            // Keyboard activation reports detail 0. Browsers decide differently
            // whether scripted focus is :focus-visible (WebKit inherits it from
            // how View preview itself got focus), so mark this route directly.
            if (event?.detail === 0) reference.dataset.epcKeyboardFocus = 'true';
            else delete reference.dataset.epcKeyboardFocus;
            reference.scrollIntoView({block:'start'}); reference.focus({preventScroll:true});
            schedule();
        };
        // A Streamlit fragment may replace reference children while the pair's
        // existing Open control survives. Restore each app-owned node on its
        // own surface instead of mistaking the pair control for complete setup.
        let titleNode = reference.querySelector('.epc-context-title');
        if (!titleNode) {
            titleNode = document.createElement('div');
            titleNode.className = 'epc-context-title';
            reference.prepend(titleNode);
        }
        if (titleNode.textContent !== title) titleNode.textContent = title;
        // A keyed Streamlit container is not natively focusable. After opening
        // a compact preview, move focus to its named group so Tab reaches the
        // Back button instead of traversing the hidden-away editor again.
        // -1 permits explicit focus without adding another Tab stop.
        reference.tabIndex = -1;
        reference.setAttribute('role', 'group');
        reference.setAttribute('aria-label', title + ' preview');
        // The keyboard ring belongs to this one entry; any later blur ends it.
        reference.onblur = () => { delete reference.dataset.epcKeyboardFocus; };
        let back = reference.querySelector('.epc-compact-back');
        if (!back) {
            back = document.createElement('button');
            back.type = 'button'; back.className = 'epc-compact-back'; back.textContent = 'Back to editing';
            const backControls = document.createElement('div');
            backControls.className = 'epc-preview-controls'; backControls.append(back);
            reference.prepend(backControls);
        }
        back.onclick = event => {
            pair.dataset.epcPreviewOpen = 'false'; open.setAttribute('aria-expanded', 'false');
            const prior = position.return;
            if (prior) {
                prior.scrolls.forEach(({node,top,left}) => {
                    if (node.isConnected) {node.scrollTop=top;node.scrollLeft=left;}
                });
                const target = prior.target;
                if (target?.isConnected && editor?.contains(target)) {
                    // Reflow/rotation can change the field's document offset.
                    // Restore its reading anchor in the current scroll owner.
                    const owner = state.ownsScroll ? root : scrollport;
                    const bounds = owner.getBoundingClientRect();
                    const lastVisible = Math.max(16,bounds.height-80);
                    const chromeTop = parseFloat(root.style.getPropertyValue?.('--epc-preview-top')) || bounds.top;
                    const firstVisible = Math.min(lastVisible,Math.max(16,chromeTop-bounds.top));
                    const offset = Math.min(Math.max(firstVisible,prior.top),lastVisible);
                    owner.scrollTop += target.getBoundingClientRect().top-bounds.top-offset;
                    if (event?.detail === 0) target.focus({preventScroll:true});
                    else {editor.setAttribute('tabindex','-1');editor.focus({preventScroll:true});}
                } else open.focus({preventScroll:true});
            } else open.focus({preventScroll:true});
            schedule();
        };
    }
    function discover() {
        discoverReview();
        // The keyed navigation may arrive after this component in the native
        // stream. Rebind through the existing child/resize measurement path,
        // including replacement of its container on a later full render.
        const currentNav = findNav();
        if (currentNav !== nav) {
            if (nav) resize.unobserve(nav);
            navigation?.dispose(); navigation = null;
            nav = currentNav;
            if (nav) resize.observe(nav);
        }
        if (nav && !navigation)
            navigation = globalThis.ENFRAWorkspaceNavigation?.create({root,app,scrollport,nav,state,geometry,schedule});
        pairs = completePairs().map(({marker,id,pair,editor,reference,editColumn,refColumn,row}) => {
            pair.classList.add('epc-workspace-pair');
            editor.classList.add('epc-workspace-editor');
            reference.classList.add('epc-workspace-reference');
            reference.setAttribute('tabindex','-1');
            reference.setAttribute('role','region');
            reference.setAttribute('aria-label', (marker.dataset.epcTitle || 'Section') + ' preview');
            editColumn.classList.add('epc-editor-column');
            refColumn.classList.add('epc-reference-column');
            row.classList.add('epc-workspace-row');
            let track = reference.parentElement;
            while (track && track !== refColumn) {
                track.classList.add('epc-reference-track'); track=track.parentElement;
            }
            addControls(pair, reference, marker.dataset.epcTitle || 'Section preview', row, editor);
            return {id, pair, reference, title:marker.dataset.epcTitle || 'Section'};
        });
    }
    function completePairs() {
        const markers = Array.from(root.querySelectorAll('[data-epc-pair]'));
        const ids = markers.map(marker=>marker.dataset.epcPair);
        // Ambiguous section owners cannot receive a deferred native command
        // or repeatedly move one pair's controls during discovery.
        return markers.filter(marker=>ids.filter(id=>id===marker.dataset.epcPair).length===1).map(marker => {
            const id = marker.dataset.epcPair;
            const pair = marker.closest('.st-key-epc_pair_' + CSS.escape(id));
            const editor = pair?.querySelector('.st-key-epc_edit_' + CSS.escape(id));
            const reference = pair?.querySelector('.st-key-epc_reference_' + CSS.escape(id));
            const editColumn = editor?.closest('[data-testid="stColumn"]');
            const refColumn = reference?.closest('[data-testid="stColumn"]');
            const row = editColumn?.parentElement;
            if (!pair || !reference || !editor || !row || row !== refColumn?.parentElement || row.dataset.testid !== 'stHorizontalBlock') return null;
            return {marker,id,pair,editor,reference,editColumn,refColumn,row};
        }).filter(Boolean);
    }
    function snapshot() {
        const visual = window.visualViewport;
        const outer = rect(scrollport), block = rect(app), style = getComputedStyle(app), insets = getComputedStyle(safe);
        const header = chrome?.getBoundingClientRect();
        const chromeBottom = header && header.width > 0 && header.bottom > outer.y &&
            header.left < block.x + block.width && header.right > block.x ? header.bottom : outer.y;
        const workingTop = Math.max(outer.y, chromeBottom);
        const left = parseFloat(style.paddingLeft) || 0, right = parseFloat(style.paddingRight) || 0;
        const textScale = Math.max(1,(parseFloat(getComputedStyle(root).fontSize)||16)/16);
        let segments = null, posture = 'unknown';
        try { segments = window.viewport?.segments ? Array.from(window.viewport.segments, r => ({x:r.x,y:r.y,width:r.width,height:r.height})) : null; } catch (_) {}
        try { posture = navigator.devicePosture?.type || 'unknown'; } catch (_) {}
        return {layout:{width:document.documentElement.clientWidth, height:window.innerHeight},
            visual:visual ? {x:visual.offsetLeft,y:visual.offsetTop,width:visual.width,height:visual.height,scale:visual.scale} : null,
            app:{x:block.x + left,y:workingTop,width:Math.max(0,block.width-left-right),height:Math.max(0,outer.y+outer.height-workingTop)},
            chromeBottom, textScale,
            scrollport:outer, segments, posture,
            ...geometry.paneMinimums(block.width-left-right, textScale, segments),
            safe:{top:parseFloat(insets.paddingTop)||0,right:parseFloat(insets.paddingRight)||0,bottom:parseFloat(insets.paddingBottom)||0,left:parseFloat(insets.paddingLeft)||0}};
    }
    function css(name, number) {root.style.setProperty('--epc-' + name, Math.round(number * 100)/100 + 'px');}
    function updateActive(context) {
        if (context.mode !== 'tabletop') {
            pairs.forEach(({pair}) => {delete pair.dataset.epcActive;});
            return;
        }
        const list = pairs.map(({id,pair}) => ({id, ...rect(pair)}));
        // Navigation has just resolved the current editor below its measured
        // toolbar, including explicit steps and boundary hysteresis. A second
        // fixed reading line above that toolbar can select the previous section
        // and hide the current editor's preview after a mode change.
        const coordinated = navigation && list.some(({id}) => id === state.navigationActive);
        state.active = coordinated ? state.navigationActive :
            geometry.selectActiveSection(list, state.active, context.editor.y + 32, 24);
        pairs.forEach(({id,pair}) => {pair.dataset.epcActive = String(id === state.active);});
    }
    // A press is over once its click has come. The browser's own mark for a
    // press, :active, stays on for a moment after a touch, and for good on a
    // control that goes away under the pointer, so it only counts until the
    // press was seen to end. The click of a touch follows its release by a few
    // milliseconds. The record outlives a redraw, which replaces the listeners.
    const CLICK_FOLLOWS = 200;
    const press = globalThis.ENFRAWorkspacePress || (globalThis.ENFRAWorkspacePress = {released:null});
    const notePress = event => {
        if (!event.isTrusted || event.type.startsWith('pointer') && !event.isPrimary) return;
        press.released = event.type === 'pointerdown' && event.button === 0 ? null :
            event.type === 'pointerup' ? now() : -Infinity;
    };
    for (const type of ['pointerdown', 'pointerup', 'pointercancel', 'click']) {
        document.addEventListener(type, notePress, {capture:true, passive:true});
        subscriptions.push(() => document.removeEventListener(type, notePress, {capture:true}));
    }
    window.addEventListener('blur', notePress);
    subscriptions.push(() => window.removeEventListener('blur', notePress));
    const pressing = () => (press.released === null || now() - press.released < CLICK_FOLLOWS) &&
        Boolean(document.querySelector(':active'));
    // history-press-layout:start
    // #1529: preview areas above the Shared report history disclosure can
    // grow between pointerdown and pointerup (streamed fragments, a late
    // measurement), shifting the summary so the native click lands
    // elsewhere and the panel needs a second press. Keep the pressed
    // summary under the pointer by compensating the scroll owner for the
    // shift, for this press only. No event is consumed or synthesized, so
    // the click still opens the panel on the press and the preview gate
    // that click opens is untouched.
    let historyPress = null;
    function stopHistoryPress() {
        if (!historyPress) return;
        cancelAnimationFrame(historyPress.frame);
        historyPress = null;
    }
    function adjustHistoryPress() {
        const press = historyPress;
        if (!press) return;
        const owner = press.owner;
        if (disposed || document.hidden || !press.summary.isConnected ||
                !owner.isConnected ||
                press.summary.closest('[inert], [data-stale="true"]') ||
                Math.abs(owner.scrollTop - press.scrollTop) > 1) {
            stopHistoryPress(); return;
        }
        const rect = press.summary.getBoundingClientRect();
        if (!rect.width || !rect.height || Math.abs(rect.x - press.x) > 1) {
            stopHistoryPress(); return;
        }
        const delta = rect.y - press.y;
        if (Math.abs(delta) > 0.5) {
            owner.scrollTop += delta;
            press.scrollTop = owner.scrollTop;
            if (Math.abs(press.summary.getBoundingClientRect().y - press.y) > 1)
                stopHistoryPress();
        }
    }
    function historyPressFrame() {
        adjustHistoryPress();
        if (historyPress) historyPress.frame = requestAnimationFrame(historyPressFrame);
    }
    const startHistoryPress = event => {
        stopHistoryPress();
        if (!event.isTrusted || !event.isPrimary || event.button !== 0) return;
        const summary = event.target?.closest?.('summary');
        const holder = summary?.closest('[class*="_history_open"]');
        const key = [...holder?.classList || []].find(name =>
            name.startsWith('st-key-') && name.endsWith('_history_open'));
        // The Shared report history expander is rendered after (outside)
        // the workspace block, so root.contains(summary) is false for the
        // real placement. Accept it there only when its st-key identifies
        // exactly one holder in the document and that holder is this one.
        const uniqueOutside = !root.contains(summary) && key &&
            document.querySelectorAll('.' + key).length === 1 &&
            document.querySelector('.' + key) === holder;
        if (!summary || !key || (!root.contains(summary) && !uniqueOutside)) return;
        const owner = root.contains(summary) && state.ownsScroll ? root : scrollport;
        const rect = summary.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        historyPress = {summary, owner, x: rect.x, y: rect.y,
            pointerId: event.pointerId, pointerX: event.clientX,
            pointerY: event.clientY, scrollTop: owner.scrollTop, frame: 0};
        historyPress.frame = requestAnimationFrame(historyPressFrame);
    };
    const moveHistoryPress = event => {
        if (historyPress && (event.pointerId !== historyPress.pointerId ||
                Math.hypot(event.clientX - historyPress.pointerX,
                    event.clientY - historyPress.pointerY) > 4)) stopHistoryPress();
    };
    document.addEventListener('pointerdown', startHistoryPress, {capture:true, passive:true});
    document.addEventListener('pointermove', moveHistoryPress, {capture:true, passive:true});
    for (const type of ['pointerup', 'pointercancel', 'wheel', 'keydown', 'visibilitychange'])
        document.addEventListener(type, stopHistoryPress, {capture:true, passive:true});
    for (const type of ['blur', 'pagehide']) window.addEventListener(type, stopHistoryPress);
    subscriptions.push(() => {
        stopHistoryPress();
        document.removeEventListener('pointerdown', startHistoryPress, {capture:true});
        document.removeEventListener('pointermove', moveHistoryPress, {capture:true});
        for (const type of ['pointerup', 'pointercancel', 'wheel', 'keydown', 'visibilitychange'])
            document.removeEventListener(type, stopHistoryPress, {capture:true});
        for (const type of ['blur', 'pagehide']) window.removeEventListener(type, stopHistoryPress);
    });
    // history-press-layout:end
    function measure() {
        frame = null;
        if (disposed || !root.isConnected || document.hidden) return;
        // A measurement can resize everything below it, including controls
        // outside the workspace. Keep them still under a press until it has
        // delivered its click, first enhancement or not; never cancel or
        // synthesize its events. Ask again on every frame: waiting for the
        // next release would leave a tap on Next undone until another tap.
        if (pressing()) {schedule(); return;}
        // What the reader is looking at before this measurement's own writes.
        // The selector is resolved here too: discovery binds it only below.
        const anchor = globalThis.ENFRAWorkspaceNavigation?.readingAnchor({state, scrollport, app, nav: findNav()});
        // The framework can replace this keyed container's class attribute
        // while retaining its native subtree. Reassert only our owned class
        // before measuring; the current mode must keep its matching CSS.
        root.classList.add('epc-workspace');
        discover();
        const sample = snapshot();
        let context = geometry.resolveDisplayContext(sample);
        // Do not place a fixed reference through transformed framework ancestors.
        if (context.mode === 'tabletop') {
            let ancestor = root.parentElement;
            while (ancestor && ancestor !== document.body) {
                const style = getComputedStyle(ancestor);
                if (style.transform !== 'none' || style.filter !== 'none' || style.perspective !== 'none') {
                    context.mode = 'compact'; context.reason = 'transformed-ancestor'; break;
                }
                ancestor = ancestor.parentElement;
            }
        }
        context = navigation?.prepare(context,sample,pairs) || context;
        const confined = context.mode === 'compact' && context.reason === 'segments-insufficient-space' && context.editor;
        const ownsScroll = context.mode === 'tabletop' || Boolean(confined);
        const ownedScrollBefore = state.ownsScroll;
        const previous = state.mode;
        const focusedPair = pairs.find(p => p.pair.querySelector('.epc-workspace-editor')?.contains(document.activeElement));
        const activeBefore = previous && previous !== context.mode ? focusedPair || pairs.find(p => p.id === state.active) || pairs.find(p => p.pair.getBoundingClientRect().bottom > sample.scrollport.y + 120) : null;
        if (!ownedScrollBefore && ownsScroll) state.outerScroll = scrollport.scrollTop;
        root.dataset.epcMode = context.mode;
        root.dataset.epcReason = context.reason || '';
        root.dataset.epcConfined = String(Boolean(confined));
        scrollport.classList.toggle('epc-workspace-scroll-owner', ownsScroll);
        if (context.editor) {
            css('editor-left',context.editor.x); css('editor-top',context.editor.y);
            css('editor-width',context.editor.width); css('editor-height',context.editor.height);
        }
        if (context.editor && context.preview) {
            css('editor-left',context.editor.x); css('editor-top',context.editor.y);
            css('editor-width',context.editor.width); css('editor-height',context.editor.height);
            css('reference-left',context.preview.x); css('reference-top',context.preview.y);
            css('reference-width',context.preview.width); css('reference-height',context.preview.height);
            css('column-gap',Math.max(0,context.preview.x-context.editor.x-context.editor.width));
        }
        const enlargement = (context.mode === 'book' || context.mode === 'tabletop') ? context.preview : (confined ? context.editor : context.bounds);
        if (enlargement) {
            const inset = Math.min(8,enlargement.width/8,enlargement.height/8);
            css('enlarge-left',enlargement.x+inset); css('enlarge-top',enlargement.y+inset);
            css('enlarge-width',Math.max(1,enlargement.width-2*inset));
            css('enlarge-height',Math.max(1,enlargement.height-2*inset));
        }
        const navStyle = nav ? getComputedStyle(nav) : null;
        css('nav-top',ownsScroll ? 0 : Math.max(sample.visual?.y||0,sample.scrollport.y,sample.chromeBottom));
        css('nav-left',sample.app.x); css('nav-width',sample.app.width);
        css('nav-space',nav ? nav.getBoundingClientRect().height : 0);
        const navTop = navStyle?.position === 'sticky' ? parseFloat(navStyle.top)||0 : 0;
        // Paged Monthly passes no navigationKey, so the legacy controller
        // never drives its native Back/picker/Next pager -- but that pager
        // is sticky in the same top band. Count its height here, or
        // preview-top and nav-clearance land underneath it on phones.
        // Never both: the two bars are alternatives for one Monthly root.
        const pager = nav ? null : root.querySelector('.st-key-monthly_page_navigation_top');
        const navHeight = (navigation?.height() || (nav ? nav.getBoundingClientRect().height : 0))
            + (pager ? pager.getBoundingClientRect().height : 0);
        const top = Math.max(sample.visual?.y || 0, sample.scrollport.y, sample.chromeBottom, navTop) + navHeight + 12;
        css('preview-top',top);
        // Publish the pager's clearance (scrollport top edge to below the
        // pager, plus the reading gap) so CSS scroll-padding/scroll-margin
        // can keep native focus, anchor and scrollIntoView landings clear
        // of the sticky pager. It lives on the scrollport because Review
        // sits outside the workspace root but under the same pager.
        const clearance = (nav || pager) ? (ownsScroll ? navHeight + 12 : Math.max(0, top - sample.scrollport.y)) : 0;
        css('nav-clearance', clearance);
        scrollport.style.setProperty?.('--epc-nav-clearance', Math.round(clearance * 100)/100 + 'px');
        const bottom = Math.min(sample.scrollport.y+sample.scrollport.height, (sample.visual?.y||0)+(sample.visual?.height||sample.layout.height));
        css('preview-height',context.mode === 'tabletop' && context.preview ? Math.max(120,context.preview.height-24) : Math.max(180,bottom-top-16));
        pairs.forEach(({reference}) => {
            // The native slot can be measured before the component's HTML
            // mounts. Account for captions/controls now, not a frame after the
            // new surface has already shifted the following section.
            const slot = reference.querySelector('[class*="st-key-epc_preview_slot_"]');
            if (!slot) return;
            const overhead = Math.max(0,slot.getBoundingClientRect().top-reference.getBoundingClientRect().top);
            const available = context.mode === 'tabletop' && context.preview ? context.preview.height : bottom-top;
            reference.style.setProperty('--epc-preview-height', Math.max(180,available-overhead-16)+'px');
        });
        if (previous !== context.mode && activeBefore) {
            // Same DOM/editor remains; only translate the meaningful scroll anchor.
            if (ownsScroll) {
                // Enter at the same unobscured reading line as Back/Next.
                // Root-top alignment hides the heading behind the sticky
                // toolbar and makes a later return jump by that toolbar's
                // height plus its reading gap. Without a sticky bar, retain
                // the other tools' existing root-top alignment.
                const inset = navHeight ? navHeight + 12 : 0;
                root.scrollTop += activeBefore.pair.getBoundingClientRect().top - context.editor.y - inset;
            }
            else if (ownedScrollBefore) scrollport.scrollTop = state.outerScroll || 0;
        }
        // When the layout itself changes (the first wide layout after a load,
        // or a resize into another mode) in page scroll, keep that element
        // where it was, so a control does not move out from under the
        // pointer. Ordinary measurements, such as the selector pinning for
        // Review, are navigation's own and are left alone.
        if (previous !== context.mode && !ownsScroll && !ownedScrollBefore)
            globalThis.ENFRAWorkspaceNavigation?.keepAnchor(anchor, scrollport);
        state.mode = context.mode;
        state.ownsScroll = ownsScroll;
        if (previous !== context.mode && ownsScroll && activeBefore)
            navigation?.reanchor(activeBefore.id);
        navigation?.update(context,sample);
        updateActive(context);
        globalThis.ENFRAWorkspaceNavigation?.focusEntries(state, root);
        globalThis.ENFRAWorkspaceNavigation?.returnEditFocus(state, root);
        const viewportSignature = JSON.stringify([sample.visual?.width,sample.visual?.height,sample.visual?.scale,sample.layout,sample.textScale,context.mode]);
        const viewportChanged = state.focusViewport && viewportSignature !== state.focusViewport;
        if (viewportChanged) {
            focusClearUntil = !ownsScroll || state.focusTextScale !== sample.textScale
                ? Date.now() + 600 : 0;
        }
        // Viewport and font changes can reflow native descendants after the first
        // resolver pass. Recheck only this bounded transition, never ordinary
        // scrolling. Deliberate input cancels the window synchronously.
        if ((viewportChanged || Date.now() < focusClearUntil) && !state.navigationRequest) {
            if (Date.now() < focusClearUntil) schedule();
            const owner = ownsScroll ? root : scrollport;
            const ownerBox = owner.getBoundingClientRect();
            globalThis.ENFRAWorkspaceNavigation?.keepFocusedClear({root,scrollport:owner,
                top:ownsScroll ? ownerBox.top + navHeight + 12 : Math.max(ownerBox.top,top),
                bottom:Math.min(ownerBox.bottom,bottom)-8});
        }
        state.focusViewport = viewportSignature;
        state.focusTextScale = sample.textScale;
        const signature = JSON.stringify([context.mode,context.editor,context.preview,top]);
        if (signature !== lastGeometry) {
            lastGeometry = signature;
            root.dispatchEvent(new CustomEvent('epc-workspace-layout',{bubbles:true,detail:{mode:context.mode}}));
        }
        // Diagnostic DOM attributes contain only layout, never report content.
    }
    // While Streamlit streams a rerun, DOM changes arrive for seconds. Measuring
    // the whole workspace on every frame of that stream blocks the browser; one
    // measurement per interval is enough, and the final one runs as soon as the
    // script stops. No timers: skipped
    // frames simply wait for the next animation frame.
    const STREAM_MEASURE_INTERVAL = 600;
    let lastMeasure = -Infinity;
    const now = () => globalThis.performance?.now?.() ?? 0;
    const scriptRunning = () => {
        try {return document.querySelector('[data-testid="stApp"]')?.getAttribute('data-test-script-state') === 'running';}
        catch (_) {return false;}
    };
    function tick() {
        frame = null;
        if (disposed) return;
        if (scriptRunning()) {
            if (now() - lastMeasure < STREAM_MEASURE_INTERVAL) {
                frame = requestAnimationFrame(tick);
                return;
            }
        }
        lastMeasure = now();
        measure();
    }
    function schedule() {if (!disposed && frame === null) frame = requestAnimationFrame(tick);}
    // Each page of the Monthly report arrives in a place of its own, without the
    // layout classes. Waiting for the interval above would show narrower columns,
    // and on a phone the preview, for a moment. Lay it out before its first paint.
    function layOutNewPage() {
        if (!data.pagedSerial || !state.mode || completePairs().every(({pair}) =>
                pair.classList.contains('epc-workspace-pair'))) return;
        if (frame !== null) cancelAnimationFrame(frame);
        lastMeasure = now();
        measure();
    }
    const resize = new ResizeObserver(schedule);
    resize.observe(app); resize.observe(scrollport);
    if (nav) resize.observe(nav);
    if (chrome) resize.observe(chrome);
    const mutation = new MutationObserver(records => {
        if (disposed) return;
        layOutNewPage();
        // Root delivery is unchanged. Outside it, structural discovery only
        // wakes for changed Review ownership or that owner's content/chain.
        // Unrelated app churn and all unowned attributes are ignored.
        if (externalReview()!==reviewTarget || records.some(record => root.contains(record.target) ||
            reviewChain.includes(record.target) || reviewTarget?.contains(record.target))) schedule();
    });
    // A rerender can retain the exact request/field nodes and replace only
    // the request nonce, or clear a stale owner after that nonce arrives.
    // Wake the existing coalesced measurement for those resolver inputs too;
    // layout-written style/class/disabled attributes must not feed it back.
    observeMutations();
    const rootClass = new MutationObserver(() => {
        if (disposed || !root.isConnected || root.classList.contains('epc-workspace')) return;
        if (!state.mode) {schedule(); return;}
        // Restore before paint, without touching scroll, focus or framework
        // classes. The resulting class record is a no-op, not a rerun loop.
        root.classList.add('epc-workspace');
        schedule();
    });
    rootClass.observe(root, {attributes:true,attributeFilter:['class']});
    listen(window,'resize'); listen(window,'orientationchange');
    listen(window.visualViewport,'resize'); listen(window.visualViewport,'scroll');
    listen(window.screen?.orientation,'change');
    try {listen(navigator.devicePosture,'change');} catch (_) {}
    ['(horizontal-viewport-segments: 2)','(vertical-viewport-segments: 2)','(prefers-reduced-motion: reduce)','(any-pointer: coarse)'].forEach(query => listen(window.matchMedia(query),'change'));
    listen(document,'visibilitychange'); listen(root,'scroll'); listen(scrollport,'scroll');
    layOutNewPage();
    schedule();
    const cleanup = next => {
        if (disposed) return;
        const transfer = next && navigation?.canHandoff(next);
        disposed = true;
        if (frame !== null) cancelAnimationFrame(frame);
        if (focusFrame !== null) cancelAnimationFrame(focusFrame);
        resize.disconnect(); mutation.disconnect(); rootClass.disconnect(); subscriptions.forEach(remove => remove());
        if (!transfer) navigation?.dispose();
        safe.remove(); scrollport.classList.remove('epc-workspace-scroll-owner');
        scrollport.style.removeProperty?.('--epc-nav-clearance');
        return transfer ? {nav,navigation} : null;
    };
    state.cleanup = cleanup;
    return cleanup;
                }
