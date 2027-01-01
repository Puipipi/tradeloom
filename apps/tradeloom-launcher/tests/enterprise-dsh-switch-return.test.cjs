'use strict'
// Offline only. Real tab, queue, configuration, refresh and file-panel code.
// The bridge, dimensions, focus events and directory responses are synthetic.
const {test}=require('node:test')
const assert=require('node:assert/strict')
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const {setImmediate:turn}=require('node:timers/promises')
const read=f=>fs.readFileSync(path.join(__dirname,f),'utf8')
const shared=read('enterprise-dsh-restored-panel.test.cjs')
const cut=shared.indexOf('async function setup(')
assert(cut>0)
const {JSDOM,VirtualConsole,rect,section,staged}=vm.compileFunction(shared.slice(0,cut)+
  '\nreturn {JSDOM,VirtualConsole,rect,section,staged}', ['require','__dirname'])(require,__dirname)
const code=section('let configurationTemplates,','async function showSceneConfiguration(')+
  section('let currentTab =','let initialPaintMain')+section('const make = (tag','function chip(')+
  section('const TABBAR_VERSION','function attachDrag(')+section('function clearScene(', 'let enterpriseNativeAccount')+
  section('function buildTabs()', 'let toolModalBack')+section('const UI_SCALE_KEY','function ensureScaleOption(')+
  section('function initUiPreferences()', 'const THEME_KEY')+section('function setStatus(', 'function initTitlebarOverflow(')
const A='agent-center',B='products',E='empty',saved='ui18.activeScene:v1',split='uiPanelSplitTree:v2'
function scenes(){
  return [A,B,E].map((id,i)=>({id,name:['Alpha','Beta','Blank'][i],cols:2,rows:1,
    panels:id===E?[]:['files','preview'].map((key,j)=>({id:key,hostPanelId:key,title:id+' '+key,
      type:'probe',col:j+1,row:1,w:1,h:1}))}))
}
function config(list){
  return {scenes:list.map(({id,name,panels})=>({id,label:name,panels:panels.map(p=>({...p}))}))}
}
function record(ratio){
  return {tree:{kind:'split',axis:'x',boundary:1,path:'r',ratio,
    first:{kind:'leaf',id:'files'},second:{kind:'leaf',id:'preview'}},
    geometry:scenes()[0].panels.map(({id,col,row,w,h})=>({id,col,row,w,h})),topology:'x1[p:files|p:preview]'}
}
async function setup(t,opts={}){
  const log=new VirtualConsole(),errors=[],calls=[],cleanup=[],refresh=[],opened=[],activated=[],reveals=[]
  log.on('jsdomError',e=>errors.push(e.message))
  const dom=new JSDOM('<!doctype html><body><button id="other">Outside</button><nav id="scenario-tabs"></nav>'+
    '<div id="status-text"></div><div id="ui-sidebar-current"></div><div id="grid"></div></body>',
    {runScripts:'outside-only',url:'https://fixture.invalid/',virtualConsole:log})
  const w=dom.window,d=w.document,$=s=>d.querySelector(s),grid=$('#grid'),nav=$('#scenario-tabs'),store=w.localStorage
  t.after(()=>{w.close();assert.deepEqual(errors,[])})
  await turn()
  let seq=0,width=opts.width||320,height=560,broken,attempts=0,decisions=0
  const frames=new Map(),timers=new Map(),prepares=[],leaves=[],reads=[]
  w.requestAnimationFrame=fn=>{frames.set(++seq,fn);return seq}
  w.cancelAnimationFrame=id=>frames.delete(id)
  w.setTimeout=fn=>{timers.set(++seq,fn);return seq}
  w.clearTimeout=id=>timers.delete(id)
  w.ResizeObserver=class{observe(){}disconnect(){}}
  w.matchMedia=()=>({matches:false})
  w.HTMLElement.prototype.scrollIntoView=function(){reveals.push(this.dataset.scId)}
  const size=(n,fn)=>Object.defineProperty(n[0],n[1],{get:fn})
  size([nav,'clientWidth'],()=>width-80)
  size([nav,'scrollWidth'],()=>520)
  grid.getBoundingClientRect=()=>rect(0,0,width,height)
  for(const key of ['clientWidth','offsetWidth','clientHeight','offsetHeight'])
    size([grid,key],()=>key.endsWith('Width')?width:height)
  const measure=w.HTMLElement.prototype.getBoundingClientRect
  w.HTMLElement.prototype.getBoundingClientRect=function(){
    if(!this.matches('.panel,.pi-slot'))return measure.call(this)
    const s=this.style,pad=parseFloat(grid.style.padding),gap=parseFloat(grid.style.columnGap)
    if(s.position==='absolute')return rect(pad+parseFloat(s.left),pad+parseFloat(s.top),parseFloat(s.width),parseFloat(s.height))
    const half=(width-pad*2-gap)/2
    return rect(pad+(this.dataset.col==='2'?half+gap:0),pad,half,height-2*pad)
  }
  const resize=x=>{w.innerWidth=width=x;w.innerHeight=height;w.dispatchEvent(new w.Event('resize'))}
  w.innerWidth=width;w.innerHeight=height
  const data={scenes:opts.blank?[]:scenes()}
  store.setItem('uiPreviewScale',String(opts.scale??1.1))
  store.setItem('uiPreviewMotion','off')
  if(opts.order)store.setItem('sceneTabOrder',JSON.stringify(opts.order))
  if(opts.layout)store.setItem(split,JSON.stringify({version:2,scenes:{[A]:record(.63),[B]:record(.41)}}))
  w.businessBridge={isDesktop:()=>!!opts.native,getNativeScale:()=>1.25,
    prepareSceneTransition:async()=>{attempts++;return prepares.shift()??{ok:true}}}
  if(opts.native)w.businessBridge.sceneSelected=scene=>activated.push(scene.id)
  else w.enterpriseWorkbench={setPanelMotion(){},activateLocalScene:id=>activated.push(id),
    prepareWorkflowLeave:async()=>{decisions++;return leaves.shift()??'ok'},
    detachScene:async id=>{opened.push(id);return true},onWorkflowFolderChanged:()=>()=>{},
    localFiles:async(id,{operation})=>{assert.equal(operation,'current');calls.push(id);return reads.shift()}}
  w.enterprisePanelRenderers={}
  if(opts.files){
    for(const s of data.scenes)if(s.panels.length)s.panels[0].enterpriseType='enterprise-local-files'
    w.eval(read('../enterprise-dsh/local-files-ui.js'))
  }
  const probe=(meta,node)=>{
    const key=meta.sceneId+'/'+meta.id
    if(key===broken)throw Error('synthetic mount failed')
    calls.push(key)
    node.textContent=key
    const dispose=()=>cleanup.push(key)
    if(opts.fast)dispose.refresh=()=>refresh.push(key)
    return dispose
  }
  const api=w.Function('grid','data','rendererRegistry','attachDrag',
    'const $=s=>document.querySelector(s),enterpriseWorkbenchMemory=false,currentThemeMode=()=>"system";let sceneLoadPromise;\n'+
    code+'\nconfigurationTemplates=data.scenes;window.createReplicaIcon=createReplicaIcon;window.expandedStateOf=expandedStateOf;'+
    'window.collapsePanel=collapsePanel;return {buildTabs,loadScenario,loadInitialScenario,initUiPreferences,readUiScale,'+
    'change:applyTrustedSceneConfiguration,pending:()=>sceneLoadPromise,mounted:()=>mountedSceneId,current:()=>currentTab,'+
    'count:()=>cleanups.size,refreshPanel,refreshCurrentScenePanels}')(grid,data,{probe},()=>{})
  api.initUiPreferences()
  const prop=k=>d.documentElement.style.getPropertyValue('--ui-grid-'+k)
  grid.style.padding=prop('padding')||'5px';grid.style.rowGap=grid.style.columnGap=prop('gap')||'5px'
  if(opts.layout){w.eval(staged.get('panel-tabs.js'));w.eval(staged.get('panel-interactions.js'))}
  api.buildTabs()
  const settle=async()=>{
    await api.pending()
    await turn()
    for(let i=0;i<10&&frames.size;i++){
      for(const [id,fn] of [...frames])if(frames.delete(id))fn(w.performance.now())
      await turn()
    }
    assert.deepEqual(errors,[])
    assert.equal(frames.size,0)
  }
  const tab=id=>nav.querySelector('[data-sc-id="'+id+'"]')
  const panel=(key='files')=>grid.querySelector('[data-panel-id="'+key+'"]')
  const button=()=>panel().querySelector('[title="刷新面板"]')
  const fire=id=>{const n=tab(id);assert(n?.isConnected);n.focus();n.click()}
  const choose=async id=>{fire(id);await settle()}
  const title=()=>$('#ui-sidebar-current').textContent
  const consistent=id=>{
    assert.equal(api.mounted(),id);assert.equal(api.current(),id)
    assert.equal(title(),data.scenes.find(s=>s.id===id).name)
    assert.equal(nav.querySelectorAll('.tab.active').length,1)
    assert(tab(id).classList.contains('active'))
    assert.equal(api.count(),id===E?0:2)
    for(const p of grid.querySelectorAll('.panel'))assert.equal(p.__meta.sceneId,id)
  }
  if(!opts.blank&&!opts.cold){await api.loadScenario(A);await settle();consistent(A)}
  return {api,grid,d,w,store,nav,tab,panel,button,fire,choose,settle,resize,title,consistent,calls,cleanup,
    refresh,opened,activated,reveals,prepares,leaves,reads,prop,attempts:()=>attempts,decisions:()=>decisions,
    fail:key=>broken=key}
}

test('PZ01 rapid A B A during preparation keeps the mounted A and never persists B',async t=>{
  const f=await setup(t),gate=Promise.withResolvers(),old=f.panel()
  f.prepares.push(gate.promise)
  f.fire(B);f.fire(B);f.fire(A)
  assert.equal(f.attempts(),2);f.consistent(A)
  gate.resolve({ok:true});await f.settle()
  assert.deepEqual(f.activated,[A]);assert.equal(f.panel(),old)
  assert.equal(f.store.getItem(saved),null);assert.equal(f.d.activeElement,f.tab(A))
  assert.equal(f.decisions(),0)
})
test('PZ08 rapid return during workflow leave drops the intermediate mount',async t=>{
  const f=await setup(t),gate=Promise.withResolvers()
  f.leaves.push(gate.promise);f.fire(B);await turn();assert.equal(f.decisions(),1)
  f.fire(A);gate.resolve('ok');await f.settle()
  f.consistent(A);assert.deepEqual(f.cleanup,[]);assert.equal(f.store.getItem(saved),null)
})
for(const reason of ['denied','exception','cancel','pending']){
  test('PZ01 rejected switch restores keyboard target and reveals A at narrow width / '+reason,async t=>{
    const f=await setup(t),gate=Promise.withResolvers()
    if(['cancel','pending'].includes(reason))f.leaves.push(gate.promise)
    else f.prepares.push(gate.promise)
    f.fire(B);await turn();assert.equal(f.d.activeElement,f.tab(B))
    if(reason==='exception')gate.reject(Error('unavailable'))
    else gate.resolve(reason==='denied'?{ok:false}:reason)
    await f.settle();f.consistent(A)
    assert.equal(f.store.getItem(saved),null);assert.deepEqual(f.cleanup,[])
    assert.ok(f.d.activeElement===f.tab(A),'rejected destination retained keyboard focus')
    assert.equal(f.reveals.at(-1),A)
    await f.choose(B);f.consistent(B);assert.equal(f.store.getItem(saved),B)
  })
}
test('PZ08 cancellation does not pull focus back from an unrelated control',async t=>{
  const f=await setup(t),gate=Promise.withResolvers(),other=f.d.querySelector('#other')
  f.leaves.push(gate.promise);f.fire(B);await turn();other.focus()
  gate.resolve('cancel');await f.settle()
  f.consistent(A);assert.equal(f.d.activeElement,other)
})
for(const fast of [false,true])for(const back of [false,true]){
  test('PZ08 stale refresh with shared id / '+(fast?'callback':'remount')+(back?' after return':' in B'),async t=>{
    const f=await setup(t,{fast}),old=f.button()
    await f.choose(B);if(back)await f.choose(A)
    const live=back?A:B,counts=()=>[f.calls.length,f.cleanup.length,f.refresh.length],prior=counts()
    assert(!old.isConnected)
    old.click()
    assert.deepEqual(counts(),prior,'detached control reached a live cleanup or refresh')
    f.button().click()
    assert.deepEqual(counts(),fast?[prior[0],prior[1],1]:[prior[0]+1,prior[1]+1,0])
    assert.equal((fast?f.refresh:f.calls).at(-1),live+'/files');f.consistent(live)
  })
}
test('PZ01 empty scene and back remove old targets and preserve the selected tab',async t=>{
  const f=await setup(t)
  await f.choose(E);f.consistent(E);assert.equal(f.grid.children.length,0)
  assert.equal(f.store.getItem(saved),E)
  f.api.refreshCurrentScenePanels();assert.equal(f.calls.length,2)
  await f.choose(A);f.consistent(A);assert.equal(f.store.getItem(saved),A)
})
test('PZ01 no available scenes never synthesize a target',async t=>{
  const f=await setup(t,{blank:true})
  assert.equal(await f.api.loadScenario(A),false)
  assert.deepEqual(f.calls,[]);assert.equal(f.nav.children.length,0);assert.equal(f.api.mounted(),null)
})

test('PZ01 configuration rename refreshes the current sidebar without remounting panels',async t=>{
  const f=await setup(t),old=f.panel(),list=scenes()
  list[0].name='Renamed'
  f.api.change(config(list));await f.settle()
  assert.equal(f.panel(),old);assert.deepEqual(f.cleanup,[])
  assert.equal(f.tab(A).querySelector('.tab-label').textContent,'Renamed')
  assert.equal(f.title(),'Renamed','sidebar still names the old scene')
  f.consistent(A)
})
test('PZ08 rebuilding the tab list keeps a surviving keyboard target',async t=>{
  const f=await setup(t)
  f.tab(B).focus();f.api.change(config(scenes()));await f.settle()
  assert.ok(f.d.activeElement===f.tab(B),'tab refresh lost keyboard focus')
  f.consistent(A)
})
test('PZ08 removal of the pending target returns focus to the active scene',async t=>{
  const f=await setup(t),gate=Promise.withResolvers()
  f.prepares.push(gate.promise);f.fire(B)
  f.api.change(config(scenes().filter(s=>s.id!==B)))
  gate.resolve({ok:true});await f.settle()
  f.consistent(A);assert.deepEqual(f.activated,[A]);assert.equal(f.store.getItem(saved),null)
  assert.ok(f.d.activeElement===f.tab(A),'removed tab lost keyboard focus')
})
for(const action of ['open','detach'])test('PZ01 replaced tab cannot dispatch '+action,async t=>{
  const f=await setup(t),old=f.tab(B)
  f.api.change(config(scenes()));assert(!old.isConnected)
  const button=n=>action==='detach'?n.querySelector('.tab-detach'):n
  button(old).click();await f.settle()
  assert.deepEqual(f.activated,[A],'obsolete tab changed the active scene')
  assert.deepEqual(f.opened,[],'obsolete tab requested a new window')
  button(f.tab(B)).click();await f.settle()
  if(action==='detach'){assert.deepEqual(f.opened,[B]);f.consistent(A)}
  else f.consistent(B)
})
test('PZ01 a failed mount clears the stale scene name and permits a retry',async t=>{
  const f=await setup(t)
  f.fail(B+'/preview');await f.choose(B)
  assert.equal(f.api.mounted(),null);assert.equal(f.api.count(),0)
  assert.equal(f.grid.children.length,0);assert.equal(f.store.getItem(saved),null)
  assert.match(f.d.querySelector('#status-text').textContent,/场景打开失败/)
  assert.ok(!f.nav.querySelector('.tab.active')&&f.title()==='工作台','failed mount advertised the previous scene')
  assert.equal(f.d.activeElement,f.tab(B))
  f.fail(null);await f.choose(B);f.consistent(B);assert.equal(f.store.getItem(saved),B)
})
test('PZ01 committed replacement satisfies cold mount when the first request was superseded',async t=>{
  const f=await setup(t,{cold:true,native:true}),gate=Promise.withResolvers()
  f.prepares.push(gate.promise)
  const initial=f.api.loadInitialScenario(A).then(v=>v,()=>false)
  f.fire(B);gate.resolve({ok:true});await f.settle()
  f.consistent(B);assert.deepEqual(f.activated,[B])
  assert.equal(await initial,true,'superseded first target rejected a successful mount')
})
test('PZ01 refused first mount never reports a successful first scene',async t=>{
  const f=await setup(t,{cold:true,native:true})
  f.prepares.push({ok:false})
  await assert.rejects(f.api.loadInitialScenario(A),e=>e.firstPaintStage==='scene')
  assert.equal(f.api.mounted(),null);assert.deepEqual(f.calls,[])
})
for(const [value,want,gap] of [[.9,.9,'4px'],[1.1,1.1,'6px'],['invalid',1,'5px'],[.75,1,'5px']]){
  test('PZ01 preference on initial load and return / '+value,async t=>{
    const f=await setup(t,{scale:value})
    const check=()=>{assert.equal(f.api.readUiScale(),want);assert.equal(f.prop('gap'),gap)}
    check();await f.choose(B);check();await f.choose(A);check()
  })
}
test('PZ01 host scale takes priority over stored preview preference',async t=>{
  const f=await setup(t,{native:true,scale:.9})
  assert.equal(f.api.readUiScale(),1.25);assert.equal(f.prop('gap'),'')
  await f.choose(B);await f.choose(A);assert.equal(f.store.getItem('uiPreviewScale'),'0.9')
})
test('PZ08 delayed directory response cannot replace a newer listing after A B A',async t=>{
  const f=await setup(t,{files:true,cold:true}),gate=Promise.withResolvers()
  const reply=path=>({path,entries:[{id:path,name:path+'.txt',kind:'file'}]})
  f.reads.push(gate.promise,reply('middle'),reply('latest'))
  const badge=()=>f.panel().querySelector('.tl-workflow-file-path-badge')
  const listing=()=>Array.from(f.panel().querySelectorAll('.tl-workflow-directory-row'),r=>r.title)
  await f.api.loadScenario(A);await f.settle()
  assert.equal(badge().textContent,'尚未打开本地目录');assert.equal(badge().tabIndex,-1)
  assert.deepEqual(listing(),[])
  await f.choose(B);assert.deepEqual(listing(),['middle.txt'])
  await f.choose(A);assert.deepEqual(listing(),['latest.txt'])
  gate.resolve(reply('obsolete'));await f.settle()
  assert.equal(badge().textContent,'latest');assert.deepEqual(listing(),['latest.txt'])
  assert.deepEqual(f.calls.filter(id=>[A,B].includes(id)),[A,B,A]);f.consistent(A)
})
for(const width of [320,420,1250])test('PZ08 saved split on switch, narrow resize and return / '+width,async t=>{
  const f=await setup(t,{layout:true,width}),original=f.store.getItem(split)
  function check(id,ratio){
    f.consistent(id)
    const gap=parseFloat(f.prop('gap')),pad=parseFloat(f.prop('padding')),w=f.w.innerWidth
    const [x,y]=['files','preview'].map(k=>{
      const p=f.panel(k)
      assert(p.style.position==='absolute'&&p.querySelector('.pi-fullscreen'))
      return p.getBoundingClientRect()
    })
    const bar=f.grid.querySelector('[data-resize-key="tx:r"]')
    assert.equal(bar?.getAttribute('aria-valuenow'),String(ratio*100))
    assert.ok(x.width>0&&y.width>0&&x.right<=y.left&&x.left>=0&&y.right<=w+.01)
    assert.ok(Math.abs(x.width-(w-2*pad-gap)*ratio)<.01&&Math.abs(y.left-x.right-gap)<.01)
  }
  check(A,.63);await f.choose(B);check(B,.41)
  f.resize(320);await f.settle();check(B,.41)
  await f.choose(A);check(A,.63);f.resize(width);await f.settle();check(A,.63)
  assert.deepEqual(JSON.parse(f.store.getItem(split)),JSON.parse(original))
})

test('PZ01 invalid empty projection leaves the prior view and controls coherent',async t=>{
  const f=await setup(t),old=f.panel()
  assert.throws(()=>f.api.change({scenes:[]}),/trusted scene configuration unavailable/,'empty configuration partly replaced the view')
  assert.equal(f.panel(),old);f.consistent(A)
  await f.choose(B);f.consistent(B)
})
test('PZ08 rename reconciles the detached window label and accessible title',async t=>{
  const f=await setup(t),identity=f.d.createElement('span')
  identity.className='solo-window-identity';identity.textContent='场景独立窗口 · Alpha'
  f.d.body.classList.add('solo');f.d.body.append(identity)
  const list=scenes();list[0].name='Renamed';f.api.change(config(list));await f.settle()
  assert.equal(identity.textContent,'场景独立窗口 · Renamed','detached scene name stayed stale')
  assert.equal(identity.getAttribute('aria-label'),identity.textContent)
  assert.equal(identity.title,identity.textContent);assert.equal(f.d.title,'织贸工作台 · Renamed（独立窗口）')
})
test('PZ01 canceled initial mount after a replacement request still fails closed',async t=>{
  const f=await setup(t,{native:true,cold:true}),gate=Promise.withResolvers()
  f.prepares.push(gate.promise,{ok:false})
  const initial=f.api.loadInitialScenario(A)
  f.fire(B);gate.resolve({ok:false})
  await assert.rejects(initial,e=>e.firstPaintStage==='scene')
  await f.settle();assert.equal(f.api.mounted(),null);assert.equal(f.store.getItem(saved),null)
})
test('PZ08 delayed denial leaves focus on a different unrequested tab',async t=>{
  const f=await setup(t),gate=Promise.withResolvers()
  f.prepares.push(gate.promise);f.fire(B);f.tab(E).focus()
  gate.resolve({ok:false});await f.settle()
  f.consistent(A);assert.equal(f.d.activeElement,f.tab(E))
})
test('PZ01 a replaced tab does not fall back to the first scene when its id vanishes',async t=>{
  const f=await setup(t)
  await f.choose(B)
  const old=f.tab(E)
  f.api.change(config(scenes().filter(s=>s.id!==E)))
  old.click();await f.settle()
  assert.equal(f.api.mounted(),B,'stale target fell back to the first scene')
  assert.equal(f.store.getItem(saved),B);f.consistent(B)
})
test('PZ01 scene chooser tolerates a malformed persisted order',async t=>{
  const f=await setup(t,{order:{invalid:true}})
  f.consistent(A);await f.choose(B);f.consistent(B)
})
test('PZ08 stale duplicate tab IDs create only one keyboard target per scene',async t=>{
  const f=await setup(t,{order:[B,'gone',B,A]})
  assert.deepEqual(Array.from(f.nav.children,x=>x.dataset.scId),[B,A,E],'duplicate saved target inflated the tab strip')
  await f.choose(B);f.consistent(B)
})

test('PZ08 narrow menu closes on scene change and its retained refresh cannot dispatch',async t=>{
  const f=await setup(t,{layout:true,fast:true})
  f.w.HTMLElement.prototype.showPopover=function(){this.removeAttribute('popover');this.style.display='block'}
  f.w.HTMLElement.prototype.hidePopover=function(){this.style.display='none'}
  function menuRefresh(){
    f.button().style.display='none'
    const trigger=f.panel().querySelector('.pi-more')
    trigger.focus();trigger.click()
    const item=Array.from(f.d.querySelectorAll('.pi-menu button')).find(b=>b.textContent==='刷新面板')
    assert(item?.isConnected&&!item.disabled)
    return item
  }
  const old=menuRefresh()
  await f.choose(B);f.consistent(B)
  assert.equal(f.d.querySelector('.pi-menu'),null)
  old.click();assert.deepEqual(f.refresh,[],'old overflow action refreshed another scene')
  menuRefresh().click();assert.deepEqual(f.refresh,[B+'/files'])
})
test('PZ01 desktop bridge can remount the current scene after interrupted hide',async t=>{
  const f=await setup(t,{native:true}),gate=Promise.withResolvers()
  const old=f.panel();f.prepares.push(gate.promise)
  f.fire(B);f.fire(A);gate.resolve({ok:true});await f.settle()
  assert.deepEqual(f.activated,[A,A]);assert(!old.isConnected);f.consistent(A)
  assert.equal(f.store.getItem(saved),A)
})
test('PZ01 replace the active scene during a switch and update its live labels together',async t=>{
  const f=await setup(t,{native:true}),gate=Promise.withResolvers(),list=scenes()
  f.prepares.push(gate.promise);f.fire(B)
  list[0].name='A edited';list[1].name='B edited'
  f.api.change(config(list))
  assert.equal(f.title(),'A edited','old sidebar survived a rename during preparation')
  gate.resolve({ok:true});await f.settle();f.consistent(B);assert.equal(f.title(),'B edited')
  assert.ok(f.d.activeElement===f.tab(B),'losing a replaced target during a switch')
})
test('PZ08 panel mount failure cannot consume initial readiness',async t=>{
  const f=await setup(t,{native:true,cold:true})
  f.fail(A+'/preview')
  await assert.rejects(f.api.loadInitialScenario(A),e=>e.firstPaintStage==='scene')
  await f.settle()
  assert.equal(f.api.count(),0);assert.equal(f.api.mounted(),null)
  f.fail(null);await f.choose(A);f.consistent(A)
})
