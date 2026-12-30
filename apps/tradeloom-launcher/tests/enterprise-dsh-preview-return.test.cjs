'use strict'
// Offline jsdom only. Pixel boxes and intermediate motion samples are supplied,
// while staging, controls, local preview, scene dispatch and cleanup use product JS.
const {test}=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const {setImmediate:turn}=require('node:timers/promises')
const read=f=>fs.readFileSync(path.join(__dirname,f),'utf8')
const shared=read('enterprise-dsh-restored-panel.test.cjs')
const cut=shared.indexOf('async function setup(')
assert(cut>0)
const {JSDOM,VirtualConsole,rect,section,staged,part}=vm.compileFunction(shared.slice(0,cut)+
  '\nreturn {JSDOM,VirtualConsole,rect,section,staged,part}', ['require','__dirname'])(require,__dirname)
const local=read('../enterprise-dsh/local-files-ui.js')
const bounds=read('../enterprise-dsh/panel-renderers.js').split('function addWorkflowPlacementControl(')[0]
const expandCode=section('const make = (tag','function chip(')+section('function panelHead(','function refreshPanel(')+
  section('function layoutGeometry(', 'function attachDrag(')
const scenesCode=section('let panelExpandStates =','let initialPaintMain')+
  section('function clearScene(', 'function loadInitialScenario(')+section('function runSceneLoadQueue()', 'function updateSidebarScene(')
const main='workflow-main',chat='workflow-chat',scene='agent-center'
const entry=(id,name,kind='file')=>({id,name,kind})
const listing=(next=false)=>({path:'sample',entries:[entry('dir','sub','folder'),
  entry(next?'rotated':'a','alpha.txt'),entry('b','beta.txt')]})
const preview=id=>({name:id==='b'?'beta.txt':'alpha.txt',version:'v1',preview:{type:'text/plain',data:id==='b'?'B text':'A text'}})

async function setup(t,{reduced=false,grouped=false}={}){
  const errors=[],log=new VirtualConsole()
  log.on('jsdomError',e=>errors.push(e.message))
  const dom=new JSDOM('<body><button id="external">Other</button><div id="grid"></div></body>',
    {runScripts:'outside-only',url:'https://fixture.invalid/',virtualConsole:log})
  const w=dom.window,d=w.document,grid=d.getElementById('grid')
  await turn()
  const frames=new Map(),timers=new Map(),filesChanged=new Set()
  let seq=0,partial=null,gate=null,resume=true,current=listing(),activeScene
  const calls=[],opened=[],prepares=[]
  t.after(()=>{w.close();assert.deepEqual(errors,[])})
  w.requestAnimationFrame=fn=>{frames.set(++seq,fn);return seq}
  w.cancelAnimationFrame=id=>frames.delete(id)
  w.setTimeout=fn=>{timers.set(++seq,fn);return seq}
  w.clearTimeout=id=>timers.delete(id)
  w.ResizeObserver=class{observe(){}disconnect(){}}
  w.matchMedia=()=>({matches:false})
  if(reduced)d.documentElement.classList.add('reduce-motion')
  const width=1218,height=818
  w.innerWidth=width;w.innerHeight=height
  grid.style.cssText='padding:5px;column-gap:8px;row-gap:8px'
  grid.getBoundingClientRect=()=>rect(0,0,width,height)
  for(const key of ['offsetWidth','offsetHeight','clientWidth','clientHeight'])
    Object.defineProperty(grid,key,{get:()=>key.endsWith('Width')?width:height})
  const panel=id=>grid.querySelector('[data-panel-id="'+id+'"]')
  const size=(s,total)=>s.endsWith('%')?parseFloat(s)*total/100:parseFloat(s)
  const box=p=>{
    const s=p.style
    if(s.position==='fixed'){
      const full=s.top.startsWith('calc(')
      const top=full?(partial??5):parseFloat(s.top)
      return rect(parseFloat(s.left),top,parseFloat(s.width),full?height-5-top:parseFloat(s.height))
    }
    if(p.matches('.pi-closed-reflow')){
      const v=name=>parseFloat(s.getPropertyValue('--pi-reflow-'+name))
      return rect(5+v('left'),5+v('top'),v('width'),v('height'))
    }
    if(s.position==='absolute')return rect(5+size(s.left,width-10),5+size(s.top,height-10),size(s.width,width-10),size(s.height,height-10))
    const right=['files',chat].includes(p.dataset.panelId),bottom=['preview',chat].includes(p.dataset.panelId)
    return rect(right?613:5,bottom?413:5,600,400)
  }
  const old=w.HTMLElement.prototype.getBoundingClientRect
  w.HTMLElement.prototype.getBoundingClientRect=function(){
    if(this.matches('.panel,.panel-slot'))return box(this)
    const p=this.closest('.panel')
    if(p){
      const r=box(p)
      if(this.matches('.panel-content'))return rect(r.left,r.top+36,r.width,r.height-36)
      if(this.matches('.panel-expand'))return rect(r.left+100,r.top+5,24,24)
      if(this.matches('.pi-fullscreen'))return rect(r.right-32,r.top+5,24,24)
      if(this.matches('.panel-header'))return rect(r.left,r.top,r.width,36)
    }
    return old.call(this)
  }
  if(grouped)w.localStorage.setItem('uiScenePanelTabs:v1',JSON.stringify({[scene]:[
    {slot:main,active:main,tabs:[main,'workflow-plan','workflow-runs']},
    {slot:'files',active:'files',tabs:['files','preview']},{slot:chat,active:chat,tabs:[chat]}]}))
  if(grouped)w.localStorage.setItem('uiGridTrackWeights:v1',JSON.stringify({version:1,scenes:{[scene]:{columns:[1,1,1,1],rows:[1,1,1,1]}}}))
  w.enterprisePanelRenderers={}
  w.enterpriseWorkbench={
    activateLocalScene:id=>{activeScene=id},
    prepareWorkflowLeave:async()=>prepares.shift()??'ok',
    onWorkflowFolderChanged(fn){filesChanged.add(fn);return ()=>filesChanged.delete(fn)},
    async localFiles(id,{operation,id:key}){
      calls.push([operation,key])
      if(id!==scene||activeScene!==id)errors.push('inactive local read')
      if(operation==='current')return current
      if(operation==='return-list'){current=listing(true);return resume?{...current,resumeId:'rotated'}:current}
      if(operation==='preview'||operation==='resume'){
        if(gate){const wait=gate;gate=null;await wait.promise}
        return preview(key)
      }
      if(operation==='open'){opened.push(key);return null}
      if(operation==='enter'&&key==='dir')return current={path:'sample/sub',entries:[],canGoUp:true}
      errors.push('unexpected operation '+operation)
    }
  }
  w.eval(local)
  const placements=w.Function(bounds+'\nreturn enterpriseSurfaceBounds')()
  const data={scenes:[{id:scene,cols:4,rows:4,panels:[main,'workflow-plan','workflow-runs','files','preview',chat].map(id=>({
    id,hostPanelId:id,type:'fixture',title:id,enterpriseType:['files','preview'].includes(id)?'enterprise-local-files':'fixture',
    col:id==='files'?4:id===chat?3:1,row:['preview',chat].includes(id)?4:1,w:id==='files'?1:['preview',chat].includes(id)?2:3,
    h:['preview',chat].includes(id)?1:3}))},{id:'products',panels:[{id:'other',title:'Other',type:'fixture',col:1,row:1,w:4,h:4}]}]}
  const api=w.Function('grid','data','rendererRegistry','attachDrag','setStatus',
    'const cleanups=new Map(), enterpriseWorkbenchMemory=false, $=s=>document.querySelector(s)||{revealSceneTab(){}},'+
    ' tabListOf=()=>[],applyTabCollapse=()=>{},updateSidebarScene=()=>{},measureTabWidths=()=>{},persistActiveScene=()=>{};'+
    'let currentTab,sceneLoadPromise;\n'+expandCode+scenesCode+
    '\nwindow.createReplicaIcon=createReplicaIcon;window.expandedStateOf=expandedStateOf;window.collapsePanel=collapsePanel;'+
    'return {loadScenario,clearScene,states:()=>panelExpandStates}')(grid,data,{fixture:()=>()=>{}},()=>{},message=>errors.push(message))
  w.eval(staged.get('panel-tabs.js'))
  w.eval(staged.get('panel-interactions.js'))
  const frame=async()=>{for(const [id,fn] of [...frames])if(frames.delete(id))fn(w.performance.now());await turn()}
  const settle=async()=>{
    await turn()
    for(let n=0;n<9&&frames.size;n++)await frame()
    assert.deepEqual(errors,[]);assert.equal(frames.size,0)
  }
  const load=async id=>{await api.loadScenario(id,true);await settle()}
  await load(scene)
  const rows=()=>[...panel('files').querySelectorAll('.tl-workflow-directory-row')]
  const row=name=>rows().find(r=>r.title===name)
  const chosen=()=>rows().find(r=>r.getAttribute('aria-current')==='true')?.title
  const view=()=>panel('preview').querySelector('pre')?.textContent
  const exp=()=>panel('preview').querySelector('.panel-expand')
  const close=()=>panel('preview').querySelector('[aria-label="关闭预览"]')
  const action=name=>[...panel('preview').querySelectorAll('button')].find(b=>b.textContent===name)
  const press=button=>{assert(button&&button.isConnected&&!button.disabled);button.focus();button.click()}
  const pick=async(name='alpha.txt')=>{press(row(name));await settle()}
  const finish=async()=>{
    const state=api.states().at(-1)
    for(let i=0;i<3&&state?.frame!=null;i++)await frame()
    if(state?.timer!=null){
      const fn=timers.get(state.timer)
      assert(fn);timers.delete(state.timer);fn()
    }
    await settle()
  }
  const escape=()=>{const e=new w.KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true})
    d.activeElement.dispatchEvent(e);return e.defaultPrevented}
  const verifyClean=()=>{assert.equal(api.states().length,0);assert(!grid.querySelector('.panel-expanded,.panel-anim,.panel-slot'))}
  const geometry=()=>[main,'files','preview',chat].map(id=>box(panel(id)))
  const surface=id=>placements(panel(id),panel(id).querySelector('.panel-content'))
  const pathText=()=>panel('files').querySelector('.tl-workflow-file-path-badge').textContent
  assert.equal(pathText(),'sample');assert.deepEqual(calls,[['current',undefined]])
  assert(panel('workflow-plan').matches('.pi-tab-inactive'))
  assert.equal(panel('preview').matches('.pi-tab-inactive'),grouped)
  return {w,d,api,panel,frame,settle,load,geometry,chosen,view,exp,close,action,press,pick,row,finish,escape,
    verifyClean,surface,pathText,calls,opened,prepares,timers,sample:y=>{partial=y},
    defer:()=>gate=Promise.withResolvers(),deny:()=>{resume=false},folder:()=>{current={path:'other',entries:[]};for(const fn of filesChanged)fn(scene)}}
}

test('PZ08 preview extension leaves the exposed directory, conversation and canvas boxes still',async t=>{
  const f=await setup(t)
  await f.pick()
  assert.equal(f.view(),'A text')
  const before=f.geometry()
  assert(f.surface(main)&&f.surface(chat))
  f.press(f.exp());await f.frame()
  assert.deepEqual(f.geometry(),before)
  f.sample(265);await f.frame()
  const middle=f.geometry()
  assert.equal(middle[2].top,265)
  assert.equal(middle[2].bottom,before[2].bottom)
  assert.equal(f.surface(main),null)
  assert(f.surface(chat))
  f.sample(null);await f.finish()
  const after=f.geometry()
  for(const i of [0,1,3]){assert.deepEqual(middle[i],before[i]);assert.deepEqual(after[i],before[i])}
  assert.equal(after[2].top,5)
  assert.equal(after[2].bottom,before[2].bottom)
  assert.equal(f.surface(main),null)
  assert(f.surface(chat))
  assert(f.escape());await f.finish();f.verifyClean()
  assert.deepEqual(f.geometry(),before);assert(f.surface(main))
  assert.equal(f.chosen(),'alpha.txt');assert.equal(f.view(),'A text')
})

test('PZ01 PZ08 a partial extension is retired on departure and resume needs a fresh ID and an explicit action',async t=>{
  const f=await setup(t)
  await f.pick();const before=f.geometry()
  const pending=Promise.withResolvers()
  f.w.businessBridge={prepareSceneTransition:()=>pending.promise}
  f.press(f.exp());await f.frame();f.sample(228);await f.frame()
  const old=f.panel('preview'),st=f.api.states()[0]
  assert.equal(f.geometry()[2].top,228)
  assert.equal(f.surface(main),null)
  const leaving=f.api.loadScenario('products',true)
  assert(old.isConnected)
  const token=st.timer
  assert(f.timers.has(token))
  pending.resolve({ok:true});await leaving;await f.settle()
  assert(!old.isConnected&&!f.timers.has(token));f.verifyClean()
  assert(!f.escape())
  f.sample(null);f.w.businessBridge=undefined
  await f.load(scene);f.verifyClean()
  assert.deepEqual(f.geometry(),before)
  assert.equal(f.view(),undefined);assert.equal(f.chosen(),undefined)
  assert.deepEqual(f.calls,[['current',undefined],['preview','a'],['return-list','a']])
  f.press(f.action('继续上次预览'));await f.settle()
  assert.deepEqual(f.calls.at(-1),['resume','rotated'])
  assert.equal(f.chosen(),'alpha.txt');assert.equal(f.view(),'A text')
  assert.equal(f.pathText(),'sample')
})
for(const reduced of [false,true])test('PZ08 repeated height toggles preserve selection and directory, reduced='+reduced,async t=>{
  const f=await setup(t,{reduced})
  await f.pick('beta.txt')
  const before=f.geometry()
  for(let i=0;i<3;i++){
    f.press(f.exp())
    if(i>0)await f.frame()
    if(i===2)await f.frame()
    f.press(f.exp())
    if(i===2){f.press(f.exp());await f.finish();assert(f.escape())}
    await f.finish()
    f.verifyClean()
    assert.deepEqual(f.geometry(),before)
    assert.equal(f.chosen(),'beta.txt');assert.equal(f.view(),'B text')
    assert.equal(f.d.activeElement,f.exp())
  }
  assert.deepEqual(f.calls,[['current',undefined],['preview','b']])
})
test('PZ01 changing the current directory leaves an already opened file alone',async t=>{
  const f=await setup(t)
  await f.pick()
  f.press(f.action('系统打开'));await f.settle()
  assert.deepEqual(f.opened,['a'])
  f.press(f.exp());await f.finish()
  await f.pick('beta.txt')
  assert.equal(f.view(),'B text');assert.equal(f.pathText(),'sample')
  f.press(f.row('sub'));await f.settle()
  assert.equal(f.pathText(),'sample/sub')
  assert.equal(f.view(),undefined);assert.equal(f.chosen(),undefined)
  assert(f.escape());await f.finish()
  assert.equal(f.pathText(),'sample/sub');assert.deepEqual(f.opened,['a'])
  await f.load('products');await f.load(scene)
  assert.equal(f.pathText(),'sample/sub');assert(!f.action('继续上次预览'))
  assert.deepEqual(f.calls.map(c=>c[0]),['current','preview','open','preview','enter','current'])
})
test('PZ01 rapid selection, close and stale reply cannot reopen an old preview',async t=>{
  const f=await setup(t)
  const wait=f.defer()
  await f.pick();assert.equal(f.chosen(),'alpha.txt')
  f.press(f.close());await f.settle()
  wait.resolve();await f.settle()
  assert.equal(f.view(),undefined);assert.equal(f.chosen(),undefined)
  await f.pick('beta.txt')
  assert.equal(f.view(),'B text')
  assert.equal(f.chosen(),'beta.txt')
  assert.deepEqual(f.calls,[['current',undefined],['preview','a'],['preview','b']])
})
test('PZ01 a stale preview cannot follow a pending read into a new mount',async t=>{
  const f=await setup(t),wait=f.defer()
  await f.pick()
  f.press(f.exp());await f.frame()
  await f.load('products');await f.load(scene)
  wait.resolve();await f.settle();f.verifyClean()
  assert.equal(f.view(),undefined);assert(!f.action('继续上次预览'))
  assert.equal(f.chosen(),undefined);assert.deepEqual(f.calls.at(-1),['current',undefined])
})
for(const mode of ['rejected','folder changed'])test('PZ01 no resume after '+mode,async t=>{
  const f=await setup(t)
  await f.pick();await f.load('products')
  if(mode==='rejected')f.deny()
  else f.folder()
  await f.load(scene)
  assert(!f.action('继续上次预览'));assert.equal(f.view(),undefined)
  assert.deepEqual(f.calls.at(-1),mode==='rejected'?['return-list','a']:['current',undefined])
  assert(!f.calls.some(([op])=>op==='resume'))
})
test('PZ01 cancelling departure keeps the original preview, focus and directory',async t=>{
  const f=await setup(t)
  await f.pick();const old=f.exp()
  f.press(old);await f.finish()
  f.prepares.push('cancel')
  await f.load('products')
  assert.equal(f.exp(),old);assert.equal(f.view(),'A text');assert.equal(f.d.activeElement,old)
  assert.equal(f.pathText(),'sample');assert.equal(f.calls.length,2)
  assert(f.escape());await f.finish();f.verifyClean()
})
test('PZ08 a covered canvas header cannot take keyboard focus but the exposed edge stays usable',async t=>{
  const f=await setup(t)
  f.press(f.exp());await f.finish()
  const hidden=f.panel(main).querySelector('.panel-expand')
  const exposed=f.panel(main).querySelector('.pi-fullscreen')
  const overlay=f.geometry()[2]
  assert(hidden.getBoundingClientRect().right<=overlay.right&&exposed.getBoundingClientRect().left>overlay.right)
  assert.equal(f.surface(main),null)
  exposed.focus();assert.equal(f.d.activeElement,exposed)
  hidden.focus();assert(f.d.activeElement!==hidden,'covered canvas control retained keyboard focus')
  assert.equal(f.d.activeElement,f.exp())
  assert(f.escape());await f.finish()
  hidden.focus();assert.equal(f.d.activeElement,hidden)
})
for(const grouped of [false,true])test('PZ01 focused preview close returns to the selected row, grouped='+grouped,async t=>{
  const f=await setup(t,{grouped})
  await f.pick()
  assert.equal(f.view(),'A text')
  assert(!f.panel('preview').matches('.pi-tab-inactive'))
  f.press(f.close());await f.settle()
  assert(!f.panel('files').matches('.pi-tab-inactive'))
  assert.equal(f.view(),undefined);assert.equal(f.chosen(),'alpha.txt')
  assert(f.d.activeElement===f.row('alpha.txt'),'closing preview lost the invoking row')
  assert.equal(f.pathText(),'sample');assert.equal(f.calls.length,2)
})
test('PZ01 a focused resume action stays in the preview after the file arrives',async t=>{
  const f=await setup(t)
  await f.pick();await f.load('products');await f.load(scene)
  f.press(f.action('继续上次预览'));await f.settle()
  assert.equal(f.view(),'A text')
  assert(f.d.activeElement===f.close(),'resuming destroyed keyboard focus')
})
test('PZ01 selecting a file keeps a live keyboard target while the directory rerenders',async t=>{
  const f=await setup(t)
  const pending=f.defer()
  await f.pick()
  const during=f.d.activeElement===f.row('alpha.txt')
  pending.resolve();await f.settle()
  assert(during&&f.d.activeElement===f.row('alpha.txt'),'selected file row lost keyboard focus')
})

for(const key of ['Enter',' '])test('PZ08 a covered pre-existing focus cannot trigger '+(key===' '?'Space':key),async t=>{
  const f=await setup(t)
  const target=f.panel(main).querySelector('.panel-expand')
  target.focus()
  f.exp().click();await f.finish()
  if(f.d.activeElement===target){
    const e=new f.w.KeyboardEvent('keydown',{key,bubbles:true,cancelable:true})
    if(target.dispatchEvent(e))target.click() // model the default button action only if allowed
  }
  const active=f.api.states().length
  await f.finish()
  assert.equal(active,1,'keyboard activated a covered control')
  assert.equal(f.d.activeElement,f.exp())
  assert(f.escape());await f.finish();f.verifyClean()
})
test('PZ08 header focus stays in the exposed area during a partial expansion',async t=>{
  const f=await setup(t)
  f.press(f.exp());await f.frame();f.sample(241);await f.frame()
  const visible=f.panel(main).querySelector('.panel-expand')
  visible.focus();assert.equal(f.d.activeElement,visible)
  f.sample(null);await f.finish()
  f.row('alpha.txt').focus()
  assert.equal(f.d.activeElement,f.row('alpha.txt'))
  assert(f.escape());await f.finish();f.verifyClean()
})
test('PZ01 grouped selection transfers focus to the live preview without an extra file read',async t=>{
  const f=await setup(t,{grouped:true})
  await f.pick()
  assert(f.panel('files').matches('.pi-tab-inactive'))
  assert(f.d.activeElement===f.close(),'grouped preview has no live keyboard target')
  assert.equal(f.calls.length,2)
})
test('PZ01 explicit cancellation during read refocuses the invoking row without selecting it',async t=>{
  const f=await setup(t)
  const pending=f.defer()
  await f.pick()
  f.press(f.close())
  pending.resolve();await f.settle()
  assert.equal(f.chosen(),undefined);assert.equal(f.view(),undefined)
  assert(f.d.activeElement===f.row('alpha.txt'),'cancel lost the invoking row')
})
test('PZ01 late reply and unfocused close do not steal unrelated focus',async t=>{
  const f=await setup(t)
  const pending=f.defer()
  await f.pick()
  const other=f.d.getElementById('external')
  other.focus();pending.resolve();await f.settle()
  assert.equal(f.d.activeElement,other)
  f.close().click();await f.settle()
  assert.equal(f.d.activeElement,other)
  assert.equal(f.view(),undefined)
})
test('PZ01 a closed row remains a marker and never becomes a resume grant',async t=>{
  const f=await setup(t)
  await f.pick()
  f.press(f.close());await f.settle()
  assert.equal(f.chosen(),'alpha.txt');assert.equal(f.view(),undefined)
  await f.load('products');await f.load(scene)
  assert.equal(f.chosen(),undefined);assert(!f.action('继续上次预览'))
  assert.deepEqual(f.calls.map(c=>c[0]),['current','preview','current'])
})

test('PZ08 a synthetic activation on a fully covered header cannot start another expansion',async t=>{
  const f=await setup(t)
  f.press(f.exp());await f.finish()
  const behind=f.panel(main).querySelector('.panel-expand')
  behind.click()
  const depth=f.api.states().length
  await f.finish()
  assert.equal(depth,1,'direct activation reached the covered header')
  assert(f.escape());await f.finish();f.verifyClean()
  behind.click();await f.finish()
  assert.equal(f.api.states()[0].wrap,f.panel(main))
  assert(f.escape());await f.finish();f.verifyClean()
})
test('PZ08 current header bounds govern coverage, including an exposed sliver and an independent column',async t=>{
  const f=await setup(t)
  const [canvas,files,previewRect,conversation]=f.geometry()
  assert.deepEqual([canvas.width,files.width,previewRect.width,conversation.width],[900,300,600,600])
  assert.deepEqual([canvas.height,previewRect.height],[520,280])
  f.press(f.exp());await f.finish()
  const edge=f.panel(main).querySelector('.pi-fullscreen')
  const cover=f.geometry()[2]
  edge.getBoundingClientRect=()=>rect(cover.right-19,10,24,24)
  edge.focus();assert.equal(f.d.activeElement,edge)
  const second=f.panel(chat).querySelector('.panel-expand')
  f.press(second);await f.finish()
  assert.equal(f.api.states().length,2)
  assert(f.escape());await f.finish()
  assert.equal(f.api.states().length,1)
  assert.equal(f.api.states()[0].wrap,f.panel('preview'))
  assert(f.escape());await f.finish();f.verifyClean()
  assert.deepEqual(f.geometry(),[canvas,files,previewRect,conversation])
})
test('PZ01 queued replacement keeps focus and selection on the latest row only',async t=>{
  const f=await setup(t)
  const wait=f.defer()
  await f.pick();await f.pick('beta.txt')
  assert.equal(f.chosen(),'beta.txt')
  wait.resolve();await f.settle()
  assert.equal(f.view(),'B text')
  assert.equal(f.chosen(),'beta.txt')
  assert.deepEqual(f.calls,[['current',undefined],['preview','a'],['preview','b']])
  assert(f.d.activeElement===f.row('beta.txt'),'queued replacement dropped row focus')
})
test('PZ01 a detached close and a lost resume grant cannot target the new scene',async t=>{
  const f=await setup(t)
  await f.pick();const old=f.close()
  await f.load('products');await f.load(scene)
  const offer=f.action('继续上次预览')
  assert(offer)
  f.folder();await f.settle()
  assert(!offer.isConnected&&!old.isConnected)
  const other=f.d.getElementById('external')
  other.focus();old.click();offer.click();await f.settle()
  assert.equal(f.d.activeElement,other)
  assert.equal(f.view(),undefined);assert(!f.chosen());assert.equal(f.pathText(),'other')
  assert(!f.calls.some(([op])=>op==='resume'))
})
