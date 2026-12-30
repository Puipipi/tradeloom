'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const path = require('node:path')
const source = file => readFileSync(path.join(__dirname, '../stage5-source06/asar/renderer/source-shell/replica-ui', file), 'utf8')
const ui = source('panel-interactions.js'), shell = source('renderer.js')
function part(text, start, end) {
  const i = text.indexOf(start), j = text.indexOf(end, i + 1)
  assert(i >= 0 && j > i, start)
  return text.slice(i, j)
}
const code = [
  part(ui, 'function setFullscreenButton(', 'function equalTracks('),
  part(ui, 'function gridScale(', 'function savedTree('),
  part(ui, 'function transitionDone(', 'function installPanel('),
  part(ui, 'function scan(root)', 'function onPointerDown('),
  part(ui, 'function onExistingExpandClick(', 'function onResizePointerInput('),
  part(shell, 'function setPanelExpandControl(', 'function refreshPanel('),
  part(shell, 'function createPanelExpansionSlot(', 'function attachDrag('),
  part(shell, 'function clearScene(', 'function commitScenario('),
  'function bind(exp, wrap) {', part(shell, "exp.addEventListener('click'", 'identity.append(exp)'), '}',
  'window.collapsePanel = collapsePanel; window.expandedStateOf = expandedStateOf; start()',
  ';({ maximize, clearScene, bind, scan, onExistingExpandClick })',
].join('\n')

// Model frame and timer queues separately. No browser animation or transition event is required.
function fixture({ reduced = false, hold = false, animate = false } = {}) {
  const frames = new Map(), timers = new Map(), slots = new Set(), states = new Map()
  const proofs = new Set(), releases = [], watchers = new Map(), animations = []
  let id = 0, now = 0, resolveHold
  const queue = fn => { frames.set(++id, fn); return id }
  const frame = () => { for (const [key, fn] of [...frames]) if (frames.delete(key)) fn() }
  function advance(ms) {
    const until = now + ms
    for (let limit = 40; limit > 0; limit--) {
      const next = [...timers].filter(([, t]) => t.at <= until).sort((a, b) => a[1].at - b[1].at)[0]
      if (!next) { now = until; return }
      const [key, t] = next
      timers.delete(key); now = t.at; t.fn()
    }
    assert.fail('timer loop')
  }
  const settle = () => { for (let i = 0; i < 5; i++) { frame(); advance(500) } }
  const document = new EventTarget(), window = new EventTarget()
  const proof = { begin() {
    const token = ++id
    proofs.add(token)
    return () => assert(proofs.delete(token), 'geometry ended once')
  } }
  window.sourcePanelGeometryProof = proof
  if (hold) window.addEventListener('tl:panel-geometry-motion', e => {
    e.detail.hold = { ready: new Promise(resolve => { resolveHold = resolve }), async finish(ok) { releases.push(ok) } }
  })
  const extent = { left: 0, top: 78, width: 1510, height: 812 }
  const dock = { left: 5, top: 83, width: 1119, height: 516 }
  const grid = {
    offsetWidth: extent.width, offsetHeight: extent.height, getBoundingClientRect: () => extent,
    insertBefore(slot, p) {
      assert.equal(p.parentNode, grid)
      slots.add(slot); slot.parentNode = grid
      slot.getBoundingClientRect = () => dock
      slot.remove = () => { slots.delete(slot); slot.parentNode = null }
    },
    replaceChildren() { slots.clear(); panel.isConnected = false; panel.parentNode = null },
    querySelectorAll: () => [],
  }
  const full = new EventTarget(), exp = new EventTarget(), panel = new EventTarget()
  for (const item of [full, exp, panel]) {
    const attrs = new Map()
    item.setAttribute = (k, v) => k === 'style' ? item.style = JSON.parse(v) : attrs.set(k, String(v))
    item.removeAttribute = k => attrs.delete(k)
    item.getAttribute = k => k === 'style' ? JSON.stringify(item.style) : attrs.get(k) ?? null
    item.dataset = {}
    item.isConnected = true
    item.replaceChildren = () => {}
  }
  exp.closest = selector => selector === '.panel-expand' ? exp : panel
  const classes = new Set()
  Object.assign(panel, {
    style: { position: 'absolute' }, parentNode: grid, offsetParent: null,
    dataset: { panelId: 'workflow-main', splitTreeManaged: 'true', col: 1, row: 1, w: 2, h: 3 },
    classList: { add: (...xs) => xs.forEach(x => classes.add(x)), remove: (...xs) => xs.forEach(x => classes.delete(x)),
      toggle: (x, value) => value ? classes.add(x) : classes.delete(x), contains: x => classes.has(x) },
    closest: selector => selector === '#grid' ? panel.parentNode : panel,
    getBoundingClientRect() {
      if (panel.style.position !== 'fixed') return dock
      const read = key => parseFloat(panel.style[key])
      return { left: read('left'), width: read('width'), top: read('top'), height: read('height') }
    },
  })
  if (animate) panel.animate = () => {
    const a = { cancelled: 0, cancel() { this.cancelled++ }, finished: new Promise(resolve => { animations.push(resolve) }) }
    return a
  }
  const noop = () => {}
  Object.assign(document, {
    documentElement: { classList: { contains: name => name === 'reduce-motion' && reduced } },
    createElement: () => ({ style: {} }), querySelectorAll: () => [], body: {}, getElementById: () => grid,
  })
  function notify(addedNodes = [], removedNodes = []) {
    for (const [observer, targets] of [...watchers]) {
      if (targets.has(document.body)) observer.callback([{ addedNodes, removedNodes }])
      else if (targets.has(grid)) observer.callback([{ target: panel, attributeName: 'class' }])
    }
  }
  const env = {
    grid, states, document, window, panelGeometryProof: proof, panelExpandStates: [], panelExpandZ: 100,
    cleanups: new Map(), createReplicaIcon: noop, make: () => ({ style: {} }),
    CustomEvent, Node: { ELEMENT_NODE: 1 }, matchMedia: () => ({ matches: false }),
    activeTreeResize: null, menu: null, adoptMenu: noop, dismissMenu: noop, applyClosedPanels: noop, installPanel: noop,
    updateResizeHandles: noop, onPointerDown: noop, onResizePointerInput: noop, onResizeKeyboardInput: noop,
    onDoubleClick: noop, onContextMenu: noop, updateConfiguredGeometry: noop, updateSwappedPanelSlots: noop,
    insertPanelSlot: noop, observer: null, resizeClassObserver: null,
    requestAnimationFrame: queue, cancelAnimationFrame: key => frames.delete(key),
    setTimeout(fn, ms) { timers.set(++id, { at: now + ms, fn }); return id },
    clearTimeout: key => timers.delete(key),
    getComputedStyle: () => ({ transform: 'none', paddingLeft: 5, paddingRight: 5, paddingTop: 5, paddingBottom: 5 }),
    MutationObserver: class {
      constructor(callback) { this.callback = callback; watchers.set(this, new Set()) }
      observe(target) { watchers.get(this).add(target) }
      disconnect() { watchers.delete(this) }
    },
  }
  const api = runInNewContext(code, env)
  api.bind(exp, panel)
  exp.click = () => {
    const e = new Event('click', { cancelable: true })
    Object.defineProperty(e, 'target', { value: exp, configurable: true })
    api.onExistingExpandClick(e)
    if (!e.defaultPrevented) exp.dispatchEvent(new Event('click', { cancelable: true }))
  }
  function check(mode) {
    assert.equal(classes.has('pi-maximized'), mode === 'full', 'fullscreen state')
    assert.equal(classes.has('panel-expanded'), mode === 'tall', 'vertical state')
    assert.equal(classes.has('panel-anim'), false, 'animation class')
    assert.equal(slots.size, Number(mode !== 'dock'), 'exclusive slot')
    assert.equal(full.getAttribute('aria-busy'), null, 'busy control')
    assert.equal(full.getAttribute('aria-pressed') === 'true', mode === 'full')
    assert.equal(exp.getAttribute('aria-pressed') === 'true', mode === 'tall')
    assert.equal(states.size, Number(mode === 'full'))
    assert.equal(env.panelExpandStates.length, Number(mode === 'tall'))
    assert.equal(proofs.size, 0, 'outstanding geometry')
    assert.equal(panel.dataset.splitTreeManaged, 'true')
    if (mode === 'dock') assert.deepEqual(panel.style, { position: 'absolute' })
    else if (mode === 'full') assert.deepEqual(panel.getBoundingClientRect(), extent)
    else if (shell.includes('st.wrap.style.height = \'calc(')) {
      assert.equal(panel.style.top, 'calc(78px + var(--ui-grid-padding,5px))')
      assert.equal(panel.style.height, 'calc(812px - 2 * var(--ui-grid-padding,5px))')
      assert.equal(parseFloat(panel.style.left), dock.left)
      assert.equal(parseFloat(panel.style.width), dock.width)
    } else assert.deepEqual(panel.getBoundingClientRect(), { ...dock, top: 78, height: 812 })
  }
  return {
    frame, advance, settle, check, tall: exp.click, full: () => api.maximize(panel, full),
    count: () => slots.size, releases, ready: token => resolveHold(token), animations,
    end: () => panel.dispatchEvent(Object.assign(new Event('transitionend'), { propertyName: 'width' })),
    close: () => { classes.add('pi-closed'); notify() },
    inactive: () => { classes.add('pi-tab-inactive'); notify() },
    activate: () => { classes.delete('pi-tab-inactive'); classes.delete('pi-closed'); notify() },
    leave(added = true) {
      api.clearScene('scene-change')
      notify(added ? [{ nodeType: 1, querySelectorAll: () => [] }] : [], [panel])
    },
    returnToScene() {
      // A new DOM node with the previous ID, sharing this window, grid, state map and clock.
      const tags = new Set(), button = new EventTarget()
      button.dataset = {}; button.setAttribute = noop
      const next = {
        parentNode: grid, isConnected: true, dataset: { ...panel.dataset }, style: { position: 'absolute' },
        classList: { contains: k => tags.has(k), add: k => tags.add(k),
          remove: (...keys) => keys.forEach(k => tags.delete(k)), toggle: (k, v) => v ? tags.add(k) : tags.delete(k) },
        getAttribute: () => JSON.stringify(next.style),
        setAttribute(k, v) { if (k === 'style') this.style = JSON.parse(v) },
        getBoundingClientRect: () => dock,
      }
      api.bind(button, next)
      notify([{ nodeType: 1, querySelectorAll: () => [] }])
      button.dispatchEvent(new Event('click', { cancelable: true }))
      frame()
      return () => {
        assert.equal(slots.size, 1)
        assert.equal(states.size, 0)
        assert.equal(env.panelExpandStates.length, 1)
        assert.equal(env.panelExpandStates[0].wrap, next)
        assert(tags.has('panel-expanded') && !tags.has('panel-anim'))
        assert.equal(next.style.width, '1119px')
        window.collapsePanel(next); settle()
        assert.deepEqual(next.style, { position: 'absolute' })
      }
    },
    quiet() { check('dock'); assert.equal(timers.size, 0, 'late timeout'); assert.equal(frames.size, 0, 'late frame') },
  }
}

test('X620 column and restore, then normal transfers both ways', async () => {
  for (const reduced of [false, true]) {
    const f = fixture({ reduced })
    f.tall(); f.settle(); f.check('tall')
    f.tall(); f.settle(); f.quiet()
    f.tall(); f.settle(); await f.full(); f.settle(); f.check('full')
    f.tall(); f.settle(); f.check('tall')
    f.tall(); f.settle(); f.quiet()
  }
})

test('two vertical clicks supersede a pending tall-to-full transfer', async () => {
  const f = fixture()
  f.tall(); f.settle(); await f.full()
  f.tall(); f.tall(); f.settle(); f.quiet()
})

test('a second maximize after collapse cannot be undone by its old timer', async () => {
  const f = fixture()
  f.tall(); f.settle(); await f.full(); f.advance(331)
  await f.full(); f.settle(); f.check('full')
})

test('a vertical click after restore wins over a queued synthetic click', async () => {
  const f = fixture({ reduced: true })
  await f.full(); f.tall(); f.tall(); f.settle(); f.check('tall')
})

test('a closing panel cannot maximize after the collapse deadline', async () => {
  const f = fixture()
  f.tall(); f.settle(); await f.full(); f.close(); f.settle(); f.quiet()
})

test('a pending geometry acknowledgement cannot add a second slot over a vertical extension', async () => {
  for (const token of [true, false]) {
    const f = fixture({ hold: true })
    const request = f.full()
    f.tall(); f.ready(token); await request
    assert.equal(f.count(), 1, 'one geometry owner')
    f.settle(); f.check('tall')
    assert.deepEqual(f.releases, [false])
  }
})

test('a scene leaving during collapse immediately clears the transfer', async () => {
  const f = fixture()
  f.tall(); f.settle(); await f.full(); f.leave(); f.quiet(); f.settle(); f.quiet()
})

test('a scene leaving during CSS restore retires both fallback and proof', async () => {
  const f = fixture()
  await f.full(); f.frame(); f.advance(70); f.tall(); f.frame()
  f.leave(); f.quiet(); f.end(); f.settle(); f.quiet()
})

test('removal without replacement cannot retain a maximized panel', async () => {
  const f = fixture({ reduced: true })
  await f.full(); f.leave(false); f.quiet()
})

test('an interrupted held restore releases once without a late vertical click', async () => {
  const f = fixture({ hold: true, animate: true })
  const request = f.full()
  f.ready(true); await request
  f.tall(); await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.animations.length, 2)
  f.leave(); f.quiet()
  for (const end of f.animations) end()
  await Promise.resolve(); f.settle(); f.quiet()
  assert.deepEqual(f.releases, [false])
})

test('reduced motion can hand a restored height directly to fullscreen', async () => {
  const f = fixture({ reduced: true })
  f.tall(); await f.full(); f.check('full')
  await f.full(); f.quiet()
})

test('a second height request during a fullscreen restore cancels its queued extension', async () => {
  const f = fixture()
  await f.full(); f.settle(); f.tall(); f.frame(); f.tall()
  f.end(); f.settle(); f.quiet()
})

test('restoring fullscreen again clears an earlier height request', async () => {
  const f = fixture()
  await f.full(); f.frame(); f.end()
  f.tall(); await f.full(); f.settle(); f.quiet()
})

test('an inactive tab cannot regain an old fullscreen state on return', async () => {
  const f = fixture()
  await f.full(); f.settle(); f.inactive(); f.activate(); f.quiet()
  await f.full(); f.settle(); f.check('full')
  f.close(); f.activate(); f.quiet()
})

test('scene removal before a fullscreen or restore frame leaves no pending geometry', async () => {
  for (const restore of [false, true]) {
    const f = fixture()
    await f.full()
    if (restore) { f.settle(); await f.full() }
    f.leave(); f.quiet(); f.settle(); f.quiet()
  }
})

test('rapid scene departure and return with the same panel ID isolates old callbacks', async () => {
  for (const late of [false, true]) {
    const a = fixture({ hold: true, animate: true })
    const initial = a.full()
    if (late) { a.ready(true); await initial; a.tall() }
    a.leave()
    const checkReturn = a.returnToScene()
    if (!late) a.ready(true)
    await initial; await new Promise(resolve => setImmediate(resolve))
    a.settle(); checkReturn(); a.quiet()
    assert.deepEqual(a.releases, [false])
  }
})

test('vertical reversal at each scene departure phase leaves the original slot intact', () => {
  for (const phase of [0, 1, 2, 3]) {
    const f = fixture()
    f.tall()
    if (phase >= 1) f.frame()
    if (phase >= 2) f.frame()
    if (phase === 3) { f.tall(); f.tall(); assert.equal(f.count(), 1) }
    f.leave(); f.quiet(); f.settle(); f.quiet()
  }
})

test('an inactive held panel never reports a settled visible guest', async () => {
  for (const restoring of [false, true]) {
    const f = fixture({ hold: true, animate: true })
    const start = f.full()
    f.ready(true); await start
    if (restoring) { f.tall(); await new Promise(resolve => setImmediate(resolve)) }
    f.inactive(); f.activate()
    f.quiet()
    for (const end of f.animations) end()
    await new Promise(resolve => setImmediate(resolve))
    assert.deepEqual(f.releases, [false])
  }
})

test('rapid opposite controls reuse the same panel over 32 restore cycles', async () => {
  for (const reduced of [false, true]) {
    const f = fixture({ reduced })
    for (let i = 0; i < 16; i++) {
      await f.full()
      if (i & 1) f.frame()
      if (i & 2) f.end()
      f.tall()
      if (i & 4) f.frame()
      if (i & 8) f.end()
      f.settle(); f.check('tall')
      f.tall(); f.settle(); f.quiet()
    }
  }
})
