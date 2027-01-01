'use strict'
// Synthetic grid measurements and in-memory storage. Run the staged header drag,
// layout, tab and scene routines without a host, profile or native windows.
const {test}=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const {setImmediate:turn}=require('node:timers/promises')
const shared=fs.readFileSync(path.join(__dirname,'enterprise-dsh-restored-panel.test.cjs'),'utf8')
const cut=shared.indexOf('async function setup(')
assert(cut>0)
const {JSDOM,VirtualConsole,rect,section,staged}=vm.compileFunction(shared.slice(0,cut)+
  '\nreturn {JSDOM,VirtualConsole,rect,section,staged}', ['require','__dirname'])(require,__dirname)
const code=section('let configurationTemplates,','async function showSceneConfiguration(')+
  section('let currentTab =','let initialPaintMain')+section('const make = (tag','function chip(')+
  section('const TABBAR_VERSION','let enterpriseNativeAccount')+
  section('function buildTabs()', 'let toolModalBack')+section('const UI_SCALE_KEY','function ensureScaleOption(')+
  section('function initUiPreferences()', 'const THEME_KEY')+section('function setStatus(', 'function initTitlebarOverflow(')
const A='agent-center',B='products',extra='component-note',groups='uiScenePanelTabs:v1'
const split='uiPanelSplitTree:v2',preset='uiSceneLayoutPresets:v1'
const hidden='.pi-tab-inactive,.pi-closed,[hidden],[inert],[aria-hidden=true]'
const debris='.tl-drag-marker,.tl-drag-chip,.panel-drop-hint,.tl-panel-lift,.snap-target,.tl-drop-preview'
const selected='.pi-component-tabs button[aria-selected=true]'
const sizes=[[1180,1],[420,1.1],[420,1]]
const tabs=active=>JSON.stringify({[A]:[{slot:'files',tabs:['files'],active:'files'},
  {slot:'preview',tabs:['preview',extra],active}]})
async function open(t,[width,scale],storage={},ids=['files','preview'],cols=ids.length){
  const log=new VirtualConsole(),errors=[],frames=new Map()
  log.on('jsdomError',e=>errors.push(e.message))
  const dom=new JSDOM('<!doctype html><body><button id="other">Outside</button><nav id="scenario-tabs"></nav>'+
    '<div id="status-text"></div><div id="ui-sidebar-current"></div><div id="grid"></div></body>',
    {runScripts:'outside-only',url:'https://fixture.invalid/',virtualConsole:log})
  const w=dom.window,d=w.document,grid=d.querySelector('#grid'),store=w.localStorage,height=560
  t.after(()=>{w.close();assert.deepEqual(errors,[])})
  await turn()
  let serial=0
  w.innerWidth=width;w.innerHeight=height
  w.requestAnimationFrame=fn=>{frames.set(++serial,fn);return serial}
  w.cancelAnimationFrame=id=>frames.delete(id)
  w.setTimeout=()=>++serial;w.clearTimeout=()=>{}
  w.ResizeObserver=class{observe(){}disconnect(){}}
  w.matchMedia=()=>({matches:false})
  const proto=w.HTMLElement.prototype,measure=proto.getBoundingClientRect
  proto.scrollIntoView=function(){}
  proto.showPopover=function(){this.removeAttribute('popover');this.style.display='block'}
  proto.hidePopover=function(){this.style.display='none'}
  grid.getBoundingClientRect=()=>rect(0,0,width,height)
  for(const key of ['clientWidth','offsetWidth','clientHeight','offsetHeight'])
    Object.defineProperty(grid,key,{get:()=>key.endsWith('Width')?width:height})
  proto.getBoundingClientRect=function(){
    if(!this.matches('.panel,.pi-slot'))return measure.call(this)
    const s=this.style,pad=parseFloat(grid.style.padding),gap=parseFloat(grid.style.columnGap)
    if(this.matches(hidden))return rect(0,0,0,0)
    if(this.classList.contains('pi-closed-reflow')){
      const get=k=>parseFloat(s.getPropertyValue('--pi-reflow-'+k))
      return rect(pad+get('left'),pad+get('top'),get('width'),get('height'))
    }
    if(s.position==='absolute')return rect(pad+parseFloat(s.left),pad+parseFloat(s.top),parseFloat(s.width),parseFloat(s.height))
    const cell=(width-pad*2-(cols-1)*gap)/cols
    return rect(pad+(+this.dataset.col-1)*(cell+gap),pad,cell,height-2*pad)
  }
  for(const [k,v] of Object.entries(storage))store.setItem(k,v)
  store.setItem('uiPreviewScale',String(scale));store.setItem('uiPreviewMotion','off')
  w.businessBridge={isDesktop:()=>false,prepareSceneTransition:async()=>({ok:true})}
  w.enterpriseWorkbench={setPanelMotion(){},activateLocalScene(){},prepareWorkflowLeave:async()=>'ok'}
  const data={scenes:[A,B].map(id=>({id,name:id,cols,rows:1,
    panels:ids.map((key,i)=>({id:key,title:key,type:'probe',hostPanelId:key,col:i+1,row:1,w:1,h:1}))}))}
  const probe=(m,n)=>{n.textContent=m.sceneId+'/'+m.id;return ()=>{}}
  const api=w.Function('grid','data','rendererRegistry',
    'const $=s=>document.querySelector(s),enterpriseWorkbenchMemory=false,currentThemeMode=()=>"system";let sceneLoadPromise;\n'+
    code+'\nconfigurationTemplates=data.scenes;window.createReplicaIcon=createReplicaIcon;window.expandedStateOf=expandedStateOf;'+
    'window.collapsePanel=collapsePanel;return {buildTabs,loadScenario,initUiPreferences,readUiScale,pending:()=>sceneLoadPromise}')(grid,data,{probe})
  api.initUiPreferences()
  assert.equal(api.readUiScale(),scale)
  const prop=k=>d.documentElement.style.getPropertyValue('--ui-grid-'+k)
  grid.style.padding=prop('padding')||'5px';grid.style.rowGap=grid.style.columnGap=prop('gap')||'5px'
  w.eval(staged.get('panel-tabs.js'));w.eval(staged.get('panel-interactions.js'))
  const settle=async()=>{
    await api.pending();await turn()
    for(let i=0;i<10&&frames.size;i++){
      for(const [id,fn] of [...frames])if(frames.delete(id))fn(w.performance.now())
      await turn()
    }
    assert.equal(frames.size,0);assert.deepEqual(errors,[])
  }
  const panel=id=>grid.querySelector('.panel[data-panel-id="'+id+'"]')
  const choose=async id=>{const n=d.querySelector('[data-sc-id="'+id+'"]');n.focus();n.click();await settle()}
  const snapshot=()=>Object.fromEntries([groups,split,preset,'uiClosedPanels:v1','uiGridTrackWeights:v1']
    .filter(k=>store.getItem(k)!==null).map(k=>[k,store.getItem(k)]))
  api.buildTabs();await api.loadScenario(A);await settle()
  return {w,d,grid,store,settle,panel,choose,snapshot,width,height}
}
function bounds(f,ids=['files','preview']){
  const visible=[...f.grid.querySelectorAll('.panel')].filter(p=>!p.closest(hidden))
  assert.deepEqual(visible.map(p=>p.dataset.panelId).sort(),[...ids].sort())
  const boxes=ids.map(id=>{
    const p=f.panel(id),r=p.getBoundingClientRect()
    assert.equal(p.querySelector(selected)?.dataset.componentTab,id)
    assert.equal(p.querySelector('.panel-content').textContent,A+'/'+id)
    assert(r.width>0&&r.height>0&&r.left>=0&&r.top>=0&&r.right<=f.width+.01&&r.bottom<=f.height+.01,JSON.stringify(r))
    return r
  })
  for(const [i,r] of boxes.entries())for(const s of boxes.slice(i+1))
    assert(r.right<=s.left||s.right<=r.left||r.bottom<=s.top||s.bottom<=r.top,'overlap')
  return boxes
}
function focus(f,id){
  const n=f.d.activeElement
  assert(n.isConnected&&!n.closest(hidden)&&n.matches('button:enabled')&&n.closest('.panel')===f.panel(id),
    'focus expected in '+id+', got '+n.tagName+' '+(n.closest('.panel')?.dataset.panelId||'-'))
}
function escape(f){f.d.activeElement.dispatchEvent(new f.w.KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}))}
function menu(f,id,label,other=false){
  const b=f.panel(id).querySelector('.pi-more')
  b.focus();b.click()
  const entry=[...f.d.querySelectorAll('.pi-menu button')].find(n=>n.textContent.endsWith(label))
  assert(entry&&!entry.disabled,'missing action '+label)
  entry.focus();assert.equal(f.d.activeElement,entry)
  if(other)f.d.querySelector('#other').focus()
  entry.click()
  assert(!f.d.querySelector('.pi-menu'))
}
function pointer(f,head,type,x,y){
  const event=new f.w.MouseEvent(type,{button:0,buttons:type==='pointerup'?0:1,clientX:x,clientY:y,bubbles:true,cancelable:true})
  Object.defineProperties(event,{pointerId:{value:7},pointerType:{value:'mouse'}})
  head.dispatchEvent(event)
}
async function lift(f,where){
  const [src,target]=bounds(f),head=f.panel('files').querySelector('.panel-header')
  const x=target.left+target.width*({left:.06,right:.94}[where]??.5)
  const y=target.top+target.height*({top:.06,bottom:.94}[where]??.5)
  f.panel('files').querySelector(selected).focus()
  pointer(f,head,'pointerdown',src.left+8,src.top+7)
  pointer(f,head,'pointermove',src.left+27,src.top+10)
  await f.settle()
  const marker=head.querySelector('.tl-drag-marker'),first=marker.style.transform
  pointer(f,head,'pointermove',x,y)
  await f.settle()
  assert.notEqual(first,marker.style.transform)
  const tile=f.panel('preview').querySelector('.panel-drop-hint .tl-drop-map span')
  assert(tile&&f.panel('preview').classList.contains('snap-target'))
  const box=['left','top','width','height'].map((k,i)=>parseFloat(tile.style[k])*(i%2?f.height:f.width)/100)
  return {box,release:()=>pointer(f,head,'pointerup',x,y),move:()=>pointer(f,head,'pointermove',x-2,y-2)}
}
const fields=['left','top','width','height']
function compare(box,r){
  fields.forEach((k,i)=>assert(Math.abs(box[i]-r[k])<.025,'preview '+box+' != '+JSON.stringify(r)))
}
const save='保存当前为预设',apply='使用已保存预设',reset='恢复默认预设'
for(const [i,size] of sizes.entries()){
  const other=sizes[i===0?1:0],title=size.join('@')
  for(const where of ['left','right','top','bottom','center'])test('PZ21 PZ22 '+title+' '+where+' hint, drop, return and reopen',async t=>{
    const f=await open(t,size),state=await lift(f,where)
    state.release();await f.settle()
    assert(!f.d.querySelector(debris))
    const [r,s]=bounds(f)
    compare(state.box,r)
    const axis=['top','bottom'].includes(where)?'y':'x',first=where==='top'||where==='left'
    const order=([a,b])=>{
      const [start,end]=first?[a,b]:[b,a]
      assert(axis==='x'?start.right<=end.left:start.bottom<=end.top,'wrong drop axis or order')
    }
    order([r,s])
    const saved=f.snapshot(),tree=JSON.parse(saved[split]).scenes[A].tree
    assert.equal(tree.axis,axis);assert.equal(tree.first.id,first?'files':'preview')
    await f.choose(B);await f.choose(A)
    order(bounds(f));compare(state.box,bounds(f)[0])
    const g=await open(t,other,saved)
    order(bounds(g));assert.equal(g.store.getItem(split),saved[split])
    const [a,b]=bounds(g),length=axis==='x'?'width':'height'
    assert(Math.abs((first?a:b)[length]/(a[length]+b[length])-tree.ratio)<.001)
    if(where==='top')console.log('X961',title,'top',state.box.join(','),'reopened',other.join('@'),[a.width,a.height,b.top].join(','))
  })
  for(const how of ['Escape','pointercancel','switch'])test('PZ21 '+title+' '+how+' cancels pending drag',async t=>{
    const f=await open(t,size),initial=bounds(f),saved=f.snapshot(),state=await lift(f,'bottom')
    state.move()
    if(how==='Escape')escape(f)
    if(how==='pointercancel')pointer(f,f.panel('files').querySelector('.panel-header'),how,0,0)
    if(how==='switch'){await f.choose(B);await f.choose(A)}
    state.release();await f.settle()
    assert(!f.d.querySelector(debris))
    assert.deepEqual(f.snapshot(),saved);assert.deepEqual(bounds(f),initial)
    if(how==='switch')assert.equal(f.d.activeElement.dataset.scId,A)
    else focus(f,'files')
  })
  for(const action of [save,reset,apply])test('PZ22 '+title+' focused menu '+action,async t=>{
    const f=await open(t,size),initial=bounds(f),state=await lift(f,'bottom')
    state.release();await f.settle()
    if(action===apply){menu(f,'preview',save);menu(f,'preview',reset);assert.deepEqual(bounds(f),initial)}
    menu(f,'preview',action);await f.settle()
    if(action===reset)assert.deepEqual(bounds(f),initial)
    else{assert(f.store.getItem(preset));compare(state.box,bounds(f)[0])}
    focus(f,'preview')
  })
  test('PZ22 '+title+' saved group becomes active and receives focus',async t=>{
    const f=await open(t,size,{[groups]:tabs(extra)},['files','preview',extra])
    bounds(f,['files',extra]);menu(f,extra,save)
    assert(f.store.getItem(preset))
    f.panel(extra).querySelector('[data-component-tab="preview"]').click();await f.settle()
    bounds(f);menu(f,'preview',apply);await f.settle()
    bounds(f,['files',extra]);focus(f,extra)
  })
  test('PZ22 '+title+' missing selected component on reopen and preset restore',async t=>{
    const f=await open(t,size,{[groups]:tabs(extra)},['files','preview',extra])
    bounds(f,['files',extra]);menu(f,extra,save);assert(f.store.getItem(preset))
    const saved=f.snapshot(),g=await open(t,other,saved,['files','preview'],3)
    bounds(g);assert(!g.panel(extra))
    menu(g,'preview',apply);await g.settle()
    bounds(g);assert(!g.panel(extra))
    assert.equal(g.d.querySelector('.pi-toast').textContent,'已应用保存的布局预设。')
    assert(!g.store.getItem(groups).includes(extra),'missing tab persisted after apply')
    assert(!g.store.getItem(split).includes(extra),'missing split persisted after apply')
    assert.equal(g.store.getItem(preset),saved[preset],'source preset mutated')
    assert(!g.grid.querySelector('[data-component-tab="'+extra+'"]'))
    focus(g,'preview')
  })
  test('PZ22 '+title+' incompatible grid keeps current layout and focus',async t=>{
    const f=await open(t,size,{[groups]:tabs(extra)},['files','preview',extra])
    menu(f,extra,save)
    const g=await open(t,other,f.snapshot()),saved=g.snapshot(),before=bounds(g)
    menu(g,'preview',apply);await g.settle()
    assert.equal(g.d.querySelector('.pi-toast').textContent,'布局预设无法应用，已保留当前布局。')
    assert.deepEqual(g.snapshot(),saved);assert.deepEqual(bounds(g),before);assert(!g.panel(extra))
    focus(g,'preview')
  })
  test('PZ22 '+title+' vertical panel arrangement and keyboard return',async t=>{
    const f=await open(t,size)
    menu(f,'preview','当前组件组上下排列');await f.settle()
    const [a,b]=bounds(f);assert(a.bottom<=b.top)
    focus(f,'preview')
  })
  test('PZ22 '+title+' Escape returns to trigger, outside focus stays outside',async t=>{
    const f=await open(t,size),b=f.panel('preview').querySelector('.pi-more')
    b.focus();b.click();assert(f.d.activeElement.closest('.pi-menu'));escape(f)
    assert.equal(f.d.activeElement,b);assert(!f.d.querySelector('.pi-menu'))
    menu(f,'preview',save,true);await f.settle()
    assert.equal(f.d.activeElement.id,'other');assert(f.store.getItem(preset))
  })
}
test('PZ22 background layout menu restores its previous selected panel',async t=>{
  const f=await open(t,sizes[1])
  f.panel('preview').querySelector(selected).focus()
  f.grid.dispatchEvent(new f.w.MouseEvent('contextmenu',{button:2,bubbles:true,cancelable:true}))
  const entry=[...f.d.querySelectorAll('.pi-menu button')].find(n=>n.textContent===save)
  assert(entry);entry.focus();entry.click();await f.settle()
  assert(f.store.getItem(preset));focus(f,'preview')
})
test('PZ22 applying preset that closes trigger selects an available panel',async t=>{
  const f=await open(t,sizes[1])
  menu(f,'preview','关闭面板');await f.settle()
  bounds(f,['files']);menu(f,'files',save);menu(f,'files',reset);await f.settle()
  bounds(f);menu(f,'preview',apply);await f.settle()
  bounds(f,['files']);focus(f,'files')
})
test('PZ22 background menu returns focus to an independent keyboard opener',async t=>{
  const f=await open(t,sizes[0]),outside=f.d.querySelector('#other')
  outside.focus()
  f.grid.dispatchEvent(new f.w.MouseEvent('contextmenu',{button:2,bubbles:true,cancelable:true}))
  const entry=[...f.d.querySelectorAll('.pi-menu button')].find(n=>n.textContent===reset)
  assert(entry);entry.focus();entry.click();await f.settle()
  assert.equal(f.d.activeElement,outside,'focus expected outside, got '+f.d.activeElement.tagName)
})
test('PZ22 scale-only reopen preserves saved tab and projected split',async t=>{
  const ids=['files','preview',extra],f=await open(t,sizes[2],{[groups]:tabs(extra)},ids)
  menu(f,extra,'当前组件组上下排列');await f.settle()
  const [a,b]=bounds(f,['files',extra])
  assert(a.bottom<=b.top,'group must split vertically before reopen')
  menu(f,extra,save)
  const g=await open(t,sizes[1],f.snapshot(),ids)
  const [c,d]=bounds(g,['files',extra])
  assert(c.bottom<=d.top&&c.width<a.width)
  menu(g,extra,apply);await g.settle()
  assert.deepEqual(bounds(g,['files',extra]),[c,d])
  focus(g,extra)
})
