// Blur the focused date input before a button click or on Enter, never from a calendar popover.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
global.globalThis.queueMicrotask ||= queueMicrotask;
eval(fs.readFileSync(path.join(__dirname, '..', 'app', 'monthly_report_date_commit.js'), 'utf8'));
function setup(opts = {}) {
  const listeners = {}, calls = [];
  const input = {tagName: 'INPUT', value: opts.value || '', blur() { calls.push('blur'); doc.activeElement = null; },
    focus() { calls.push('focus'); doc.activeElement = input; },
    closest: s => s.includes('stDateInput') ? input : null};
  const calendar = opts.calendar ? {} : null;
  const doc = {activeElement: input,
    querySelector: () => calendar,
    addEventListener: (t, f) => (listeners[t] ||= []).push(f),
    removeEventListener: (t, f) => { listeners[t] = (listeners[t] || []).filter(x => x !== f); }};
  const button = {tagName: 'BUTTON', closest: s => s.includes('button') ? button : null};
  const popoverCell = {tagName: 'DIV', closest: s => s.includes('button') ? popoverCell : s.includes('popover') ? popoverCell : null};
  const fire = (t, e) => (listeners[t] || []).forEach(f => f(e));
  return {doc, input, button, popoverCell, calls, fire, listeners};
}
(async () => {
  let c = setup();
  const dispose = globalThis.ENFRADateCommit.install(c.doc);
  c.fire('pointerdown', {target: c.button});
  assert.deepEqual(c.calls, ['blur'], 'button pointerdown blurs the focused date input');
  c = setup(); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('pointerdown', {target: c.popoverCell});
  assert.deepEqual(c.calls, [], 'a calendar popover click keeps focus');
  c = setup(); globalThis.ENFRADateCommit.install(c.doc);
  const ownControl = {tagName: 'BUTTON', closest: s => (s.includes('stDateInput') || s.includes('button')) ? ownControl : null};
  c.fire('pointerdown', {target: ownControl});
  assert.deepEqual(c.calls, [], "the date field's own Clear control never blurs first (it would reopen the calendar)");
  c = setup(); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('keydown', {key: 'Enter', target: c.input});
  await Promise.resolve();
  assert.deepEqual(c.calls, ['blur'], 'Enter blurs the date input after native handling');
  c = setup(); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('keydown', {key: 'a', target: c.input});
  await Promise.resolve();
  assert.deepEqual(c.calls, [], 'other keys never blur');
  c = setup({value: '2026-11-13', calendar: true}); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('input', {target: c.input});
  await Promise.resolve();
  assert.deepEqual(c.calls, ['blur'], 'a fully typed date dismisses the open calendar');
  c = setup({value: '2026-11-1', calendar: true}); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('input', {target: c.input});
  await Promise.resolve();
  assert.deepEqual(c.calls, [], 'a partial date keeps the calendar open');
  c = setup({value: '2026-11-13'}); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('input', {target: c.input});
  await Promise.resolve();
  assert.deepEqual(c.calls, [], 'no open calendar keeps focus');
  c = setup(); globalThis.ENFRADateCommit.install(c.doc);
  const mk = (button) => { const cell = {tagName: 'DIV', closest: s => s.includes('gridcell') ? cell : s.includes('baseweb="calendar"') ? cell : null}; return {target: cell, button, prevented: false, preventDefault() { this.prevented = true; }}; };
  let ev = mk(0); c.fire('mousedown', ev);
  assert.equal(ev.prevented, true, 'mouse day pick never moves focus off the date input');
  ev = mk(2); c.fire('mousedown', ev);
  assert.equal(ev.prevented, false, 'non-primary buttons are untouched');
  c = setup(); globalThis.ENFRADateCommit.install(c.doc); c.doc.activeElement = null;
  ev = mk(0); c.fire('mousedown', ev);
  assert.equal(ev.prevented, false, 'no focused date input leaves mousedown alone');
  c = setup(); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('click', {target: c.input});
  assert.deepEqual(c.calls, ['blur', 'focus'], 'a click on the already-focused date input re-fires focus so the calendar can reopen');
  c = setup({calendar: true}); globalThis.ENFRADateCommit.install(c.doc);
  c.fire('click', {target: c.input});
  assert.deepEqual(c.calls, [], 'a click with the calendar open leaves focus alone');
  const d = setup(); const off = globalThis.ENFRADateCommit.install(d.doc); off();
  d.fire('pointerdown', {target: d.button});
  assert.deepEqual(d.calls, [], 'dispose removes the listeners');
  console.log('ok');
})();
