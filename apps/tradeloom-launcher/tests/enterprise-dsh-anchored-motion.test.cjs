'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const source = readFileSync(join(__dirname, '../stage5-source06/asar/renderer/source-shell/replica-ui/renderer.js'), 'utf8')
const block = (start, end) => source.slice(source.indexOf('function ' + start + '('), source.indexOf('function ' + end + '('))

// Drive the real renderer callbacks one frame or timer batch at a time.
function fixture(reduce = false) {
  let nextId = 0
  const frames = new Map(), timers = new Map(), slots = new Set(), observers = new Set()
  const queue = map => fn => { map.set(++nextId, fn); return nextId }
  const flush = map => { for (const [id, fn] of [...map]) if (map.delete(id)) fn() }
  const extent = { top: 40, height: 735 }
  const column = { left: 33.25, width: 502.5, top: 201, height: 312 }
  const grid = {
    getBoundingClientRect: () => extent,
    insertBefore(slot) { slots.add(slot); slot.parentNode = grid },
    removeChild(slot) { slot.remove() },
    replaceChildren() { slots.clear() }, querySelectorAll() { return [] },
  }
  const panel = () => {
    const classes = new Set()
    const wrap = {
      parentNode: grid, isConnected: true, dataset: { splitTreeManaged: 'true' }, style: { position: 'absolute' },
      getAttribute() { return JSON.stringify(this.style) },
      setAttribute(_, value) { this.style = JSON.parse(value) },
      getBoundingClientRect: () => column,
      classList: {
        contains: name => classes.has(name), add: n => classes.add(n),
        remove: (...names) => names.forEach(n => classes.delete(n)),
        toggle: (n, on) => on ? classes.add(n) : classes.delete(n),
      },
    }
    return { wrap, btn: { pressed: false } }
  }
  const window = new EventTarget(), document = new EventTarget()
  document.documentElement = { classList: { contains: () => false } }
  const api = runInNewContext([
    'let panelExpandStates = [], panelExpandZ = 100',
    block('restorePanelExpansionLayout', 'attachDrag'), block('clearScene', 'commitScenario'),
    '({ expandPanel, collapsePanel, clearScene, depth: () => panelExpandStates.length })',
  ].join('\n'), {
    grid, window, document, cleanups: new Map(),
    createPanelExpansionSlot: () => ({ getBoundingClientRect: () => column, remove() { slots.delete(this) } }),
    setPanelExpandControl: (b, value) => { b.pressed = value },
    requestAnimationFrame: queue(frames), cancelAnimationFrame: id => frames.delete(id),
    setTimeout: queue(timers), clearTimeout: id => timers.delete(id),
    matchMedia: () => ({ matches: reduce }),
    MutationObserver: class {
      constructor(callback) { this.notify = callback }
      observe() { observers.add(this) }
      disconnect() { observers.delete(this) }
    },
  })
  const esc = () => document.dispatchEvent(Object.assign(new Event('keydown', { cancelable: true }), { key: 'Escape' }))
  const counts = () => [api.depth(), slots.size, frames.size, timers.size, observers.size]
  return {
    panel, esc, extent, counts, expand: p => api.expandPanel(p.wrap, p.btn), collapse: p => api.collapsePanel(p.wrap),
    frame: () => flush(frames), settle() { flush(frames); flush(frames); flush(timers) },
    resize: () => window.dispatchEvent(new Event('resize')), clear: api.clearScene,
    remove(p) { p.wrap.parentNode = null; p.wrap.isConnected = false; for (const o of observers) o.notify() },
    clean(p) {
      assert.deepEqual(counts(), [0, 0, 0, 0, 0])
      assert.equal(p.btn.pressed, false)
      assert.deepEqual(p.wrap.style, { position: 'absolute' })
      assert.equal(p.wrap.dataset.splitTreeManaged, 'true')
      assert.ok(!p.wrap.classList.contains('panel-expanded') && !p.wrap.classList.contains('panel-anim'))
    },
  }
}

test('Escape cancels opening before either frame and no late work survives', () => {
  for (const afterFrame of [false, true]) {
    const f = fixture(), p = f.panel()
    f.expand(p)
    if (afterFrame) f.frame()
    f.esc(); f.clean(p); f.settle(); f.clean(p)
  }
})

test('reopening a folding pane owns one slot and Escape unwinds topmost only', () => {
  const f = fixture(), a = f.panel(), b = f.panel()
  f.expand(a); f.expand(b); f.settle()
  f.collapse(a); f.expand(a); f.settle()
  assert.equal(f.counts()[1], 2)
  assert.equal(a.wrap.style.position, 'fixed')
  assert.equal(a.wrap.style.left, '33.25px')
  f.esc(); f.settle()
  assert.equal(a.btn.pressed, false)
  assert.equal(b.btn.pressed, true)
  f.esc(); f.settle(); f.clean(a); f.clean(b)
})

test('resize wins over a pending frame and settles a folding pane', () => {
  const f = fixture(), p = f.panel()
  f.expand(p); f.extent.height = 509; f.resize()
  assert.equal(f.counts()[2], 0)
  f.settle()
  assert.equal(p.wrap.style.height, '509px')
  f.collapse(p); f.resize(); f.clean(p)
})

test('scene exit and detached panes retire pending frames and both completion timers', () => {
  for (const operation of ['clear', 'remove']) for (const phase of ['frame', 'opening', 'closing']) {
    const f = fixture(), p = f.panel()
    f.expand(p)
    if (phase !== 'frame') { f.frame(); f.frame() }
    if (phase === 'closing') f.collapse(p)
    f[operation](p); f.clean(p); f.settle(); f.clean(p)
  }
})

test('reduced motion goes directly to both endpoints', () => {
  const f = fixture(true), p = f.panel()
  f.expand(p)
  assert.equal(p.wrap.style.height, '735px')
  assert.deepEqual(f.counts().slice(2, 4), [0, 0])
  f.collapse(p); f.clean(p)
})
