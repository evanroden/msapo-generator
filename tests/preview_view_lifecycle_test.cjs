// Model repeated Streamlit v2 render invocations on one mounted shadow root.
// This deliberately queues an old observer after the new two-page DOM exists.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const runInNewContext = vm.runInNewContext;
vm.runInNewContext = (source,context) => runInNewContext(source,{
    requestAnimationFrame:callback=>{callback();return null;},cancelAnimationFrame:()=>{},...context,
});

class Element {
    constructor(tag='div') {Object.assign(this,{tag,children:[],dataset:{},style:{},listeners:new Map(),clientHeight:500,clientWidth:400,scrollTop:0,offsetTop:0});}
    append(...children) {for(const child of children)child.parent=this;this.children.push(...children);}
    get parentElement() {return this.parent || null;}
    get nextElementSibling() {return this.parent?.children[this.parent.children.indexOf(this)+1] || null;}
    insertBefore(child,before) {child.remove();child.parent=this;this.children.splice(before?this.children.indexOf(before):this.children.length,0,child);}
    prepend(child) {this.insertBefore(child,this.children[0]);}
    replaceChildren(...children) {this.children=children;}
    remove() {if(this.parent)this.parent.children=this.parent.children.filter(child=>child!==this);}
    querySelectorAll(selector) {
        const matches = element => selector.startsWith('.') ? element.className===selector.slice(1) :
            selector.startsWith('[data-action=') ? element.dataset.action===selector.match(/"(.*?)"/)[1] :
            selector.startsWith('figure[data-index=') ? element.tag==='figure' && element.dataset.index===selector.match(/"(.*?)"/)[1] : element.tag===selector;
        return this.children.flatMap(child=>[...(matches(child)?[child]:[]),...child.querySelectorAll(selector)]);
    }
    querySelector(selector) {return this.querySelectorAll(selector)[0] || null;}
    addEventListener(type,callback) {if(!this.listeners.has(type))this.listeners.set(type,new Set());this.listeners.get(type).add(callback);}
    removeEventListener(type,callback) {this.listeners.get(type)?.delete(callback);}
    closest() {return null;}
    getBoundingClientRect() {return {top:0,bottom:500};}
    setAttribute(key,value) {this[key]=value;}
    getAttribute(key) {return this[key];}
}
function dom() {
    const root=new Element(), panel=new Element();panel.className='report-preview';root.append(panel);
    for(const name of ['status','scroll','position']) {const e=new Element();e.className='report-preview-'+name;panel.append(e);}
    const retry=new Element('button');retry.dataset.action='retry-request';panel.append(retry);
    return {root,panel};
}

test('compact preview belongs below its section heading without moving native editors',()=>{
    const file=fs.readFileSync('app/workspace_layout.js','utf8');
    const source='function addControls'+file.split('function addControls')[1].split('function discover')[0];
    const document={createElement:tag=>new Element(tag),activeElement:null},state={};
    const add=vm.runInNewContext('('+source+')',{document,state,controlsOwner:{},subscriptions:[],schedule:()=>{}});
    const pair=new Element(),marker=new Element(),divider=new Element('hr'),heading=new Element('h3');
    const rowWrapper=new Element(),row=new Element(),reference=new Element(),input=new Element('textarea');
    pair.append(marker,divider,heading,rowWrapper);rowWrapper.append(row);row.append(input,reference);
    const original=[...pair.children],inputs=[...row.children];
    add(pair,reference,'Water',row);
    const open=pair.querySelector('.epc-compact-open'),controls=open.parentElement;
    const ordered=[marker,divider,heading,controls,rowWrapper];
    assert.deepEqual(pair.children.map(node=>ordered.indexOf(node)),[0,1,2,3,4],
        'View preview must follow its own heading rather than the previous section');
    assert.deepEqual(row.children,inputs,'the native editor and reference never move');
    add(pair,reference,'Water',row);
    assert.equal(pair.querySelectorAll('.epc-compact-open').length,1);
    assert.equal(pair.querySelector('.epc-compact-open'),open,'measurement retains the same control');
    assert.deepEqual(pair.children.filter(node=>node!==controls),original);
    // Upgrade a retained app-owned control from the former pre-heading slot.
    pair.prepend(controls);document.activeElement=open;
    let refocused=0;open.focus=options=>{assert.equal(options.preventScroll,true);refocused++;};
    add(pair,reference,'Water',row);
    assert.equal(controls.nextElementSibling,rowWrapper);
    assert.equal(refocused,1);
    assert.deepEqual(row.children,inputs);
});

test('viewer presents a scroll-only document without page, fit, zoom or enlarge controls',()=>{
    const file=fs.readFileSync('app/monthly_report_preview_view.py','utf8');
    const html=file.split('\n').find(line=>line.startsWith('HTML = '));
    assert.ok(html && html.includes('report-preview-scroll'));
    assert.ok(html.includes('tabindex="0"'),'native keyboard scrolling remains available');
    assert.ok(html.includes('retry-request') && html.includes(' hidden>'),'only failure retry is present');
    assert.ok(!/<select|data-action="(?:previous|next|enlarge)"|Fit width|Fit page|125%|150%/.test(html),
        'no disabled, hidden, or focusable legacy navigation/zoom widgets remain');
});

test('new page data disposes prior observers and late callbacks cannot size or request old data',()=>{
    const {root,panel}=dom(), timers=new Map(), sent=[], observers=[];
    let sequence=0;
    class Observer {constructor(callback){this.callback=callback;this.active=true;observers.push(this);}observe(){}disconnect(){this.active=false;}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:callback=>{timers.set(++sequence,callback);return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const invoke=data=>render({parentElement:root,data:{viewScope:'draft-a|activity',pages:[],...data},setStateValue:(name,value)=>sent.push(value)});
    const oldCleanup=invoke({generation:'preparing',sizes:[],ready:false});
    const oldIntersection=observers[0],oldResize=observers[1];
    oldIntersection.callback([{isIntersecting:true}]);
    const newCleanup=invoke({generation:'current',sizes:[[612,792],[612,792]],ready:true});
    assert.equal(panel.querySelectorAll('figure').length,2);
    assert.equal(observers.filter(observer=>observer.active).length,3);
    assert.equal(document.listeners.has('keydown'),false,'preview has no enlargement Escape handler');
    // Already queued work can run even after disconnect. It must be a no-op.
    assert.doesNotThrow(()=>oldResize.callback());
    oldIntersection.callback([{isIntersecting:false}]);
    oldCleanup(); // A delayed framework unmount cannot cancel this render.
    assert.equal(timers.size,1);
    for(const callback of timers.values())callback();timers.clear();
    assert.equal(sent.length,1);
    assert.equal(sent[0].generation,'current');
    assert.equal(sent[0].visible,true);
    assert.deepEqual(Array.from(sent[0].pages),[0,1]);
    const figures=panel.querySelectorAll('figure');
    figures[0].getBoundingClientRect=()=>({top:-480,bottom:20});
    figures[1].getBoundingClientRect=()=>({top:20,bottom:480});
    observers[4].callback();
    for(const callback of timers.values())callback();timers.clear();
    assert.equal(panel._previewState.page,1,'a preceding caption sliver cannot select the wrong page');
    assert.equal(panel.querySelector('.report-preview-position').textContent,'2 / 2');
    // Explicit source inspection can unmount before the scroll debounce fires.
    // Persist that exact latest offset rather than the previous acknowledgment.
    panel.querySelector('.report-preview-scroll').scrollTop=137;
    newCleanup();newCleanup();
    assert.equal(context.window.__enfraPreviewViews.get('draft-a|activity').offset,137);
    assert.equal(observers.filter(observer=>observer.active).length,0);
    assert.equal(document.listeners.has('keydown'),false);
});

test('delayed workspace cleanup cannot release a newer tabletop scroll owner',()=>{
    const root=new Element(),scrollport=new Element(),app=new Element(),document=new Element();
    const classes=element=>{const values=new Set();element.classList={add:value=>values.add(value),remove:value=>values.delete(value),contains:value=>values.has(value)};};
    [root,scrollport,app].forEach(classes);
    root.closest=selector=>selector.includes('stMainBlockContainer')?app:scrollport;
    const create=document.createElement=tag=>{const element=new Element(tag);element.remove=()=>{};return element;};
    document.querySelector=()=>root;
    const window=new Element();window.matchMedia=()=>new Element();
    const observers=[],frames=new Map();let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const context={window,document,navigator:{},CSS:{escape:value=>value},globalThis:{ENFRAWorkspaceGeometry:{}},ResizeObserver:Observer,MutationObserver:Observer,
        requestAnimationFrame:callback=>{frames.set(++sequence,callback);return sequence;},cancelAnimationFrame:id=>frames.delete(id)};
    const source=fs.readFileSync('app/workspace_layout.js','utf8');
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const previous=render({data:{workflow:'monthly',identity:'same-draft'}});
    const current=render({data:{workflow:'monthly',identity:'same-draft'}});
    // A newer measurement now owns the outer scroller. Delayed old cleanup
    // must not clear this class or cancel the current measurement request.
    scrollport.classList.add('epc-workspace-scroll-owner');
    previous();
    assert.equal(scrollport.classList.contains('epc-workspace-scroll-owner'),true);
    assert.equal(frames.size,1);
    current();current();
    assert.equal(scrollport.classList.contains('epc-workspace-scroll-owner'),false);
    assert.equal(frames.size,0);
});

test('framework root-class replacement restores only owned layout without scroll or native editor changes',()=>{
    const root=new Element(),scrollport=new Element(),app=new Element(),document=new Element();
    const input=new Element('textarea');input.value='Pending native text';input.selectionStart=7;input.selectionEnd=12;
    root.append(input);root.isConnected=true;root.scrollTop=71;scrollport.scrollTop=10353;
    const classes=element=>{const values=new Set();element.classList={add:value=>values.add(value),remove:value=>values.delete(value),
        contains:value=>values.has(value),toggle:(value,on)=>on?values.add(value):values.delete(value)};};
    [root,scrollport,app].forEach(classes);root.classList.add('framework-root');
    root.style.setProperty=()=>{};
    [root,scrollport,app].forEach(node=>{node.getBoundingClientRect=()=>({x:0,y:0,top:0,bottom:757,width:545,height:757});});
    root.closest=selector=>selector.includes('stMainBlockContainer')?app:scrollport;
    root.dispatchEvent=()=>{};
    document.createElement=tag=>new Element(tag);document.activeElement=input;
    document.querySelector=selector=>selector.includes('st-key-epc_workspace')?root:null;
    document.documentElement={clientWidth:545};document.body=new Element();
    const window=new Element();window.innerHeight=757;window.matchMedia=()=>new Element();
    const observers=[],frames=new Map();let sequence=0,measurements=0;
    class Observer {
        constructor(callback){this.callback=callback;this.active=true;observers.push(this);}
        observe(target,options){this.target=target;this.options=options;}
        disconnect(){this.active=false;}
    }
    const context={window,document,navigator:{},CSS:{escape:value=>value},
        globalThis:{ENFRAWorkspaceGeometry:{paneMinimums:()=>({minEditor:360,minPreview:320,minHeight:240}),resolveDisplayContext:()=>{measurements++;return {
            mode:'compact',reason:'single-segment',bounds:{x:0,y:0,width:545,height:757}};}}},
        ResizeObserver:Observer,MutationObserver:Observer,
        CustomEvent:class {constructor(type,options){this.type=type;this.detail=options.detail;}},
        getComputedStyle:()=>({paddingLeft:'0',paddingRight:'0',fontSize:'16px'}),
        requestAnimationFrame:callback=>{frames.set(++sequence,callback);return sequence;},cancelAnimationFrame:id=>frames.delete(id)};
    const source=fs.readFileSync('app/workspace_layout.js','utf8');
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const flush=()=>{const pending=[...frames];frames.clear();pending.forEach(([,callback])=>callback());};
    const previous=render({data:{workflow:'monthly',identity:'same-draft'}});flush();
    const owners=observers.filter(observer=>observer.target===root && observer.options?.attributes && !observer.options.subtree);
    assert.equal(owners.length,1,'the root-only class observer has one exact owner');
    const owned=owners[0];
    assert.ok(owned,'root-only class changes must be observed even without a child mutation');
    assert.deepEqual(Array.from(owned.options.attributeFilter),['class']);
    assert.ok(!owned.options.subtree,'native/grid subtree class changes do not trigger layout work');
    root.classList.remove('epc-workspace');
    owned.callback([{target:root,attributeName:'class'}]);
    assert.equal(root.classList.contains('epc-workspace'),true,'restore the owned class before the next paint');
    assert.equal(root.classList.contains('framework-root'),true);
    assert.equal(frames.size,1);
    owned.callback([{target:root,attributeName:'class'}]); // delivery of our own restoration
    assert.equal(frames.size,1,'owned class restoration converges without an observer loop');
    flush();
    assert.equal(measurements,2);assert.equal(frames.size,0);
    assert.equal(root.children[0],input);assert.equal(document.activeElement,input);
    assert.equal(input.value,'Pending native text');assert.equal(input.selectionStart,7);assert.equal(input.selectionEnd,12);
    assert.equal(root.scrollTop,71);assert.equal(scrollport.scrollTop,10353);
    const current=render({data:{workflow:'monthly',identity:'same-draft'}});
    root.classList.remove('epc-workspace');
    owned.callback([{target:root,attributeName:'class'}]);previous();
    assert.equal(root.classList.contains('epc-workspace'),false,'queued old observer cannot mutate a newer owner');
    assert.equal(owned.active,false);
    flush();assert.equal(root.classList.contains('epc-workspace'),true,'current measurement also restores its root class');
    current();assert.equal(observers.filter(observer=>observer.active).length,0);
    assert.equal(frames.size,0);
});

test('only visible pending preview polls at 750ms and stale invocation cannot poll a new generation',()=>{
    const {root,panel}=dom(),timers=new Map(),sent=[],observers=[];let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const invoke=(generation,pending)=>render({parentElement:root,data:{generation,pending,viewScope:'one|activity',pages:[],sizes:[],ready:false},setStateValue:(name,value)=>sent.push({name,value})});
    const fire=delay=>{const entry=[...timers].find(([,value])=>value.delay===delay);assert.ok(entry,'expected timer '+delay);timers.delete(entry[0]);entry[1].callback();};
    const cleanup=invoke('old',true);
    fire(120);
    assert.equal([...timers.values()].filter(t=>t.delay===750).length,0,'offscreen pending work does not poll');
    observers[0].callback([{isIntersecting:true}]);fire(120);fire(750);
    assert.equal(sent.filter(item=>item.name==='poll').length,1);
    assert.equal(sent.at(-1).value.generation,'old');
    assert.equal(sent.at(-1).value.sequence,1);
    const stalePoll=[...timers.values()].find(t=>t.delay===750).callback;
    const newCleanup=invoke('current',false);cleanup();stalePoll();fire(120);
    assert.equal(sent.filter(item=>item.name==='poll').length,1,'disposed generation cannot send a late poll');
    assert.equal([...timers.values()].filter(t=>t.delay===750).length,0,'current complete preview does not poll');
    newCleanup();invoke('new-pending',true);fire(120);
    document.hidden=true;document.listeners.get('visibilitychange').forEach(fn=>fn());fire(120);
    assert.equal([...timers.values()].filter(t=>t.delay===750).length,0,'hidden document suspends pending polls');
    panel._previewCleanup();
    assert.equal(timers.size,0);
});

test('offscreen active editor polls only while its document is visible and mounted',()=>{
    const {root,panel}=dom(),timers=new Map(),sent=[];let sequence=0;
    class Observer {constructor(callback){this.callback=callback;}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{generation:'active',pending:true,activeForPreparation:true,
        viewScope:'one|activity',pages:[],sizes:[],ready:false},setStateValue:(name,value)=>sent.push({name,value})});
    const fire=delay=>{const entry=[...timers].find(([,value])=>value.delay===delay);assert.ok(entry);timers.delete(entry[0]);entry[1].callback();};
    fire(120);fire(750);
    assert.equal(sent.filter(item=>item.name==='poll').length,1);
    document.hidden=true;document.listeners.get('visibilitychange').forEach(fn=>fn());fire(120);
    assert.equal([...timers.values()].filter(t=>t.delay===750).length,0,'hidden browser tabs do not poll');
    cleanup();
    assert.equal(timers.size,0,'unmounted active editor cannot keep polling');
});

test('offscreen active paged preview requests remaining pages before scrolling',()=>{
    const {root,panel}=dom(), timers=new Map(), sent=[];let sequence=0;
    const workspace=new Element(); workspace.dataset.epcMode='compact';
    workspace.querySelector=selector=>selector==='.st-key-monthly_page_navigation_top'?{}:null;
    root.closest=selector=>selector.includes('st-key-epc_workspace_')?workspace:null;
    class Observer {constructor(callback){this.callback=callback;}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const initial={visible:false,pages:[0],dpi:96,generation:'current',ticketKey:'a'.repeat(32)};
    const invoke=(pages,ack,active=true)=>render({parentElement:root,data:{generation:'current',viewScope:'draft|section',
        pages,sizes:Array.from({length:5},()=>[612,792]),ready:true,preloadAll:true,
        activeForPreparation:active,ticketKey:'a'.repeat(32),acknowledgedViewport:ack},
        setStateValue:(name,value)=>sent.push({name,value})});
    const fire=()=>{const entry=[...timers].find(([,value])=>value.delay===120);assert.ok(entry);timers.delete(entry[0]);entry[1].callback();};
    let cleanup=invoke([{index:0,image:'first'}],initial);
    fire();
    let request=sent.filter(value=>value.name==='viewport').at(-1).value;
    assert.equal(request.visible,false);
    assert.deepEqual(Array.from(request.pages),[1,2]);
    cleanup=invoke([{index:1,image:'second'},{index:2,image:'third'}],request);
    fire();
    request=sent.filter(value=>value.name==='viewport').at(-1).value;
    assert.deepEqual(Array.from(request.pages),[3,4]);
    assert.equal(panel._previewState.pageCache.pages.size,3);
    cleanup();
    assert.equal(timers.size,0);
});

test('background preview resumes polling after a busy framework without sending during edits',()=>{
    const {root,panel}=dom(),timers=new Map(),sent=[];let sequence=0;
    const app=new Element();app['data-test-script-state']='running';
    root.closest=selector=>selector==='[data-testid="stApp"]'?app:null;
    class Observer {constructor(callback){this.callback=callback;}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{generation:'current',backgroundPending:true,activeForPreparation:true,
        viewScope:'one|activity',pages:[],sizes:[],ready:false},setStateValue:(name,value)=>sent.push({name,value})});
    const fire=delay=>{const entry=[...timers].find(([,value])=>value.delay===delay);assert.ok(entry,'expected timer '+delay);timers.delete(entry[0]);entry[1].callback();};
    fire(120);fire(2000);fire(2000);
    assert.equal(sent.length,0,'background activity cannot overtake a pending edit');
    app['data-test-script-state']='notRunning';
    fire(2000);
    assert.equal(sent.filter(item=>item.name==='poll').length,1,'the next idle heartbeat resumes preparation');
    cleanup();assert.equal(timers.size,0);
});

test('repeated framework updates cannot postpone an already scheduled background poll',()=>{
    const {root}=dom(),timers=new Map(),sent=[],observers=[];let sequence=0;
    const app=new Element();app['data-test-script-state']='notRunning';
    root.closest=selector=>selector==='[data-testid="stApp"]'?app:null;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(target){this.target=target;}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{generation:'current',backgroundPending:true,activeForPreparation:true,
        viewScope:'one|activity',pages:[],sizes:[],ready:false},setStateValue:(name,value)=>sent.push({name,value})});
    const fire=delay=>{const entry=[...timers].find(([,value])=>value.delay===delay);assert.ok(entry,'expected timer '+delay);timers.delete(entry[0]);entry[1].callback();};
    fire(120);
    const first=[...timers].find(([,value])=>value.delay===2000)?.[0];
    assert.ok(first);
    const observer=observers.find(item=>item.target===app);assert.ok(observer);
    for(let i=0;i<3;i++) {
        observer.callback();fire(120);
        assert.ok(timers.has(first),'an unrelated update must not restart the pending timer');
    }
    fire(2000);
    assert.equal(sent.filter(item=>item.name==='poll').length,1);
    cleanup();assert.equal(timers.size,0);
});

test('hidden remount and cache reload preserve a page anchor until real pagination returns',()=>{
    const {root,panel}=dom(),timers=new Map(),observers=[];let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:callback=>{timers.set(++sequence,callback);return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const invoke=sizes=>render({parentElement:root,data:{generation:'same-content',viewScope:'one|activity',pages:[],sizes,ready:Boolean(sizes.length)},setStateValue:()=>{}});
    const sizes=[[612,792],[612,792],[612,792]];
    invoke(sizes);
    const scroll=panel.querySelector('.report-preview-scroll');
    const figures=scroll.querySelectorAll('figure');
    // A normal scrolling action moves the third page into view. No internal
    // navigation controls or direct preview-state injection are involved.
    figures.forEach((figure,index)=>{
        figure.offsetTop=index*600;
        figure.getBoundingClientRect=()=>({
            top:index*600-scroll.scrollTop,bottom:(index+1)*600-scroll.scrollTop
        });
    });
    assert.equal(figures[0].style.width,'376px','native pages fit the available 400px pane');
    scroll.scrollTop=1273;
    for(const listener of scroll.listeners.get('scroll'))listener();
    for(const callback of [...timers.values()])callback();timers.clear();
    assert.equal(panel._previewState.page,2,'scrolling selects page three');
    // Hide before cleanup, as compact/tabletop may do before a fragment update.
    panel._previewCleanup();
    scroll.clientWidth=0;scroll.clientHeight=0;scroll.scrollTop=0;
    invoke([]);
    assert.equal(panel._previewState.page,2,'unknown pagination cannot clamp to placeholder page one');
    assert.equal(context.window.__enfraPreviewViews.get('one|activity').offset,73);
    assert.equal(panel.querySelector('.report-preview-position').textContent,'—');
    invoke(sizes);
    assert.equal(panel._previewState.page,2);
    const figure=scroll.querySelector('figure[data-index="2"]');
    Object.defineProperty(figure,'offsetTop',{get:()=>scroll.clientWidth*2});
    scroll.clientWidth=600;scroll.clientHeight=400;
    observers.at(-2).callback();
    assert.equal(scroll.scrollTop,1273,'becoming measurable restores exact page and offset');
    assert.equal(panel.querySelector('.report-preview-position').textContent,'3 / 3');
    scroll.clientWidth=450;
    observers.at(-2).callback();
    assert.equal(scroll.scrollTop,973,'resize preserves the same page anchor');
    invoke([[612,792]]);
    assert.equal(panel._previewState.page,0,'known changed pagination uses nearest surviving page');
    panel._previewCleanup();
});

// One preview of three 600px pages in a 400x500 pane, with its real scroll
// listener, resize observer and debounce, for scrolls that meet a size change.
function readingBench() {
    const app=new Element(),timers=new Map(),resizes=[];let sequence=0;
    class Observer {observe(){}disconnect(){}}
    class Resize extends Observer {constructor(callback){super();resizes.push(callback);}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Resize,MutationObserver:Observer,
        setTimeout:callback=>{timers.set(++sequence,callback);return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const mount=()=>{
        const {root,panel}=dom(),scroll=panel.querySelector('.report-preview-scroll');
        root.closest=selector=>selector==='[data-testid="stApp"]'?app:null;
        Object.defineProperty(scroll,'scrollHeight',{get:()=>1800+parseFloat(scroll.style.paddingBottom||0)});
        // Every page element that a render creates is 600px high.
        const append=scroll.append.bind(scroll);
        scroll.append=figure=>{append(figure);
            Object.defineProperty(figure,'offsetTop',{get:()=>Number(figure.dataset.index)*600});
            figure.getBoundingClientRect=()=>({top:figure.offsetTop-scroll.scrollTop,bottom:figure.offsetTop+600-scroll.scrollTop});
        };
        const cleanup=render({parentElement:root,data:{generation:'same-content',viewScope:'one|packet',pages:[],
            sizes:[[612,792],[612,792],[612,792]],ready:true},setStateValue:()=>{}});
        return {panel,scroll,cleanup,resized:resizes.at(-1),label:()=>panel.querySelector('.report-preview-position').textContent,
            scrollTo:top=>{scroll.scrollTop=top;for(const listener of scroll.listeners.get('scroll'))listener();}};
    };
    return {app,mount,settle:()=>{for(const callback of [...timers.values()])callback();timers.clear();}};
}

test('a scroll counts at once: a pane that changes its size while the page runs keeps the reader in place',()=>{
    const bench=readingBench(),{panel,scroll,scrollTo,resized,label}=bench.mount();
    bench.settle();
    bench.app.setAttribute('data-test-script-state','running');
    scrollTo(1212);
    assert.equal(label(),'3 / 3','the page counter follows the scroll, not the end of the run');
    bench.settle(); // a running page sends no request, however long it takes
    scroll.clientHeight=497;
    resized();
    assert.equal(scroll.scrollTop,1212,'the preview must not jump back to the page before the scroll');
    bench.app.setAttribute('data-test-script-state','notRunning');
    bench.settle();
    assert.equal(panel._previewState.page,2);
    assert.equal(label(),'3 / 3');
});

test('a scroll that a size change causes does not replace the place of the reader',()=>{
    const bench=readingBench(),{scroll,scrollTo,resized,label}=bench.mount();
    scrollTo(1212);
    // A taller pane cannot scroll that far: the browser moves the pages itself.
    scroll.clientHeight=1500;
    scrollTo(scroll.scrollHeight-scroll.clientHeight);
    assert.equal(label(),'3 / 3');
    resized();
    assert.equal(scroll.scrollTop,1212);
});

test('a scroll that comes before a size change is handled is still the reader\'s',()=>{
    for (const height of [497,503]) {
        const bench=readingBench(),{scroll,scrollTo,resized,label}=bench.mount();
        scrollTo(1212);
        scroll.clientHeight=height;
        scrollTo(612);
        assert.equal(label(),'2 / 3');
        resized();
        assert.equal(scroll.scrollTop,612,'the preview must not go back to the page before the scroll');
        bench.settle();
        assert.equal(label(),'2 / 3');
    }
});

test('a preview that is replaced right after a scroll opens again at that place',()=>{
    const bench=readingBench(),first=bench.mount();
    bench.settle();
    first.scrollTo(612);
    // The framework removes the element first and cleans up afterwards.
    first.scroll.clientWidth=0;first.scroll.clientHeight=0;first.scroll.scrollTop=0;
    first.cleanup();
    const second=bench.mount();
    assert.equal(second.scroll.scrollTop,612);
    assert.equal(second.label(),'2 / 3');
});

test('tabletop active reference uses its measured upper bounds when observer clips lower ancestor',()=>{
    const {root,panel}=dom(),timers=new Map(),observers=[],sent=[];let sequence=0;
    const workspace=new Element(),pair=new Element();
    workspace.dataset.epcMode='tabletop';pair.dataset.epcActive='true';
    // Only the server-rendered keyed containers exist at first mount. The
    // async layout adapter has not added either presentation class yet.
    root.closest=selector=>selector==='[class*="st-key-epc_workspace_"]'?workspace:
        selector==='[class*="st-key-epc_pair_"]'?pair:null;
    panel.getBoundingClientRect=()=>({left:80,right:1360,top:56,bottom:380,width:1280,height:324});
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1,innerWidth:1440,innerHeight:900},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:callback=>{timers.set(++sequence,callback);return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{generation:'one',viewScope:'expense|receipt2',pages:[],sizes:[],ready:false},setStateValue:(name,value)=>sent.push(value)});
    const fire=()=>{for(const callback of timers.values())callback();timers.clear();};
    observers[0].callback([{isIntersecting:false}]);fire();
    assert.equal(sent.at(-1).visible,true,'visible active upper preview must be admitted');
    pair.dataset.epcActive='false';observers[2].callback();fire();
    assert.equal(sent.at(-1).visible,false,'outgoing receipt cannot continue requesting pages');
    pair.dataset.epcActive='true';document.hidden=true;observers[2].callback();fire();
    assert.equal(sent.at(-1).visible,false,'background pages remain suspended');
    cleanup();
});

test('interrupted viewport delivery reconciles applied server state without repeating acknowledged work',()=>{
    const {root,panel}=dom(),timers=new Map(),observers=[],sent=[];let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const invoke=ack=>render({parentElement:root,data:{generation:'receipt-a',viewScope:'expense|receipt-a',pages:[],sizes:[],ready:false,
        acknowledgedViewport:{visible:ack,pages:[0],dpi:96,generation:'receipt-a'}},setStateValue:(name,value)=>sent.push(value)});
    const fire=(delay=120)=>{for(const [id,item] of [...timers])if(item.delay===delay){timers.delete(id);item.callback();}};
    invoke(false);observers[0].callback([{isIntersecting:true}]);fire();
    assert.equal(sent.length,1);assert.equal(sent[0].visible,true);
    // A competing rerun stored the browser value but did not apply its callback.
    // The canonical server acknowledgment remains false on the next invocation.
    invoke(false);fire();
    assert.equal(sent.length,2,'a send alone cannot leave a visible pane stuck forever');
    assert.ok(sent[1].requestId>sent[0].requestId,'retry must remain a distinct Streamlit state update');
    invoke(true);fire();
    assert.equal(sent.length,2,'acknowledged viewport causes no redundant Python event');
    assert.equal(timers.size,0,'acknowledgment cancels its retry timer');
    invoke(false);fire();
    const start=sent.length;
    fire(2000);fire(2000);fire(2000);
    assert.equal(sent.length,start+2,'no-response delivery retries at most twice');
    assert.equal(timers.size,0,'a disconnected request cannot poll forever');
    assert.equal(panel.querySelector('[data-action="retry-request"]').hidden,false);
    for(let repeat=0;repeat<5;repeat++) {invoke(false);fire();fire(2000);}
    assert.equal(sent.length,start+2,'stale rerenders cannot bypass the transmission budget');
    assert.equal(timers.size,0,'exhausted rerenders cannot restart acknowledgment polling');
    assert.equal(panel.querySelector('[data-action="retry-request"]').hidden,false,'recovery remains available after rerender');
    assert.equal(panel.querySelector('.report-preview-status').textContent,'Preview request interrupted — retry.');
    panel.querySelector('[data-action="retry-request"]').onclick();
    assert.equal(sent.length,start+3,'explicit retry delivers only this bounded view request');
    assert.equal(panel.querySelector('[data-action="retry-request"]').hidden,true);
    fire(2000);fire(2000);fire(2000);
    assert.equal(panel.querySelector('[data-action="retry-request"]').hidden,false);
    // A different desired request receives its own budget and clears the old
    // failure while pending; no click is required to navigate away from it.
    context.window.devicePixelRatio=3;
    panel.querySelector('.report-preview-scroll').clientWidth=600;
    observers.at(-2).callback();fire();
    assert.equal(sent.at(-1).dpi,150);
    assert.equal(panel._previewState.requestAttempts,1);
    assert.equal(panel.querySelector('[data-action="retry-request"]').hidden,true);
    assert.equal(panel.querySelector('.report-preview-status').textContent,'');
    panel._previewCleanup();
    assert.equal(timers.size,0,'unmount cancels pending acknowledgment recovery');
});

test('preview requests and pending polls yield to full editing reruns until framework idle',()=>{
    const {root,panel}=dom(),app=new Element(),timers=new Map(),observers=[],sent=[];let sequence=0;
    app.setAttribute('data-test-script-state','rerunRequested');
    root.closest=selector=>selector==='[data-testid="stApp"]'?app:null;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const fire=delay=>{for(const [id,item] of [...timers])if(item.delay===delay){timers.delete(id);item.callback();}};
    render({parentElement:root,data:{generation:'edit',viewScope:'monthly|activity',pages:[],sizes:[],ready:false,pending:true},
        setStateValue:(name,value)=>sent.push({name,value})});
    observers[0].callback([{isIntersecting:true}]);fire(120);
    assert.equal(sent.length,0,'viewport cannot supersede a queued business edit');
    app.setAttribute('data-test-script-state','running');observers[3].callback();fire(120);
    assert.equal(sent.length,0,'full rerun remains undisturbed');
    app.setAttribute('data-test-script-state','notRunning');observers[3].callback();fire(120);
    assert.equal(sent.length,1);assert.equal(sent[0].name,'viewport');
    app.setAttribute('data-test-script-state','rerunRequested');fire(750);
    assert.equal(sent.length,1,'an already scheduled pending poll also yields');
    app.setAttribute('data-test-script-state','notRunning');observers[3].callback();fire(120);fire(750);
    assert.equal(sent.length,2);assert.equal(sent[1].name,'poll');
    panel._previewCleanup();assert.equal(timers.size,0);
});

test('a retained preview cannot send a fragment after its paged section is replaced',()=>{
    const {root,panel}=dom(), app=new Element(), workspace=new Element(), pair=new Element();
    const timers=new Map(), sent=[], observers={intersection:[],resize:[],mutation:[]};
    let sequence=0, current='cover', extra=[];
    app.setAttribute('data-test-script-state','notRunning');
    workspace.dataset.epcFullRender='synthetic-render'; workspace.dataset.epcMode='wide';
    workspace.querySelectorAll=selector=>selector==='[data-epc-monthly-surface]' ?
        [...(current ? [{dataset:{epcMonthlySurface:current},closest:()=>null}] : []), ...extra] : [];
    root.closest=selector=>selector==='[data-testid="stApp"]'?app:
        selector==='[class*="st-key-epc_workspace_"]'?workspace:
        selector==='[class*="st-key-epc_pair_"]'?pair:null;
    class Intersection {constructor(callback){this.callback=callback;observers.intersection.push(this);}observe(){}disconnect(){}}
    class Resize {constructor(callback){this.callback=callback;observers.resize.push(this);}observe(){}disconnect(){}}
    class Mutation {constructor(callback){this.callback=callback;observers.mutation.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Intersection,ResizeObserver:Resize,MutationObserver:Mutation,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{generation:'one',viewScope:'monthly|cover',pagedOwner:'cover',
        pages:[],sizes:[],ready:false,pending:true,activeForPreparation:true},
        setStateValue:(name,value)=>sent.push({name,value})});
    const fire=delay=>{for(const [id,item] of [...timers])if(item.delay===delay){timers.delete(id);item.callback();}};
    observers.intersection[0].callback([{isIntersecting:true}]);fire(120);fire(750);
    assert.ok(sent.some(item=>item.name==='viewport') && sent.some(item=>item.name==='poll'),
        'the current page still receives its viewport and preparation polls');
    const before=sent.length;
    current='report_review';
    panel.querySelector('.report-preview-scroll').clientWidth=1200;
    observers.resize[0].callback();fire(120);fire(750);fire(2000);
    assert.equal(sent.length,before,'the retained old component cannot address its retired fragment');
    current=null;observers.resize[0].callback();fire(120);
    assert.equal(sent.length,before,'an ambiguous or missing page marker fails closed');
    current='cover';extra=[{dataset:{epcMonthlySurface:'report_review'},closest:()=>null}];
    observers.resize[0].callback();fire(120);
    assert.equal(sent.length,before,'two current page markers also fail closed');
    extra=[{dataset:{epcMonthlySurface:'report_review'},closest:()=>({})}];
    observers.resize[0].callback();fire(120);
    assert.ok(sent.length>before,'the current page can request its own changed viewport again');
    cleanup();
});

test('late hidden response retains only the current decoded page during a visible layout return',()=>{
    const {root,panel}=dom(),timers=new Map(),observers=[];let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:callback=>{timers.set(++sequence,callback);return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const invoke=(pages,generation='current')=>render({parentElement:root,data:{generation,viewScope:'one|activity',
        pages,sizes:[[612,792],[612,792],[612,792]],ready:true},setStateValue:()=>{}});
    invoke([{index:0,image:'first'},{index:1,image:'second'}]);
    panel._previewState.page=1;panel._previewState.visible=true;
    const selected=panel.querySelector('figure[data-index="1"]').querySelector('img');
    invoke([]); // Server applied the outgoing compact/hidden request.
    assert.equal(panel.querySelectorAll('img').length,1);
    assert.equal(panel.querySelector('img'),selected,'same decoded page survives the late empty response');
    invoke([{index:2,image:'next'}]);
    assert.equal(panel.querySelectorAll('img').length,2,'one retained selected page fits the two-image bound');
    invoke([{index:0,image:'new-first'},{index:2,image:'new-next'}]);
    assert.equal(panel.querySelectorAll('img').length,2,'two supplied pages evict any third retained page');
    invoke([{index:1,image:'second'}]);panel._previewState.visible=false;invoke([]);
    assert.equal(panel.querySelectorAll('img').length,0,'an actually hidden surface still releases its images');
    panel._previewState.visible=true;invoke([{index:1,image:'second'}]);invoke([],'new-content');
    assert.equal(panel.querySelectorAll('img').length,0,'new report content cannot inherit old imagery');
    panel._previewCleanup();
});


test('native editing event withholds preview fragments until matching full-render receipt is idle',()=>{
    const {root,panel}=dom(),app=new Element(),workspace=new Element();
    const editPair=new Element(),scorecardPair=new Element();
    const timers=new Map(),sent=[],observers={intersection:[],resize:[],mutation:[]};
    let sequence=0;
    app.setAttribute('data-test-script-state','notRunning');
    workspace.dataset.epcFullRender='full-before-native-edit';
    workspace.dataset.epcMode='wide';
    root.closest=selector=>selector==='[data-testid="stApp"]'?app:
        selector==='[class*="st-key-epc_workspace_"]'?workspace:
        selector==='[class*="st-key-epc_pair_"]'?editPair:null;
    class Intersection {constructor(callback){this.callback=callback;observers.intersection.push(this);}
        observe(){}disconnect(){}}
    class Resize {constructor(callback){this.callback=callback;observers.resize.push(this);}
        observe(){}disconnect(){}}
    class Mutation {constructor(callback){this.callback=callback;observers.mutation.push(this);}
        observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const window={devicePixelRatio:1};
    const context={window,document,Map,JSON,Array,Number,Math,String,Boolean,
        IntersectionObserver:Intersection,ResizeObserver:Resize,MutationObserver:Mutation,
        setTimeout:(callback,delay)=>{timers.set(++sequence,{callback,delay});return sequence;},
        clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8')
        .split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{generation:'same',viewScope:'expense|receipt',
        pages:[],sizes:[[612,792]],ready:true},setStateValue:(name,value)=>sent.push({name,value})});
    const fire=delay=>{
        for(const [id,item] of [...timers])if(item.delay===delay){timers.delete(id);item.callback();}
    };
    observers.intersection[0].callback([{isIntersecting:true}]);fire(120);
    assert.equal(sent.length,1);
    const gate=window.__enfraPreviewNativeEditGates.get(app);
    assert.ok(gate && !gate.pending);
    const navigate=()=>app.listeners.get('change').forEach(fn=>fn({target:{
        matches:selector=>selector.includes('select'),
        closest:selector=>selector==='.epc-section-navigation'?{}:null
    }}));
    navigate();
    assert.equal(gate.pending,false,'display-only section navigation never waits for a business receipt');
    app.listeners.get('change').forEach(fn=>fn({target:{
        matches:selector=>selector.includes('input'),closest:()=>null
    }}));
    assert.equal(gate.pending,true,'the native event queues a whole report rerun');
    navigate();assert.equal(gate.pending,true,'navigation cannot acknowledge a pending business edit');
    panel.querySelector('.report-preview-scroll').clientWidth=1200;
    observers.resize[0].callback();fire(120);
    assert.equal(sent.length,1,'no fragment may overtake pending business input');
    workspace.dataset.epcFullRender='full-after-native-edit';
    app.setAttribute('data-test-script-state','running');
    observers.mutation[0].callback();fire(120);
    assert.equal(gate.pending,true,'a new stamp without script completion is not an acknowledgment');
    assert.equal(sent.length,1,'preview remains deferred during the full run');
    app.setAttribute('data-test-script-state','notRunning');
    observers.mutation[0].callback();fire(120);
    assert.equal(gate.pending,false,'only a distinct completed full-run stamp releases it');
    assert.equal(sent.length,2,'deferred viewport request is sent after canonical editing');
    assert.equal(sent[1].value.dpi,150);
    // Ordinary labels/focus and viewer-native Retry never imply a business
    // rerun; WebKit checkbox labels do, even before their native change event.
    const activate=target=>app.listeners.get('click').forEach(fn=>fn({target}));
    const textLabel={querySelector:()=>null};
    activate({closest:selector=>selector==='label'?textLabel:null});
    assert.equal(gate.pending,false,'text-label focus cannot stall an output preview');
    activate({closest:selector=>selector==='.report-preview'?panel:null});
    assert.equal(gate.pending,false,'preview-owned actions cannot stall themselves');
    const choiceLabel={querySelector:selector=>selector.includes('checkbox')?{}:null};
    activate({closest:selector=>selector==='label'?choiceLabel:null});
    assert.equal(gate.pending,true,'checkbox click guards before a change event bubbles');
    panel.querySelector('.report-preview-scroll').clientWidth=360;
    observers.resize[0].callback();fire(120);
    assert.equal(sent.length,2,'WebKit click must not interleave a fragment with editor rerun');
    workspace.dataset.epcFullRender='full-after-checkbox';
    app.setAttribute('data-test-script-state','running');
    observers.mutation[0].callback();fire(120);
    assert.equal(sent.length,2,'a running full script is not finished');
    app.setAttribute('data-test-script-state','notRunning');
    observers.mutation[0].callback();fire(120);
    assert.equal(gate.pending,false,'click gate releases only on a completed full render');
    assert.equal(sent.length,3,'latest coalesced viewport follows the full editor');
    // WebKit can send view fragments while a long Activity text area is still
    // unblurred through book/tabletop/wide transitions. Its first input event
    // must guard those fragments BEFORE the native change/full-editor rerun.
    const typeInto=target=>app.listeners.get('input').forEach(fn=>fn({target}));
    typeInto({matches:selector=>selector==='input',closest:()=>null});
    assert.equal(gate.pending,false,'ordinary unrelated controls do not stall previews');
    typeInto({matches:selector=>selector==='textarea',
        closest:selector=>selector==='.report-preview'?panel:null});
    assert.equal(gate.pending,false,'typing inside preview is not a report edit');
    typeInto({matches:selector=>selector==='textarea',
        closest:selector=>selector.includes('st-key-epc_edit_')?{}:
            selector.includes('st-key-epc_pair_')?editPair:null});
    assert.equal(gate.pending,true,'unblurred Activity input must guard before blur');
    assert.equal(gate.blockAll,false,'typing does not claim a whole editor rerun');
    assert.equal(gate.scopePair,editPair,'only the edited section is held');
    // A user may scroll the lower tabletop editor to an unrelated section
    // *without blurring* Activity. Its initially unseen preview must still
    // request its first useful page rather than saying loads when visible.
    const {root:siblingRoot}=dom(),siblingSent=[];
    siblingRoot.closest=selector=>selector==='[data-testid="stApp"]'?app:
        selector==='[class*="st-key-epc_workspace_"]'?workspace:
        selector==='[class*="st-key-epc_pair_"]'?scorecardPair:null;
    const siblingCleanup=render({parentElement:siblingRoot,data:{generation:'same',
        viewScope:'expense|scorecards',pages:[],sizes:[[612,792]],ready:true},
        setStateValue:(name,value)=>siblingSent.push({name,value})});
    observers.intersection.at(-1).callback([{isIntersecting:true}]);fire(120);
    assert.equal(siblingSent.length,1,
        'another newly visible section requests content while Activity is still unblurred');
    panel.querySelector('.report-preview-scroll').clientWidth=1200;
    observers.resize[0].callback();fire(120);
    assert.equal(sent.length,3,'the actively edited section withholds its preview while unblurred');
    // Native blur/change now actually starts a full Streamlit render; protect
    // all panes during this short race, then release on the canonical receipt.
    app.listeners.get('change').forEach(fn=>fn({target:{
        matches:selector=>selector.includes('textarea'),closest:()=>null
    }}));
    assert.equal(gate.blockAll,true,'committing native edit protects all sections');
    workspace.dataset.epcFullRender='full-after-unblurred-activity';
    app.setAttribute('data-test-script-state','running');
    observers.mutation[0].callback();fire(120);
    assert.equal(gate.pending,true,'new full-render stamp needs completed editor run');
    app.setAttribute('data-test-script-state','notRunning');
    observers.mutation[0].callback();fire(120);
    assert.equal(gate.pending,false,'acknowledged edited report releases only deferred view requests');
    assert.equal(sent.length,4,'one bounded latest preview request follows full Activity commit');
    assert.equal(Object.hasOwn(gate,'text'),false,'no input or receipt text is copied');
    siblingCleanup();
    cleanup();
    assert.equal(app.listeners.get('input').size,0,'multiline capture listener cleans up');
    assert.equal(app.listeners.get('change').size,0,'all native listeners clean up');
    assert.equal(app.listeners.get('click').size,0,'the label capture listener cleans up');
    assert.equal(window.__enfraPreviewNativeEditGates.get(app),undefined);
});

// App-owned controls may record DOM reading positions, never editor values or
// a second editable copy. This deterministic model is not physical-device QA.
function compactReturnHarness({state={},root=null,scrollport=null,offset=1800,height=600}={}) {
    const source=fs.readFileSync('app/workspace_layout.js','utf8');
    const controls='function addControls'+source.split('function addControls')[1].split('function discover')[0];
    const document={createElement:tag=>new Element(tag),activeElement:null};
    const connect=node=>{
        node.isConnected=true;node.scrollLeft=0;
        node.contains=target=>{for(let current=target;current;current=current.parentElement)if(current===node)return true;return false;};
        node.focus=options=>{assert.equal(options.preventScroll,true);document.activeElement=node;node.focusCalls=(node.focusCalls||0)+1;};
        return node;
    };
    scrollport=scrollport || connect(new Element());root=root || connect(new Element());
    if(!root.parentElement)scrollport.append(root);
    scrollport.bounds={top:0,bottom:height,height};
    scrollport.getBoundingClientRect=()=>scrollport.bounds;
    root.bounds={top:80,bottom:480,height:400};root.getBoundingClientRect=()=>root.bounds;
    const pair=connect(new Element()),rowWrapper=connect(new Element()),row=connect(new Element());
    const editor=connect(new Element()),reference=connect(new Element()),field=connect(new Element('textarea'));
    root.append(pair);pair.append(new Element('h3'),rowWrapper);rowWrapper.append(row);row.append(editor,reference);editor.append(field);
    field.documentOffset=offset;field.value='Unblurred native wording';field.selectionStart=9;field.selectionEnd=12;
    field.matches=()=>true;
    field.getBoundingClientRect=()=>{
        const top=state.ownsScroll ? root.bounds.top+field.documentOffset-root.scrollTop : field.documentOffset-scrollport.scrollTop;
        return {top,bottom:top+140,height:140};
    };
    reference.scrollIntoView=()=>{(state.ownsScroll?root:scrollport).scrollTop=3600;};
    pair.scrollIntoView=()=>{scrollport.scrollTop=400;}; // historical section-top return
    const subscriptions=[],context={document,state,root,scrollport,controlsOwner:{},subscriptions,schedule:()=>{}};
    const add=vm.runInNewContext('('+controls+')',context);
    const render=()=>{
        add(pair,reference,'Activity',row,editor);
        connect(pair.querySelector('.epc-compact-open'));connect(reference.querySelector('.epc-compact-back'));
    };
    render();
    const open=()=>pair.querySelector('.epc-compact-open');
    const back=()=>reference.querySelector('.epc-compact-back');
    const remember=()=>{document.activeElement=field;for(const listener of pair.listeners.get('input') || [])listener({target:field});};
    const enter=()=>{open().onpointerdown?.();document.activeElement=open();open().onclick({detail:1});};
    return {state,root,scrollport,pair,row,editor,reference,field,document,render,open,back,remember,enter,subscriptions};
}

test('narrow pointer preview return restores the last field position and preserves native input without reopening keyboard',()=>{
    const h=compactReturnHarness();h.scrollport.scrollTop=1500;h.field.scrollTop=35;h.remember();
    const native=[...h.row.children],text=h.field.value,selection=[h.field.selectionStart,h.field.selectionEnd];
    h.scrollport.scrollTop=400; // reach View preview beneath the section heading
    for(const listener of h.pair.listeners.get('focusout') || [])listener({type:'focusout',target:h.field});
    h.enter();assert.equal(h.scrollport.scrollTop,3600);
    h.field.scrollTop=0;h.back().onclick({detail:1});
    assert.equal(h.scrollport.scrollTop,1500,'return to the edited paragraph, not the section heading');
    assert.equal(h.field.scrollTop,35,'restore the native textarea reading position');
    assert.equal(h.document.activeElement,h.editor,'pointer return focuses a non-text editing surface');
    assert.equal(h.field.focusCalls || 0,0,'a pointer Back must not reopen the software keyboard');
    assert.equal(h.field.value,text);assert.deepEqual([h.field.selectionStart,h.field.selectionEnd],selection);
    assert.deepEqual(h.row.children,native,'never clone or reparent the native editor');
    assert.equal(h.open().getAttribute('aria-expanded'),'false');
    assert.equal(h.pair.querySelectorAll('.epc-compact-open').length,1);
});

test('narrow keyboard Back restores the same native field across a replaced preview and repeated measurements',()=>{
    const h=compactReturnHarness();h.scrollport.scrollTop=1500;h.remember();
    h.field.scrollTop=77;
    for(const listener of h.pair.listeners.get('focusout') || [])listener({type:'focusout',target:h.field});
    h.document.activeElement=h.open();h.open().onclick({detail:0});
    const open=h.open(),field=h.field;
    h.reference.replaceChildren();h.render();h.render();
    assert.equal(h.open(),open);
    h.back().onclick({detail:0});
    assert.equal(h.document.activeElement,field);assert.equal(h.scrollport.scrollTop,1500);
    assert.equal(h.field.scrollTop,77,'keyboard blur retains the final native field reading position');
    assert.equal(h.field.selectionStart,9);assert.equal(h.field.selectionEnd,12);
    assert.equal(h.pair.listeners.get('input').size,1);
    assert.equal(h.pair.listeners.get('focusin').size,1,'layout measurement cannot multiply input listeners');
    h.subscriptions.forEach(remove=>remove());
    assert.equal(h.pair.listeners.get('input').size,0);
});

test('narrow return follows the same field after viewport reflow and scroll-owner change',()=>{
    const h=compactReturnHarness();h.scrollport.scrollTop=1500;h.remember();h.enter();
    h.field.documentOffset+=250;h.scrollport.bounds={top:0,height:320,bottom:320};
    h.back().onclick({detail:1});
    assert.equal(h.field.getBoundingClientRect().top,240,'the stored anchor stays visible when the viewport shrinks');
    h.remember();h.enter();h.state.ownsScroll=true;
    h.back().onclick({detail:1});
    assert.equal(h.field.getBoundingClientRect().top-h.root.bounds.top,240,
        'a confined/tabletop transition restores the anchor in the current working scroll root');
    assert.equal(h.document.activeElement,h.editor);
});

test('narrow return keeps the restored field clear of measured sticky chrome',()=>{
    const h=compactReturnHarness({offset:1540});h.scrollport.scrollTop=1500;h.remember();h.enter();
    h.root.style.getPropertyValue=()=> '112px';
    h.back().onclick({detail:1});
    assert.equal(h.field.getBoundingClientRect().top,112);
    assert.equal(h.document.activeElement,h.editor);
});

test('short untouched section returns to its opening position and a detached field is never refocused',()=>{
    const h=compactReturnHarness({offset:250});h.scrollport.scrollTop=80;h.enter();h.back().onclick({detail:0});
    assert.equal(h.scrollport.scrollTop,80);assert.equal(h.document.activeElement,h.open());
    h.scrollport.scrollTop=100;h.remember();h.enter();h.field.isConnected=false;
    h.back().onclick({detail:0});
    assert.equal(h.scrollport.scrollTop,100);assert.equal(h.document.activeElement,h.open());
    assert.equal(h.field.focusCalls || 0,0);
});

test('preview return positions belong to each section even when two previews were opened',()=>{
    const state={},first=compactReturnHarness({state});
    const second=compactReturnHarness({state,root:first.root,scrollport:first.scrollport,offset:4900});
    first.scrollport.scrollTop=1500;first.remember();first.enter();
    second.scrollport.scrollTop=4600;second.remember();second.enter();second.back().onclick({detail:1});
    assert.equal(second.scrollport.scrollTop,4600);
    first.back().onclick({detail:1});
    assert.equal(first.scrollport.scrollTop,1500,'another section cannot replace the return anchor');
    assert.equal(first.field.value,'Unblurred native wording');
});

test('cold section preview starts at meaningful content once and preserves subsequent reading',()=>{
    const {root,panel}=dom(),timers=new Map(),observers=[];let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const window={devicePixelRatio:1};
    const context={window,document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:callback=>{timers.set(++sequence,callback);return sequence;},clearTimeout:id=>timers.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const invoke=data=>render({parentElement:root,data:{viewScope:'same-report|training',pages:[],...data},setStateValue:()=>{}});
    let cleanup=invoke({generation:'cold',sizes:[],ready:false});
    assert.equal(panel._previewState.positioned,false,'placeholder pagination is not a reading choice');
    cleanup();
    cleanup=invoke({generation:'ready',sizes:[[612,792],[612,792],[612,792]],initialPage:1,ready:true});
    assert.equal(panel._previewState.page,1);
    assert.equal(panel.querySelectorAll('figure').length,3,'the divider and all content pages remain reachable');
    assert.equal(panel.querySelector('.report-preview-position').textContent,'2 / 3');
    panel._previewState.page=2;panel.querySelector('.report-preview-scroll').scrollTop=43;
    cleanup();
    cleanup=invoke({generation:'edited',sizes:[[612,792],[612,792],[612,792]],initialPage:1,ready:true});
    assert.equal(panel._previewState.page,2,'editing does not reset the reading page');
    assert.equal(panel.querySelector('.report-preview-scroll').scrollTop,43);
    cleanup();
    cleanup=invoke({generation:'evicted',sizes:[],ready:false});cleanup();
    cleanup=invoke({generation:'retry',sizes:[[612,792],[612,792],[612,792]],initialPage:1,ready:true});
    assert.equal(panel._previewState.page,2,'error/eviction and retry retain the reading position');
    // Natural scrolling back to the divider is a deliberate reading position.
    panel._previewState.page=0;panel.querySelector('.report-preview-scroll').scrollTop=0;cleanup();
    cleanup=invoke({generation:'edited-again',sizes:[[612,792],[612,792]],initialPage:1,ready:true});
    assert.equal(panel._previewState.page,0,'the initial hint never overrides an existing reading choice');
    cleanup();
});

test('tall portrait final page gets bounded trailing room without hiding its divider',()=>{
    const {root,panel}=dom();
    class Observer {constructor(callback){this.callback=callback;}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const scroll=panel.querySelector('.report-preview-scroll');
    scroll.clientHeight=638;
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:()=>1,clearTimeout:()=>{}};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{viewScope:'portrait|activity',generation:'one',sizes:[[612,792],[612,792]],initialPage:1,pages:[],ready:true},setStateValue:()=>{}});
    assert.equal(panel.querySelectorAll('figure').length,2,'divider remains reachable');
    assert.equal(scroll.style.paddingBottom,'122px','only enough room to align the final page is added');
    assert.equal(panel._previewState.page,1);
    cleanup();
});


test('preview coalesces resize writes outside observer delivery and cancels on unmount',()=>{
    const {root,panel}=dom(), observers=[], frames=new Map();let sequence=0;
    class Observer {constructor(callback){this.callback=callback;observers.push(this);}observe(){}disconnect(){}}
    const document=new Element();document.createElement=tag=>new Element(tag);
    const context={window:{devicePixelRatio:1},document,Map,JSON,Array,Number,Math,String,
        IntersectionObserver:Observer,ResizeObserver:Observer,MutationObserver:Observer,
        setTimeout:()=>1,clearTimeout:()=>{},
        requestAnimationFrame:callback=>{frames.set(++sequence,callback);return sequence;},cancelAnimationFrame:id=>frames.delete(id)};
    const source=fs.readFileSync('app/monthly_report_preview_view.py','utf8').split('JS = r"""\n')[1].split('\n"""')[0];
    const render=vm.runInNewContext('('+source.replace('export default function','function')+')',context);
    const cleanup=render({parentElement:root,data:{viewScope:'portrait|resize',generation:'one',sizes:[[612,792],[612,792]],pages:[],ready:true},setStateValue:()=>{}});
    const scroll=panel.querySelector('.report-preview-scroll'),original=scroll.style.paddingBottom;
    scroll.clientHeight=638;
    observers[1].callback();observers[1].callback();
    assert.equal(frames.size,1,'resize deliveries share one animation frame');
    assert.equal(scroll.style.paddingBottom,original,'no layout write during observer delivery');
    const [id,callback]=[...frames][0];frames.delete(id);callback();
    assert.equal(scroll.style.paddingBottom,'122px');
    observers[1].callback();assert.equal(frames.size,1);
    cleanup();assert.equal(frames.size,0,'unmount cancels the scheduled resize');
    observers[1].callback();assert.equal(frames.size,0,'stale observer cannot schedule work');
});
