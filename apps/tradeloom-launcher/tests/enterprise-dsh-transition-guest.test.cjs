'use strict'
// Join the X748 host and UI doubles only at their public IPC and event boundaries.
// No production module is rewritten. Staging writes JavaScript to a Map.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm')
const { setImmediate: turn } = require('node:timers/promises')
const dir = path.resolve(__dirname, '../enterprise-dsh')
const text = f => fs.readFileSync(f, 'utf8')
function section(src, a, b) {
  const i = src.indexOf(a), j = src.indexOf(b, i + 1)
  assert(i >= 0 && j > i, a)
  return src.slice(i, j)
}
function once(src, a, b) {
  assert.equal(src.split(a).length, 2, a)
  return src.replace(a, () => b)
}
function stage() {
  const original = path.resolve(dir, '../stage5-source06/asar/renderer/source-shell')
  const scratch = path.join(original, 'virtual-test-output'), out = new Map()
  const virtual = {
    mkdirSync() {}, copyFileSync() {}, cpSync() {},
    readFileSync(f) { return text(f.startsWith(scratch) ? path.join(original, path.relative(scratch, f)) : f) },
    writeFileSync(f, v) { assert(f.startsWith(scratch)); out.set(path.basename(f), v) },
    appendFileSync(f, v) { this.writeFileSync(f, out.get(path.basename(f)) + v) },
  }
  virtual.appendFileSync = virtual.appendFileSync.bind(virtual)
  const mod = {}
  const use = id => id === 'node:fs' ? virtual : id.startsWith('.') ? require(path.join(dir, id)) : require(id)
  vm.compileFunction(text(path.join(dir, 'stage-renderer.cjs')), ['module', 'require', '__dirname'])(mod, use, dir)
  mod.exports.stageRenderer(scratch)
  return out
}
const staged = stage()
const transition = section(staged.get('renderer.js'), 'function commitScenario(scene)', '  // Advance the bridge generation')
assert(transition.indexOf('activateLocalScene') > 0 && transition.indexOf('activateLocalScene') < transition.indexOf('clearScene('))
// The extracted function normally closes over the renderer's normalized scene list.
const sceneData = (...ids) => ({ scenes: ids.map(id => ({ id })) })
const leave = vm.compileFunction('let currentTab = "agent-center", activePanelDragCancel\n' + transition +
  '\n}\ncommitScenario({id:"products"})', ['window','clearScene','data'])

test('departure checks outgoing focus only when the active scene has been removed', () => {
  for (const retained of [true, false]) {
    const calls = []
    const window = {
      document: { activeElement: { closest() { calls.push('focus check'); return null } } },
      enterpriseWorkbench: { activateLocalScene(id) { calls.push(id) } },
    }
    leave(window, () => calls.push('clear'), retained ? sceneData('agent-center', 'products') : sceneData('products'))
    assert.deepEqual(calls, retained ? ['products', 'clear'] : ['focus check', 'products', 'clear'])
  }
})

// Keep the existing test setup for real host, guest, shortcut dispatcher and synthetic session.
const keyboard = path.join(__dirname, 'enterprise-dsh-scene-input.test.cjs')
const speed = text(keyboard)
const prepare = speed.slice(0, speed.indexOf("test('a distinct committed scene"))
const setup = section(speed,'  let invalidations = 0', '  const product = ')
const input = section(speed,'  const [view] = win.views', "  await t.test('registered shortcuts")
  .replace('unexpected shortcut delivery to Product','unexpected shortcut delivery to workflow guest')
const start = vm.compileFunction(prepare + String.raw`
  Window.prototype.getContentBounds = () => ({width:1510,height:890})
  View.prototype.setBounds = function (b) { this.bounds = { ...b } }
  return async t => {
    SETUP
    return { win, send, counts: () => [opens,invalidations,disconnects],
      gate() { policyGate = Promise.withResolvers(); return policyGate.resolve },
      async connect() {
        await turn()
        INPUT
        await ask('native-surface-mounted', await ask('native-surface-descriptor'))
        return {view, guest, key, up, down, press, get sent() { return forwarded }}
      }
    }
  }
`.replace('SETUP',setup).replace('INPUT',input),['require','__dirname','__filename'])(require,__dirname,keyboard)

// Instrument just the test double, exposing its clock and lifecycle. This is a lower-right assistant.
const ui = text(path.join(__dirname, 'enterprise-dsh-panel-handoff.test.cjs'))
let shell = ui.slice(0,ui.indexOf("test('X620 column"))
shell = once(shell, 'const dock = { left: 5, top: 83, width: 1119, height: 516 }',
  'const dock = { left: 759, top: 607, width: 746, height: 278 }')
shell = once(shell,"panelId: 'workflow-main'","panelId: 'workflow-chat'")
shell = once(shell,'const code = [', "const code = [part(ui, 'const eligibleHeader =', 'function announce('), " +
  "part(ui, 'function onDoubleClick(', 'function onContextMenu('),")
shell = once(shell,'frame, advance, settle, check, tall: exp.click',
  'env, api, panel, fullButton: full, frames, timers, slots, watchers, proofs, notify, frame, advance, settle, check, tall: exp.click')
const createPanel = vm.compileFunction(shell + '\nreturn fixture', ['require','__dirname'])(
  id => id === 'node:fs' ? {readFileSync: f => staged.get(path.basename(f))} : require(id), __dirname)

const id = 'agent-center/native-chat', noop = () => {}
const rect = (left, top, width, height) => ({ left,top,width,height,right:left+width,bottom:top+height })
const element = () => Object.assign(new EventTarget(), { isConnected:true, setAttribute:noop, append:noop,
  replaceChildren:noop, remove() { this.isConnected=false } })
const dock = {x:759,y:647,width:746,height:238}
const tall = {x:759,y:123,width:746,height:762}
const full = {x:0,y:118,width:1510,height:772}

async function workflow(t) {
  const host = await start(t)
  const context = vm.createContext({ window:{} })
  vm.runInContext(text(path.join(dir,'panel-renderers.js')),context)
  const render = context.window.enterprisePanelRenderers['enterprise-surface']
  const placements = [], removed = [], announcements = []
  let keys, scene
  function mount(options) {
    const f = createPanel(options), {env,panel} = f, {document,window,grid} = env
    const blockers = [], mask = {hidden:true}, sizes = new Set(), subscriptions = new Set()
    const listen = fn => { subscriptions.add(fn); return () => subscriptions.delete(fn) }
    const measure = panel.getBoundingClientRect.bind(panel)
    panel.getBoundingClientRect = () => {
      const b = measure()
      const height = String(panel.style.height).startsWith('calc(')
      return rect(b.left,height ? 83 : b.top,b.width,height ? 802 : b.height)
    }
    panel.querySelector = selector => selector === '.pi-fullscreen' ? f.fullButton : {append:noop}
    // Follow the real resize dispatcher up to the projected layout boundary.
    const measured=[]
    grid.classList={contains:()=>true,add:noop}
    env.updateResizeHandles=vm.runInNewContext(section(staged.get('panel-interactions.js'),
      'function updateResizeHandles(', 'function positionResizeHandles(')+';updateResizeHandles', {
        document, activeTreeResize:null, resizeLayer:{parentElement:grid},
        sceneGridInfo:gridNode=>{assert.equal(gridNode,grid);return {sceneId:scene}},
        updateClosedProjectionHandles:(target,info)=>{measured.push(info.sceneId);return true},
      })
    function header() {
      const head={closest:q=>q==='.panel-header'?head:q==='.panel'?panel:null}
      env.onDoubleClick({target:head,preventDefault:noop,stopPropagation:noop})
    }
    const events = new EventTarget()
    grid.addEventListener = events.addEventListener.bind(events)
    grid.removeEventListener = events.removeEventListener.bind(events)
    document.readyState = 'complete'
    document.getElementById = name => name === 'modal-mask' ? mask : name === 'grid' ? grid : null
    document.querySelector = () => null
    document.querySelectorAll = selector => selector.includes('#grid') ?
      [panel,...blockers].filter(p=>p.classList.contains('panel-expanded')||p.classList.contains('pi-maximized')) : []
    const surface = Object.assign(element(),{parentElement:panel,getBoundingClientRect() {
      const r=panel.getBoundingClientRect()
      return rect(r.left,r.top+40,r.width,r.height-40)
    }})
    window.enterpriseWorkbench = {
      onAssistantPlacement:listen, onPanelUnavailable:listen, assistantPlacement:async ()=>'docked',
      placePanel(...args) { placements.push(args); host.send('place',args) },
      removePanel(...args) { removed.push(args); host.send('remove',...args) },
      activateLocalScene(name) {
        scene=name; announcements.push(name); host.send('active-local-scene',name)
        assert(!keys.view.visible,'announcement must park before removal')
        keys.key(false)
      },
    }
    Object.assign(context,{window,document,el:element,
      requestAnimationFrame:env.requestAnimationFrame,cancelAnimationFrame:env.cancelAnimationFrame,
      setTimeout:env.setTimeout,clearTimeout:env.clearTimeout,
      MutationObserver:env.MutationObserver, ResizeObserver:class {
        constructor(fn){this.fn=fn;sizes.add(this)} observe(){} disconnect(){sizes.delete(this)}
      },
      getComputedStyle:p=>({display:'block',visibility:'visible',...p.style})})
    scene='agent-center'
    host.send('active-local-scene',scene)
    const dispose=render({surfaceId:id,type:'chat',assistantPopout:true},surface)
    env.cleanups.set(panel,dispose)
    function draw() {
      for (const watcher of sizes) watcher.fn()
      f.frame()
    }
    draw()
    const generation=dispose.placedGeneration()
    assert(generation>0)
    function hit(x,y) {
      const v=keys.view, b=v.bounds
      return Boolean(host.win.views.has(v)&&v.visible&&b&&x>=b.x&&y>=b.y&&x<b.x+b.width&&y<b.y+b.height)
    }
    function verify(expected) {
      assert.equal(Boolean(keys.view.visible && host.win.views.has(keys.view)),!!expected,'guest visibility')
      if (expected) {
        assert.deepEqual(keys.view.bounds,expected)
        const {x,y,width:w,height:h}=expected
        assert(hit(x,y) && hit(x+w-1,y+h-1))
        assert(!hit(x-1,y) && !hit(x,y-1) && !hit(x+w,y) && !hit(x,y+h),'half-open edges and header')
      } else assert(!hit(800,700) && !hit(800,150))
    }
    function exit(checkQueued=false) {
      leave(window,env.cleanups.size ? f.api.clearScene : assert.fail,sceneData('agent-center', 'products'))
      f.notify([], [panel])
      assert.deepEqual(removed.at(-1),[id,'scene-change',generation])
      verify(null)
      if (checkQueued) {
        assert.equal(scene,'products')
        const afterDeparture=measured.length
        f.frame()
        assert.deepEqual(measured.slice(afterDeparture),[],'old header action must not remeasure the next scene')
      }
      assert.deepEqual([f.frames.size,f.timers.size,f.slots.size,f.proofs.size,sizes.size,subscriptions.size,f.watchers.size],
        [0,0,0,0,0,0,2],'only the two document observers may remain')
      f.quiet()
      const count=placements.length
      f.end(); f.settle(); window.dispatchEvent(new Event('resize')); f.frame()
      assert.equal(placements.length,count,'no stale placement')
    }
    return {...f,draw,exit,verify,hit,mask,blockers,generation,header,updates:()=>measured.length}
  }
  const p=mount()
  keys=await host.connect()
  t.after(()=>t.diagnostic('Workflow forwards='+keys.sent+' placements='+placements.length+
    ' removals='+removed.length+' scene announcements='+announcements.length))
  p.verify(dock); keys.key(true)
  return {host,p,keys,mount,placements,removed,announcements}
}

test('real mounted guest follows fullscreen, reversed height, exposed edges and modal',async t=>{
  const {p,keys}=await workflow(t)
  await p.full(); p.draw(); p.verify(full); keys.key(true)
  p.advance(45); p.tall(); p.draw(); p.verify(dock)
  p.end(); p.advance(0); p.draw(); p.draw(); p.draw()
  p.verify(tall); keys.key(true)
  assert(!p.hit(758,200) && p.hit(759,200))
  let edge=759
  p.blockers.push({classList:{contains:k=>k==='panel-expanded'},style:{zIndex:20000},
    getBoundingClientRect:()=>rect(5,83,edge-5,802)})
  p.draw(); p.verify(tall)
  edge+=.25; p.draw(); p.verify(null); keys.key(false)
  p.blockers.length=0; p.draw(); p.verify(tall)
  p.mask.hidden=false; p.draw(); p.verify(null); keys.key(false)
  p.mask.hidden=true; p.draw(); p.verify(tall); keys.key(true)
  p.tall(); p.advance(331); p.draw(); p.verify(dock)
  p.exit()
})

test('blur, non-main focus and refocus gate the real shortcut dispatcher',async t=>{
  const {p,keys}=await workflow(t)
  const {guest}=keys
  let focus=true
  guest.isFocused=()=>focus
  keys.down(false,{code:'KeyD'})
  focus=false; guest.emit('blur')
  keys.key(false); p.verify(dock)
  focus=true; guest.emit('focus')
  keys.key(false,{code:'KeyF'}); keys.up('KeyD')
  guest.focusedFrame={}; keys.key(false)
  guest.focusedFrame=guest.mainFrame; keys.key(true)
  keys.down(false,{code:'KeyD'}); keys.key(true,{code:'KeyF'}); keys.up('KeyD')
  p.exit()
})

test('cover without blur cannot complete a chord after the guest returns',async t=>{
  const {p,keys}=await workflow(t)
  keys.down(false,{code:'KeyD'})
  p.mask.hidden=false; p.draw(); p.verify(null)
  p.mask.hidden=true; p.draw(); p.verify(dock)
  keys.key(false,{code:'KeyF'}); keys.up('KeyD'); keys.key(true)
  p.exit()
})

test('departure during restore retires the outgoing panel before same-ID return',async t=>{
  const {host,keys,mount,p,placements,removed,announcements}=await workflow(t)
  let current=p
  for(const phase of ['opening','fullscreen','restoring','queued','extending','folding']) {
    const old=current, prior=old.generation
    await old.full()
    if(phase!=='opening')old.draw()
    if(!['opening','fullscreen'].includes(phase)){old.tall();old.draw()}
    if(['queued','extending','folding'].includes(phase))old.end()
    if(['extending','folding'].includes(phase)){old.advance(0);old.draw()}
    if(phase==='folding'){old.draw();old.draw();old.tall()}
    keys.down(false,{code:'KeyD'}); old.exit()
    const resume=host.gate()
    current=mount()
    assert(current.generation>prior)
    await turn(); keys.key(false); current.verify(null)
    host.send('place',[id,[0,0,1510,890],prior]); current.verify(null)
    resume(); await turn()
    current.verify(dock); keys.key(false,{code:'KeyF'}); keys.up('KeyD'); keys.key(true)
    const n=placements.length
    old.end(); old.advance(2500); old.frame()
    assert.equal(placements.length,n)
    current.verify(dock)
    host.send('remove',id,'scene-change',prior)
    current.verify(dock)
  }
  assert.deepEqual(host.counts(),[1,6,6])
  assert.equal(removed.length,6)
  assert.deepEqual(announcements, Array(6).fill('products'))
  t.diagnostic('Six interruptions, one open, six invalidations and six disconnects. Consecutive generations ' +
    removed.map(row=>row[2]).join(',')+' returned to '+current.generation)
  current.exit()
})

test('opposite height clicks cancel stale fullscreen work on a live guest',async t=>{
  const {p,keys}=await workflow(t)
  p.tall(); p.draw(); p.draw(); p.draw(); p.verify(tall)
  await p.full(); p.tall(); p.tall(); p.advance(1100); p.draw()
  p.verify(dock); keys.key(true)
  assert.equal(p.slots.size,0)
  p.exit()
})

test('a header double-click followed by departure cannot measure the next scene',async t=>{
  const {p}=await workflow(t)
  p.header()
  p.exit(true)
})

test('a double-click restore interrupted by departure cannot leave a resize callback',async t=>{
  const {p,keys}=await workflow(t)
  p.header(); p.draw(); p.verify(full); keys.key(true)
  p.end(); assert(p.updates()>0)
  p.header()
  p.exit(true)
})

test('header actions still update live geometry with normal and reduced motion',async t=>{
  const {p,keys,mount}=await workflow(t)
  let panel=p
  for(const reduced of [false,true]) {
    if(reduced) { panel=mount({reduced:true}); await turn(); panel.verify(dock) }
    for(let i=0;i<4;i++) {
      const start=panel.updates()
      panel.header(); panel.draw(); panel.verify(full)
      if(i%2)panel.end()
      else panel.advance(370)
      assert(panel.updates()>start)
      const middle=panel.updates()
      panel.header(); panel.draw()
      if(i%2)panel.end()
      else panel.advance(370)
      panel.draw(); panel.verify(dock); keys.key(true)
      assert(panel.updates()>middle)
      assert.equal(panel.slots.size+panel.proofs.size,0)
    }
    panel.exit()
  }
})

test('a focus loss during fullscreen restore cannot carry a chord into the height view',async t=>{
  const {p,keys}=await workflow(t)
  p.header(); p.draw(); p.verify(full)
  keys.down(false,{code:'KeyD'})
  p.tall(); p.draw()
  keys.guest.isFocused=()=>false
  keys.guest.emit('blur'); keys.key(false)
  p.end(); p.advance(0); p.draw(); p.draw(); p.draw(); p.verify(tall)
  keys.guest.isFocused=()=>true
  keys.guest.emit('focus'); keys.key(false,{code:'KeyF'}); keys.up('KeyD')
  keys.key(true)
  p.inactive(); p.draw(); p.verify(null); keys.key(false)
  p.activate(); p.draw(); p.verify(dock); keys.key(true)
  p.exit()
})

test('a returning guest stays hidden when a modal interrupts policy revalidation',async t=>{
  const {host,p,mount,keys}=await workflow(t)
  p.header(); p.draw(); p.tall(); p.exit()
  const release=host.gate(), next=mount()
  await turn()
  next.mask.hidden=false; next.draw(); next.verify(null); keys.key(false)
  release(); await turn(); next.verify(null); keys.key(false)
  assert(host.win.views.has(keys.view))
  next.mask.hidden=true; next.draw(); next.verify(dock); keys.key(true)
  assert.deepEqual(host.counts(),[1,1,1])
  next.exit()
})
