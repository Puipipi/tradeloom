'use strict'
// Offline only. Keep staging in memory and supply synthetic view geometry and policy.
const {test}=require('node:test')
const assert=require('node:assert/strict')
const path=require('node:path'),vm=require('node:vm')
const {readFileSync}=require('node:fs')
const dir=path.resolve(__dirname,'../enterprise-dsh')
const text=f=>readFileSync(f,'utf8')
const product=f=>text(path.join(dir,f)).replaceAll('\r\n','\n')
const testSource=f=>text(path.join(__dirname,f+'.test.cjs')).replaceAll('\r\n','\n')
function part(s,a,b) {
  const i=s.indexOf(a),j=s.indexOf(b,i+1)
  assert(i>=0 && j>i,a)
  return s.slice(i,j)
}
function stage(){
  const map=new Map(),source=path.resolve(dir,'../stage5-source06/asar/renderer/source-shell')
  const scratch=path.join(source,'virtual-stage')
  const fs={mkdirSync(){},copyFileSync(){},cpSync(){},
    readFileSync(f){return text(f.startsWith(scratch)?path.join(source,path.relative(scratch,f)):f)},
    writeFileSync(f,v){assert(f.startsWith(scratch));map.set(path.basename(f),v)},
    appendFileSync(f,v){fs.writeFileSync(f,map.get(path.basename(f))+v)}}
  const mod={}
  const use=k=>k==='node:fs'?fs:k.startsWith('.')?require(path.join(dir,k)):require(k)
  vm.compileFunction(product('stage-renderer.cjs'),['module','require','__dirname'])(mod,use,dir)
  mod.exports.stageRenderer(scratch)
  return map
}
const staged=stage()
const noop=()=>{}
function storage(){
  const store=new Map()
  return {getItem:k=>store.get(k)??null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)}
}
function events(){
  const listeners=new Map()
  return {addEventListener(k,f){if(!listeners.has(k))listeners.set(k,new Set());listeners.get(k).add(f)},
    removeEventListener(k,f){listeners.get(k)?.delete(f)},
    fire(k,event){for(const f of [...listeners.get(k)||[]])f(event)}}
}
function shell(width=810,height=500,store=storage()){
  const document={...events(),readyState:'loading',getElementById:()=>null,activeElement:null}
  const window={...events(),innerWidth:width,innerHeight:height,localStorage:store,dispatchEvent:e=>window.fire(e.type,e)}
  function node(tag='div'){
    const classes=new Set(),attrs={}
    const el={...events(),tag,dataset:{},style:{},children:[],isConnected:true,scrollLeft:0,tabIndex:tag==='button'?0:-1,
      classList:{contains:c=>classes.has(c),add:c=>classes.add(c),remove:c=>classes.delete(c),
        toggle:(c,on)=>on?classes.add(c):classes.delete(c)},
      getAttribute:k=>attrs[k],setAttribute:(k,v)=>attrs[k]=String(v),
      getBoundingClientRect:()=>({left:0,right:100,top:0,bottom:30,width:100,height:30}),
      offsetWidth:195,offsetHeight:155,focus(){if(!el.disabled&&el.isConnected)document.activeElement=el},
      append(...nodes){for(const n of nodes){n.parentElement=el;el.children.push(n)}},
      prepend(n){el.children.unshift(n);n.parentElement=el},
      insertBefore(n,b){if(!b)el.append(n);else{el.children.splice(el.children.indexOf(b),0,n);n.parentElement=el}},
      replaceChildren(...nodes){el.children=[];el.append(...nodes)},
      contains:n=>n===el||el.children.some(c=>c.contains(n)),
      remove(){el.isConnected=false;const p=el.parentElement;if(p)p.children.splice(p.children.indexOf(el),1)},
      closest:k=>k==='[data-component-tab]'&&el.dataset.componentTab?el:
        k==='.panel'&&el.dataset.panelId?el:el.parentElement?.closest(k),
      querySelectorAll:k=>el.children.filter(c=>k==='button:not(:disabled)'?c.tag==='button'&&!c.disabled:
        k==='[aria-selected="true"]'?c.getAttribute('aria-selected')==='true':
        k==='[data-component-tab]'?c.dataset.componentTab:k==='.panel-header'?c.tag==='header':false),
      querySelector:k=>el.querySelectorAll(k)[0]??null}
    return el
  }
  document.createElement=node
  document.body=node()
  document.querySelectorAll=k=>k==='.pi-menu'?document.body.children.filter(n=>n.className==='pi-menu'):[]
  const env={window,document,localStorage:store,CustomEvent,Event,createReplicaIcon:()=>node(),
    getComputedStyle:()=>({display:'block'}),requestAnimationFrame:f=>f()}
  const src=staged.get('panel-interactions.js')
  const mark="  if (document.readyState === 'loading')"
  assert.equal(src.split(mark).length,2)
  vm.runInNewContext(src.replace(mark,'  window.qa={onContextMenu,openMenu,isValidLayoutPreset,writeActiveLayoutPreset,savedTree,treeRects,getSceneTracks}\n'+mark),env)
  return {window,document,node,env,api:window.qa}
}
function menuAt(x,y,width=810,height=500,allowed=false,mouse=false){
  const {window,document,node,api}=shell(width,height)
  const panel=node(),header=node('header'),button=node('button')
  panel.dataset={panelId:'files',sceneId:'center'}
  panel.append(header);header.append(button)
  const rect={left:x-24,top:y-20,right:x,bottom:y,width:24,height:20}
  button.getBoundingClientRect=()=>rect
  header.getBoundingClientRect=()=>({...rect,left:0,width})
  button.closest=s=>s==='.panel-header'?header:s==='.panel'?panel:null
  window.businessBridge={panelMenuCapabilities:()=>({independent:allowed,nativeConversation:allowed})}
  button.focus()
  let stopped=false
  api.onContextMenu({target:button,clientX:0,clientY:0,button:mouse?2:0,pointerType:mouse?'mouse':'',
    preventDefault(){stopped=true},stopPropagation:noop})
  assert(stopped)
  const menu=document.querySelectorAll('.pi-menu')[0]
  assert(menu)
  const key=(key,ctrlKey=false)=>{
    let prevented=false
    document.fire('keydown',{key,ctrlKey,target:document.activeElement,preventDefault(){prevented=true}})
    return prevented
  }
  return {button,header,key,menu,window,document,api,xy:[parseFloat(menu.style.left),parseFloat(menu.style.top)]}
}
test('PZ03 keyboard context menu follows the focused header button at every corner',t=>{
  const observed=[]
  for(const [w,h] of [[810,500],[331,294]]){
    for(const x of [33,w-14])for(const y of [25,h-11]){
      const f=menuAt(x,y,w,h)
      observed.push(f.xy)
      assert(f.xy[0]>=8&&f.xy[0]+195<=w-8&&f.xy[1]>=8&&f.xy[1]+155<=h-8)
      assert(f.key('Escape'))
      assert.equal(f.document.activeElement,f.button)
      assert.equal(f.menu.isConnected,false)
    }
  }
  t.diagnostic('corners '+JSON.stringify(observed))
  assert.deepEqual(observed,[[8,30],[8,337],[601,30],[601,337],[8,30],[8,131],[122,30],[122,131]])
})
test('PZ03 real pointer at origin, keyboard navigation and restricted panel actions',()=>{
  const f=menuAt(680,370,810,500,true,true)
  assert.deepEqual(f.xy,[8,8])
  const items=f.menu.querySelectorAll('button:not(:disabled)')
  assert(items.length>=2)
  assert.equal(f.document.activeElement,items[0])
  assert(!f.key('ArrowDown',true))
  for(const [key,index] of [['ArrowUp',-1],['Home',0],['ArrowDown',1],['End',-1]]){
    assert(f.key(key));assert.equal(f.document.activeElement,items.at(index))
  }
  assert(!f.key('Tab'))
  assert.equal(f.document.activeElement,f.button)
  assert(items.some(b=>b.textContent==='独立窗口'))
  const g=menuAt(500,200)
  assert.deepEqual(g.menu.children.map(b=>b.textContent),['关闭面板'])
  g.window.fire('resize',{})
  assert(!g.menu.isConnected)
})

test('PZ02 PZ01 keyboard selection wraps, keeps focus, skips closed tabs and survives re-entry',()=>{
  const store=storage(), ids=['files','preview','native-chat','retired']
  store.setItem('uiScenePanelTabs:v1',JSON.stringify({center:[{slot:'files',active:'files',tabs:ids}]}))
  function enter(w){
    const {node,env,document,window}=shell(w,500,store)
    const grid=node()
    const panels=ids.map(id=>{
      const p=node()
      p.dataset.panelId=id;p.append(node('header'))
      if(id==='retired')p.classList.add('pi-closed')
      p.closest=s=>s==='#grid'?grid:s==='.panel'?p:null
      return p
    })
    const info={sceneId:'center',panels,geometry:ids.map(id=>({id}))}
    vm.runInNewContext(staged.get('panel-tabs.js'),env)
    const tabs=window.sourcePanelTabs
    tabs.getSceneInfo=()=>info
    window.enterprisePanelMotion.tabRect=noop
    window.enterprisePanelMotion.switchTab=noop
    window.addEventListener('scene-panel-tabs-changed',()=>tabs.render(info))
    tabs.render(info)
    const active=()=>panels.find(p=>p.getAttribute('aria-hidden')==='false')
    const button=()=>active().children[0].children[0].children.find(b=>b.tabIndex===0)
    button().focus()
    function press(key,expected,ctrlKey=false){
      let prevented=false
      document.fire('keydown',{key,target:button(),ctrlKey,stopPropagation:noop,preventDefault(){prevented=true}})
      assert.equal(prevented,!ctrlKey)
      assert.equal(active().dataset.panelId,expected)
      assert.equal(document.activeElement,button())
      assert.equal(button().dataset.componentTab,expected)
      assert.equal(button().parentElement.children.length,3)
    }
    return {press,selected:()=>active().dataset.panelId}
  }
  const first=enter(372)
  first.press('ArrowLeft','native-chat')
  first.press('ArrowRight','files')
  first.press('End','native-chat')
  first.press('Home','files')
  first.press('ArrowRight','preview')
  first.press('ArrowRight','preview',true)
  assert.equal(enter(1280).selected(),'preview')
})

test('M9-08 PZ01 PZ22 manual routes and assistant seats follow the current projection',()=>{
  const {projectWorkbench}=require('../enterprise-dsh/projection.cjs')
  const policy={role:'owner',authentication:{email_verified:true},ui_revision:'synthetic',
    configuration_conflict:false,workbench:{personal:['records','products','customers','deliveries']}}
  const allowed=projectWorkbench(policy,'personal')
  assert(allowed.routes.has('products/business-main'))
  assert(allowed.assistantSeats.has('products/native-chat'))
  assert(allowed.scenes.some(s=>s.id==='customers'))
  const limited=projectWorkbench({...policy,role:'registrar'},'personal')
  assert(limited.routes.has('center/business-main'))
  assert(!limited.routes.has('products/business-main'))
  assert.equal(limited.assistantSeats.size,0)
  assert(!limited.scenes.some(s=>s.id==='products'))
  assert.equal(projectWorkbench({...policy,authentication:{}},'personal'),null)
  assert.equal(projectWorkbench({...policy,configuration_conflict:true},'personal'),null)
  assert.equal(projectWorkbench({...policy,role:'registrar'},'server'),null)
})

test('PZ22 actual layout reader dispatch rechecks the caller, rejects a second read and discards a late result',async()=>{
  const code=part(product('host.cjs'),'  const legacyLayoutRequestAllowed =',"  contents.ipc.handle('enterprise-dsh:read-legacy-layout-from-launcher'")
  function setup(mode='personal',sceneId,accountVisible=false){
    const handlers=new Map(),gate=Promise.withResolvers(),caller={}
    let allowed=true,reads=0
    vm.runInNewContext(code,{mode,sceneId,accountVisible,contents:{ipc:{handle:(n,fn)=>handlers.set(n,fn)}},
      localSender:e=>e===caller,authorize:async()=>allowed,legacyLayoutAvailable:()=>true,
      readLegacyLayout(){reads++;return gate.promise}})
    return {call:(e=caller)=>handlers.get('enterprise-dsh:read-legacy-layout')(e),
      resolve:gate.resolve,deny:()=>allowed=false,reads:()=>reads}
  }
  for(const f of [setup('server'),setup('personal','products'),setup('personal',undefined,true)]){
    assert.equal((await f.call()).reason,'forbidden')
    assert.equal(f.reads(),0)
  }
  const t=setup()
  assert.equal((await t.call({})).reason,'forbidden')
  const waiting=t.call()
  assert.equal((await t.call()).reason,'forbidden')
  t.deny();t.resolve({ok:true,layout:'synthetic'})
  assert.equal((await waiting).reason,'forbidden')
  assert.equal(t.reads(),1)
  const allowed=setup()
  allowed.resolve({ok:true,layout:'synthetic'})
  assert.equal((await allowed.call()).layout,'synthetic')
})

test('PZ22 PZ08 restore a two-axis preset across widths, reject retired panels and roll back a failed save',t=>{
  const store=storage(),ids=['files','preview','chat']
  const geometry=ids.map((id,i)=>({id,col:i===1?2:1,row:i===2?2:1,w:i===2?2:1,h:1}))
  const info={sceneId:'center',columns:2,rows:2,geometry,panels:ids.map(panelId=>({dataset:{panelId}}))}
  const leaf=id=>({kind:'leaf',id})
  const tree={kind:'split',axis:'y',ratio:0.65,boundary:1,path:'r',second:leaf('chat'),
    first:{kind:'split',axis:'x',ratio:0.4,boundary:1,path:'r0',first:leaf('files'),second:leaf('preview')}}
  const preset={geometry,tree,tracks:{columns:[0.8,1.2],rows:[1.3,0.7]},closedPanelIds:[],
    groups:ids.map(id=>({slot:id,active:id,tabs:[id]}))}
  const make=w=>{
    const f=shell(w,630,store)
    vm.runInNewContext(staged.get('panel-tabs.js'),f.env)
    return f.api
  }
  const api=make(1440)
  assert(api.isValidLayoutPreset(info,preset))
  assert(api.writeActiveLayoutPreset(info,preset,false))
  for(const w of [1440,780,358,1440]){
    const a=make(w)
    const saved=a.savedTree(info)
    assert.deepEqual(JSON.parse(JSON.stringify(saved.tree)),tree)
    const rects=a.treeRects(saved.tree,{left:0,top:0,width:w,height:630,right:w,bottom:630},{x:8,y:8})
    const [files,preview,chat]=ids.map(k=>rects.get(k))
    assert.equal(files.left,0);assert.equal(files.right+8,preview.left)
    assert.equal(preview.right,w);assert.equal(chat.right,w)
    assert.equal(preview.bottom+8,chat.top);assert.equal(chat.bottom,630)
    assert(files.width>0&&preview.width>0&&chat.height>0)
    assert(Math.abs(files.width/(w-8)-0.4)<0.005)
    t.diagnostic('restored '+JSON.stringify([w,files.width,preview.width,chat.top]))
    const limited={...info,geometry:geometry.slice(0,2),panels:info.panels.slice(0,2)}
    assert.equal(a.savedTree(limited),null)
    assert(!a.isValidLayoutPreset(limited,preset))
  }
  assert(!api.isValidLayoutPreset(info,{...preset,closedPanelIds:['unknown']}))
  assert(!api.isValidLayoutPreset(info,{...preset,tracks:{columns:[0,1],rows:[1,1]}}))
  const key='uiGridTrackWeights:v1',prior=store.getItem(key),write=store.setItem
  store.setItem=(k,v)=>{if(k==='uiPanelSplitTree:v2')throw Error('storage quota');write(k,v)}
  assert.equal(api.writeActiveLayoutPreset(info,{...preset,tracks:{columns:[1,1],rows:[1,1]}},false),false)
  assert.equal(store.getItem(key),prior)
})

test('PZ04 PZ08 staged scale and theme reach panel variables, read-only storage and solo windows',t=>{
  const renderer=staged.get('renderer.js'),store=storage()
  const {panelThemeVariables}=require('../enterprise-dsh/panel-theme.cjs')
  const code=part(renderer,'const UI_SCALE_KEY =','function ensureScaleOption(')+'\n'+
    part(renderer,'let enterpriseAccountTheme,','function initTheme(')+
    '\n;({applyUiScale,readUiScale,applyTheme,applyUiMotion})'
  const snapshots=[],motion=[],vars={}
  let solo=false,opaque=true,resizes=0
  const window={matchMedia:()=>({matches:false}),dispatchEvent(){resizes++},
    enterpriseWorkbench:{setPanelTheme:v=>snapshots.push(v),setPanelMotion:v=>motion.push(v)}}
  const document={documentElement:{dataset:{},style:{setProperty:(k,v)=>vars[k]=v},classList:{toggle:noop}},
    body:{classList:{contains:()=>solo}},getElementById:()=>null,
    createElement:()=>({getContext:()=>({clearRect:noop,fillRect:noop,getImageData:()=>({data:[32,44,64,opaque?255:0]})})})}
  const env={window,document,Event,localStorage:store,THEME_KEY:'mode',getComputedStyle:()=>({getPropertyValue:()=>'#202c40'}),
    requestAnimationFrame:f=>f(),CSS:{supports:()=>true}}
  const open=()=>vm.runInNewContext(code,{...env})
  const api=open()
  for(const [mode,n,font,header] of [['light',1,'13px','28px'],['dark',1.1,'14px','31px'],['system',0.9,'12px','26px'],['light',1,'13px','28px']]){
    store.setItem('mode',mode)
    api.applyTheme(mode);api.applyUiScale(n)
    const {preference,...value}=snapshots.at(-1)
    assert.equal(value.colorScheme,mode==='system'?'dark':mode)
    assert.equal(preference,mode)
    assert.equal(value.scale,n)
    assert.equal(vars['--ui-font-size'],font);assert.equal(vars['--ui-panel-header-height'],header)
    assert.equal(panelThemeVariables(value)['--wb-font-body'],Math.round(14*n)+'px')
    assert.equal(open().readUiScale(),n)
  }
  assert.equal(resizes,4)
  api.applyUiScale(5)
  assert.equal(api.readUiScale(),1)
  store.setItem=()=>{throw Error('synthetic read-only storage')}
  api.applyUiScale(1.1);api.applyTheme('dark')
  assert.equal(snapshots.at(-1).scale,1.1)
  api.applyUiMotion(false);api.applyUiMotion(true)
  const count=snapshots.length
  opaque=false;api.applyTheme('light')
  assert.equal(snapshots.length,count)
  opaque=true;solo=true;api.applyUiScale(0.9);api.applyUiMotion(false)
  assert.equal(snapshots.length,count)
  assert.deepEqual(motion,[false,true])
  t.diagnostic('scale [1,1.1,0.9,1] fallback=1 read-only=1.1')
})

test('PZ60 synthetic notification click waits for recheck, restores once and ignores stale clicks',async()=>{
  const {EventEmitter}=require('node:events')
  const fake={exports:{}},notices=[]
  const local=k=>k==='node:fs'?{existsSync:f=>f.endsWith('notification.png')}:require(k)
  local.cache={};local.resolve=()=>'/fixture/absent'
  vm.compileFunction(product('desktop-tray.cjs'),['module','require','__dirname','process'])(
    fake,local,dir,{env:{},execPath:'synthetic.exe'})
  const make=vm.compileFunction(part(testSource('desktop-tray'),'async function fixture(', "test('main window")+
    '\nreturn fixture',['EventEmitter'])(EventEmitter)
  class Notification extends EventEmitter{
    static isSupported(){return true}
    constructor(details){super();this.details=details;notices.push(this)}
    show(){this.shown=true}
    close(){this.closed=true}
  }
  const turn=()=>new Promise(resolve=>setImmediate(resolve))
  for(const granted of [false,true]){
    const t=await make({title:'示例工作台'},Notification,fake.exports.createDesktopTray)
    const win=t.window()
    const gate=Promise.withResolvers()
    win.recheckBeforeRestore=()=>gate.promise
    t.tray.watch(win);win.close()
    const n=notices.at(-1)
    assert(n.shown&&!win.visible)
    assert.equal(n.details.title,'示例工作台')
    assert.match(n.details.body,/已收至系统托盘/)
    assert.equal(path.basename(n.details.icon),'notification.png')
    assert(n.details.silent)
    n.emit('click');assert(!win.visible)
    gate.resolve(granted);await turn()
    assert.equal(win.visible,granted)
    assert.equal(t.errors.length,granted?0:1)
    if(granted){assert(n.closed);win.close();n.emit('click');await turn();assert(!win.visible)}
    await t.exit()
    assert.equal(t.quitCount(),1)
  }
})

// Replay the production tab-drop suite without copying the source directory or building a shell.
const drop=testSource('enterprise-dsh-tab-drop')
const virtual='stage-in-memory'
const fromMemory=k=>k==='node:fs'?{
  mkdtempSync:()=>virtual,rmSync:f=>assert.equal(f,virtual),
  readFileSync:f=>{assert(f.startsWith(virtual+path.sep));return staged.get(path.basename(f))},
}:k==='../enterprise-dsh/stage-renderer.cjs'?{stageRenderer:f=>assert.equal(f,virtual)}:require(k)
vm.compileFunction(drop,['require'])(fromMemory)

test('M9-08 desktop form and log switch preserves both drafts and avoids rewriting history',()=>{
  const registration=text(path.resolve(__dirname,'../../../enterprise_portal/static/enterprise_portal/registration-tabs.js'))
  const {node,document,window}=shell(350)
  document.documentElement={dataset:{tradeloomDesktop:'1'}}
  const bar=node(),form=node(),log=node()
  form.draft='Synthetic item';log.filter='Synthetic filter'
  const links=['#record-new','#record-log'].map(hash=>Object.assign(node('a'),{hash,closest(){return this},
    removeAttribute(k){this.setAttribute(k,'')}}))
  bar.append(...links);bar.querySelectorAll=()=>links
  document.querySelector=k=>k==='.record-switch'?bar:null
  document.getElementById=k=>({'record-new':form,'record-log':log})[k]
  vm.runInNewContext(registration,{document,window,location:{hash:''},history:{replaceState:()=>assert.fail('desktop history')}})
  function select(i,ctrlKey=false){
    let prevented=false
    bar.fire('click',{target:links[i],button:0,ctrlKey,preventDefault(){prevented=true}})
    assert.equal(prevented,!ctrlKey)
  }
  for(let pass=0;pass<2;pass++){
    select(1,true);assert.equal(log.hidden,true)
    select(1);assert.equal(links[1].getAttribute('aria-current'),'page')
    assert(form.hidden&&!log.hidden)
    select(0);assert(log.hidden&&!form.hidden)
    assert.equal(form.draft,'Synthetic item');assert.equal(log.filter,'Synthetic filter')
  }
})

test('PZ01 a stale scene falls back within the latest projection, denied preparation preserves the prior choice',async()=>{
  const renderer=staged.get('renderer.js')
  const queue=part(renderer,'let sceneRequestVersion','let initialSceneCommit')+
    part(renderer,'function runSceneLoadQueue()', 'function updateSidebarScene(')+'\n;loadScenario'
  const data={scenes:['center','products'].map(id=>({id}))}
  let ok=true
  const saved=[],mounted=[],errors=[]
  const load=vm.runInNewContext(queue,{data,initialSceneCommit:null,sceneLoadPromise:null,
    window:{businessBridge:{prepareSceneTransition:async()=>({ok})}},
    persistActiveScene:id=>saved.push(id),commitScenario:s=>{mounted.push(s.id);return true},
    clearScene:noop,setStatus:s=>errors.push(s)})
  await load('center')
  await load('products',true)
  ok=false;await load('center',true)
  assert.deepEqual(saved,['products']);assert.equal(errors.length,1)
  ok=true;await load('center',true)
  data.scenes.splice(1)
  await load('products',true)
  assert.deepEqual(mounted,['center','products','center'])
  assert.deepEqual(saved,['products','center'])
})

test('PZ21 tab moves commit the indicated before and after edges and reject an off-strip release',()=>{
  const setup=vm.compileFunction(part(drop,'function setup(t)',"test('the marker")+'\nreturn setup',
    ['stageTabs','readFileSync','join','runInNewContext'])(()=>virtual,fromMemory('node:fs').readFileSync,path.join,vm.runInNewContext)
  for(const x of [82,198]){
    const f=setup()
    // The stock fixture always hits the first tab. Also target the final visible tab.
    f.overview.buttons[1].getBoundingClientRect=()=>({left:140,width:60})
    f.scope.elementFromPoint=px=>f.overview.buttons[px<140?0:1]
    f.emit('pointermove',x)
    const actual=f.overview.buttons.find(tab=>tab.dataset.dropEdge)
    assert(actual)
    assert.equal(actual.dataset.dropEdge,x===82?'before':'after')
    f.emit('pointerup',x)
    const list=f.groups()[0].tabs
    assert.equal(list.indexOf('files'),list.indexOf(actual.dataset.componentTab)+(x===82?-1:1))
    assert.equal(f.removed(),1)
    assert(!actual.dataset.dropEdge)
  }
  const f=setup(),prior=f.groups()
  f.scope.elementFromPoint=()=>null
  f.emit('pointermove',-30);f.emit('pointerup',-30)
  assert.deepEqual(f.groups(),prior)
  assert.equal(f.removed(),1)
})

test('PZ03 scene shortcut keeps valid pointer coordinates, skips disabled entries and returns focus',()=>{
  const {node,api,document}=shell()
  const scene=node(),button=node('button'),grid=node(),panel=node()
  panel.dataset={panelId:'files',sceneId:'center',col:1,row:1,w:1,h:1}
  grid.style.getPropertyValue=()=>1
  grid.querySelectorAll=()=>[panel]
  document.getElementById=id=>id==='grid'?grid:null
  scene.append(button);button.focus()
  button.closest=k=>k==='#scenebar'?scene:null
  button.getBoundingClientRect=()=>({right:575,bottom:65})
  function check(x,y,pointerId,expected){
    api.onContextMenu({target:button,button:2,pointerId,clientX:x,clientY:y,pointerType:'',
      preventDefault:noop,stopPropagation:noop})
    const menu=document.querySelectorAll('.pi-menu')[0]
    assert.equal(menu.children.length,3)
    assert(menu.children[1].disabled)
    assert.equal(document.activeElement,menu.children[0])
    document.fire('keydown',{key:'ArrowDown',preventDefault:noop})
    assert.equal(document.activeElement,menu.children[2])
    const actual=[parseFloat(menu.style.left),parseFloat(menu.style.top)]
    document.fire('keydown',{key:'Escape',preventDefault:noop})
    assert.equal(document.activeElement,button)
    assert.deepEqual(actual,expected)
  }
  check(360,177,2,[165,182])
  check(0,0,2,[8,8])
  check(0,0,-1,[380,70])
})
