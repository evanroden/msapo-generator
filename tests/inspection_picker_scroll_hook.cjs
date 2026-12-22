// Execute the exact pinned native hook with explicit positive and negative owners.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const [file, scenario] = process.argv.slice(2);
const source = fs.readFileSync(file, 'utf8');
const start = source.indexOf('function Jt(e)'), end = source.indexOf('function Yt()', start);
const latestStart = source.indexOf('function Ze('), latestEnd = source.indexOf('var Qe=', latestStart);
assert.ok(start >= 0 && end > start && latestStart >= 0 && latestEnd > latestStart);
const hook = source.slice(latestStart, latestEnd) + source.slice(start, end);
class Node {
  constructor(parent=null) { this.parentNode=parent; this.scrollTop=0; this.scrollLeft=0; }
  contains(child) { for(let n=child;n;n=n.parentNode) if(n===this) return true; return false; }
}
class HTMLInputElement extends Node {}
class HTMLTextAreaElement extends Node {}
const doc=new Node(), root=new Node(doc), pane=new Node(root), trigger=new Node(pane), unrelated=new Node(root);
doc.scrollingElement=root;
const ownerKey='st-key-test_inspection_review_selected';
const owner={classList:[scenario==='other_owner'?'st-key-test_inspection_review_selected_old':ownerKey]};
const panel={classList:{contains(key){return scenario!=='other_panel'&&key==='st-key-test_inspection_review_panel';}}};
trigger.querySelector=() => scenario==='other_label'?null:{};
trigger.closest=(query) => query.includes('_inspection_review_selected')?owner:query.includes('_inspection_review_panel')?panel:null;
const win={}, handlers=new Set(); let cleanup, closes=0;
win.addEventListener=(event,fn,capture)=>{assert.equal(event,'scroll');assert.equal(capture,true);handlers.add(fn)};
win.removeEventListener=(event,fn)=>handlers.delete(fn);
const native=new Function('u','Xe','z','Node','HTMLInputElement','HTMLTextAreaElement','L','window','document','qt',`${hook};return Jt;`)(
  {useEffect:fn=>{cleanup=fn()},useRef:value=>({current:value}),useCallback:fn=>fn},fn=>fn(),event=>event.target,
  Node,HTMLInputElement,HTMLTextAreaElement,(parent,child)=>parent.contains(child),win,doc,new WeakMap());
native({triggerRef:{current:trigger},isOpen:true,onClose:()=>closes++});
const target=scenario==='unrelated_scroll'?unrelated:pane; target.scrollTop=90;
for(const fn of handlers) fn({target});
assert.equal(closes,scenario==='owned'||scenario==='unrelated_scroll'?0:1);
cleanup(); assert.equal(handlers.size,0);
