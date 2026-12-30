const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')

const source = readFileSync(require.resolve('../enterprise-dsh/panel-renderers.js'), 'utf8')

function pane(left, top, right, bottom, zIndex = 'auto') {
  const classes = new Set(zIndex === 'auto' ? [] : ['panel-expanded'])
  return {
    classList: { contains: name => classes.has(name), add: name => classes.add(name) },
    display: 'block', visibility: 'visible', zIndex, hidden: false,
    getBoundingClientRect: () => ({ left, top, right, bottom, width: right - left, height: bottom - top }),
  }
}

function renderer(overlays, hooks = {}) {
  const context = {
    window: {}, getComputedStyle: node => node,
    document: {
      body: {}, getElementById: () => null, querySelector: () => null,
      querySelectorAll: selector => selector.includes('.panel-expanded') ? overlays : [],
      addEventListener() {}, removeEventListener() {},
    },
    ...hooks,
  }
  runInNewContext(source, context)
  return context
}

test('shell-only preview and files both cover native content, regardless of expansion order', () => {
  const canvas = pane(0, 28, 898, 396)
  const chat = pane(604, 432, 1200, 800)
  for (const [previewZ, filesZ] of [[101, 102], [102, 101]]) {
    const preview = pane(0, 0, 596, 800, previewZ)
    const files = pane(906, 0, 1200, 800, filesZ)
    const { enterpriseSurfaceBounds: bounds } = renderer([files, preview])
    assert.equal(bounds(canvas, canvas), null)
    assert.equal(bounds(chat, chat), null)
    preview.hidden = true
    assert.deepEqual(Array.from(bounds(canvas, canvas)), [0, 28, 898, 396])
    assert.equal(bounds(chat, chat), null)
    files.classList.add('pi-tab-inactive')
    assert.deepEqual(Array.from(bounds(chat, chat)), [604, 432, 1200, 800])
  }
})

test('an expanded native pane yields only to higher overlapping panels, with DOM order breaking ties', () => {
  const self = pane(0, 0, 600, 800, 102)
  const other = pane(0, 0, 300, 800, 101)
  const edge = pane(600, 0, 1200, 800, 105)
  const layers = [self, other, edge]
  const { enterpriseSurfaceBounds: bounds } = renderer(layers)
  const visible = () => bounds(self, self) !== null
  assert.equal(visible(), true)
  other.zIndex = 103
  assert.equal(visible(), false)
  other.zIndex = 102
  assert.equal(visible(), false)
  layers.reverse()
  assert.equal(visible(), true)
  other.classList.add('pi-maximized')
  assert.equal(visible(), true)
  other.zIndex = 10000
  assert.equal(visible(), false)
  other.visibility = 'hidden'
  assert.equal(visible(), true)
  other.visibility = 'visible'
  other.classList.add('pi-closed')
  assert.equal(visible(), true)
  self.visibility = 'hidden'
  assert.equal(visible(), false)
})

test('shell height transitions recheck overlap without a native resize, then stop requesting frames', () => {
  const self = pane(0, 0, 600, 396)
  self.closest = () => null
  const preview = pane(0, 404, 596, 800, 101)
  preview.classList.add('panel-anim')
  const movement = { playState: 'running', transitionProperty: 'height' }
  preview.getAnimations = () => [movement, { playState: 'running', animationName: 'panelGlow' }]
  const frames = new Map(), sent = []
  let next = 0
  class Observer { observe() {} disconnect() {} }
  const { window } = renderer([preview], {
    window: {
      addEventListener() {}, removeEventListener() {},
      enterpriseWorkbench: {
        placePanel: (_id, rect) => sent.push(Boolean(rect)),
        onPanelReady() {}, onPanelUnavailable: () => () => {}, removePanel() {},
      },
    },
    ResizeObserver: Observer, MutationObserver: Observer,
    requestAnimationFrame: fn => { frames.set(++next, fn); return next },
    cancelAnimationFrame: id => frames.delete(id),
    el: () => ({ setAttribute() {} }),
  })
  const content = Object.assign(pane(0, 28, 600, 396),
    { isConnected: true, parentElement: self, append() {}, replaceChildren() {} })
  const dispose = window.enterprisePanelRenderers['enterprise-surface']({ surfaceId: 'canvas', type: 'canvas' }, content)
  const tick = () => {
    assert.equal(frames.size, 1)
    const [[id, fn]] = frames
    frames.delete(id)
    fn()
  }
  tick()
  const home = preview.getBoundingClientRect
  preview.getBoundingClientRect = pane(0, 50, 596, 800).getBoundingClientRect
  tick()
  tick()
  preview.getBoundingClientRect = home
  movement.playState = 'finished'
  tick()
  assert.deepEqual(sent, [true, false, true])
  assert.equal(frames.size, 0)
  dispose()
})
