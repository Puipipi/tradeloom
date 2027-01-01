'use strict'
// Exercise the existing staged renderer with two synthetic panels. The boxes
// model CSS layout and supplied DIP changes, never native frames or displays.
const {test} = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const {setImmediate: turn} = require('node:timers/promises')
const read = s => fs.readFileSync(path.resolve(__dirname,s),'utf8')
const prior = read('enterprise-dsh-restored-panel.test.cjs')
const cut = prior.indexOf('async function setup(')
assert(cut>0)
const {JSDOM,VirtualConsole,rect,section,staged,part} = vm.compileFunction(prior.slice(0,cut)+
  '\nreturn {JSDOM,VirtualConsole,rect,section,staged,part}', ['require','__dirname'])(require,__dirname)
const legacy = read('../enterprise-dsh/legacy-layout-reader.cjs')
const compact = vm.compileFunction(part(legacy,'const pageURL =','async function runLegacyLayoutReader(')+
  '\nreturn compactPayload')()
const splitKey = 'uiPanelSplitTree:v2'
const ids = ['files','preview']
function layout(axis,ratio) {
  const leaf = id => ({kind:'leaf',id})
  const tree = {kind:'split',axis,boundary:1,path:'r',ratio,first:leaf(ids[0]),second:leaf(ids[1])}
  const geometry = ids.map((id,i)=>({id,col:axis==='x'?i+1:1,row:axis==='y'?i+1:1,w:1,h:1}))
  return {tree,geometry,topology:axis+'1[p:files|p:preview]'}
}
const encode = record => JSON.stringify({version:2,scenes:{center:record}})
function importSplit(axis,record) {
  const scenes = new Map([['center',{panels:new Set(ids),cols:axis==='x'?2:1,rows:axis==='y'?2:1}]])
  return compact(null,null,encode(record),null,null,scenes)[splitKey].scenes.center
}

async function fixture(t,axis,record,width=1440,height=848) {
  const errors=[], log=new VirtualConsole()
  log.on('jsdomError',e=>errors.push(e.message))
  const dom=new JSDOM('<body><div id="grid"></div></body>',{
    url:'https://fixture.invalid/',runScripts:'outside-only',virtualConsole:log})
  const w=dom.window,d=w.document,grid=d.querySelector('#grid')
  t.after(()=>w.close())
  await turn()
  let serial=0
  const frames=new Map(),timers=new Map(),sizes=new Set()
  w.requestAnimationFrame=fn=>{frames.set(++serial,fn);return serial}
  w.cancelAnimationFrame=id=>frames.delete(id)
  w.setTimeout=(fn,delay)=>{timers.set(++serial,{fn,delay});return serial}
  w.clearTimeout=id=>timers.delete(id)
  w.ResizeObserver=class {
    constructor(fn){this.fn=fn}
    observe(){sizes.add(this)}
    disconnect(){sizes.delete(this)}
  }
  w.matchMedia=()=>({matches:false})
  grid.style.setProperty('--cols',axis==='x'?'2':'1')
  grid.style.setProperty('--rows',axis==='y'?'2':'1')
  grid.style.padding='5px';grid.style.columnGap='8px';grid.style.rowGap='8px'
  for(const key of ['clientWidth','offsetWidth','clientHeight','offsetHeight'])
    Object.defineProperty(grid,key,{get:()=>key.endsWith('Width')?width:height})
  grid.getBoundingClientRect=()=>rect(0,0,width,height)
  const viewport=(x,y)=>{w.innerWidth=width=x;w.innerHeight=height=y}
  viewport(width,height)
  const store=w.localStorage
  store.setItem(splitKey,encode(record))
  const panelCode=section('const make = (tag','function chip(')+section('function panelHead(','function refreshPanel(')+
    section('function layoutGeometry(','function createPanelExpansionSlot(')
  const make=w.Function('grid','cleanups','rendererRegistry','attachDrag',panelCode+
    '\nwindow.createReplicaIcon=createReplicaIcon;return makePanel')(grid,new Map(),{fixture:()=>()=>{}},()=>{})
  const box=(p,i)=>{
    const s=p.style
    if(s.position==='fixed'||s.position==='absolute'){
      const gap=s.position==='fixed'?0:5
      return rect(gap+parseFloat(s.left),gap+parseFloat(s.top),parseFloat(s.width),parseFloat(s.height))
    }
    return axis==='x'?rect(5+i*((width-18)/2+8),5,(width-18)/2,height-10)
      :rect(5,5+i*((height-18)/2+8),width-10,(height-18)/2)
  }
  const measure=w.HTMLElement.prototype.getBoundingClientRect
  w.HTMLElement.prototype.getBoundingClientRect=function(){
    if(this.matches('.pi-slot'))return box(this,0)
    return measure.call(this)
  }
  w.eval(staged.get('panel-tabs.js'))
  w.eval(staged.get('panel-interactions.js'))
  const panel=i=>grid.querySelector('[data-panel-id="'+ids[i]+'"]')
  function mount(scene){
    grid.replaceChildren()
    for(const [i,item] of layout(axis,.5).geometry.entries()){
      const p=make({...item,title:item.id,type:'fixture',sceneId:scene},i)
      p.style.minWidth=p.style.minHeight='0px'
      p.getBoundingClientRect=()=>box(p,i)
    }
    return true
  }
  const scene=section('let sceneRequestVersion','let initialSceneCommit')+
    section('function runSceneLoadQueue()', 'function updateSidebarScene(')
  const change=w.Function('data','persistActiveScene','commitScenario','clearScene','setStatus',
    'let sceneLoadPromise,initialSceneCommit,enterpriseWorkbenchMemory=false;\n'+scene+'\nreturn loadScenario')(
      {scenes:['center','products'].map(id=>({id}))},()=>{},s=>mount(s.id),()=>grid.replaceChildren(),()=>{})
  async function frame(){
    for(const [key,fn] of [...frames])if(frames.delete(key))fn(w.performance.now())
    await turn()
  }
  async function settle(){
    await turn()
    for(let i=0;i<8&&frames.size;i++)await frame()
    assert.deepEqual(errors,[],'renderer callbacks raised '+errors.join(', '))
    assert.equal(frames.size,0,'orphan animation frame')
    assert.equal([...timers.values()].filter(x=>x.delay===360).length,0,'orphan transition timer')
  }
  const load=async name=>{await change(name,true);await settle()}
  const resize=(x,y)=>{
    viewport(x,y);w.dispatchEvent(new w.Event('resize'))
    for(const o of [...sizes])o.fn()
  }
  function verify(ratio) {
    const separator=grid.querySelector('[data-resize-key="t'+axis+':r"]')
    assert(separator&&!separator.closest('[hidden]'),'no live separator')
    assert.equal(separator.getAttribute('aria-valuenow'),String(Math.round(100*ratio)),'divider does not match the active split')
    const [a,b]=ids.map((_,i)=>{
      const p=panel(i)
      assert(p?.isConnected&&!p.matches('[hidden],.pi-closed,.pi-maximized,.panel-anim,.pi-tab-inactive'))
      const btn=p.querySelector('.pi-fullscreen')
      assert(btn&&!btn.disabled)
      btn.focus();assert.equal(d.activeElement,btn)
      const r=p.getBoundingClientRect()
      assert(r.width>0&&r.height>0,'unreachable '+p.dataset.panelId+' '+r.width+'x'+r.height)
      assert(r.left>=4.99&&r.top>=4.99&&r.right<=width-4.99&&r.bottom<=height-4.99,'panel outside grid')
      return r
    })
    const near=(a,b)=>assert(Math.abs(a-b)<.01,a+' != '+b)
    near(a.left,5);near(a.top,5);near(b.right,width-5);near(b.bottom,height-5)
    if(axis==='x'){near(a.right+8,b.left);near(a.width,(width-18)*ratio);near(a.height,height-10)}
    else{near(a.bottom+8,b.top);near(a.height,(height-18)*ratio);near(a.width,width-10)}
    assert(!grid.querySelector('.pi-slot'))
  }
  await load('center')
  function nudge(sign) {
    const handle=grid.querySelector('[data-resize-key="t'+axis+':r"]')
    assert(handle&&handle.getAttribute('role')==='separator'&&handle.tabIndex===0)
    handle.focus();assert.equal(d.activeElement,handle)
    const key=axis==='x'?(sign<0?'ArrowLeft':'ArrowRight'):(sign<0?'ArrowUp':'ArrowDown')
    const e=new w.KeyboardEvent('keydown',{key,bubbles:true,cancelable:true,shiftKey:true})
    handle.dispatchEvent(e)
    assert(e.defaultPrevented)
    return JSON.parse(store.getItem(splitKey)).scenes.center.tree.ratio
  }
  return {w,grid,store,panel,frame,load,change,settle,resize,verify,timers,nudge,
    toggle:()=>panel(0).querySelector('.pi-fullscreen').click()}
}

for(const axis of ['x','y']){
  test('PZ08 '+axis+' delayed scene switch interrupts maximize and restore, preserving saved slots',async t=>{
    const record=importSplit(axis,layout(axis,.37))
    const f=await fixture(t,axis,record)
    f.verify(.37)
    for(const reverse of [false,true]){
      const old=f.panel(0)
      f.toggle();await f.frame()
      assert(old.matches('.pi-maximized.panel-anim'))
      if(reverse){f.toggle();await f.frame()}
      const stale=[...f.timers.values()].find(item=>item.delay===360)
      assert(stale)
      const pending=Promise.withResolvers()
      f.w.businessBridge={prepareSceneTransition:()=>pending.promise}
      const leaving=f.change('products',true)
      f.resize(920,620)
      assert(old.isConnected)
      pending.resolve({ok:true});await leaving;await f.settle()
      assert(!old.isConnected)
      stale.fn()
      f.verify(.5)
      f.w.businessBridge=undefined
      await f.load('center');f.verify(.37)
      f.resize(1440,848);await f.settle();f.verify(.37)
      assert.equal(f.store.getItem(splitKey),encode(record))
    }
  })
  test('PZ08 '+axis+' display contracts during restore before the fallback timer fires',async t=>{
    const record=layout(axis,.41)
    const f=await fixture(t,axis,record)
    f.toggle();await f.frame()
    const stale=[...f.timers.values()].find(item=>item.delay===360)
    assert(stale)
    f.toggle();await f.frame()
    const restore=[...f.timers.values()].find(item=>item.delay===360)
    assert(restore&&restore!==stale)
    f.resize(980,640);await f.frame()
    stale.fn();restore.fn();await f.settle()
    f.verify(.41)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' single screen, missing secondary and reopen retain the custom split',async t=>{
    const {startupPresentation}=require('../../tradeloom-enterprise-client/startup-presentation.cjs')
    const primary={id:1,workArea:{x:0,y:0,width:1080,height:720}}
    let current={id:2,workArea:{x:-1600,y:0,width:1600,height:864}}
    const get=()=>({screenToDipPoint:p=>p,getPrimaryDisplay:()=>primary,getDisplayNearestPoint:()=>current})
    const mode=startupPresentation(['--tradeloom-cua-secondary-inactive=-400,400'],get)
    const remote=mode.secondarySurface.options(1440,920,900,620)
    const record=layout(axis,.62)
    const f=await fixture(t,axis,record,1080,720)
    f.verify(.62)
    f.resize(remote.width,remote.height);await f.settle();f.verify(.62)
    current=primary
    assert.throws(()=>mode.secondarySurface.options(1440,920,900,620),/secondary work area is unavailable/)
    assert.equal(startupPresentation([],get),null)
    f.resize(1080,720);await f.settle();f.verify(.62)
    const stored=JSON.parse(f.store.getItem(splitKey)).scenes.center
    assert.deepEqual(stored,record)
    const fresh=await fixture(t,axis,stored,1080,720)
    fresh.verify(.62)
  })
  for(const ratio of [0,1])test('PZ22 '+axis+' legacy endpoint '+ratio+' reopens through the keyboard separator',async t=>{
    const record=importSplit(axis,layout(axis,ratio))
    assert.equal(record.tree.ratio,ratio)
    const f=await fixture(t,axis,record,980,640)
    assert.equal(f.store.getItem(splitKey),encode(record))
    const next=f.nudge(ratio===0?1:-1)
    assert(next>0&&next<1)
    await f.settle()
    f.verify(next)
  })
  test('PZ22 '+axis+' keyboard resize preserves intentional endpoints and recovers on reopen',async t=>{
    const f=await fixture(t,axis,layout(axis,.5),980,640)
    for(const sign of [-1,1]) {
      let ratio
      for(let n=0;n<17;n++)ratio=f.nudge(sign)
      await f.settle()
      assert.equal(ratio,sign<0?0:1)
      const fresh=await fixture(t,axis,JSON.parse(f.store.getItem(splitKey)).scenes.center,1080,720)
      const restored=fresh.nudge(-sign)
      assert(restored>0&&restored<1)
      await fresh.settle()
      fresh.verify(restored)
    }
  })
  test('PZ22 '+axis+' configured layout keeps a matching branch ratio',async t=>{
    const record=layout(axis,.31)
    record.configurationGeometryUpdated=true
    const f=await fixture(t,axis,record)
    f.verify(.31)
    f.resize(980,640);await f.settle();f.verify(.31)
    await f.load('products');await f.load('center');f.verify(.31)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ08 PZ22 '+axis+' configuration event during departure reopens once at the saved divider',async t=>{
    const record=layout(axis,.44)
    const f=await fixture(t,axis,record)
    const pending=Promise.withResolvers()
    f.w.businessBridge={prepareSceneTransition:()=>pending.promise}
    f.toggle();await f.frame()
    const late=[...f.timers.values()].find(item=>item.delay===360)
    assert(late)
    const leaving=f.change('products',true)
    const before=record.geometry
    f.w.dispatchEvent(new f.w.CustomEvent('scene-configuration-layout',{detail:[{sceneId:'center',before,after:before}]}))
    pending.resolve({ok:true});await leaving;await f.settle()
    f.verify(.5)
    f.w.businessBridge=undefined
    await f.load('center');late.fn();await f.settle()
    const stored=JSON.parse(f.store.getItem(splitKey)).scenes.center
    assert.deepEqual(stored,{...record,configurationGeometryUpdated:true})
    f.verify(.44)
    f.resize(1080,720);await f.settle();f.verify(.44)
    assert.equal(f.grid.querySelectorAll('[role="separator"]').length,1)
  })
  test('PZ22 '+axis+' a different configured axis cannot supply a stale ratio',async t=>{
    const record=layout(axis==='x'?'y':'x',.2)
    record.geometry=layout(axis,.5).geometry
    record.configurationGeometryUpdated=true
    const f=await fixture(t,axis,record)
    f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' reopen with retired slots does not reuse a detached divider',async t=>{
    const f=await fixture(t,axis,layout(axis,.37))
    f.verify(.37)
    await f.load('products')
    const stale=layout(axis,.27)
    stale.geometry[1].id=stale.tree.second.id='retired'
    stale.topology=axis+'1[p:files|p:retired]'
    f.store.setItem(splitKey,encode(stale))
    await f.load('center');f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(stale))
  })
  test('PZ22 '+axis+' coordinates beyond a smaller grid do not overwrite current slots',async t=>{
    const record=layout(axis,.3)
    const key=axis==='x'?'col':'row'
    record.geometry[1][key]=3
    assert.equal(importSplit(axis,record),undefined)
    const f=await fixture(t,axis,record)
    assert.equal(f.panel(1).dataset[key],'2','stale slot outside new grid')
    f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' configured layout rejects a damaged split branch',async t=>{
    const record=layout(axis,.3)
    record.configurationGeometryUpdated=true
    delete record.tree.second
    const f=await fixture(t,axis,record)
    f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' inconsistent stored topology cannot supply a ratio after configuration',async t=>{
    const record=layout(axis,.24)
    record.configurationGeometryUpdated=true
    record.topology=axis+'1[p:files|p:retired]'
    const f=await fixture(t,axis,record)
    f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' stale data cannot abort a configuration change',async t=>{
    const record=layout(axis,.41)
    const f=await fixture(t,axis,record)
    const before=record.geometry
    const damaged=layout(axis,.3)
    damaged.geometry[1]=null
    f.store.setItem(splitKey,encode(damaged))
    f.w.dispatchEvent(new f.w.CustomEvent('scene-configuration-layout',{detail:[{sceneId:'center',before,after:before}]}))
    await f.settle()
    assert.equal(f.store.getItem(splitKey),encode(damaged))
    await f.load('products');await f.load('center');f.verify(.5)
  })
  test('PZ22 '+axis+' damaged geometry cannot stop panel setup',async t=>{
    const record=layout(axis,.3)
    record.geometry[1]=null
    assert.equal(importSplit(axis,record),undefined)
    const f=await fixture(t,axis,record)
    f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' duplicate stored slots cannot replace a remounted pair',async t=>{
    const f=await fixture(t,axis,layout(axis,.35))
    await f.load('products')
    const record=layout(axis,.22)
    record.geometry[1].id='files'
    f.store.setItem(splitKey,encode(record))
    await f.load('center')
    f.verify(.5)
    assert.equal(f.store.getItem(splitKey),encode(record))
  })
  test('PZ22 '+axis+' retired panel falls back to the current pair',async t=>{
    const stale=layout(axis,.3)
    stale.geometry[1].id=stale.tree.second.id='retired'
    stale.topology=axis+'1[p:files|p:retired]'
    assert.equal(importSplit(axis,stale),undefined)
    const f=await fixture(t,axis,stale)
    f.verify(.5)
    assert(!f.grid.querySelector('[data-panel-id="retired"]'))
  })
}
