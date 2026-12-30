'use strict'
// Exercise the shipped UI with the existing X771 virtual stage and X773 jsdom.
// Bounds are inputs to JavaScript. No compositor, hit-testing engine or device is present.
const {test}=require('node:test')
const assert=require('node:assert/strict')
const {readFileSync}=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const {setImmediate:turn}=require('node:timers/promises')
const {JSDOM,VirtualConsole}=require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const source=readFileSync(path.join(__dirname,'enterprise-dsh-journey.test.cjs'),'utf8')
const cut=source.indexOf('const noop=')
assert(cut>0)
const {part,staged}=vm.compileFunction(source.slice(0,cut)+'\nreturn {part,staged}', ['require','__dirname'])(require,__dirname)
const renderer=staged.get('renderer.js')
const section=(a,b)=>part(renderer,a,b)
const keys={group:'uiScenePanelTabs:v1',closed:'uiClosedPanels:v1'}
const rect=(left,top,width,height)=>({left,top,width,height,bottom:top+height,right:left+width})
const selected='.pi-component-tabs [aria-selected="true"]'
const hidden='.pi-closed,.pi-tab-inactive,[hidden],[aria-hidden="true"]'
async function setup(t,width=360,scale=1.1) {
  const errors=[],console=new VirtualConsole()
  console.on('jsdomError',e=>errors.push(e.message))
  const dom=new JSDOM('<!doctype html><body><button id="outside">Back</button><div id="grid"></div></body>',
    {url:'https://fixture.invalid/',runScripts:'outside-only',virtualConsole:console})
  const w=dom.window,d=w.document,grid=d.getElementById('grid')
  t.after(()=>{w.close();assert.deepEqual(errors,[])})
  await turn()
  // jsdom hides a manual popover but does not model the browser's open top layer.
  w.HTMLElement.prototype.showPopover=function(){this.removeAttribute('popover');this.style.display='block'}
  w.HTMLElement.prototype.hidePopover=function(){this.style.display='none'}
  for(const [key,size] of [['offsetWidth',140],['offsetHeight',170]])
    Object.defineProperty(w.HTMLDivElement.prototype,key,{configurable:true,get(){return this.matches('.pi-menu')?size:0}})
  let serial=0,activeWidth=width,height=430,adjustments=0
  const frames=new Map(),sizes=new Set()
  w.requestAnimationFrame=fn=>{frames.set(++serial,fn);return serial}
  w.cancelAnimationFrame=k=>frames.delete(k)
  w.ResizeObserver=class {
    constructor(fn){this.fn=fn}
    observe(){sizes.add(this)}
    disconnect(){sizes.delete(this)}
  }
  w.matchMedia=()=>({matches:false})
  w.createReplicaIcon=()=>d.createElement('i')
  w.document.documentElement.classList.add('reduce-motion')
  for(const k of ['offsetWidth','clientWidth','offsetHeight','clientHeight'])
    Object.defineProperty(grid,k,{get:()=>k.endsWith('Width')?activeWidth:height})
  grid.style.setProperty('--cols','2')
  grid.style.setProperty('--rows','1')
  grid.style.padding='5px';grid.style.columnGap='8px';grid.style.rowGap='8px'
  grid.getBoundingClientRect=()=>rect(0,0,activeWidth,height)
  w.innerWidth=activeWidth;w.innerHeight=height
  const store=w.localStorage
  store.setItem(keys.group,JSON.stringify({center:[{slot:'files',active:'preview',tabs:['files','preview']},
    {slot:'overview',active:'overview',tabs:['overview']}]}))
  const panelCode=section('const make = (tag','function chip(')+section('function panelHead(','function refreshPanel(')+
    section('function layoutGeometry(','function createPanelExpansionSlot(')
  const make=w.Function('grid','cleanups','rendererRegistry','attachDrag',panelCode+
    '\nwindow.createReplicaIcon=createReplicaIcon;return makePanel')(grid,new Map(),{fixture:()=>()=>{}},()=>{})
  const zoom=w.Function("const THEME_KEY='theme';\n"+section('let enterpriseAccountTheme,','function applyTheme(')+
    section('const UI_SCALE_KEY =','function applyUiMotion(')+'\nreturn applyUiScale')()
  zoom(scale)
  w.eval(staged.get('panel-tabs.js'))
  w.eval(staged.get('panel-interactions.js'))
  const render=w.sourcePanelTabs.render
  w.sourcePanelTabs.render=(...args)=>{adjustments++;return render(...args)}
  const panel=id=>grid.querySelector('[data-panel-id="'+id+'"]')
  const button=(id,s)=>panel(id).querySelector(s)
  const active=()=>d.activeElement
  const key=(n,k)=>n.dispatchEvent(new w.KeyboardEvent('keydown',{key:k,bubbles:true,cancelable:true}))
  function mount(scene='center'){
    grid.replaceChildren()
    const fields=scene==='center'?['files','preview','overview']:['elsewhere']
    fields.forEach((id,i)=>{
      const item=make({id,title:'Sample '+id,type:'fixture',sceneId:scene,
        col:i===2?2:1,row:1,w:scene==='center'?1:2,h:1},i)
      item.getBoundingClientRect=()=>{
        const slot=(activeWidth-18)/2
        if(item.matches(hidden))return rect(0,0,0,0)
        if(item.classList.contains('pi-closed-reflow')){
          const get=k=>parseFloat(item.style.getPropertyValue('--pi-reflow-'+k))
          return rect(get('left')+5,get('top')+5,get('width'),get('height'))
        }
        return rect(i===2?13+slot:5,5,scene==='center'?slot:activeWidth-10,height-10)
      }
    })
  }
  const settle=async()=>{
    await turn()
    for(let i=0;i<6&&frames.size;i++){
      for(const [id,fn] of [...frames])if(frames.delete(id))fn()
      await turn()
    }
    assert.equal(frames.size,0)
    assert.deepEqual(errors,[])
  }
  const resize=async width=>{
    activeWidth=width;w.innerWidth=width
    w.dispatchEvent(new w.Event('resize'))
    for(const s of sizes)s.fn()
    await settle()
  }
  const focusLabel=()=>[active().closest('.panel')?.dataset.panelId||'-',active().dataset.componentTab||active().className||active().tagName]
  const visibleFocus=id=>{
    assert.equal(active().closest('.panel'),panel(id),'focus belongs to the visible replacement')
    assert(active().isConnected&&!active().closest(hidden),'focus must not remain in a hidden group')
    assert.equal(active().tagName,'BUTTON')
    assert(!active().disabled)
  }
  function action(id,s,match){
    const trigger=button(id,s)
    trigger.focus();trigger.click()
    const entry=[...d.querySelectorAll('.pi-menu button')].find(n=>match.test(n.textContent))
    assert(entry&&!entry.disabled,'missing menu action '+match)
    entry.focus();assert.equal(active(),entry);entry.click()
    assert(!d.querySelector('.pi-menu'))
  }
  const scene=section('let sceneRequestVersion','let initialSceneCommit')+section('function runSceneLoadQueue()', 'function updateSidebarScene(')
  const saved=[]
  const load=w.Function('data','persistActiveScene','commitScenario','clearScene','setStatus',
    'let sceneLoadPromise,initialSceneCommit,enterpriseWorkbenchMemory=false;\n'+scene+'\nreturn loadScenario')(
      {scenes:['center','products'].map(id=>({id}))},id=>saved.push(id),s=>{mount(s.id);return true},
      ()=>grid.replaceChildren(),()=>{})
  await load('center');await settle()
  assert.equal(adjustments,1,'one X759 render for the delivered mount')
  assert.equal(button('preview','.pi-close').getAttribute('aria-label'),'关闭面板')
  assert.equal(button('preview',selected).dataset.componentTab,'preview')
  assert(!panel('preview').matches(hidden))
  return {w,d,grid,panel,button,active,key,settle,resize,action,visibleFocus,focusLabel,load,saved,store,zoom,
    renders:()=>adjustments}
}
test('PZ02 direct close keeps keyboard focus on the remaining tab in the same slot',async t=>{
  const f=await setup(t)
  const close=f.button('preview','.pi-close')
  close.focus();close.click()
  assert(f.panel('preview').matches('.pi-closed'))
  t.diagnostic('focus close '+JSON.stringify(f.focusLabel()))
  f.visibleFocus('files')
  await f.settle()
  f.visibleFocus('files')
})
test('PZ02 PZ22 restored tab takes keyboard focus after menu dismissal',async t=>{
  const f=await setup(t)
  f.action('preview','.pi-more',/^关闭面板$/)
  await f.settle()
  assert(f.panel('preview').matches('.pi-closed'))
  f.action('files','.pi-tab-add',/^恢复面板.*preview/)
  await f.settle()
  assert(!f.panel('preview').matches(hidden))
  t.diagnostic('focus restore '+JSON.stringify(f.focusLabel()))
  f.visibleFocus('preview')
})

test('PZ02 menu close and last-tab fallback keep a live keyboard target; the last panel cannot close',async t=>{
  const f=await setup(t,320,1.1)
  f.action('preview','.pi-more',/^关闭面板$/)
  await f.settle()
  f.visibleFocus('files')
  assert.equal(f.active(),f.button('files',selected))
  const close=f.button('files','.pi-close')
  close.focus();close.click()
  await f.settle()
  f.visibleFocus('overview')
  const last=f.button('overview','.pi-close')
  last.focus();last.click()
  assert(!f.panel('overview').matches(hidden))
  assert.equal(f.active(),last)
  assert.match(f.d.querySelector('.pi-toast').textContent,/至少/)
})

test('PZ02 external focus and a rejected popped-out close stay put',async t=>{
  const f=await setup(t,380,1)
  f.w.businessBridge={panelMenuCapabilities:()=>({placement:'popped-out'})}
  const close=f.button('preview','.pi-close')
  close.focus();close.click()
  assert.equal(f.active(),close)
  assert(!f.panel('preview').matches(hidden))
  assert.match(f.d.querySelector('.pi-toast').textContent,/独立窗口/)
  f.w.businessBridge=undefined
  const outside=f.d.getElementById('outside')
  outside.focus()
  close.click();await f.settle()
  assert(f.panel('preview').matches(hidden))
  assert.equal(f.active(),outside)
})

test('PZ03 Escape and keyboard anchor survive re-entry, menu magnification and resize',async t=>{
  const f=await setup(t,376,1.1)
  await f.load('products',true);await f.settle()
  await f.load('center',true);await f.settle()
  const trigger=f.button('preview','.pi-more')
  trigger.getBoundingClientRect=()=>rect(279,45,22,22)
  trigger.focus()
  trigger.dispatchEvent(new f.w.MouseEvent('contextmenu',{bubbles:true,cancelable:true,button:0,clientX:0,clientY:0}))
  const menu=f.d.querySelector('.pi-menu')
  assert(menu.contains(f.active()))
  assert.deepEqual([menu.style.left,menu.style.top],['161px','72px'])
  f.key(f.active(),'Escape')
  assert(!menu.isConnected)
  assert.equal(f.active(),trigger)
  trigger.click();assert(f.d.querySelector('.pi-menu'))
  await f.resize(328)
  assert(!f.d.querySelector('.pi-menu'))
})

test('PZ08 PZ22 delayed scene return preserves the closed set, active tab and one render per mount',async t=>{
  const f=await setup(t,360,1.1)
  const close=f.button('preview','.pi-close')
  close.focus();close.click()
  await f.settle()
  const stored=()=>JSON.parse(f.store.getItem(keys.closed)).center
  assert.deepEqual(stored(),['preview'])
  const pending=Promise.withResolvers()
  f.w.businessBridge={prepareSceneTransition:()=>pending.promise}
  const leaving=f.load('products',true)
  await f.resize(320)
  const plus=f.button('files','.pi-tab-add')
  plus.focus();plus.click()
  assert(f.d.querySelector('.pi-menu').contains(f.active()))
  f.key(f.active(),'Escape')
  assert.equal(f.active(),plus)
  assert.equal(f.d.querySelector('.pi-menu'),null)
  const count=f.renders()
  pending.resolve({ok:true});await leaving;await f.settle()
  assert(!plus.isConnected)
  const outside=f.d.getElementById('outside')
  outside.focus()
  await f.load('center',true);await f.settle()
  assert.equal(f.active(),outside)
  assert.equal(f.renders(),count+2)
  assert.deepEqual(f.saved,['products','center'])
  assert(f.panel('preview').matches('.pi-closed'))
  assert.equal(f.button('files',selected).dataset.componentTab,'files')
  assert.deepEqual(stored(),['preview'])
  f.action('files','.pi-tab-add',/^恢复面板.*preview/)
  await f.settle()
  assert(!f.panel('preview').matches(hidden))
  assert.deepEqual(stored()||[],[])
  assert.equal(f.button('preview',selected).dataset.componentTab,'preview')
  f.visibleFocus('preview')
})
test('PZ08 stale pending scene and canceled preparation do not replace live controls',async t=>{
  const f=await setup(t,326,1.1)
  const gate=Promise.withResolvers()
  f.w.businessBridge={prepareSceneTransition:()=>gate.promise}
  const pending=f.load('products',true)
  const close=f.button('preview','.pi-close')
  close.focus()
  const returned=f.load('center',true)
  gate.resolve({ok:true});await Promise.all([pending,returned]);await f.settle()
  assert.equal(f.active(),close);assert.equal(f.renders(),1)
  f.w.businessBridge.prepareSceneTransition=async()=>({ok:false})
  await f.load('products',true);await f.settle()
  assert.equal(f.active(),close);assert(close.isConnected)
  assert.deepEqual(f.saved,[])
  close.click()
  assert(f.panel('preview').matches('.pi-closed'))
})

test('PZ02 PZ08 narrow header preserves the labeled close action, and arrow switching stays in its own row',async t=>{
  const f=await setup(t,320,1.1)
  const css=staged.get('style.css')
  assert.match(css,/\.panel-header:has\(\.pi-component-tabs\) \.panel-title[^{]*\{display:none\}/)
  assert.match(css,/\.pi-component-tabs\{[^}]*min-width:0;overflow:auto/)
  assert.match(css,/\.panel-controls\{[^}]*flex:0 0 auto/)
  const compact=part(css,'@container (max-width:180px)','@container (max-width:300px)')
  assert.match(compact,/刷新面板[^}]*\.pi-fullscreen\{display:none\}/)
  assert(!compact.includes('pi-close'))
  assert.match(css,/@container \(max-width:300px\)[\s\S]*?\.panel-header\{gap:2px;padding-inline:3px\}/)
  assert.match(css,/\.panel-expand\{width:22px;height:20px\}/)
  const samples=[]
  for(const [width,scale] of [[320,1.1],[360,1],[408,1.1],[480,1],[320,1.1]]){
    f.zoom(scale);await f.resize(width)
    const root=f.d.documentElement.style
    const size=parseFloat(root.getPropertyValue('--ui-control-size'))
    const height=parseFloat(root.getPropertyValue('--ui-panel-header-height'))
    assert.deepEqual([height,size],scale===1?[28,20]:[31,22])
    const p=f.panel('preview')
    const controls=p.querySelector('.panel-controls')
    const close=controls.querySelector('.pi-close')
    assert.equal(controls.lastElementChild,close)
    assert.equal(close.type,'button')
    assert.equal(close.tabIndex,0)
    assert.equal(close.getAttribute('aria-label'),'关闭面板')
    const slot=p.getBoundingClientRect().width
    assert(slot>0&&slot<300)
    // Conservative header budget, including the 2 px panel border, padding,
    // three flex gaps, the expand control and its margin, and the add button.
    const shown=controls.children.length-(slot-2<=180?2:0)
    const residual=slot-2-6-3*2-23-(shown+1)*size
    assert(residual>0&&size<height,'non-scrolling controls must fit the modeled header')
    samples.push([width,scale,slot,residual])
    const current=f.button('preview',selected)
    current.focus();f.key(current,'ArrowLeft')
    f.visibleFocus('files')
    f.key(f.active(),'ArrowRight')
    await f.settle()
    f.visibleFocus('preview')
    close.focus();assert.equal(f.active(),close)
  }
  t.diagnostic('bounds '+JSON.stringify(samples))
})

test('PZ02 the duplicate assistant label and an inert neighboring panel are never focus targets',async t=>{
  const f=await setup(t)
  f.panel('overview').setAttribute('inert','')
  f.button('files','.pi-component-tabs').setAttribute('aria-hidden','true')
  const close=f.button('preview','.pi-close')
  close.focus();close.click()
  f.visibleFocus('files')
  assert.equal(f.active(),f.button('files','.pi-more'))
})

// The existing canvas fixture supplies the same two-node graph and event dispatch.
// Resolve its relative dynamic import at the original test location, with real modules.
const portal=path.resolve(__dirname,'../../../enterprise_portal')
const canvasFile=path.join(portal,'tests/workbench-workflow-interaction.test.mjs')
const canvasTest=readFileSync(canvasFile,'utf8')
const factory=part(canvasTest,'async function loadCanvas(', "test('the startup prompt")
const loadCanvas=vm.compileFunction(factory.replace('await import(', 'await load(')+'\nreturn loadCanvas',
  ['load','assert'])(name=>import(new URL(name,require('node:url').pathToFileURL(canvasFile)).href),assert)

test('PZ08 B04 delayed hidden canvas, toolbar wrap and cancel remain separate from the panel title',async t=>{
  const style=readFileSync(path.join(portal,'static/enterprise_portal/dsh-workflow.css'),'utf8')
  const html=readFileSync(path.join(portal,'templates/enterprise_portal/workbench_workflow_canvas.html'),'utf8')
  assert.match(style,/\.tl-wf-surface\s*\{[^}]*overflow:hidden/)
  assert.match(style,/\.tl-wf-toolbar\s*\{[^}]*flex-wrap:wrap/)
  assert.match(html,/class="tl-wf-toolbar"[\s\S]+class="tl-wf-surface"[\s\S]+class="tl-wf-layer"/)
  let viewportBox
  const c=await loadCanvas(t,undefined,(_root,_layer,_controls,_doc,box)=>{
    viewportBox=box
    Object.assign(box,{width:0,height:0})
  })
  t.mock.timers.enable({apis:['setTimeout']})
  const snapshots=[]
  function check(top,w,h){
    const [dx,dy,scale]=c.transform()
    const entry=c.layer.children[0]
    const y=top+dy+parseFloat(entry.style.top)*scale
    assert(Number.isFinite(y)&&y>=top&&y<top+h,'entry title starts inside the modeled surface')
    snapshots.push([w,h,top,Math.round(y)])
  }
  for(const [top,w,h] of [[124,470,228],[170,328,148],[186,296,118],[122,520,252]]){
    viewportBox.top=top
    c.viewport.resize(w,h)
    check(top,w,h)
    t.mock.timers.tick(120)
    check(top,w,h)
    if(w===470)continue // Leave the first automatic wrap untouched.
    const entry=c.layer.children[0]
    entry.emit('keydown',{key:'F10',shiftKey:true})
    const edit=c.doc.activeElement
    edit.emit('click')
    assert(c.editor.open)
    c.cancel.focus()
    c.editor.emit('keydown',{key:'Escape',isComposing:true})
    assert(c.editor.open)
    c.editor.emit('keydown',{key:'Escape'})
    assert(!c.editor.open)
    assert.equal(c.doc.activeElement,entry)
    assert.equal(c.frames.size,0)
  }
  assert.equal(fetch.mock.callCount(),0)
  t.diagnostic('canvas '+JSON.stringify(snapshots))
})

test('PZ02 PZ22 an optional assistant tab reopens with the scene and can close or cancel at enlarged scale',async t=>{
  const f=await setup(t,320,1.1)
  const closed=[],mounted=[]
  f.w.enterpriseWorkbench={closeAssistantTab:id=>closed.push(id)}
  f.w.enterprisePanelRenderers={'enterprise-surface':panel=>{mounted.push(panel.surfaceId);return ()=>{}}}
  f.w.Function(section('const make = (tag','function chip(')+
    '\n;'+readFileSync(path.resolve(__dirname,'../enterprise-dsh/assistant-tabs.js'),'utf8'))()
  const base={id:'center/base',roleId:'fixed',label:'Sample overview'}
  const extra={id:'center/extra',roleId:'extra',label:'Sample helper'}
  const attach=()=>f.w.enterprisePanelRenderers['enterprise-assistant-tabs'](
    {fixedAssistant:base,optionalAssistants:[extra]},f.button('overview','.panel-content'))
  let dispose=attach()
  const open=()=>{
    const trigger=f.button('overview','.pi-tab-add')
    trigger.getBoundingClientRect=()=>rect(232,74,22,22)
    trigger.focus();f.w.enterpriseAssistantTabs.open(f.panel('overview'),trigger)
    assert(f.d.querySelector('.business-assistant-menu').contains(f.active()))
    return trigger
  }
  const add=open()
  f.key(f.active(),'Escape')
  assert.equal(f.active(),add)
  assert(!f.d.querySelector('.business-assistant-menu'))
  open();f.active().click()
  await f.settle()
  assert.equal(f.active().dataset.assistantTabRole,'extra')
  dispose('scene-change')
  await f.load('products',true);await f.settle()
  await f.load('center',true);await f.settle()
  dispose=attach();await f.settle()
  const close=f.button('overview','.business-assistant-tab-close')
  assert.equal(close.getAttribute('aria-label'),'关闭Sample helper')
  assert.equal(close.tabIndex,0)
  close.focus();assert.equal(f.active(),close)
  close.click();await f.settle()
  assert.equal(f.active().dataset.assistantFixed,'true')
  assert.equal(f.active().getAttribute('aria-selected'),'true')
  assert(!f.button('overview','.business-assistant-tab-close'))
  assert.deepEqual(closed,[extra.id])
  assert.deepEqual(mounted,[base.id,extra.id,extra.id,base.id])
  dispose('scene-change')
})
