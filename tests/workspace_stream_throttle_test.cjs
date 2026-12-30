const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

// Runs the real throttle code from workspace_layout.js with stubbed browser
// objects: measurements during a streaming rerun are limited, the last one is
// not lost, and an idle page measures on the very next frame as before.
function harness() {
    const source = fs.readFileSync('app/workspace_layout.js', 'utf8');
    const start = source.indexOf('const STREAM_MEASURE_INTERVAL');
    const end = source.indexOf('const resize = new ResizeObserver', start);
    const code = source.slice(start, end);
    const state = {running: true, clock: 0, measures: 0, frames: [], pairs: []};
    const context = {
        document: {querySelector: () => ({getAttribute: () => state.running ? 'running' : 'notRunning'})},
        globalThis: {performance: {now: () => state.clock}},
        requestAnimationFrame: callback => {state.frames.push(callback); return state.frames.length;},
        cancelAnimationFrame: id => {state.frames[id - 1] = () => {};},
        data: {pagedSerial: 1}, state: {mode: 'wide'}, completePairs: () => state.pairs.map(pair => ({pair})),
        measure: () => {
            state.measures += 1; context.frame = null;
            state.pairs.forEach(pair => pair.classList.add('epc-workspace-pair'));
        }, frame: null, disposed: false,
    };
    vm.createContext(context);
    vm.runInContext('var frame=null,disposed=false;' + code.replace(/^const /, 'var ').replace(/let lastMeasure/, 'var lastMeasure'), context);
    state.context = context;
    state.step = (ms = 16) => {
        state.clock += ms;
        const pending = state.frames.splice(0);
        pending.forEach(callback => callback());
    };
    return state;
}

test('streaming rerun measures about once per interval, not every frame', () => {
    const h = harness();
    h.context.schedule();
    for (let i = 0; i < 200; i += 1) {h.step(); h.context.schedule();}
    // 200 frames of ~16 ms is 3.2 s: at most one measure per 600 ms plus the first.
    assert.ok(h.measures >= 1 && h.measures <= 7, 'measures=' + h.measures);
});

test('the final measurement runs on the first frame after the script stops', () => {
    const h = harness();
    h.context.schedule();
    for (let i = 0; i < 10; i += 1) {h.step(); h.context.schedule();}
    const before = h.measures;
    h.running = false;
    h.step();
    assert.equal(h.measures, before + 1);
});

test('an idle page measures on the next frame', () => {
    const h = harness();
    h.running = false;
    h.context.schedule();
    h.step();
    assert.equal(h.measures, 1);
    h.context.schedule();
    h.step(1);
    assert.equal(h.measures, 2);
});

test('a stream that never ends is still measured every interval', () => {
    const h = harness();
    for (let i = 0; i < 1200; i += 1) {h.context.schedule(); h.step();}
    assert.ok(h.measures >= 25 && h.measures <= 35, 'measures=' + h.measures);
});

const page = () => {const classes = new Set(); return {classList: {add: name => classes.add(name), contains: name => classes.has(name)}};};

test('a page that just arrived is laid out at once, and only once', () => {
    const h = harness();
    h.context.schedule(); h.step(1000);
    assert.equal(h.measures, 1);
    h.context.schedule();
    h.pairs = [page()];
    h.context.layOutNewPage();
    assert.equal(h.measures, 2, 'before the next frame, inside the interval');
    for (let i = 0; i < 20; i += 1) {h.context.layOutNewPage(); h.context.schedule(); h.step();}
    assert.equal(h.measures, 2, 'the interval still holds for the same page');
});

test('the first layout and the other workspaces keep their own timing', () => {
    for (const change of [h => {h.context.state.mode = null;}, h => {h.context.data.pagedSerial = null;}]) {
        const h = harness();
        h.pairs = [page()]; change(h);
        h.context.layOutNewPage();
        assert.equal(h.measures, 0);
    }
});
