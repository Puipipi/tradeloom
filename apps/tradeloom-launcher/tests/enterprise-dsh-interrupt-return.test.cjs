'use strict'
// The existing X852 and X878 helpers mount the virtually staged launcher in jsdom.
// Callbacks and dimensions are synthetic. Never open an operating system window.
const {test}=require('node:test')
const assert=require('node:assert/strict')
const path=require('node:path'),fs=require('node:fs'),vm=require('node:vm')
const {setImmediate:turn}=require('node:timers/promises')
function fixture(name){
  const source=fs.readFileSync(path.join(__dirname,'enterprise-dsh-'+name+'.test.cjs'),'utf8')
  const i=source.indexOf("\ntest('PZ")
  assert(i>0)
  return vm.compileFunction(source.slice(0,i)+'\nreturn setup',['require','__dirname'])(require,__dirname)
}
const preview=fixture('preview-return'),shell=fixture('switch-return')
const A='agent-center',B='products',C='empty'
const key='ui18.activeScene:v1'
function menuHost(f){
  const {w,d}=f
  w.HTMLElement.prototype.showPopover=function(){this.removeAttribute('popover');this.style.display='block'}
  w.HTMLElement.prototype.hidePopover=function(){this.style.display='none'}
  const sent=[]
  let placement='docked'
  const bridge=w.businessBridge??={}
  bridge.panelMenuCapabilities=()=>({independent:true,placement})
  bridge.requestPanelPlacement=async p=>{
    sent.push({panel:p?.dataset.panelId,scene:p?.__meta.sceneId,live:p?.isConnected})
    placement=placement==='docked'?'popped-out':'docked'
    return {ok:true}
  }
  const visible=()=>d.querySelector('.pi-menu')
  function open(p){
    const trigger=p.querySelector('.pi-more')
    assert(trigger?.isConnected)
    trigger.focus();trigger.click()
    assert(visible()?.isConnected)
    return trigger
  }
  function entry(label){
    const item=Array.from(visible().querySelectorAll('button')).find(b=>b.textContent===label)
    assert(item?.isConnected&&!item.disabled,'missing menu item '+label)
    return item
  }
  const gridMenu=()=>{
    const grid=d.getElementById('grid')
    grid.dispatchEvent(new w.MouseEvent('contextmenu',{clientX:9,clientY:9,bubbles:true,cancelable:true}))
    assert(visible()?.isConnected)
  }
  return {open,entry,visible,gridMenu,sent}
}
function observe(f){
  const {w}=f,steps=[],frames=new Set(),timers=new Set(),resizes=new Set()
  const raf=w.requestAnimationFrame,caf=w.cancelAnimationFrame,timer=w.setTimeout,clear=w.clearTimeout
  const listen=w.addEventListener,unlisten=w.removeEventListener
  w.requestAnimationFrame=fn=>{
    const id=raf(time=>{frames.delete(id);steps.push('frame');fn(time)})
    frames.add(id);return id
  }
  w.cancelAnimationFrame=id=>{frames.delete(id);caf(id)}
  w.setTimeout=(fn,ms,...args)=>{
    const id=timer(()=>{timers.delete(id);steps.push('timer');fn(...args)},ms)
    timers.add(id);return id
  }
  w.clearTimeout=id=>{timers.delete(id);clear(id)}
  w.addEventListener=function(name,fn,...rest){
    if(name==='resize')resizes.add(fn)
    return listen.call(this,name,fn,...rest)
  }
  w.removeEventListener=function(name,fn,...rest){
    if(name==='resize')resizes.delete(fn)
    return unlisten.call(this,name,fn,...rest)
  }
  const resize=()=>{steps.push('resize');w.dispatchEvent(new w.Event('resize'))}
  const sample=label=>{
    const state=f.api.states()[0]
    const phase=!state?'rest':state.closing?'closing':state.frame!=null?'scheduled':state.timer!=null?'extending':'expanded'
    return label+'='+phase+'/'+(f.chosen()||'-')
  }
  return {frames,timers,resizes,steps,resize,sample}
}
async function activeShell(t){
  const f=await shell(t,{layout:true,fast:true,width:420})
  f.d.documentElement.classList.remove('reduce-motion')
  return {f,m:menuHost(f)}
}
for(const destination of ['empty','failed','ordinary']){
  test('outgoing panel menu is gone at the first grid replacement observation / '+destination,async t=>{
    const {f,m}=await activeShell(t)
    const panel=f.panel(),anchor=m.open(panel),old=m.entry('独立窗口')
    await f.settle()
    const seen=[]
    const watcher=new f.w.MutationObserver(()=>{
      if(!panel.isConnected)seen.push(Boolean(old.isConnected&&m.visible()))
    })
    watcher.observe(f.grid,{childList:true})
    if(destination==='failed')f.fail(B+'/preview')
    await f.choose(destination==='empty'?C:B);watcher.disconnect()
    assert(!panel.isConnected&&seen.length)
    if(destination==='failed')assert.equal(f.api.mounted(),null)
    else f.consistent(destination==='empty'?C:B)
    t.diagnostic('X946 '+destination+' old menu at observer/settled '+seen[0]+'/'+Boolean(m.visible()))
    assert.ok(!seen[0]&&!m.visible()&&!old.isConnected,'outgoing menu survived removal of its panel')
    assert.equal(anchor.getAttribute('aria-expanded'),'false')
    assert.deepEqual(m.sent,[])
  })
}
for(const target of [B,C])test('grid layout menu cannot follow a new grid owner / '+target,async t=>{
  const {f,m}=await activeShell(t)
  m.gridMenu();await f.settle()
  const old=m.visible()
  assert(old.querySelector('.pi-menu-item'))
  await f.choose(target);f.consistent(target)
  assert.ok(!m.visible()&&!old.isConnected,'old grid menu remained in the new scene')
})
test('detached placement action cannot use a later menu owner',async t=>{
  const {f,m}=await activeShell(t)
  m.open(f.panel());const old=m.entry('独立窗口')
  await f.choose(B);assert(!old.isConnected)
  m.open(f.panel('preview'));const fresh=m.entry('独立窗口')
  old.click()
  assert.deepEqual(m.sent,[],'retained action targeted a different live panel')
  assert(fresh.isConnected)
  fresh.click()
  assert.deepEqual(m.sent,[{scene:B,panel:'preview',live:true}])
})
test('stale close item cannot clear a restored panel selection',async t=>{
  const {f,m}=await activeShell(t)
  m.open(f.panel());const old=m.entry('关闭面板')
  await f.choose(B);await f.choose(A)
  const owner=f.panel('preview')
  m.open(owner);const fresh=m.entry('关闭面板')
  old.click();await f.settle()
  assert.ok(!owner.classList.contains('pi-closed')&&fresh.isConnected,'old close action changed the restored panel')
  fresh.click();await f.settle()
  assert(owner.classList.contains('pi-closed'))
})
test('a discarded item stays inert when no replacement menu exists',async t=>{
  const {f,m}=await activeShell(t)
  m.open(f.panel());const item=m.entry('独立窗口')
  await f.choose(B);assert(!item.isConnected)
  item.click()
  assert.deepEqual(m.sent,[],'discarded window action still reached the bridge')
})
test('current placement menu reflects supplied placement and remains usable after cancel',async t=>{
  const {f,m}=await activeShell(t)
  const p=f.panel()
  m.open(p);m.entry('独立窗口').click();await f.settle()
  assert(!m.visible());assert.equal(m.sent.length,1)
  const trigger=m.open(p),back=m.entry('收回工作台')
  f.leaves.push('cancel')
  await f.choose(B);f.consistent(A)
  assert.equal(f.panel(),p);assert(back.isConnected)
  assert.equal(trigger.getAttribute('aria-expanded'),'true')
  back.click();await f.settle()
  assert.equal(m.sent.length,2)
  assert(m.sent.every(x=>x.live&&x.scene===A&&x.panel==='files'))
  assert.equal(f.store.getItem(key),null)
})

const nativeText=fs.readFileSync(path.join(__dirname,
  '../stage5-source06/asar/renderer/source-shell/replica-ui/business-bridge.js'),'utf8')
function workflowBridge(f,p){
  const start=nativeText.indexOf('  function panelMenuCapabilities(')
  const end=nativeText.indexOf('  function insertRoleControl(',start)
  assert(start>0&&end>start)
  let gate
  const record={active:true,panel:p,host:p.querySelector('.panel-content'),placement:'docked',status:'context-mounted'}
  const state={workflowRecord:record,workflowMounted:true,sceneTransitionPending:false}
  const calls=[]
  const response=placement=>({componentKey:'workflow-canvas-native',status:'context-mounted',placement})
  const app={workflowCanvas:{
    status:async()=>{calls.push('status');return gate?gate.promise:response(record.placement)},
    popOut:async()=>{calls.push('out');return response('popped-out')},
    returnToDock:async()=>{calls.push('in');return response('docked')}
  }}
  const bridge=f.w.Function('state','app','syncWorkflow',
    nativeText.slice(start,end)+'\nreturn {panelMenuCapabilities,requestPanelPlacement}')(state,app,async()=>calls.push('sync'))
  Object.assign(f.w.businessBridge,bridge)
  return {state,record,calls,hold:()=>gate=Promise.withResolvers(),response}
}
test('placement capability checks and returned placement are scoped to the current workflow',async t=>{
  const {f,m}=await activeShell(t),owner=f.panel(),b=workflowBridge(f,owner)
  assert(!f.w.businessBridge.panelMenuCapabilities(f.panel('preview')).independent)
  b.state.sceneTransitionPending=true
  assert(!f.w.businessBridge.panelMenuCapabilities(owner).independent)
  b.state.sceneTransitionPending=false
  m.open(owner);m.entry('独立窗口').click();await f.settle()
  assert.equal(b.record.placement,'popped-out')
  m.open(owner);m.entry('收回工作台').click();await f.settle()
  assert.equal(b.record.placement,'docked')
  assert.deepEqual(b.calls,['status','out','status','in','sync'])
  assert.deepEqual(f.opened,[])
})
for(const same of [false,true])test('late placement failure stays with its original owner / return='+same,async t=>{
  const {f,m}=await activeShell(t),owner=f.panel(),b=workflowBridge(f,owner),gate=b.hold()
  m.open(owner);m.entry('独立窗口').click();await turn()
  assert.equal(b.record.placementPending,true)
  await f.choose(B);if(same)await f.choose(A)
  assert(!owner.isConnected)
  b.state.workflowRecord=null
  gate.resolve(b.response('docked'));await f.settle()
  f.consistent(same?A:B);assert.equal(b.record.placementPending,false)
  assert.deepEqual(b.calls,['status'])
  assert.ok(!f.d.querySelector('.pi-toast-visible'),'old placement error appeared over the replacement scene')
})
test('a current pending independent action still reports refusal',async t=>{
  const {f,m}=await activeShell(t),b=workflowBridge(f,f.panel())
  b.record.placementPending=true
  m.open(f.panel());m.entry('独立窗口').click();await f.settle()
  assert.match(f.d.querySelector('.pi-toast-visible').textContent,/独立窗口操作正在进行/)
  assert.deepEqual(b.calls,[])
})
test('a grid menu is retired before the bridge observes the new scene',async t=>{
  const {f,m}=await activeShell(t),sequence=[]
  m.gridMenu();await f.settle()
  f.w.businessBridge.sceneSelected=s=>sequence.push([s.id,Boolean(m.visible()),f.grid.querySelectorAll('.panel').length])
  await f.choose(B)
  assert.deepEqual(sequence,[[B,false,0]],'old toolbar survived into sceneSelected')
})
test('a second switch while the first is preparing retains only the committed menu owner',async t=>{
  const {f,m}=await activeShell(t),gate=Promise.withResolvers(),old=f.panel()
  const previewPanel=f.panel('preview')
  previewPanel.querySelector('.panel-expand').click()
  assert(previewPanel.classList.contains('panel-expanded'))
  f.prepares.push(gate.promise)
  m.open(old);const item=m.entry('独立窗口')
  f.fire(B);await turn()
  assert(old.isConnected&&item.isConnected);f.consistent(A)
  f.fire(C);gate.resolve({ok:true});await f.settle()
  f.consistent(C);assert.deepEqual(f.activated,[A,C]);assert.equal(f.store.getItem(key),C)
  assert(!previewPanel.isConnected&&!f.grid.querySelector('.panel-slot'))
  if(item.isConnected)item.click()
  assert.deepEqual(m.sent,[],'orphaned menu sent a placement request after a second switch')
  assert(!m.visible())
})
for(const reduced of [false,true])for(const barrier of ['prepare','leave','cancel']){
  test('preview selection, interrupt and resize / '+barrier+' reduced='+reduced,async t=>{
    const f=await preview(t,{reduced}),mon=observe(f),gate=Promise.withResolvers()
    await f.pick('beta.txt')
    const old=f.panel('preview'),initial=f.geometry(),trace=[mon.sample('selected')]
    const activated=[]
    const original=f.w.enterpriseWorkbench.activateLocalScene
    f.w.enterpriseWorkbench.activateLocalScene=id=>{activated.push(id);return original(id)}
    f.press(f.exp())
    const st=f.api.states()[0]
    assert(mon.resizes.has(st.onResize))
    trace.push(mon.sample('start'))
    if(reduced)assert(st.frame==null&&st.timer==null)
    else{
      assert(mon.frames.has(st.frame));await f.frame()
      assert(mon.frames.has(st.frame));f.sample(241)
    }
    if(barrier==='prepare')f.w.businessBridge={prepareSceneTransition:()=>gate.promise}
    else f.prepares.push(gate.promise)
    const first=f.api.loadScenario(B,true);await turn()
    assert(old.isConnected);trace.push(mon.sample('pending'))
    const second=barrier==='cancel'?null:f.api.loadScenario(A,true)
    if(!reduced){
      await f.frame()
      assert(mon.timers.has(st.timer))
      assert.equal(f.geometry()[2].top,241)
      assert.deepEqual(f.geometry()[1],initial[1]);assert.deepEqual(f.geometry()[3],initial[3])
    }
    const token=st.timer
    f.sample(null);mon.resize();await turn()
    assert(!mon.frames.has(st.frame)&&!mon.timers.has(token)&&!f.timers.has(token))
    assert(st.frame==null&&st.timer==null)
    trace.push(mon.sample('resize'))
    gate.resolve(barrier==='prepare'?{ok:true}:barrier==='cancel'?'cancel':'ok')
    await Promise.all([first,second]);await f.settle()
    assert.deepEqual(activated,[])
    assert.equal(f.panel('preview'),old);assert.equal(f.chosen(),'beta.txt')
    assert.equal(f.view(),'B text');assert.equal(f.pathText(),'sample')
    assert.equal(f.d.activeElement,f.exp());trace.push(mon.sample('settled'))
    assert(f.escape())
    const closingToken=st.timer
    trace.push(mon.sample('collapse'))
    mon.resize();await f.settle();f.verifyClean()
    assert(!mon.resizes.has(st.onResize)&&!mon.timers.has(closingToken))
    assert.equal(f.panel('preview'),old);assert.deepEqual(f.geometry(),initial)
    assert.equal(f.view(),'B text');assert.equal(f.chosen(),'beta.txt')
    assert.deepEqual(f.calls,[['current',undefined],['preview','b']])
    trace.push(mon.sample('restored'))
    t.diagnostic('X946 '+barrier+' reduced='+reduced+' '+trace.join(' > '))
  })
}
for(const point of ['scheduled','between frames','extending','closing','reduced']){
  test('committed departure cancels preview work and requires explicit fresh resume / '+point,async t=>{
    const f=await preview(t,{reduced:point==='reduced'}),mon=observe(f)
    await f.pick()
    const owner=f.panel('preview')
    f.press(f.exp())
    if(['between frames','extending','closing'].includes(point))await f.frame()
    if(['extending','closing'].includes(point))await f.frame()
    if(point==='closing'){await f.finish();assert(f.escape())}
    const st=f.api.states()[0],frame=st.frame,timer=st.timer
    assert(mon.resizes.has(st.onResize))
    if(frame!=null)assert(mon.frames.has(frame))
    if(timer!=null)assert(mon.timers.has(timer))
    await f.load(B);f.verifyClean()
    assert(!owner.isConnected&&!mon.resizes.has(st.onResize))
    assert(!mon.frames.has(frame)&&!mon.timers.has(timer)&&!f.timers.has(timer))
    mon.resize();await f.settle()
    assert(!f.escape());assert(f.panel('other').isConnected)
    await f.load(A);f.verifyClean()
    assert.notEqual(f.panel('preview'),owner)
    assert.equal(f.chosen(),undefined);assert.equal(f.view(),undefined)
    assert.deepEqual(f.calls,[['current',undefined],['preview','a'],['return-list','a']])
    f.press(f.action('继续上次预览'));await f.settle()
    assert.equal(f.view(),'A text');assert.equal(f.chosen(),'alpha.txt')
    assert.deepEqual(f.calls.at(-1),['resume','rotated']);assert.deepEqual(f.opened,[])
  })
}

test('while cancellation is pending, resize dismisses only the active menu and keeps the selection',async t=>{
  const f=await preview(t),mon=observe(f),m=menuHost(f)
  await f.pick()
  const panel=f.panel('files'),gate=Promise.withResolvers()
  f.press(f.exp());await f.frame()
  f.prepares.push(gate.promise)
  const load=f.api.loadScenario(B,true);await turn()
  const trigger=m.open(panel)
  assert(m.visible())
  mon.resize();gate.resolve('cancel');await load;await f.settle()
  assert(!m.visible());assert.equal(trigger.getAttribute('aria-expanded'),'false')
  assert.equal(f.chosen(),'alpha.txt');assert.equal(f.view(),'A text')
  assert.equal(f.panel('files'),panel);assert.equal(f.geometry()[2].top,5)
  f.press(f.exp());await f.finish();f.verifyClean()
  assert.equal(f.chosen(),'alpha.txt');assert.equal(f.view(),'A text');assert.deepEqual(m.sent,[])
})
test('scene cancellation keeps a live detached-window action after a newer request',async t=>{
  const {f,m}=await activeShell(t),gate=Promise.withResolvers(),old=f.panel()
  m.open(old);const item=m.entry('独立窗口')
  f.leaves.push(gate.promise)
  f.fire(B);await turn();f.fire(C)
  gate.resolve('cancel');await f.settle()
  f.consistent(A);assert.equal(old,f.panel());assert.equal(f.d.activeElement,f.tab(A))
  assert(item.isConnected)
  item.click();assert.deepEqual(m.sent,[{scene:A,panel:'files',live:true}])
})
test('a live docked window menu does not inherit the detached action from a previous mount',async t=>{
  const {f,m}=await activeShell(t)
  const a=f.panel(),first=workflowBridge(f,a)
  m.open(a);m.entry('独立窗口').click();await f.settle()
  m.open(a);const old=m.entry('收回工作台')
  await f.choose(B);await f.choose(A)
  const next=f.panel(),second=workflowBridge(f,next)
  m.open(next);const current=m.entry('独立窗口')
  assert(!old.isConnected)
  old.click();await f.settle()
  assert.deepEqual(second.calls,[],'stale return invoked pop-out on the restored owner')
  assert(current.isConnected);assert.deepEqual(first.calls,['status','out'])
  current.click();await f.settle();assert.deepEqual(second.calls,['status','out'])
})
test('late rejected placement cannot add a replacement-scene toast',async t=>{
  const {f,m}=await activeShell(t),pending=Promise.withResolvers()
  f.w.businessBridge.requestPanelPlacement=()=>pending.promise
  m.open(f.panel());m.entry('独立窗口').click()
  await f.choose(B);pending.reject(Error('synthetic unavailable'))
  await f.settle()
  assert(!f.d.querySelector('.pi-toast-visible'),'detached placement rejection announced on the next scene')
})
test('adopted menus leave with the old panel and keep the real anchor state correct',async t=>{
  const {f}=await activeShell(t)
  const panel=f.panel(),trigger=panel.querySelector('.pi-more'),element=f.d.createElement('div')
  element.className='pi-menu business-assistant-menu'
  f.d.body.append(element);f.w.sourcePanelInteractions.adoptMenu(element,trigger,panel)
  await f.settle();assert.equal(trigger.getAttribute('aria-expanded'),'true')
  await f.choose(C);f.consistent(C)
  assert.ok(!element.isConnected&&trigger.getAttribute('aria-expanded')==='false','adopted panel menu outlived the outgoing scene')
})

test('a late explicit dismiss can remove only its own menu',async t=>{
  const {f,m}=await activeShell(t)
  const pi=f.w.sourcePanelInteractions
  m.open(f.panel());const stale=m.visible()
  m.open(f.panel('preview'));const fresh=m.visible()
  assert(!stale.isConnected&&fresh.isConnected)
  pi.dismissMenu(stale);pi.dismissMenu(undefined)
  assert.equal(m.visible(),fresh);assert(fresh.isConnected)
  pi.dismissMenu(fresh);assert(!m.visible())
})
for(const reduced of [false,true])test('a second switch interrupts collapse without clearing the selected file / reduced='+reduced,async t=>{
  const f=await preview(t,{reduced}),mon=observe(f)
  await f.pick('beta.txt')
  const trigger=f.exp(),gate=Promise.withResolvers(),stable=f.geometry()
  f.press(trigger);await f.finish()
  const old=f.api.states()[0]
  assert(f.escape());const timer=old.timer
  if(reduced)f.verifyClean()
  else assert(old.closing&&mon.timers.has(timer))
  f.prepares.push(gate.promise)
  const leave=f.api.loadScenario(B,true)
  await turn()
  const back=f.api.loadScenario(A,true)
  mon.resize()
  gate.resolve('ok')
  await Promise.all([leave,back]);await f.settle()
  f.verifyClean()
  assert.equal(f.exp(),trigger);assert.deepEqual(f.geometry(),stable)
  assert(!mon.resizes.has(old.onResize)&&!mon.timers.has(timer))
  assert.equal(f.view(),'B text');assert.equal(f.chosen(),'beta.txt')
  assert.deepEqual(f.calls,[['current',undefined],['preview','b']])
})
