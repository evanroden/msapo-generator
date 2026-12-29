const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// #1529: pointerdown landed on the Shared report history disclosure, then two
// preview areas above it grew (30px + 60px) before pointerup, shifting the
// disclosure 90px so the click landed elsewhere. The pressed summary must stay
// under the pointer for the whole press, without consuming or synthesizing
// any event (the native click, and the preview gate it opens, stay intact).
function harness(holders = 1) {
    const source = fs.readFileSync('app/workspace_layout.js', 'utf8');
    const start = source.indexOf('// history-press-layout:start');
    const end = source.indexOf('// history-press-layout:end');
    assert.ok(start >= 0 && end > start, 'history press layout guard missing');
    const code = source.slice(start, end);
    const listeners = {}, windows = {}, frames = new Map();
    let next = 1, offset = 300;
    const on = (map, type, fn) => {(map[type] ??= []).push(fn);};
    const owner = {classList: ['st-key-monthly_history_open']};
    const summary = {
        isConnected: true,
        closest(selector) {
            if (selector === 'summary') return this;
            if (selector.includes('_history_open')) return owner;
            return null;
        },
        getBoundingClientRect: () => ({x: 20, y: offset - scrollport.scrollTop, width: 200, height: 40}),
    };
    // Real placement (monthly_report_guided.py): the Shared report history
    // expander renders after the workspace block, so the summary is NOT
    // inside root; it is identified only by its unique st-key holder.
    const root = {contains: () => false};
    const scrollport = {isConnected: true, scrollTop: 0};
    const document = {hidden: false, addEventListener: (t, f) => on(listeners, t, f),
        removeEventListener: () => {},
        querySelectorAll: sel => sel === '.st-key-monthly_history_open'
            ? Array.from({length: holders}, () => owner) : [],
        querySelector: sel => sel === '.st-key-monthly_history_open' ? owner : null};
    const window = {addEventListener: (t, f) => on(windows, t, f), removeEventListener: () => {}};
    const context = {document, window, root, scrollport, state: {ownsScroll: false},
        disposed: false, subscriptions: [],
        requestAnimationFrame: f => {frames.set(next, f); return next++;},
        cancelAnimationFrame: i => frames.delete(i)};
    vm.createContext(context);
    vm.runInContext(code, context);
    const fire = (type, fields = {}, win = false) => {
        for (const f of (win ? windows : listeners)[type] || [])
            f({isTrusted: true, isPrimary: true, button: 0, pointerType: 'mouse',
               pointerId: 1, clientX: 40, clientY: 320, target: summary, ...fields});
    };
    const step = () => {const pending = [...frames.values()]; frames.clear(); pending.forEach(f => f());};
    return {fire, step, summary, scrollport, frames,
        shift(n) {offset += n; step();},
        get y() {return summary.getBoundingClientRect().y;}};
}

test('pressed history summary stays put while previews above grow 90px', () => {
    const h = harness();
    h.fire('pointerdown');
    h.shift(30);
    assert.equal(h.y, 300);
    h.shift(60);
    assert.equal(h.y, 300);
    h.fire('pointerup');
    h.shift(50);
    assert.equal(h.y, 350, 'compensation ends at pointerup');
    assert.equal(h.frames.size, 0);
});

test('drag, wheel and keyboard cancel compensation', () => {
    for (const cancel of [
        h => h.fire('pointermove', {clientX: 60}),
        h => h.fire('wheel'),
        h => h.fire('keydown'),
        h => h.fire('pointercancel'),
    ]) {
        const h = harness();
        h.fire('pointerdown');
        cancel(h);
        h.shift(90);
        assert.equal(h.y, 390);
    }
});

test('unrelated or untrusted presses are ignored', () => {
    for (const fields of [{isTrusted: false}, {isPrimary: false}, {button: 2},
                          {target: {closest: () => null}}]) {
        const h = harness();
        h.fire('pointerdown', fields);
        h.shift(90);
        assert.equal(h.y, 390);
    }
});

test('duplicated history holder outside the workspace is ignored', () => {
    const h = harness(2);
    h.fire('pointerdown');
    h.shift(90);
    assert.equal(h.y, 390);
});

test('user scroll during the press cancels compensation', () => {
    const h = harness();
    h.fire('pointerdown');
    h.scrollport.scrollTop = 100;
    h.shift(90);
    assert.equal(h.scrollport.scrollTop, 100);
});
