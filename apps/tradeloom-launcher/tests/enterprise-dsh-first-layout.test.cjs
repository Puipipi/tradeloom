'use strict'
// Count synchronous work and pending callbacks. No wall-clock threshold or native paint claim.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const { setImmediate: turn } = require('node:timers/promises')
const joined = fs.readFileSync(path.join(__dirname,'enterprise-dsh-transition-guest.test.cjs'),'utf8')
const prefix = joined.slice(0,joined.indexOf('async function workflow(t)'))
assert(prefix.includes('const start =') && prefix.length < joined.length)
const { start, staged, rect, noop, id } = vm.compileFunction(prefix +
  '\nreturn {start,staged,rect,noop,id}', ['require','__dirname'])(require,__dirname)
const panelCode = fs.readFileSync(require.resolve('../enterprise-dsh/panel-renderers.js'),'utf8')
const main = 'workflow-main', chat = 'workflow-chat', names = [main,'workflow-plan','workflow-runs','files','preview',chat]
const groups = [main,'files','preview',chat].map(slot=>({slot,active:slot,tabs:slot===main?names.slice(0,3):[slot]}))
const dock = {x:613,y:573,width:600,height:240}, small = {x:413,y:378,width:400,height:135}

async function fixture(t, parsing = false) {
  const host=await start(t)
  const counts={renders:0,queries:0,gridRects:0,panelRects:0,reflowWrites:0,trackWrites:0,storage:0,
    deliveries:0,frames:0,tabFrames:0,tabRects:0,detachedRects:0,placements:0,attachments:0,bounds:0,redraws:0}
  const snapshot=()=>({...counts,opens:host.counts()[0]})
  const delta=prior=>Object.fromEntries(Object.entries(snapshot()).map(([k,v])=>[k,v-prior[k]]))
  const pending=new Map(), tabs=new Map(), timers=new Map(), mutations=new Set(), sizes=new Set(), placements=[]
  let seq=0, width=1218, height=818, panels=[], dispose, view, guest
  const contentView=host.win.contentView, attach=contentView.addChildView
  contentView.addChildView=v=>{
    counts.attachments++
    if(!view) {
      view=v
      const setBounds=v.setBounds.bind(v)
      v.setBounds=box=>{counts.bounds++; setBounds(box)}
      v.webContents.invalidate=()=>{counts.redraws++}
    }
    assert.equal(view,v,'retained guest identity')
    return attach(v)
  }
  const window=new EventTarget(), document=new EventTarget()
  function changed(target, addedNodes=[], removedNodes=[], attributeName) {
    for(const m of mutations) for(const [root,options] of m.targets) {
      if(attributeName ? !options.attributeFilter?.includes(attributeName) : !options.childList)continue
      let p=target
      if(options.subtree)while(p && p!==root)p=p.parentElement
      if(p!==root)continue
      m.records.push({target,addedNodes,removedNodes,attributeName})
      break
    }
  }
  class MutationObserver {
    targets=new Map();records=[]
    constructor(fn){this.fn=fn;mutations.add(this)}
    observe(target,options){this.targets.set(target,options)}
    disconnect(){mutations.delete(this);this.records=[]}
  }
  class ResizeObserver {
    constructor(fn){this.fn=fn;sizes.add(this)}
    observe(){} disconnect(){sizes.delete(this)}
  }
  function flush() {
    for(let pass=0;pass<12;pass++) {
      const batch=[...mutations].filter(m=>m.records.length)
      if(!batch.length)return
      for(const m of batch) {
        if(m.targets.has(document.body)&&m.targets.size===1)counts.deliveries++
        m.fn(m.records.splice(0))
      }
    }
    assert.fail('mutation delivery did not settle')
  }
  function node(tag='div') {
    const e=new EventTarget(), classes=new Set(), attrs={}
    const toggle=(name,on)=>{
      if(classes.has(name)===!!on)return
      if(on)classes.add(name);else classes.delete(name)
      changed(e,[],[],'class')
    }
    Object.assign(e,{nodeType:1,dataset:{},children:[],tagName:tag,hidden:false,scrollLeft:0,
      style:{getPropertyValue:k=>e.style[k]||'',setProperty(k,v){
        if(k==='--pi-reflow-width')counts.reflowWrites++
        e.style[k]=v
      }},
      classList:{contains:k=>classes.has(k),toggle,add:(...ks)=>ks.forEach(k=>toggle(k,true)),
        remove:(...ks)=>ks.forEach(k=>toggle(k,false))},
      setAttribute(k,v){attrs[k]=String(v)},getAttribute:k=>attrs[k]??null,removeAttribute:k=>delete attrs[k],
      matches:s=>s==='.panel'&&classes.has('panel'),
      closest:s=>s==='#grid'?grid:null,
      getBoundingClientRect(){
        counts.tabRects++
        if(!e.isConnected)counts.detachedRects++
        return rect(tag==='button'?12:0,0,80,20)
      },
      querySelector:s=>s==='[aria-selected="true"]'?e.children.find(c=>c.getAttribute('aria-selected')==='true')
        :s.endsWith('.panel-header')?e.header:s.endsWith('.panel-controls')?e.controls:null,
      querySelectorAll(s){
        if(s===':scope > .panel'){counts.queries++;return e.children.filter(c=>c.matches?.('.panel'))}
        if(s!=='.panel')return []
        return e.children.flatMap(c=>[...(c.matches?.(s)?[c]:[]),...(c.querySelectorAll?.(s)||[])])
      },
      append(...children){
        for(const c of children){c.parentElement=c.parentNode=e;e.children.push(c)}
        changed(e,children)
      },
      insertBefore(child,anchor){if(anchor)anchor.before(child);else e.append(child)},
      before(child){
        const p=e.parentElement
        child.parentNode=child.parentElement=p
        p.children.splice(p.children.indexOf(e),0,child)
        changed(p,[child])
      },
      replaceChildren(...children){
        const old=e.children.splice(0)
        for(const c of old)c.parentElement=c.parentNode=null
        if(old.length)changed(e,[],old)
        if(children.length)e.append(...children)
      },
      remove(){
        const p=e.parentElement
        if(p){p.children.splice(p.children.indexOf(e),1);e.parentElement=null;changed(p,[],[e])}
      },
    })
    Object.defineProperty(e,'isConnected',{get:()=>e===body || !!e.parentElement?.isConnected})
    Object.defineProperty(e,'className',{set:v=>v.split(' ').forEach(k=>toggle(k,true)),get:()=>[...classes].join(' ')})
    return e
  }
  const body=node(),grid=node()
  body.append(grid)
  for(const prop of ['gridTemplateColumns','gridTemplateRows']){
    let value=''
    Object.defineProperty(grid.style,prop,{get:()=>value,set:v=>{counts.trackWrites++;value=v}})
  }
  for(const k of ['clientWidth','offsetWidth','clientHeight','offsetHeight'])
    Object.defineProperty(grid,k,{get:()=>k.endsWith('Width')?width:height})
  grid.getBoundingClientRect=()=>{counts.gridRects++;return rect(0,0,width,height)}
  Object.assign(document,{body,readyState:parsing?'loading':'complete',documentElement:node(),
    createElement:node,getElementById:k=>k==='grid'?grid:null,querySelector:()=>null,
    querySelectorAll:s=>body.querySelectorAll(s)})
  let saved=null
  const storage={getItem(k){
    counts.storage++
    if(k==='uiScenePanelTabs:v1')return saved
    return k==='uiGridTrackWeights:v1' ? JSON.stringify({version:1,scenes:{
      pinwheel:{columns:[1,2,1],rows:[2,1,1]},
    }}) : null
  },setItem(k,v){if(k==='uiScenePanelTabs:v1')saved=v}}
  window.localStorage=storage
  window.enterpriseWorkbench={onAssistantPlacement:()=>noop,onPanelUnavailable:()=>noop,assistantPlacement:async()=>'docked',
    placePanel(...args){counts.placements++;placements.push(args);host.send('place',args)},
    removePanel(...args){host.send('remove',...args)}}
  const env={window,document,localStorage:storage,Node:{ELEMENT_NODE:1},MutationObserver,ResizeObserver,
    getComputedStyle:e=>({columnGap:'8px',rowGap:'8px',display:'block',visibility:'visible',
      ...e.style,getPropertyValue:k=>k.startsWith('padding-')?'5px':'0px'}),
    createReplicaIcon:()=>node(),el:()=>node(),CustomEvent,
    requestAnimationFrame(fn){pending.set(++seq,fn);return seq},cancelAnimationFrame:key=>pending.delete(key),
    setTimeout(fn,ms){timers.set(++seq,{fn,ms});return seq},clearTimeout:key=>timers.delete(key)}
  vm.runInNewContext(panelCode,env)
  vm.runInNewContext(staged.get('panel-tabs.js'),{...env,
    requestAnimationFrame(fn){tabs.set(++seq,fn);return seq},cancelAnimationFrame:key=>tabs.delete(key)})
  const render=window.sourcePanelTabs.render
  window.sourcePanelTabs.render=(...args)=>{counts.renders++;return render(...args)}
  vm.runInNewContext(staged.get('panel-interactions.js'),env)
  function mount(hidden=false,batch=false) {
    host.send('active-local-scene','agent-center')
    panels=names.map((name,i)=>{
      const p=node(), c=node()
      p.className='panel'
      const [col,row,w,h]=[[1,1,2,3],[3,1,1,3],[3,1,1,3],[4,1,1,3],[1,4,2,1],[3,4,2,1]][i]
      Object.assign(p.dataset,{sceneId:'agent-center',panelId:name,col,row,w,h})
      p.__meta={sceneId:'agent-center',id:name,col,row,w,h}
      p.header=node();p.controls=p.header.controls=c;p.header.append(c);p.append(p.header)
      p.getBoundingClientRect=()=>{
        counts.panelRects++
        if(!width||!height||p.hidden)return rect(0,0,0,0)
        if(!p.classList.contains('pi-closed-reflow'))return rect(5+(col-1)*300,5+(row-1)*200,w*300,h*200)
        const value=k=>parseFloat(p.style['--pi-reflow-'+k])
        return rect(5+value('left'),5+value('top'),value('width'),value('height'))
      }
      return p
    })
    // Multiple synchronous appends, one native mutation delivery.
    if(batch){grid.remove();body.append(grid);grid.append(...panels)}
    else for(const p of panels)grid.append(p)
    const owner=panels.at(-1), content=node()
    owner.hidden=hidden
    owner.append(content)
    content.getBoundingClientRect=()=>{
      const r=owner.getBoundingClientRect()
      return rect(r.left,r.top+40,r.width,Math.max(0,r.height-40))
    }
    dispose=window.enterprisePanelRenderers['enterprise-surface']({surfaceId:id,type:'chat',assistantPopout:true},content)
  }
  function frame() {
    flush()
    assert(pending.size<=1,'one outstanding placement per guest')
    for(const [key,fn] of [...tabs,...pending].sort(([a],[b])=>a-b)){
      if(tabs.delete(key)){counts.tabFrames++;fn()}
      else if(pending.delete(key)){counts.frames++;fn()}
    }
    flush()
    assert.equal(pending.size+tabs.size,0)
  }
  function resize(w,h,fromWindow=true){
    width=w;height=h
    if(fromWindow)window.dispatchEvent(new Event('resize'))
    for(const r of sizes)r.fn()
  }
  function leave() {
    host.send('active-local-scene','products')
    dispose('scene-change')
    grid.replaceChildren();panels=[];flush()
    assert.deepEqual([pending.size,timers.size,mutations.size,sizes.size],[0,0,2,1],'only shell observers remain')
  }
  async function ready(box){
    await turn()
    if(!guest){
      assert(view && !view.visible,'first mount waits for acknowledgement')
      guest=await host.connect()
    }
    assert(view.visible)
    assert.deepEqual(view.bounds,box)
    guest.key(true)
    assert.deepEqual(JSON.parse(saved)['agent-center'],groups)
    for(const panel of panels){
      assert.equal(panel.controls.children.filter(c=>c.classList.contains('pi-fullscreen')).length,1)
      const bars=panel.header.children.filter(c=>c.classList.contains('pi-component-tabs'))
      assert.equal(bars.length,1)
      const selected=groups.some(g=>g.active===panel.dataset.panelId)
      assert.equal(panel.getAttribute('aria-hidden'),String(!selected))
      assert.equal(bars[0].scrollLeft,selected?12:0)
    }
  }
  return {counts,snapshot,delta,mount,flush,frame,resize,ready,leave,placements,
    pinwheel(){
      delete window.sourcePanelTabs
      grid.style['--cols']='3';grid.style['--rows']='3'
      const cells=[[1,1,2,1],[3,1,1,2],[2,3,2,1],[1,2,1,2],[2,2,1,1]]
      cells.forEach(([col,row,w,h],index)=>{
        const item=node()
        item.className='panel'
        item.dataset={col,row,w,h,panelId:'cell-'+index,sceneId:'pinwheel'}
        item.getBoundingClientRect=()=>rect(5+(col-1)*400,5+(row-1)*260,w*400-8,h*260-8)
        grid.append(item)
      })
    },
    handles:()=>grid.children.find(c=>c.classList.contains('pi-resize-layer'))?.children,
    tracks:()=>[grid.style.gridTemplateColumns,grid.style.gridTemplateRows],
    parsed(){document.readyState='interactive';document.dispatchEvent(new Event('DOMContentLoaded'))},
    reveal(){const owner=panels.at(-1);owner.hidden=false;changed(owner,[],[],'hidden')},
    noise(n){for(let i=0;i<n;i++)panels[0].append(node())},
    queued:()=>[pending.size,timers.size,mutations.size,sizes.size],
    tabQueue:()=>tabs.size,
    invisible(){assert(!view?.visible);guest?.key(false)},
  }
}
function record(t,step,values){t.diagnostic(step+' '+JSON.stringify(values))}

test('first layout during parsing waits for the tab projection and one guest acknowledgement',async t=>{
  const f=await fixture(t,true)
  f.mount();f.flush();f.frame()
  assert.deepEqual(f.queued(),[0,1,1,1],'loading message armed, no pre-parse surface frame')
  assert.deepEqual(f.placements,[])
  assert.equal(f.snapshot().opens,0)
  f.parsed();f.frame();await f.ready(dock)
  record(t,'parsed',f.snapshot())
  assert.deepEqual([f.counts.renders,f.counts.placements,f.snapshot().opens,f.counts.redraws],[1,1,1,1])
  f.leave()
})

test('one cold six-panel delivery installs all controls without repeating global layout',async t=>{
  const f=await fixture(t)
  const before=f.snapshot()
  f.mount();f.flush()
  assert.deepEqual(f.queued(),[1,1,3,2],'one placement and one loading timer, plus the surface and grid observers')
  assert.equal(f.tabQueue(),4,'one selected-tab adjustment per visible group')
  f.frame();await f.ready(dock)
  const work=f.delta(before)
  record(t,'cold',work)
  assert.deepEqual([work.placements,work.opens,work.redraws],[1,1,1])
  assert.deepEqual([work.tabFrames,work.tabRects,work.detachedRects],[4,8,0])
  assert.equal(work.renders,1,'one tab render per mount')
  f.leave()
})

test('unrelated child bursts cannot replay panel layout or redraw a ready guest',async t=>{
  const f=await fixture(t)
  f.mount();f.frame();await f.ready(dock)
  const before=f.snapshot()
  f.noise(24);f.frame();await f.ready(dock)
  const work=f.delta(before)
  record(t,'content',work)
  assert.deepEqual([work.renders,work.gridRects,work.placements,work.opens,work.redraws],[0,0,0,0,0])
  f.leave()
})

test('hidden startup and repeated resize notifications do not prepare or redraw twice',async t=>{
  const f=await fixture(t)
  f.mount(true);f.frame();await turn()
  f.invisible()
  record(t,'hidden',f.snapshot())
  assert.deepEqual([f.placements[0][1],f.snapshot().opens,f.counts.redraws],[null,0,0])
  const initial=f.snapshot()
  f.reveal();f.resize(1218,818,false);f.frame();await f.ready(dock)
  record(t,'reveal',f.delta(initial))
  const before=f.snapshot()
  for(let i=0;i<5;i++)f.resize(1218,818,false)
  f.frame();await f.ready(dock)
  record(t,'same-size',f.delta(before))
  assert.deepEqual([f.delta(before).frames,f.delta(before).attachments,f.delta(before).bounds],[1,0,0])
  assert.deepEqual([f.counts.placements,f.snapshot().opens,f.counts.redraws],[2,1,1])
  f.leave()
})

test('empty scene resize between departure and return keeps the shell ready',async t=>{
  const f=await fixture(t)
  f.mount();f.frame();await f.ready(dock)
  f.leave()
  assert.doesNotThrow(()=>f.resize(818,518,false))
  f.mount();f.frame();await f.ready(small)
  assert.equal(f.snapshot().opens,1)
  f.leave()
})

test('zero size and re-entry separate relayout, placement, retained preparation and reveal',async t=>{
  const f=await fixture(t)
  f.resize(0,0,false);f.mount();f.frame();await turn();f.invisible()
  assert.equal(f.snapshot().opens,0)
  f.resize(818,518);f.frame();await f.ready(small)
  f.resize(0,0);f.frame();f.invisible()
  f.resize(1218,818);f.frame();await f.ready(dock)
  const initial=f.snapshot()
  record(t,'size-reopen',initial)
  assert.deepEqual([initial.opens,initial.attachments,initial.placements,initial.redraws],[1,1,4,2])
  const samples=[]
  for(let i=0;i<8;i++) {
    f.leave()
    const start=performance.now()
    f.mount(); f.frame()
    samples.push(performance.now()-start)
    await f.ready(dock)
  }
  const work=f.delta(initial)
  record(t,'eight-returns',work)
  record(t,'sync-js-ms',samples.map(v=>Number(v.toFixed(3))))
  assert.deepEqual([work.opens,work.placements,work.redraws,work.renders],[0,8,8,8])
  assert.deepEqual([work.attachments,work.frames,work.tabFrames,work.detachedRects],[8,8,32,0])
  f.leave()
})

test('an unsplit pinwheel writes grid columns and rows once before first layout',async t=>{
  const f=await fixture(t,true)
  f.pinwheel();f.parsed();f.flush()
  record(t,'pinwheel',f.snapshot())
  assert(f.handles().length>0,'fallback handles are available')
  assert.deepEqual(f.tracks(),['minmax(0, 0.75fr) minmax(0, 1.5fr) minmax(0, 0.75fr)',
    'minmax(0, 1.5fr) minmax(0, 0.75fr) minmax(0, 0.75fr)'])
  const before=f.handles().map(h=>h.style.left)
  f.resize(818,518,false)
  assert.notDeepEqual(f.handles().map(h=>h.style.left),before,'resize repositions the existing handles')
  assert.equal(f.counts.trackWrites,2,'one column write, one row write')
  assert.equal(f.snapshot().opens,0)
})

test('departure before the first frame stops detached tab measurements and guest work',async t=>{
  const f=await fixture(t)
  f.mount(false,true);f.flush()
  assert.deepEqual(f.queued(),[1,1,3,2])
  f.leave()
  record(t,'aborted-queues',{surface:f.queued(),tabs:f.tabQueue()})
  f.frame();await turn()
  record(t,'aborted',f.snapshot())
  assert.equal(f.snapshot().opens,0)
  assert.deepEqual(f.placements,[])
  assert.equal(f.counts.detachedRects,0,'do not measure tab bars removed before their first frame')
})

test('nested root and panel insertions settle once on immediate return',async t=>{
  const f=await fixture(t)
  f.mount(false,true);f.flush();f.leave()
  const start=f.snapshot()
  f.mount(false,true);f.frame();await f.ready(dock)
  const work=f.delta(start)
  record(t,'nested-return',work)
  assert.deepEqual([work.renders,work.placements,work.opens,work.redraws],[1,1,1,1])
  assert.equal(work.detachedRects,0)
  f.leave()
})
