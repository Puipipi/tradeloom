const { test } = require('node:test')
const assert = require('node:assert/strict')
const { runInNewContext } = require('node:vm')
const { readFileSync } = require('node:fs')

function fixture(readyState) {
  const listeners = new Map(), frames = new Set(), sent = []
  let hiddenTab = false, notify
  const document = {
    readyState, body: {}, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
    addEventListener(type, fn) { listeners.set(type, fn) },
    removeEventListener(type, fn) { if (listeners.get(type) === fn) listeners.delete(type) },
  }
  const viewport = { classList: { contains: name => name === 'pi-tab-inactive' && hiddenTab }, closest: () => null }
  const content = {
    parentElement: viewport, isConnected: true, append() {}, replaceChildren() {},
    getBoundingClientRect: () => ({ left: 10, top: 20, right: 310, bottom: 220, width: 300, height: 200 }),
  }
  class Observer { constructor(fn) { notify = fn } observe() {} disconnect() {} }
  const window = {
    addEventListener() {}, removeEventListener() {},
    enterpriseWorkbench: {
      onPanelReady() {}, onPanelUnavailable: () => () => {}, removePanel() {},
      placePanel(id, rect, generation, tabbed) { sent.push([id, Boolean(rect), generation, tabbed]) },
    },
  }
  runInNewContext(readFileSync(require.resolve('../enterprise-dsh/panel-renderers.js'), 'utf8'), {
    document, window, ResizeObserver: Observer, MutationObserver: Observer, el: () => ({}),
    requestAnimationFrame(fn) { frames.add(fn); return fn }, cancelAnimationFrame(fn) { frames.delete(fn) },
    getComputedStyle: () => ({ display: 'block' }),
  })
  const dispose = window.enterprisePanelRenderers['enterprise-surface']({surfaceId:'agent-center/business-plan'}, content)
  return {
    sent, dispose, notify, listeners,
    layout() {
      document.readyState = 'interactive'
      listeners.get('DOMContentLoaded')?.()
      hiddenTab = true
    },
    activate() { hiddenTab = false; notify() },
    tick() { for (const fn of [...frames]) { frames.delete(fn); fn() } },
  }
}

test('initial placement waits for component tab layout even when observers fire during parsing', () => {
  const ui = fixture('loading')
  ui.notify()
  ui.tick()
  assert.deepEqual(ui.sent, [])
  ui.layout()
  ui.tick()
  assert.deepEqual(ui.sent, [['agent-center/business-plan', false, 1, true]])
  ui.activate()
  ui.tick()
  assert.deepEqual(ui.sent[1], ['agent-center/business-plan', true, 1, false])
  ui.dispose()
})

test('early disposal cancels startup and a later scene can place immediately', () => {
  const first = fixture('loading')
  first.dispose()
  assert.equal(first.listeners.has('DOMContentLoaded'), false)
  first.layout()
  first.tick()
  assert.deepEqual(first.sent, [])
  const next = fixture('complete')
  next.tick()
  next.notify()
  next.tick()
  assert.deepEqual(next.sent, [['agent-center/business-plan', true, 1, false]])
  next.dispose()
})
