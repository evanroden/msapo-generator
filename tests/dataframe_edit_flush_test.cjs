'use strict';
const assert = require('node:assert/strict');
const {before, after} = JSON.parse(process.argv[2]);
function hooks() {
  const slots=[]; let cursor=0, effects=[];
  const same=(a,b)=>a&&b&&a.length===b.length&&a.every((x,i)=>Object.is(x,b[i]));
  const U={
    useState(init){const i=cursor++;slots[i]??={value:typeof init==='function'?init():init};return [slots[i].value,x=>{slots[i].value=typeof x==='function'?x(slots[i].value):x}]},
    useRef(init){const i=cursor++;slots[i]??={current:init};return slots[i]},
    useCallback(fn,deps){const i=cursor++;if(!slots[i]||!same(slots[i].deps,deps))slots[i]={value:fn,deps};return slots[i].value},
    useEffect(fn,deps){const i=cursor++;if(!slots[i]||!same(slots[i].deps,deps)){const old=slots[i];slots[i]={deps};effects.push(()=>{old?.cleanup?.();slots[i].cleanup=fn()})}},
  };
  return {U,render(fn,props){cursor=0;const value=fn(props);for(const f of effects)f();effects=[];return value}};
}
function run(source,{disabled=false,hasAction=true,pending=true,select=true}={}) {
  const env=hooks(), frames=[], sent=[];
  let dirty=pending, flushes=0;
  const hook=new Function('U','requestAnimationFrame','cancelAnimationFrame','zl','Dh','Bl','return '+source)(
    env.U,fn=>{frames.push(fn);return frames.length},()=>{},()=>true,
    (column,map)=>map[column.name]?column.name:undefined,
    ()=>({kind:'menu',actions:['Insert blank above'],bounds:{clickY:300,clickX:190}}));
  const props={element:{id:'grid',formId:'',buttonClickWidgets:hasAction?{row:'action'}:{}},
    widgetMgr:{setStringTriggerValue:(_id,value)=>sent.push(['action',JSON.parse(value)])},
    columns:[{name:'row'}],getCellContent:()=>({}),getOriginalIndex:x=>x,theme:{},disabled,
    flushEditState:()=>{flushes++;if(dirty){sent.push(['edit','pending cell']);dirty=false}}};
  let h=env.render(hook,props);
  h.onCellClicked([0,0],{bounds:{},localEventX:5,localEventY:5,preventDefault(){}});
  for(const f of frames.splice(0))f();
  h=env.render(hook,props);
  if(select&&h.buttonActionMenu)h.handleMenuSelectAction('Insert blank above');
  return {sent,flushes};
}
assert.deepEqual(run(before).sent,[['action',{row:0,label:'Insert blank above'}]]);
assert.deepEqual(run(after).sent,[['edit','pending cell'],['action',{row:0,label:'Insert blank above'}]]);
assert.deepEqual(run(after,{pending:false}).sent,[['action',{row:0,label:'Insert blank above'}]]);
for(const option of [{disabled:true},{hasAction:false},{select:false}]) {
  const result=run(after,option); assert.deepEqual(result.sent,[]); assert.equal(result.flushes,0);
}
console.log('PASS native DataFrame action flush ordering and guards');
