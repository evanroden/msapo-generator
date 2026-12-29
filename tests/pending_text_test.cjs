// Text typed just before the connection drops goes out once its field works again.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '..', 'app', 'workspace_pending_text.js'), 'utf8');
global.FocusEvent = class { constructor(type, options) { Object.assign(this, {type, ...options}); } };
function setup() {
  delete globalThis.ENFRAPendingText;
  const observers = new Set(), listeners = {};
  global.MutationObserver = class {
    constructor(callback) { this.callback = callback; }
    observe(node, options) {
      assert.deepEqual(options, {attributes: true, attributeFilter: ['disabled']});
      this.node = node; observers.add(this);
    }
    disconnect() { observers.delete(this); }
  };
  (0, eval)(source);
  const app = {state: 'CONNECTED', getAttribute: () => app.state};
  const doc = {activeElement: null,
    querySelector: s => s === '[data-testid="stApp"]' ? app : null,
    addEventListener: (type, f, capture) => { assert.equal(capture, true); (listeners[type] ||= []).push(f); },
    removeEventListener: (type, f) => { listeners[type] = (listeners[type] || []).filter(x => x !== f); }};
  // `taken` counts the leave events that got past the document to Streamlit.
  const fire = (type, target) => {
    const event = {type, target, stopped: false, stopPropagation() { event.stopped = true; }};
    (listeners[type] || []).forEach(f => f(event));
    if (type === 'focusout' && !event.stopped) target.taken += 1;
  };
  const field = (widget = 'stTextInput', tag = 'input') => {
    const node = {disabled: false, isConnected: true, taken: 0,
      matches: s => s.split(',').includes('[data-testid="' + widget + '"] ' + tag),
      dispatchEvent: event => { assert.equal(event.bubbles, true); fire(event.type, node); }};
    return node;
  };
  const type = node => { doc.activeElement = node; fire('input', node); };
  const leave = node => { doc.activeElement = null; fire('focusout', node); };
  const disable = (node, value) => {
    node.disabled = value;
    [...observers].filter(o => o.node === node).forEach(o => o.callback());
  };
  const drop = node => { app.state = 'PINGING_SERVER'; disable(node, true); };
  const restore = node => { app.state = 'CONNECTED'; disable(node, false); };
  const install = () => globalThis.ENFRAPendingText.install(doc);
  return {doc, app, field, type, leave, disable, drop, restore, install, observers, listeners};
}
for (const [widget, tag] of [['stTextInput', 'input'], ['stTextArea', 'textarea'], ['stNumberInput', 'input']]) {
  const c = setup(), node = c.field(widget, tag); c.install();
  c.type(node); c.drop(node); c.leave(node);
  assert.equal(node.taken, 0, widget + ': nothing is taken while no message can be sent');
  c.restore(node);
  assert.equal(node.taken, 1, widget + ': the text goes out as soon as the field works again');
  c.drop(node); c.restore(node);
  assert.equal(node.taken, 1, widget + ': a later interruption repeats nothing');
}
let c = setup(), node = c.field(); c.install();
c.type(node); c.drop(node); c.doc.activeElement = null; c.restore(node);
assert.equal(node.taken, 1, 'a browser that never reports the lost focus is covered too');
c = setup(); node = c.field(); c.install();
c.type(node); c.disable(node, true); c.leave(node); c.app.state = 'PINGING_SERVER';
assert.equal(node.taken, 1, 'the focus can go before the page says it is offline, when React ignores the event');
c.restore(node);
assert.equal(node.taken, 2, 'so the event is repeated then as well');
c = setup(); node = c.field(); c.install();
c.type(node); c.leave(node);
assert.equal(node.taken, 1, 'text left normally is taken at once');
c.drop(node); c.restore(node);
assert.equal(node.taken, 1, 'and is not repeated after an interruption');
c = setup(); node = c.field(); c.install();
c.type(node); c.drop(node); c.restore(node);
assert.equal(node.taken, 0, 'a field that kept its focus is left to its reader');
c.leave(node);
assert.equal(node.taken, 1, 'whose own leaving hands the text over');
c = setup(); node = c.field('stTextArea', 'textarea'); c.install();
c.type(node); c.disable(node, true); c.leave(node);
assert.equal(node.taken, 1, 'a field the form itself disables keeps its native handling');
c = setup(); node = c.field('stSelectbox'); c.install();
c.type(node); c.drop(node); c.leave(node); c.restore(node);
assert.equal(node.taken, 1, 'a search in a list is not typed text');
c = setup(); node = c.field(); c.install()();
assert.deepEqual([c.listeners.input, c.listeners.focusout, c.observers.size], [[], [], 0], 'dispose removes everything');
let dispose = c.install();
c.type(node); c.drop(node); c.leave(node); dispose(); dispose = c.install(); c.restore(node);
assert.equal(node.taken, 1, 'a redraw during the interruption keeps the pending text');
c.type(node); c.drop(node); c.leave(node); dispose(); c.restore(node); c.install();
assert.equal(node.taken, 2, 'and text whose field came back between two installs');
dispose(); c.install();
assert.equal(node.taken, 2, 'installing again repeats nothing');
c = setup(); node = c.field(); c.install();
c.type(node); c.drop(node); c.leave(node); node.isConnected = false; c.restore(node);
assert.equal(node.taken, 0, 'a field that is gone is forgotten');
assert.equal(c.observers.size, 0);
c = setup(); node = c.field(); const other = c.field(); c.install();
c.type(node); c.leave(node); c.type(other); c.drop(other); c.leave(other); c.disable(node, true); c.disable(node, false); c.restore(other);
assert.deepEqual([node.taken, other.taken], [1, 1], 'only the field typed in last is pending');
console.log('ok');
