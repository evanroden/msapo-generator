// Display-only navigation between final review and the one native source form.
// It never reads/writes input values or submits an edit. The caller disposes it
// with its workspace; only a same-report reading anchor survives a full rerun.
globalThis.ENFRASourceReviewNavigation = {
    install(app, state) {
        let disposed = false, frame = null, controlsFrame = null, nativeToken = null, pageFrame = null, cancelPending = () => {};
        const loadingText = 'Loading correction controls…';
        const workspaceSelector = '[class*="st-key-epc_workspace_monthly"]';
        const reportIdentity = state.identity;
        function currentAnchor(id) {
            const current = [...app.querySelectorAll('#' + CSS.escape(id))].filter(node =>
                node.isConnected && !node.closest('[data-stale="true"], [inert]') && node.getClientRects().length);
            return current.length === 1 ? current[0] : null;
        }
        function correctionWorkspace(node, source, kind) {
            if (!node?.isConnected || !app.contains(node) || node.closest('[data-stale="true"]')) return null;
            const enclosing = node.closest(workspaceSelector);
            if (enclosing) return enclosing;
            // Final review is a stable sibling after the workspace. Its
            // server-owned exact-source marker must identify this report;
            // an arbitrary matching href elsewhere in the app is not enough.
            const group = node.closest('[class*="st-key-source_correction_"]');
            if (!group?.isConnected || group.closest('[data-stale="true"]')) return null;
            const markers = group.querySelectorAll('.enfra-source-correction');
            if (markers.length !== 1 || !markers[0].isConnected ||
                markers[0].closest('[data-stale="true"]') ||
                markers[0].dataset.reportIdentity !== reportIdentity ||
                markers[0].dataset.sourceId !== source || markers[0].dataset.kind !== kind) return null;
            const exact = [...app.querySelectorAll('.enfra-source-correction')].filter(
                marker => marker.dataset.sourceId === source && marker.dataset.kind === kind);
            if (exact.length !== 1 || exact[0] !== markers[0]) return null;
            const workspaces = app.querySelectorAll(workspaceSelector);
            if (workspaces.length !== 1 || workspaces[0]._epcWorkspace !== state) return null;
            return workspaces[0];
        }
        function sourceBoundary(source, workspace) {
            if (!reportIdentity || state.identity !== reportIdentity ||
                !workspace || workspace._epcWorkspace !== state || !workspace.dataset.epcMode ||
                !app.contains(workspace) || workspace.closest('[data-stale="true"]')) return null;
            // A resumed report's fixed source forms are siblings before its
            // workspace. Match one current exact-source marker; never select
            // the first duplicate or another report's otherwise valid form.
            const markers = [...app.querySelectorAll('[id^="source-details-"]')].filter(
                marker => marker.id === 'source-details-' + source);
            if (markers.length !== 1 || !markers[0].isConnected ||
                markers[0].closest('[data-stale="true"]')) return null;
            const boundary = markers[0].closest('[class*="st-key-source_detail_editor_"]');
            if (!boundary?.isConnected || !app.contains(boundary) ||
                boundary.closest('[data-stale="true"]')) return null;
            const enclosing = boundary.closest(workspaceSelector);
            if (enclosing) return enclosing === workspace ? boundary : null;
            const group = boundary.closest('[class*="_source_metadata_corrections"],[class*="_source_manager_panel"]');
            const owners = group?.querySelectorAll('.enfra-source-correction-owner');
            if (owners?.length !== 1 || !owners[0].isConnected ||
                owners[0].dataset.reportIdentity !== reportIdentity ||
                owners[0].closest('[data-stale="true"]')) return null;
            return boundary;
        }
        function syncControls(retiring = false) {
            // The standard alert is already readable while the v2 adapter or
            // native field is a skeleton. Never advertise an inert anchor.
            // Show our link beside the final status; keep the framework's
            // status, alert, source form and all business inputs in their nodes.
            app.querySelectorAll('.enfra-source-correction').forEach(marker => {
                const container = marker.closest('[class*="st-key-source_correction_"]');
                const alert = container?.querySelector('[data-testid="stAlert"]');
                if (!alert) return;
                const loading = [...alert.querySelectorAll('strong')].reverse().find(
                    node => node.textContent === loadingText);
                if (!loading) return;
                const current = alert.querySelector('a[data-enfra-correction-link]');
                const source = marker.dataset.sourceId, kind = marker.dataset.kind;
                const workspace = correctionWorkspace(marker, source, kind);
                const boundary = sourceBoundary(source, workspace);
                const field = boundary && fieldFor(boundary, kind);
                const ready = !retiring && !disposed && ['site', 'date'].includes(kind) &&
                    workspace?._epcWorkspace === state && Boolean(workspace.dataset.epcMode) &&
                    Boolean(boundary) &&
                    !boundary.closest('[data-stale="true"]') &&
                    field?.isConnected && !field.disabled && !field.closest('[data-stale="true"]');
                if (ready && !current) {
                    const link = document.createElement('a');
                    link.textContent = marker.dataset.label;
                    link.setAttribute('href', '#source-details-' + source + '--' + kind);
                    link.setAttribute('data-enfra-correction-link', '');
                    loading.after(link);
                } else if (!ready && current) current.remove();
                // Retain the framework's status node, too. Removing it would
                // make a later ordinary Markdown reconciliation unsafe.
                loading.hidden = Boolean(ready);
            });
        }
        function controlsChanged() {
            if (disposed || controlsFrame !== null) return;
            controlsFrame = requestAnimationFrame(() => {controlsFrame = null;syncControls();nativeRequests();returnLinks();});
        }
        function validExactReturn({link,marker,field,back} = {}) {
            if (state.identity !== reportIdentity ||
                marker?.dataset.navigationOwner !== 'exact-manager-page' ||
                !link?.classList?.contains('enfra-page-correction-request') ||
                !link.dataset.token || marker.dataset.navigationToken !== link.dataset.token ||
                !back?.isConnected || !app.contains(back) || back.hidden ||
                marker.parentElement.querySelector('.enfra-correction-return') !== back) return false;
            const exact = globalThis.ENFRAPictureCorrections?.resolve(app, link, reportIdentity);
            return exact?.marker === marker && exact?.field === field &&
                app.contains(marker) && !field.closest('[inert]') && Boolean(field.getClientRects().length);
        }
        function retireExactPresentation() {
            const task = state.sourceReviewExactReturn;
            if (task?.back.isConnected && app.contains(task.back)) task.back.hidden = true;
            state.sourceReviewExactReturn = null;
        }
        function exactReturnOwner() {
            const task = state.sourceReviewExactReturn;
            if (!task) return null;
            if (validExactReturn(task)) return task;
            retireExactPresentation();
            return null;
        }
        function returnLinks() {
            const exact = exactReturnOwner();
            app.querySelectorAll('.enfra-source-review-return').forEach(link => {
                const hidden = Boolean(exact) || state.identity !== reportIdentity ||
                    link.dataset.sourceId !== state.sourceReviewReturn?.source;
                const label = state.sourceReviewReturn?.target === 'report-section-water'
                    ? 'Return to report pages' : 'Return to review';
                // This runs from the existing DOM lifecycle observer too;
                // unchanged presentation must not schedule another mutation.
                if (link.hidden !== hidden) link.hidden = hidden;
                if (link.textContent !== label) link.textContent = label;
            });
        }
        function exactReady(event) {
            if (disposed || !validExactReturn(event.detail)) return;
            const {link, marker, field, back} = event.detail;
            const consumed = state.managerReturnTokens || (state.managerReturnTokens = new Set());
            if (consumed.has(link.dataset.token)) {
                const active = state.sourceReviewExactReturn;
                if (active?.link !== link || active?.marker !== marker ||
                    active?.field !== field || active?.back !== back) back.hidden = true;
                returnLinks();
                return;
            }
            consumed.add(link.dataset.token);
            // Navigation owns presentation, not persistence. Retain the old
            // legacy task even if this working-state landing's save failed.
            state.sourceReviewExactReturn = {link,marker,field,back};
            returnLinks();
        }
        function owner(node) {
            for (let p = node.parentElement; p; p = p.parentElement)
                if (p.scrollHeight > p.clientHeight && /auto|scroll/.test(getComputedStyle(p).overflowY)) return p;
            return document.scrollingElement;
        }
        function fieldFor(boundary, kind) {
            const labels = kind === 'site' ? ['Source sites', 'Source facility'] : ['Source date'];
            const field = labels.map(label => boundary.querySelector('input[aria-label="'+label+'"]')).find(Boolean);
            if (field || kind !== 'date') return field;
            // The scalar input announces "Select a date." Its visible widget
            // label identifies this source's date without changing semantics.
            const widget = [...boundary.querySelectorAll('[data-testid="stDateInput"]')].find(
                node => node.querySelector('label')?.textContent.trim() === 'Source date');
            return widget?.querySelector('input');
        }
        function keepFocusedVisible(field, boundary, source, workspace, currentWorkspace) {
            // Preview images can expand above an already focused native field.
            // Watch only the current layout, and stop at the first user gesture.
            const layout = app.matches?.('[data-testid="stMainBlockContainer"]') ? app :
                app.querySelector('[data-testid="stMainBlockContainer"]');
            if (typeof ResizeObserver !== 'function' || !layout) return;
            const interactionRoot = app.closest?.('[data-testid="stMain"]') || app;
            let active = true, frameId = null;
            const timers = [];
            const focusedAt = Date.now();
            function onScroll() {
                // Only the restore-scroll race is corrected: it lands in
                // the same settle as the focus. A later scroll is
                // navigation (a click scrolling its target into view, an
                // anchor jump) and must not be fought — layout shifts
                // still correct through the observers below.
                if (Date.now() - focusedAt <= 3000) scheduleVisibilityCheck();
            }
            function scheduleVisibilityCheck() {
                if (!active || frameId !== null) return;
                frameId = requestAnimationFrame(() => {
                    frameId = null;
                    if (!active || disposed || document.activeElement !== field ||
                        currentWorkspace() !== workspace || sourceBoundary(source, workspace) !== boundary ||
                        !field.isConnected || field.closest('[data-stale="true"]')) {stop();return;}
                    const rect = field.getBoundingClientRect();
                    // A field can be inside the viewport yet unreachable: a
                    // date popover positioned from a pre-shift rect, or a
                    // sticky bar, can cover its center. Re-centering fires
                    // the scroll the popover listens to, so it repositions
                    // clear of the field.
                    const hit = typeof document.elementFromPoint === 'function'
                        ? document.elementFromPoint(
                            rect.x + rect.width / 2, rect.y + rect.height / 2)
                        : null;
                    const obscured = Boolean(hit) && hit !== field &&
                        !field.contains(hit) && !hit.contains(field);
                    if (rect.top < 0 || rect.bottom > window.innerHeight || obscured)
                        field.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
                });
            }
            const observer = new ResizeObserver(scheduleVisibilityCheck);
            // Some browsers keep the outer scrollport at a fixed height. Watch
            // the source form's ancestors too, and detect newly inserted content.
            const mutations = new MutationObserver(scheduleVisibilityCheck);
            function stop() {
                if (!active) return;
                active = false;observer.disconnect();mutations.disconnect();clearTimeout(deadline);
                timers.forEach(clearTimeout);
                if (frameId !== null) cancelAnimationFrame(frameId);
                for (const type of ['pointerdown','keydown','wheel','touchstart'])
                    interactionRoot.removeEventListener(type, stop, true);
                interactionRoot.removeEventListener('scroll', onScroll, true);
            }
            // Layout shifts can land well after focus on a slow device
            // (a preview finishing, a late disclosure), so the watcher
            // lives while the field stays focused and untouched; the
            // gesture, focus-loss, workspace and boundary stops above
            // bound it, and this deadline only retires a forgotten one.
            const deadline = setTimeout(stop, 120000);
            for (const type of ['pointerdown','keydown','wheel','touchstart'])
                interactionRoot.addEventListener(type, stop, true);
            // A scroll is not a mutation or resize: the workspace's own
            // restore-scroll can move the port after this focus landed,
            // stranding the field outside the viewport with no observer
            // ever firing again. Watch scrolls too, and re-check on a
            // short fuse for races that settle without any event.
            interactionRoot.addEventListener('scroll', onScroll, true);
            timers.push(setTimeout(scheduleVisibilityCheck, 150));
            timers.push(setTimeout(scheduleVisibilityCheck, 500));
            observer.observe(layout);
            for (let node = boundary; node && node !== layout; node = node.parentElement)
                observer.observe(node);
            mutations.observe(layout, {childList:true, subtree:true});
            cancelPending = stop;
        }
        function focusWhenReady(boundary, kind, source, workspace, link, focused = () => {},
                                currentWorkspace = () => correctionWorkspace(link, source, kind)) {
            cancelPending();
            let active = true, waiting = false, deadline = null;
            const observer = new MutationObserver(schedule);
            function stop() {
                if (!active) return;
                active = false;
                observer.disconnect();
                if (deadline !== null) clearTimeout(deadline);
                if (frame !== null) {cancelAnimationFrame(frame);frame = null;}
                app.removeEventListener('pointerdown', stop, true);
                app.removeEventListener('keydown', stop, true);
            }
            function schedule() {
                if (!active || disposed || frame !== null) return;
                frame = requestAnimationFrame(() => {frame = null;attempt();});
            }
            function attempt() {
                if (!active || disposed) return;
                if (currentWorkspace() !== workspace ||
                    sourceBoundary(source, workspace) !== boundary) {stop();return;}
                const field = fieldFor(boundary, kind);
                if (field?.closest('[data-stale="true"]')) {stop();return;}
                if (!field || field.disabled || !field.isConnected || field.closest('[inert]')) return;
                // Wait for native opening animation, never an endless loading
                // shimmer elsewhere in this panel. No observer survives 5s.
                const animations = (boundary.getAnimations?.({subtree:true}) || []).filter(
                    animation => animation.playState === 'running' &&
                    animation.effect?.getComputedTiming?.().endTime !== Infinity);
                if (animations.length) {
                    if (!waiting) {
                        waiting = true;
                        Promise.allSettled(animations.map(animation => animation.finished)).then(() => {
                            waiting = false;schedule();
                        });
                    }
                    return;
                }
                stop();
                field.focus({preventScroll:true});
                field.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
                focused();
                keepFocusedVisible(field, boundary, source, workspace, currentWorkspace);
            }
            cancelPending = stop;
            observer.observe(boundary, {subtree:true, childList:true, attributes:true,
                attributeFilter:['inert','open','disabled','style','data-stale']});
            app.addEventListener('pointerdown', stop, true);
            app.addEventListener('keydown', stop, true);
            deadline = setTimeout(stop, 5000);
            schedule();
        }
        function openDisclosures(boundary) {
            const parents=[];
            for(let p=boundary.parentElement;p;p=p.parentElement) if(p.tagName==='DETAILS') parents.unshift(p);
            [...parents,...boundary.querySelectorAll('details')].forEach(details => {
                // During native closing animation open remains true while
                // the direct Streamlit body is already inert. Reopen through
                // that same native transition; never remove inert ourselves.
                const body = details.querySelector(':scope > [data-testid="stExpanderDetails"]');
                if (!details.open || body?.hasAttribute('inert'))
                    details.querySelector(':scope > summary')?.click();
            });
        }
        function requestWorkspace(request) {
            if (!request?.isConnected || !app.contains(request) ||
                request.closest('[data-stale="true"]') || state.identity !== reportIdentity) return null;
            const enclosing = request.closest(workspaceSelector);
            if (enclosing) return enclosing._epcWorkspace === state && enclosing.dataset.epcMode ? enclosing : null;
            const group = request.closest('[class*="_source_manager_panel"]');
            const owners = group?.querySelectorAll('.enfra-source-correction-owner');
            if (owners?.length !== 1 || !owners[0].isConnected ||
                owners[0].dataset.reportIdentity !== reportIdentity ||
                owners[0].closest('[data-stale="true"]')) return null;
            const workspaces = app.querySelectorAll(workspaceSelector);
            return workspaces.length === 1 && workspaces[0]._epcWorkspace === state &&
                workspaces[0].dataset.epcMode ? workspaces[0] : null;
        }
        function nativeRequests() {
            const request = app.querySelector('.enfra-source-review-target');
            const workspace = requestWorkspace(request);
            const token = request?.dataset.token;
            if (workspace && token && token !== state.sourceReviewFocusToken && token !== nativeToken &&
                ['site', 'date'].includes(request.dataset.field)) {
                const boundary = sourceBoundary(request.dataset.sourceId, workspace);
                if (boundary) {
                    nativeToken = token;
                    openDisclosures(boundary);
                    focusWhenReady(boundary, request.dataset.field, request.dataset.sourceId, workspace, request,
                        () => {state.sourceReviewFocusToken = token;}, () => requestWorkspace(request));
                }
            }
            const pageRequest = app.querySelector('.enfra-report-page-target');
            const pageWorkspace = requestWorkspace(pageRequest);
            const pageToken = pageRequest?.dataset.token;
            const context = pageWorkspace && document.getElementById('source-page-context-' + pageRequest.dataset.sourceId);
            const ownsPage = () => context?.isConnected && app.contains(context) &&
                !context.closest('[data-stale="true"]') && context.closest(workspaceSelector) === pageWorkspace;
            if (ownsPage() && pageToken && pageToken !== state.sourcePageFocusToken && pageFrame === null) {
                pageFrame = requestAnimationFrame(() => {
                    pageFrame = null;
                    if (disposed || !ownsPage() || requestWorkspace(pageRequest) !== pageWorkspace ||
                        document.getElementById('source-page-context-' + pageRequest.dataset.sourceId) !== context) return;
                    state.sourcePageFocusToken = pageToken;
                    context.setAttribute('tabindex', '-1');context.focus({preventScroll:true});
                    context.scrollIntoView({block:'center',inline:'nearest',behavior:'instant'});
                });
            }
        }
        function click(event) {
            if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
            const button=event.target?.closest?.('button');
            // The page-context container key is view-scoped
            // (st-key-<scope>_source_page_correction_<id>) so two sections
            // can review one page; match the scoped suffix, not one scope.
            const pageContext=button?.closest?.('[class*="st-key-"][class*="_source_page_correction_"]')?.querySelector?.('.enfra-source-page-correction');
            if(pageContext?.dataset?.returnTarget==='report-section-water') {
                const section=app.querySelector('#report-section-water');
                if(section) {
                    retireExactPresentation();
                    state.sourceReviewReturn={source:pageContext.dataset.sourceId,target:'report-section-water',
                        anchor:'source-page-context-'+pageContext.dataset.sourceId,link:button,
                        linkTop:button.getBoundingClientRect().top,reviewTop:section.getBoundingClientRect().top};
                    returnLinks();return;
                }
            }
            const warning=button?.closest?.('[class*="st-key-monthly_source_warning_"]')?.querySelector?.('.enfra-source-warning');
            const reviewTarget=currentAnchor('report-review');
            if (warning?.dataset.navigationOwner === 'exact-manager-page') {
                // This native callback may still be rejected. Do not create
                // a second legacy task or retire an earlier valid Return.
                // Only the accepted exact destination can hand ownership over.
                return;
            }
            if(warning&&reviewTarget) {
                // Let the native callback select/open the source and commit
                // any delivered edits. Only remember presentation context.
                retireExactPresentation();
                state.sourceReviewReturn={source:warning.dataset.sourceId,link:button,
                    linkTop:button.getBoundingClientRect().top,reviewTop:reviewTarget.getBoundingClientRect().top};
                returnLinks();return;
            }
            const link = event.target?.closest?.('a');
            if (!link || !app.contains(link)) return;
            if (link === state.sourceReviewExactReturn?.back) {
                // The existing workspace handler performs the actual Return.
                // Restore only our prior presentation, without scrolling.
                retireExactPresentation();
                returnLinks();
                return;
            }
            if (link.classList.contains('enfra-source-review-return')) {
                const prior = state.sourceReviewReturn;
                const review = currentAnchor(prior?.target || 'report-review');
                if (!prior || !review) return;
                event.preventDefault();
                cancelPending();
                const origin = prior.link;
                const originCurrent = origin?.isConnected &&
                    !origin.closest('[data-stale="true"], [inert]') &&
                    Boolean(origin.getClientRects().length);
                const original = originCurrent ? origin : (prior.anchor ? currentAnchor(prior.anchor) : null) || review;
                const scroll = owner(original);
                const top = original === review ? prior.reviewTop : prior.linkTop;
                // Retire our own affordance before measuring the destination.
                // Its removal can change the warning's document position;
                // restoring first leaves WebKit one line above that position.
                state.sourceReviewReturn = null;
                returnLinks();
                original.setAttribute('tabindex', '-1');
                original.focus({preventScroll:true});
                scroll.scrollTop += original.getBoundingClientRect().top - top;
                return;
            }
            const match = /^#source-details-(.+)--(site|date)$/.exec(link.getAttribute('href') || '');
            if (!match) return;
            event.preventDefault();
            const workspace = correctionWorkspace(link, match[1], match[2]);
            const boundary = sourceBoundary(match[1], workspace);
            const review = currentAnchor('report-review');
            if (!boundary || !review) return;
            const field = fieldFor(boundary, match[2]);
            if (field?.disabled || field?.closest('[data-stale="true"]')) return;
            retireExactPresentation();
            state.sourceReviewReturn = {source:match[1], link,
                linkTop:link.getBoundingClientRect().top, reviewTop:review.getBoundingClientRect().top};
            // Activate the native summary so Streamlit updates the body's
            // inert state as well as details.open. Setting open alone makes
            // the form visible while leaving its inputs unable to take focus.
            // Opening the disclosure never submits or accepts source details.
            openDisclosures(boundary);
            returnLinks();
            // Cold native fields can still be skeletons at this point. Open
            // the real panel now and hand focus over once its input exists.
            focusWhenReady(boundary, match[2], match[1], workspace, link);
        }
        app.addEventListener('click', click);
        app.addEventListener('enfra-exact-correction-ready', exactReady);
        // This display-only observer also sees newly streamed warnings and
        // lazy native controls. It does not wait for unrelated/offscreen
        // previews, read values, submit, or use a timer as readiness proof.
        const controlsObserver = new MutationObserver(controlsChanged);
        controlsObserver.observe(app, {subtree:true, childList:true, attributes:true,
            attributeFilter:['disabled','inert','data-stale','data-epc-mode','data-report-identity','data-source-id','data-kind','data-navigation-owner','data-navigation-token','data-token','id']});
        controlsChanged();
        // A valid correction can remove its warning and form. The keyed return
        // location stays mounted; reveal it again after that ordinary rerun.
        returnLinks();
        nativeRequests();
        return () => {
            disposed=true;cancelPending();controlsObserver.disconnect();
            if (pageFrame !== null) cancelAnimationFrame(pageFrame);
            if (controlsFrame !== null) cancelAnimationFrame(controlsFrame);
            syncControls(true);
            app.removeEventListener('click',click);
            app.removeEventListener('enfra-exact-correction-ready',exactReady);
        };
    },
};
