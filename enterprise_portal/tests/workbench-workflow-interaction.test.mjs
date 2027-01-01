import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { runInNewContext } from 'node:vm'

// Exercise the actual canvas module without a browser, a user session, or any writes.
async function loadCanvas(t, navigation, setup) {
  const frames = new Map()
  let serial = 0
  const box = { left: 20, top: 30, width: 480, height: 320 }
  const el = () => ({
    listeners: {}, style: { setProperty() {} }, classList: { add() {}, remove() {} },
    dataset: {}, children: [], scrollTop: 0, scrollLeft: 0, clientWidth: 480, clientHeight: 320,
    offsetWidth: 138, offsetHeight: 50, getBoundingClientRect: () => box,
    setAttribute() {}, removeAttribute() {}, remove() { this.removed = true }, replaceChildren() {}, closest() {},
    addEventListener(key, fn) { (this.listeners[key] ??= []).push(fn) },
    emit(key, fields = {}) {
      for (const fn of this.listeners[key] || []) fn({ target: this, preventDefault() {}, ...fields })
    },
    append(...children) { this.children.push(...children) },
    focus(options) { this.focusedWith = options; doc.activeElement = this },
    setPointerCapture() {},
  })
  const doc = el()
  const root = el(), surface = el(), layer = el(), paths = el(), viewport = el()
  viewport.ResizeObserver = class {
    constructor(callback) { this.callback = callback }
    observe() {
      viewport.resize = (width, height) => {
        Object.assign(box, { width, height })
        this.callback([{ contentRect: box }])
      }
    }
  }
  const editor = el(), cancel = el(), title = el(), description = el(), form = el(), button = el()
  const controls = new Map([
    ['.tl-wf-surface', surface], ['.tl-wf-layer', layer], ['.workbench-node-editor', editor],
    ['.tl-wf-tabs a[aria-current="page"]', el()], ['[data-fit]', el()], ['[data-reload]', el()],
    ['[data-node-message]', el()], ['[data-remove-node]', el()], ['.tl-wf-counts', el()],
    ['[data-zoom="in"]', el()], ['[data-zoom="out"]', el()], ['[data-zoom="reset"]', el()],
    ['[data-copy-markdown]', button],
    ['[name="csrfmiddlewaretoken"]', el()], ['[data-undo-delete]', el()],
  ])
  if (navigation) {
    const tab = controls.get('.tl-wf-tabs a[aria-current="page"]')
    tab.scrollIntoView = () => {}
    controls.set('[data-rename-tab]', tab)
    controls.set('[data-tab-rename]', Object.assign(el(), { hidden: true, elements: { title: el() } }))
    controls.set('.tl-wf-new-workflow', { form: el() })
    controls.set('[data-editor-message]', el())
  }
  root.dataset = { editUrl: '/synthetic', revision: '1' }
  root.ownerDocument = { defaultView: viewport }
  root.querySelector = key => controls.get(key)
  const add = el(), menu = el()
  add.dataset.addNode = 'input'
  add.closest = () => menu
  menu.querySelector = () => el()
  root.querySelectorAll = key => key === '[data-add-node]' ? [add] : []
  layer.querySelector = () => paths
  const fields = new Map([['input', title], ['textarea', description], ['form', form], ['[data-node-cancel]', cancel]])
  if (navigation) fields.set('[data-editor-message]', controls.get('[data-editor-message]'))
  editor.querySelector = key => fields.get(key)
  editor.contains = item => item === title || item === cancel
  editor.show = () => { editor.open = true; title.focus() }
  editor.close = () => { editor.open = false }
  viewport.scrollTo = () => {}
  const nodes = [{ title: 'A', kind: 'input', x: 5, y: 15 }, { title: 'B', kind: 'review', x: 218, y: 15 }]
  doc.querySelector = () => root
  doc.getElementById = () => ({ textContent: JSON.stringify({ nodes, edges: [[0, 1]] }) })
  doc.createElement = doc.createElementNS = el
  for (const [key, value] of Object.entries({
    ...(navigation ? { location: navigation } : {}),
    document: doc, window: viewport, navigator: { userAgent: 'test' },
    requestAnimationFrame: fn => { frames.set(serial, fn); return serial++ },
    cancelAnimationFrame: id => frames.delete(id),
  })) {
    const original = Object.getOwnPropertyDescriptor(globalThis, key)
    Object.defineProperty(globalThis, key, { configurable: true, value })
    t.after(() => original ? Object.defineProperty(globalThis, key, original) : delete globalThis[key])
  }
  t.mock.method(globalThis, 'fetch', () => assert.fail('navigation must not save'))
  setup?.(root, layer, controls, doc, box)
  await import('../static/enterprise_portal/workbench-workflow-canvas.js?case=' + encodeURIComponent(t.name))
  const transform = () => layer.style.transform.match(/-?[\d.]+/g).map(Number)
  const wheel = (deltaY, x = 50, y = 80) => surface.emit('wheel', {
    deltaY, clientX: x + box.left, clientY: y + box.top,
  })
  return { layer, root, surface, viewport, frames, wheel, transform, controls, doc, editor, title, cancel }
}

test('the startup prompt clears only after graph rendering and zoom setup', async t => {
  let removed = false, unlocked = false
  const { layer } = await loadCanvas(t, undefined, (root, target, controls) => {
    root.previousElementSibling = {
      matches: selector => selector === '.wf-startup',
      remove() {
        assert.equal(target.children.length, 2)
        assert.ok(target.style.transform)
        assert.equal(controls.get('[data-zoom="in"]').listeners.click.length, 1)
        removed = true
      },
    }
    root.removeAttribute = name => { if (name === 'inert') unlocked = true }
  })
  assert.ok(removed && unlocked)
  assert.equal(layer.children.length, 2)
  assert.equal(fetch.mock.callCount(), 0)
})

test('switching drafts waits for an explicit node decision without changing modified clicks', async t => {
  const { root, layer, controls, title, editor, doc, cancel } = await loadCanvas(t, {})
  const tab = { href: '/synthetic?canvas=B' }
  const switchTab = (ctrlKey = false) => {
    let prevented = false
    root.emit('click', { target: { closest: () => tab }, button: 0, ctrlKey, preventDefault() { prevented = true } })
    return prevented
  }
  layer.children[0].emit('keydown', { key: 'Enter' })
  title.value = 'Unsubmitted title'
  doc.activeElement = tab
  assert.equal(switchTab(true), false)
  assert.equal(switchTab(), true)
  assert.equal(editor.open, true)
  assert.equal(doc.activeElement, title)
  assert.equal(title.value, 'Unsubmitted title')
  const feedback = controls.get('[data-editor-message]')
  assert.match(feedback.textContent, /保存或取消/)
  feedback.textContent = 'Existing error'
  assert.equal(switchTab(), true)
  assert.equal(feedback.textContent, 'Existing error')
  cancel.emit('click')
  assert.equal(switchTab(), false)
  assert.equal(fetch.mock.callCount(), 0)
})

test('refresh targets the displayed draft even when opened at the latest-draft URL', async t => {
  const destinations = []
  const { controls } = await loadCanvas(t, {
    reload: () => destinations.push('latest'), replace: url => destinations.push(url),
  })
  controls.get('[data-reload]').emit('click')
  assert.deepEqual(destinations, ['/synthetic'])
})

test('edge double click does not select text and delayed deletion never shows an early result', async t => {
  const { layer, controls } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const edge = layer.querySelector('svg').children[0]
  const counts = controls.get('.tl-wf-counts')
  let prevented = 0
  for (const detail of [1, 2]) {
    edge.emit('mousedown', { button: 0, detail, preventDefault() { prevented++ } })
    assert.equal(prevented, detail - 1)
  }
  const pending = Promise.withResolvers()
  fetch.mock.mockImplementation(() => pending.promise)
  const remove = edge.listeners.dblclick[0]()
  t.mock.timers.tick(100)
  assert.match(counts.textContent, /连线 1/)
  t.mock.timers.tick(500)
  assert.match(counts.textContent, /连线删除中/)
  controls.get('[data-zoom="in"]').emit('click')
  assert.match(counts.textContent, /连线删除中.*110%/)
  pending.resolve({ ok: false, json: async () => ({ error: '未保存' }) })
  await remove
  assert.equal(controls.get('[data-node-message]').textContent, '未保存')
  assert.match(counts.textContent, /连线 1.*110%/)
  await edge.listeners.dblclick[0]()
  t.mock.timers.tick(500)
  assert.match(counts.textContent, /连线 1.*110%/)
})

test('a slow edge success publishes the committed count before clearing busy', async t => {
  const { layer, root, controls, doc } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const counts = controls.get('.tl-wf-counts')
  const graph = JSON.parse(doc.getElementById('workbench-workflow-data').textContent)
  const pending = Promise.withResolvers()
  fetch.mock.mockImplementation(() => pending.promise)
  const releases = []
  root.removeAttribute = name => {
    if (name === 'aria-busy') releases.push([root.dataset.revision, counts.textContent])
  }
  const remove = layer.querySelector('svg').children[0].listeners.dblclick[0]()
  t.mock.timers.tick(500)
  assert.match(counts.textContent, /连线删除中/)
  assert.deepEqual(releases, [])
  pending.resolve({ ok: true, json: async () => ({ revision: 2, graph: { ...graph, edges: [] } }) })
  await remove
  assert.equal(releases.length, 1)
  assert.equal(Number(releases[0][0]), 2)
  assert.match(releases[0][1], /连线 0/)
  assert.equal(releases[0][1], counts.textContent)
})

test('a render failure after graph acknowledgement asks for refresh without retrying', async t => {
  const { layer, controls, root, doc } = await loadCanvas(t)
  const svg = layer.querySelector('svg')
  const remove = svg.children[0].listeners.dblclick[0]
  const message = controls.get('[data-node-message]')
  fetch.mock.mockImplementationOnce(async () => { throw new Error('offline') })
  await remove()
  assert.match(message.textContent, /未能保存画布/)
  assert.equal(Number(root.dataset.revision), 1)
  const { nodes } = JSON.parse(doc.getElementById('workbench-workflow-data').textContent)
  fetch.mock.mockImplementationOnce(async () => ({
    ok: true, json: async () => ({ revision: 2, graph: { nodes, edges: [] } }),
  }))
  svg.replaceChildren = () => { throw new Error('redraw failed') }
  await remove()
  assert.equal(Number(root.dataset.revision), 2)
  assert.match(message.textContent, /画布已保存.*刷新画布/)
  assert.equal(fetch.mock.callCount(), 2)
})

test('the renamed node label is published with its revision before busy clears', async t => {
  const { root, layer, editor, title } = await loadCanvas(t)
  const item = layer.children[0], label = { textContent: 'A' }
  item.querySelector = () => label
  item.querySelectorAll = () => []
  const form = editor.querySelector('form')
  form.elements = { node_title: title, description: editor.querySelector('textarea') }
  const submit = { textContent: '保存节点' }
  form.querySelector = () => submit
  const releases = []
  root.removeAttribute = key => {
    if (key === 'aria-busy') releases.push([root.dataset.revision, label.textContent])
  }
  item.emit('dblclick')
  title.value = 'Updated'
  fetch.mock.mockImplementation(async () => ({ ok: true, json: async () => ({
    revision: '2', node: { title: 'Updated', kind: 'input', x: 5, y: 15 },
  }) }))
  await form.listeners.submit[0]({ preventDefault() {} })
  assert.deepEqual(releases, [['2', 'Updated']])
  assert.equal(editor.open, false)
})

test('a committed rename still acknowledges the popup when the label cannot render', async t => {
  const { layer, controls, viewport } = await loadCanvas(t)
  navigator.userAgent = 'Electron/45.0'
  const origin = 'https://fixture.invalid'
  const original = Object.getOwnPropertyDescriptor(globalThis, 'location')
  Object.defineProperty(globalThis, 'location', { configurable: true, value: new URL(origin) })
  t.after(() => original ? Object.defineProperty(globalThis, 'location', original) : delete globalThis.location)
  const replies = []
  const child = { postMessage: (data, target) => replies.push([data.saved, data.error, target]) }
  viewport.open = () => child
  const item = layer.children[0]
  item.querySelector = () => ({ set textContent(value) { throw new Error('cannot update label') } })
  item.emit('dblclick')
  fetch.mock.mockImplementation(async () => ({ ok: true, json: async () => ({
    revision: '2', node: { title: 'Updated', kind: 'input', x: 5, y: 15 },
  }) }))
  await viewport.listeners.message[0]({ origin, source: child, data: {
    type: 'workflow-node-change', index: 0, revision: '1', change: 'rename', title: 'Updated', description: '',
  } })
  assert.deepEqual(replies, [[true, '', origin]])
  assert.match(controls.get('[data-node-message]').textContent, /画布已保存.*刷新画布/)
  assert.equal(fetch.mock.callCount(), 1)
})

test('a committed drag is not rolled back if the undo control fails to update', async t => {
  const { layer, controls, surface } = await loadCanvas(t)
  const target = layer.children[0]
  target.closest = key => key === '.tl-wf-node[data-node-index]' ? target : null
  const pointer = { target, pointerId: 5, isPrimary: true, button: 0, clientX: 60, clientY: 50 }
  surface.emit('pointerdown', pointer)
  surface.emit('pointermove', { ...pointer, clientX: 95 })
  const left = target.style.left
  assert.notEqual(left, '5px')
  Object.defineProperty(controls.get('[data-undo-delete]'), 'hidden', {
    set() { throw new Error('cannot update undo') },
  })
  fetch.mock.mockImplementation(async () => ({ ok: true, json: async () => ({
    revision: '2', node: { title: 'A', kind: 'input', x: parseInt(left, 10), y: 15 },
  }) }))
  await surface.listeners.pointerup[0](pointer)
  assert.equal(target.style.left, left)
  assert.match(controls.get('[data-node-message]').textContent, /画布已保存.*刷新画布/)
  assert.equal(fetch.mock.callCount(), 1)
})

test('a failed deletion redraw blocks the old indexes until refresh', async t => {
  const { layer, controls, editor, title, surface } = await loadCanvas(t)
  const item = layer.children[0], svg = layer.querySelector('svg')
  const edge = svg.children[0]
  const form = editor.querySelector('form')
  form.elements = { node_title: title, description: editor.querySelector('textarea') }
  item.emit('dblclick')
  fetch.mock.mockImplementation(async () => ({ ok: true, json: async () => ({
    revision: '2', graph: { nodes: [{ title: 'B', kind: 'review', x: 218, y: 15 }], edges: [] },
  }) }))
  svg.replaceChildren = () => { throw new Error('redraw failed') }
  await controls.get('[data-remove-node]').listeners.click[0]()
  assert.equal(editor.open, false)
  assert.equal(surface.inert, true)
  item.emit('dblclick')
  assert.equal(editor.open, false)
  await edge.listeners.dblclick[0]()
  assert.equal(fetch.mock.callCount(), 1)
  assert.match(controls.get('[data-node-message]').textContent, /画布已保存.*刷新画布/)
})

for (const action of ['untouched', 'pending zoom', 'pending pan', 'oversized', 'present',
  'retry', 'retry after input', 'arrow roundtrip', 'scroll roundtrip', 'hidden']) {
  test('adding a row to an initial view — ' + action, async t => {
    const { doc, root, controls, viewport, surface, transform } = await loadCanvas(t)
    t.mock.timers.enable({ apis: ['setTimeout'] })
    viewport.resize(410, action === 'present' ? 500 : 170)
    t.mock.timers.tick(150)
    const graph = JSON.parse(doc.getElementById('workbench-workflow-data').textContent)
    const y = action === 'oversized' ? 1400 : 145
    graph.nodes.push({ title: 'New', kind: 'input', x: 218, y })
    const pending = Promise.withResolvers()
    fetch.mock.mockImplementation(() => pending.promise)
    const released = []
    root.removeAttribute = key => { if (key === 'aria-busy') released.push(transform()) }
    const add = root.querySelectorAll('[data-add-node]')[0].listeners.click[0]
    if (action.startsWith('retry')) {
      const original = transform()
      fetch.mock.mockImplementationOnce(async () => ({ ok: false, json: async () => ({ error: 'rejected' }) }))
      await add()
      // The rejection banner shrinks the surface. Do not reframe it or resubmit.
      viewport.resize(410, 141)
      t.mock.timers.tick(150)
      assert.deepEqual(transform(), original)
      assert.equal(fetch.mock.callCount(), 1)
      assert.equal(root.dataset.revision, '1')
      if (action === 'retry after input') surface.emit('keydown', { key: 'ArrowLeft' })
      viewport.resize(410, 170)
      released.length = 0
    }
    const save = add()
    if (action === 'hidden') doc.hidden = true
    if (action === 'arrow roundtrip') {
      surface.emit('keydown', { key: 'ArrowLeft' })
      surface.emit('keydown', { key: 'ArrowRight' })
    }
    if (action === 'scroll roundtrip') {
      surface.scrollLeft = 19
      surface.emit('scroll')
      surface.scrollLeft = 0
      surface.emit('scroll')
    }
    if (action === 'pending zoom') {
      controls.get('[data-zoom="in"]').emit('click')
      controls.get('[data-zoom="out"]').emit('click')
    }
    if (action === 'pending pan') surface.emit('keydown', { key: 'ArrowUp' })
    const chosen = transform()
    pending.resolve({ ok: true, json: async () => ({ revision: '2', graph }) })
    await save
    assert.equal(fetch.mock.callCount(), action.startsWith('retry') ? 2 : 1)
    const final = transform()
    assert.deepEqual(released, [final])
    if (action === 'untouched' || action === 'retry') {
      assert.ok(final[1] + 15 * final[2] >= 0)
      assert.ok(final[1] + (y + 96) * final[2] <= 170)
      assert.ok(final[2] >= .65 && final[2] <= chosen[2])
    } else assert.deepEqual(final, chosen)
    viewport.resize(520, 340)
    t.mock.timers.tick(160)
    assert.deepEqual(transform(), final)
  })
}

async function additions(t) {
  const canvas = await loadCanvas(t)
  const { root, surface, controls, doc } = canvas
  const graph = JSON.parse(doc.getElementById('workbench-workflow-data').textContent)
  const actions = []
  const summary = { before: button => actions.push(button), getBoundingClientRect: () => ({ left: 360, top: 0 }) }
  controls.set('[data-kinds]', summary)
  const card = { left: 50, right: 240, top: 500, bottom: 596 }
  const port = { left: 235, right: 245, top: 543, bottom: 553 }
  surface.getBoundingClientRect = () => ({ left: 20, right: 500, top: 30, bottom: 350, width: 480, height: 320 })
  const make = doc.createElement
  doc.createElement = tag => {
    const item = make(tag)
    item.querySelectorAll = selector => selector === '[data-port]' ? item.children.filter(c => c.dataset.port) : []
    item.getBoundingClientRect = () => item.dataset.port ? port : card
    return item
  }
  const add = root.querySelectorAll('[data-add-node]')[0].listeners.click[0]
  fetch.mock.mockImplementation(async () => {
    graph.nodes.push({ title: 'More', kind: 'input', x: 220, y: graph.nodes.length * 250 })
    return { ok: true, json: async () => ({ revision: String(graph.nodes.length - 1), graph }) }
  })
  controls.get('[data-zoom="out"]').emit('click')
  return { ...canvas, add, actions, card, port, summary }
}

test('only the latest offscreen addition offers a one-use jump at the chosen zoom', async t => {
  const { add, actions, transform, doc, editor } = await additions(t)
  const start = transform()
  await add()
  await add()
  assert.equal(actions.length, 2)
  assert.ok(actions[0].removed)
  actions[0].emit('click')
  assert.deepEqual(transform(), start)
  actions[1].emit('click')
  assert.ok(actions[1].removed)
  assert.equal(transform()[2], start[2])
  assert.notEqual(transform()[1], start[1])
  assert.equal(doc.activeElement.dataset.nodeIndex, 3)
  doc.activeElement.emit('keydown', { key: 'Enter', repeat: true })
  assert.ok(!editor.open)
  doc.activeElement.emit('keydown', { key: 'Enter' })
  assert.ok(editor.open)
  assert.equal(fetch.mock.callCount(), 2)
})

test('a clipped port qualifies even when its card fits, until the view changes', async t => {
  const { add, actions, card, port, transform, doc, surface, viewport } = await additions(t)
  Object.assign(card, { left: 305, right: 495, top: 100, bottom: 196 })
  Object.assign(port, { left: 490, right: 500, top: 143, bottom: 153 })
  await add()
  assert.equal(actions.length, 0)
  port.right++
  await add()
  assert.equal(actions.length, 1)
  assert.equal(actions[0].textContent, '定位新增节点 4')
  const start = transform()
  viewport.resize(480, 320)
  assert.ok(!actions[0].removed)
  doc.hidden = true
  doc.emit('visibilitychange')
  doc.hidden = false
  assert.ok(actions[0].removed)
  actions[0].emit('click')
  await add()
  surface.scrollLeft = 5
  surface.emit('scroll')
  surface.scrollLeft = 0
  assert.ok(actions[1].removed)
  actions[1].emit('click')
  await add()
  viewport.resize(480, 319)
  assert.ok(actions[2].removed)
  actions[2].emit('click')
  assert.deepEqual(transform(), start)
  assert.equal(fetch.mock.callCount(), 4)
})

test('an addition never takes space from a packed toolbar or hint', async t => {
  const { add, actions, controls, doc, surface, summary, transform } = await additions(t)
  summary.getBoundingClientRect = () => ({ left: 360, top: actions.length ? 25 : 0 })
  controls.set('.tl-wf-canvas-hint', { offsetHeight: 20 })
  doc.createRange = () => ({ selectNodeContents() {}, getBoundingClientRect: () => ({ right: 354 }) })
  surface.before = button => { button.getBoundingClientRect = () => ({ left: 360 }) }
  const start = transform()
  await add()
  assert.equal(actions.length, 1)
  assert.ok(actions[0].removed)
  actions[0].emit('click')
  assert.deepEqual(transform(), start)
  assert.equal(fetch.mock.callCount(), 1)
})

test('undo on a reopened canvas fits the restored graph only until manual zoom', async t => {
  const { controls, transform } = await loadCanvas(t)
  const undo = controls.get('[data-undo-delete]').listeners.click[0]
  const restored = [{ title: 'A', kind: 'input', x: 5, y: 15 }, { title: 'B', kind: 'review', x: 218, y: 15 }]
  fetch.mock.mockImplementation(async () => ({
    ok: true, json: async () => ({ revision: 2, graph: { nodes: restored, edges: [[0, 1]] } }),
  }))
  for (const y of [215, 310]) {
    restored.push({ title: 'Restored', kind: 'review', x: 5, y })
    if (y === 310) controls.get('[data-zoom="in"]').emit('click')
    const prior = transform()
    controls.get('[data-undo-delete]').hidden = false
    await undo()
    if (y === 215) assert.ok(transform()[1] + (y + 96) * transform()[2] <= 320)
    else assert.deepEqual(transform(), prior)
  }
})

test('receipt rows keep a framed graph in place but cannot cover the nodes', async t => {
  const feedback = { offsetHeight: 0 }
  const { viewport, transform, controls } = await loadCanvas(t, undefined, (_root, _layer, elements) => {
    elements.set('.wf-feedback', feedback)
  })
  t.mock.timers.enable({ apis: ['setTimeout'] })
  viewport.resize(480, 320)
  for (const fit of [false, true]) {
    if (fit) controls.get('[data-fit]').emit('click')
    const before = transform()
    for (const row of [35, 54, 0]) {
      feedback.offsetHeight = row
      viewport.resize(480, 320 - row)
      t.mock.timers.tick(200)
      assert.deepEqual(transform(), before)
    }
  }
  feedback.offsetHeight = 190
  viewport.resize(480, 130)
  const before = transform()
  t.mock.timers.tick(200)
  assert.ok(transform()[2] < before[2])
})

test('untouched fit follows settled surface size until a user takes over', async t => {
  const { viewport, transform, controls, surface } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  // Deliver the initial observation before simulating a later splitter drag.
  viewport.resize(480, 320)
  const start = transform()
  const point = { isPrimary: true, button: 0, pointerId: 1, clientX: 9, clientY: 5 }
  surface.emit('pointerdown', point)
  surface.emit('pointerup', point)
  viewport.resize(310, 140)
  viewport.resize(350, 190)
  assert.deepEqual(transform(), start)
  t.mock.timers.tick(250)
  const fitted = transform()
  assert.ok(fitted[2] < 1 && fitted[2] > .65)
  viewport.resize(480, 320)
  t.mock.timers.tick(250)
  assert.deepEqual(transform(), start)
  viewport.resize(350, 190)
  controls.get('[data-zoom="in"]').emit('click')
  const chosen = transform()
  t.mock.timers.tick(250)
  viewport.resize(310, 140)
  t.mock.timers.tick(250)
  assert.deepEqual(transform(), chosen)
})

test('explicit Fit follows a settled split and keeps the full Fit range after hiding', async t => {
  const { viewport, controls, transform } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const fit = () => controls.get('[data-fit]').emit('click')
  viewport.resize(960, 600)
  fit()
  const enlarged = transform()
  assert.equal(enlarged[2], 1.6)
  viewport.resize(600, 320)
  viewport.resize(0, 0)
  t.mock.timers.tick(200)
  assert.deepEqual(transform(), enlarged)
  viewport.resize(280, 130)
  viewport.resize(240, 118)
  t.mock.timers.tick(50)
  assert.deepEqual(transform(), enlarged)
  t.mock.timers.tick(150)
  const small = transform()
  assert.ok(small[2] < .65 && small[2] > .05)
  fit()
  assert.deepEqual(transform(), small)
  viewport.resize(960, 600)
  t.mock.timers.tick(200)
  assert.deepEqual(transform(), enlarged)
  assert.equal(fetch.mock.callCount(), 0)
})

test('manual actions and editing cancel a pending explicit Fit without modifying a draft', async t => {
  const { viewport, controls, transform, surface, layer, editor, title } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  for (const takeOver of [
    () => controls.get('[data-zoom="in"]').emit('click'),
    () => surface.emit('keydown', { key: 'ArrowRight' }),
    () => { surface.scrollTop = 8; surface.emit('scroll'); surface.scrollTop = 0 },
    () => layer.children[0].emit('keydown', { key: 'Enter' }),
  ]) {
    viewport.resize(840, 480)
    controls.get('[data-fit]').emit('click')
    viewport.resize(320, 160)
    takeOver()
    const chosen = transform()
    if (editor.open) title.value = 'Unsaved'
    t.mock.timers.tick(200)
    viewport.resize(420, 190)
    t.mock.timers.tick(200)
    assert.deepEqual(transform(), chosen)
  }
  assert.ok(editor.open)
  assert.equal(title.value, 'Unsaved')
  assert.equal(fetch.mock.callCount(), 0)
})

test('a pending resize does not move a dragged node or reframe the cancelled drag', async t => {
  const { viewport, transform, surface, layer } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  // Deliver the initial observation before simulating a later splitter drag.
  viewport.resize(480, 320)
  const start = transform()
  const target = layer.children[0]
  target.closest = selector => selector.includes('data-node-index') ? target : null
  const point = { isPrimary: true, button: 0, pointerId: 2, clientX: 6, clientY: 8, target }
  viewport.resize(350, 190)
  surface.emit('pointerdown', point)
  surface.emit('pointermove', { ...point, clientX: 30 })
  t.mock.timers.tick(250)
  assert.notEqual(target.style.left, '5px')
  surface.emit('lostpointercapture', point)
  assert.equal(target.style.left, '5px')
  assert.deepEqual(transform(), start)
})

test('a burst preserves cursor pivots including native scroll and yields to resize or reset', async t => {
  const { surface, frames, viewport, wheel, transform, controls } = await loadCanvas(t)
  surface.scrollTop = 38
  let [x, y, scale] = transform()
  wheel(0)
  assert.deepEqual(transform(), [x, y, scale])
  assert.equal(frames.size, 0)
  for (const [a, b, delta] of [[80, 60, -1], [120, 150, 1], [180, 230, -1]]) {
    wheel(delta, a, b)
    const factor = delta < 0 ? 1.1 : .9
    x = a - (a - x) * factor
    y = b + 38 - (b + 38 - y) * factor
    scale *= factor
  }
  assert.deepEqual([...frames.keys()], [0])
  viewport.emit('resize')
  assert.deepEqual(transform(), [Math.round(x), Math.round(y), scale])
  assert.equal(frames.size, 0)
  wheel(-1)
  controls.get('[data-zoom="reset"]').emit('click')
  assert.equal(frames.size, 0)
  assert.equal(transform()[2], 1)
  controls.get('[data-fit]').emit('click')
  assert.equal(surface.scrollTop, 0)
})

test('wheel while panning preserves the next pointer delta', async t => {
  const { surface, wheel, transform, frames } = await loadCanvas(t)
  const at = n => ({ isPrimary: true, pointerId: 1, button: 0, clientX: n, clientY: n })
  surface.emit('pointerdown', at(10))
  surface.emit('pointermove', at(20))
  wheel(-1, 340, 270)
  const [frame] = frames.values()
  frames.clear()
  frame?.()
  const [x, y] = transform()
  surface.emit('pointermove', at(24))
  surface.emit('pointerup', at(24))
  assert.deepEqual(transform().slice(0, 2), [x + 4, y + 4])
})

test('context menu opens the intended editor, rejects stale actions and restores focus on Cancel', async t => {
  const { root, layer, frames, wheel, transform, editor, title, doc, cancel } = await loadCanvas(t)
  const [first, second] = layer.children
  wheel(-1)
  first.emit('contextmenu', { clientX: 99, clientY: 120 })
  assert.equal(frames.size, 0)
  const stale = doc.activeElement
  assert.ok(stale, 'context menu must focus its edit command')
  second.emit('keydown', { key: 'F10', shiftKey: true })
  const current = doc.activeElement
  stale.emit('click')
  assert.ok(!editor.open)
  assert.ok(root.children[0].removed)
  const view = transform()
  current.emit('click')
  assert.equal(title.value, 'B')
  title.value = 'unsaved'
  cancel.focus()
  cancel.emit('click')
  assert.equal(doc.activeElement, second)
  assert.deepEqual(second.focusedWith, { preventScroll: true })
  assert.deepEqual(transform(), view)
  second.emit('contextmenu', { clientX: 99, clientY: 120 })
  doc.activeElement.emit('keydown', { key: 'Escape' })
  assert.equal(doc.activeElement, second)
  assert.equal(editor.open, false)
})

test('inline node save protects both fields through failure and retry, then unlocks on reuse', async t => {
  const { root, controls, layer, editor, title, cancel } = await loadCanvas(t)
  const form = editor.querySelector('form')
  const description = editor.querySelector('textarea')
  const submit = { textContent: '保存节点' }
  form.elements = { node_title: title, description }
  form.querySelector = key => key === '[type=submit]' ? submit : undefined
  controls.set('[name="csrfmiddlewaretoken"]', { value: 'fixture' })
  root.removeAttribute = () => {}
  let release
  globalThis.fetch.mock.mockImplementation(() => new Promise(resolve => { release = resolve }))
  layer.children[0].emit('keydown', { key: 'Enter' })
  description.value = 'first'
  title.readOnly = true
  description.readOnly = false
  for (const ok of [false, true]) {
    form.emit('submit')
    form.emit('submit')
    assert.equal(globalThis.fetch.mock.callCount(), ok ? 2 : 1)
    assert.equal(submit.textContent, '保存中…')
    assert(title.readOnly && description.readOnly && !cancel.disabled)
    release({ ok, json: async () => ok
      ? { revision: '2', node: { title: 'A', description: 'retry', kind: 'input', x: 5, y: 15 } }
      : { error: 'rejected' } })
    await new Promise(resolve => setImmediate(resolve))
    assert.equal(editor.open, !ok)
    assert(title.readOnly && !description.readOnly)
    assert.equal(submit.textContent, '保存节点')
    if (!ok) description.value = 'retry'
  }
  layer.children[0].emit('keydown', { key: 'Enter' })
  assert.equal(description.value, 'retry')
  assert.equal(description.readOnly, false)
})

test('popup save ignores stale messages and restores prior control state on failure', () => {
  const field = () => ({ addEventListener(name, fn) { this[name] = fn } })
  const title = { value: 'A', readOnly: false, focus() {}, select() {} }
  const description = { value: 'note', readOnly: true }
  const remove = { ...field(), disabled: true }
  const submit = { disabled: false, textContent: '保存节点' }
  const cancel = field(), status = {}, form = field()
  const controls = { form, '[type=submit]': submit, '[data-remove-node]': remove,
    '[data-editor-message]': status, '[data-node-cancel]': cancel }
  form.querySelector = key => controls[key]
  form.elements = { node_title: title, description }
  const editor = { dataset: { node: '0', revision: '1' }, querySelector: form.querySelector }
  const posts = []
  const window = { ...field(), opener: { postMessage: payload => posts.push(payload) }, close() { this.closed = true } }
  const origin = 'https://fixture.invalid'
  const js = readFileSync(new URL('../static/enterprise_portal/workbench-workflow-node-editor.js', import.meta.url), 'utf8')
  runInNewContext(js, { document: { querySelector: () => editor }, window, location: { origin } })
  const reply = (revision, saved) => window.message({ source: window.opener, origin,
    data: { type: 'workflow-node-result', index: 0, revision, saved, error: 'rejected' } })
  form.submit({ preventDefault() {} })
  form.submit({ preventDefault() {} })
  reply('2', true)
  assert.equal(posts.length, 1)
  assert(title.readOnly && description.readOnly && submit.disabled && !cancel.disabled && !window.closed)
  assert.equal(submit.textContent, '保存中…')
  reply('1', false)
  assert(!title.readOnly && description.readOnly && !submit.disabled && remove.disabled)
  assert.equal(status.textContent, 'rejected')
  assert.equal(submit.textContent, '保存节点')
  title.value = 'B'
  form.submit({ preventDefault() {} })
  reply('1', true)
  assert.equal(posts[1].title, 'B')
  assert(window.closed)
})

test('another primary pointer cannot replace a captured node drag or its cancellation', async t => {
  const { layer, surface, transform } = await loadCanvas(t)
  const [node, other] = layer.children
  for (const item of [node, other]) item.closest = key => key === '.tl-wf-node[data-node-index]' ? item : null
  const first = { target: node, button: 0, pointerId: 4, pointerType: 'mouse', isPrimary: true, clientX: 20, clientY: 40 }
  const second = { ...first, target: surface, pointerId: 7, pointerType: 'touch' }
  const view = transform()
  const start = () => {
    surface.emit('pointerdown', first)
    surface.emit('pointermove', { ...first, clientX: 44 })
    assert.notEqual(node.style.left, '5px')
  }
  start()
  surface.emit('pointerdown', second)
  surface.emit('pointermove', { ...second, clientY: 86 })
  surface.emit('lostpointercapture', second)
  surface.emit('lostpointercapture', first)
  assert.equal(node.style.left, '5px')
  assert.deepEqual(transform(), view)
  assert.equal(fetch.mock.callCount(), 0)

  start()
  surface.emit('pointerdown', { ...second, target: other })
  await surface.listeners.pointerup[0](second)
  surface.emit('pointermove', { ...first, clientX: 68 })
  const left = node.style.left
  fetch.mock.mockImplementation(async (url, init) => {
    assert.equal(init.body.get('index'), '0')
    assert.equal(init.body.get('x') + 'px', left)
    return { ok: true, json: async () => ({
      revision: '2', node: { title: 'A', kind: 'input', x: parseInt(left, 10), y: 15 },
    }) }
  })
  await surface.listeners.pointerup[0]({ ...first, clientX: 68 })
  assert.equal(fetch.mock.callCount(), 1)
  assert.equal(other.style.left, '218px')
})

test('port and pan capture are exclusive even for different primary types', async t => {
  const { layer, surface, transform } = await loadCanvas(t)
  const [node] = layer.children
  const port = node.children.find(element => element.dataset.port === 'out')
  node.querySelector = () => port
  let captured = 0
  port.setPointerCapture = () => { captured++ }
  const touch = { isPrimary: true, button: 0, clientX: 20, clientY: 40, pointerId: 4, pointerType: 'touch' }
  const mouse = { ...touch, pointerId: 1, pointerType: 'mouse' }
  surface.emit('pointerdown', mouse)
  port.emit('pointerdown', touch)
  assert.equal(captured, 0)
  surface.emit('lostpointercapture', mouse)
  port.emit('pointerdown', touch)
  assert.equal(captured, 1)
  const view = transform()
  surface.emit('pointerdown', mouse)
  surface.emit('pointermove', { ...mouse, clientX: 50 })
  assert.deepEqual(transform(), view)
  surface.emit('lostpointercapture', touch)
  surface.emit('pointerdown', mouse)
  surface.emit('pointermove', { ...mouse, clientX: 50 })
  surface.emit('pointerup', mouse)
  assert.notDeepEqual(transform(), view)
  assert.equal(fetch.mock.callCount(), 0)
})

test('a captured connector marks only a compatible receiver and clears it before any save', async t => {
  const kinds = ['review', 'review', 'review', 'output', 'input', 'review', 'output']
  const { layer, surface, doc, transform } = await loadCanvas(t, undefined, (_root, _layer, _controls, doc) => {
    doc.getElementById = () => ({ textContent: JSON.stringify({
      nodes: kinds.map((kind, i) => ({ kind, title: String(i), x: i * 210, y: 40 })),
      edges: [[0, 1], [1, 2], [2, 3]],
    }) })
  })
  const nodes = layer.children
  for (const node of nodes) {
    node.closest = () => node
    node.querySelector = selector => node.children.find(el => el.dataset.port === (selector.includes('"in"') ? 'in' : 'out'))
  }
  const port = nodes[2].querySelector('[data-port="out"]')
  const down = { isPrimary: true, button: 0, pointerId: 7, clientX: 20, clientY: 40 }
  const over = { ...down, target: port, clientX: 90 }
  const view = transform()
  let hit
  doc.elementFromPoint = () => hit
  const move = (node, expected) => {
    hit = node
    surface.emit('pointermove', over)
    assert.deepEqual(nodes.filter(n => n.dataset.linkTarget != null).map(n => String(n.dataset.nodeIndex)), expected)
  }
  for (const end of ['pointercancel', 'lostpointercapture', 'keydown', 'pointerup']) {
    port.emit('pointerdown', down)
    hit = nodes[5]
    surface.emit('pointermove', { ...down, target: port, clientX: down.clientX + 3 })
    assert.equal(hit.dataset.linkTarget, undefined)
    move(nodes[5], ['5'])
    surface.emit('pointercancel', { pointerId: 8 })
    assert.equal(nodes[5].dataset.linkTarget, '')
    move(nodes[6], ['6'])
    surface.emit('pointerleave', over)
    assert.equal(nodes[6].dataset.linkTarget, undefined)
    // Self, ancestors, duplicate, source-only, foreign surface and empty space.
    for (const node of [nodes[2], nodes[0], nodes[1], nodes[3], nodes[4], { ...nodes[5], closest() { return this } }, null]) {
      move(nodes[5], ['5'])
      move(node, [])
    }
    move(nodes[6], ['6'])
    hit = null // Release must use fresh coordinates, not the last highlighted node.
    surface.emit(end, { ...over, key: 'Escape' })
    assert.equal(nodes[6].dataset.linkTarget, undefined)
    assert.deepEqual(transform(), view)
    assert.equal(fetch.mock.callCount(), 0)
  }
})

test('a full canvas does not advertise another edge during a port drag', async t => {
  const nodes = Array.from({ length: 15 }, (_, i) => ({ kind: 'review', title: String(i), x: i * 210, y: 20 }))
  const edges = nodes.flatMap((_, i) => nodes.slice(i + 1).map((_, j) => [i, i + j + 1])).slice(0, 80)
  const { layer, surface, doc } = await loadCanvas(t, undefined, (_root, _layer, _controls, doc) => {
    doc.getElementById = () => ({ textContent: JSON.stringify({ nodes, edges }) })
  })
  const from = layer.children[13], to = layer.children[14]
  const port = from.children.find(c => c.dataset.port === 'out')
  from.querySelector = () => port
  to.querySelector = () => to.children.find(c => c.dataset.port === 'in')
  to.closest = doc.elementFromPoint = () => to
  const point = { isPrimary: true, button: 0, pointerId: 3, clientX: 20, clientY: 30 }
  port.emit('pointerdown', point)
  surface.emit('pointermove', { ...point, target: port, clientX: 140 })
  assert.equal(to.dataset.linkTarget, undefined)
  surface.emit('pointercancel', point)
  assert.equal(fetch.mock.callCount(), 0)
})

function starterCanvas(t, width, height) {
  return loadCanvas(t, undefined, (root, _layer, controls, doc, box) => {
    delete root.dataset.editUrl
    controls.delete('.tl-wf-tabs a[aria-current="page"]')
    Object.assign(box, { width, height })
    doc.getElementById = () => ({ textContent: JSON.stringify({
      nodes: [{ title: '输入', kind: 'input', x: 40, y: 60 }], edges: [],
    }) })
  })
}

function assertStarterVisible(transform, width, height) {
  const [x, y, scale] = transform()
  assert.ok(x + 40 * scale >= 0 && x + 230 * scale <= width, 'starter exceeds width')
  assert.ok(y + 60 * scale >= 0 && y + 156 * scale <= height, 'starter bottom clipped')
  assert.ok(scale > 0 && scale <= 1)
}

test('starter card fits on first compact mount without changing the real graph', async t => {
  const { transform } = await starterCanvas(t, 660, 140)
  assertStarterVisible(transform, 660, 140)
  assert.deepEqual(transform(), [0, -24, 1])
})

test('starter card follows hide, return and toolbar wrap until manual zoom', async t => {
  const { transform, viewport, controls } = await starterCanvas(t, 960, 320)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  assert.deepEqual(transform(), [0, 0, 1])
  for (const [width, height] of [[0, 0], [660, 140], [186, 98], [960, 320]]) {
    viewport.resize(width, height)
    t.mock.timers.tick(180)
    if (width) assertStarterVisible(transform, width, height)
  }
  assert.deepEqual(transform(), [0, 0, 1])
  viewport.resize(660, 140)
  controls.get('[data-zoom="in"]').emit('click')
  const manual = transform()
  t.mock.timers.tick(180)
  viewport.resize(590, 120)
  t.mock.timers.tick(180)
  assert.deepEqual(transform(), manual)
})

test('starter mounted hidden becomes visible at the first nonzero size', async t => {
  const { transform, viewport } = await starterCanvas(t, 0, 0)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  viewport.resize(660, 140)
  t.mock.timers.tick(180)
  assertStarterVisible(transform, 660, 140)
})


test('a saved graph settles as soon as a hidden guest gets real bounds', async t => {
  const { viewport, transform } = await loadCanvas(t, undefined,
    (_root, _layer, _controls, _doc, box) => Object.assign(box, { width: 0, height: 0 }))
  t.mock.timers.enable({ apis: ['setTimeout'] })
  viewport.resize(960, 0)
  viewport.resize(960, 320)
  const first = transform()
  assert.ok(first[0] > 0 && first[1] > 0 && first[2] === 1, 'first visible frame should be centered')
  t.mock.timers.tick(180)
  assert.deepEqual(transform(), first)
  viewport.resize(550, 210)
  t.mock.timers.tick(90)
  assert.deepEqual(transform(), first, 'ordinary splitter movement stays debounced')
  t.mock.timers.tick(90)
  assert.notDeepEqual(transform(), first)
  assert.equal(fetch.mock.callCount(), 0)
})

test('a hidden draft has no clipped first frame in a short split', async t => {
  const { transform, viewport } = await starterCanvas(t, 0, 0)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  viewport.resize(660, 140)
  assertStarterVisible(transform, 660, 140)
  const visible = transform()
  t.mock.timers.tick(200)
  assert.deepEqual(transform(), visible)
})


test('provisional positive bounds do not survive the first observer delivery', async t => {
  const { transform, viewport } = await loadCanvas(t, undefined,
    (_root, _layer, _controls, _doc, box) => Object.assign(box, { width: 193, height: 103 }))
  t.mock.timers.enable({ apis: ['setTimeout'] })
  assert.equal(transform()[2], .9)
  viewport.resize(960, 320)
  const first = transform()
  assert.ok(first[0] > 0 && first[1] > 0 && first[2] === 1, 'stale provisional scale')
  t.mock.timers.tick(180)
  assert.deepEqual(transform(), first)
})

test('first real bounds do not override user zoom or a normal first splitter drag', async t => {
  const { transform, controls, viewport } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const normal = transform()
  viewport.resize(480, 320)
  viewport.resize(890, 260)
  assert.deepEqual(transform(), normal)
  controls.get('[data-zoom="in"]').emit('click')
  const chosen = transform()
  viewport.resize(950, 300)
  t.mock.timers.tick(150)
  assert.deepEqual(transform(), chosen)
})

test('a gesture already in progress wins even on first observation', async t => {
  const { viewport, transform, surface, layer } = await loadCanvas(t)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const start = transform()
  const target = layer.children[0]
  target.closest = selector => selector.includes('data-node-index') ? target : null
  const point = { isPrimary: true, button: 0, pointerId: 3, clientX: 6, clientY: 8, target }
  surface.emit('pointerdown', point)
  viewport.resize(350, 190)
  surface.emit('pointermove', { ...point, clientX: 26 })
  assert.notEqual(target.style.left, '5px')
  surface.emit('lostpointercapture', point)
  t.mock.timers.tick(180)
  assert.deepEqual(transform(), start)
  assert.equal(target.style.left, '5px')
  assert.equal(fetch.mock.callCount(), 0)
})

test('manual zoom in a hidden guest takes precedence over an automatic fit', async t => {
  const { viewport, transform, controls } = await starterCanvas(t, 0, 0)
  t.mock.timers.enable({ apis: ['setTimeout'] })
  controls.get('[data-zoom="in"]').emit('click')
  const chosen = transform()
  viewport.resize(660, 140)
  t.mock.timers.tick(180)
  assert.deepEqual(transform(), chosen)
})

test('canvas title and starter actions each have one source', () => {
  const template = readFileSync(new URL('../templates/enterprise_portal/workbench_workflow_canvas.html', import.meta.url), 'utf8')
  assert.doesNotMatch(template, /{{ canvas\.title/)
  assert.match(template, /data-rename-tab data-workflow-title/)
  assert.equal(template.match(/name="template" value="review"/g).length, 1)
  assert.equal(template.match(/'enterprise-portable-canvas' %}/g).length, 1)
  const tools = template.split('<div data-tools></div>')[1].split('</details>')[0]
  assert.doesNotMatch(tools, /href=|从工作流导入工具节点/)
  assert.match(tools, /wf-tools-empty/)
  assert.match(tools, /wf-tools-locate/)
  assert.match(template, /tl-wf-doc-actions[^]*?data-reload[^]*?<\/details>/)
  assert.doesNotMatch(template.split('class="tl-wf-body"')[1], /name="template"|导入已有工作流/)
})

test('a node highlights only real connections and focus survives pointer leave', async t => {
  const { layer } = await loadCanvas(t)
  const edge = layer.querySelector('svg').children[0]
  const attrs = new Set()
  edge.setAttribute = key => attrs.add(key)
  edge.removeAttribute = key => attrs.delete(key)
  layer.children[0].emit('pointerenter')
  layer.children[1].emit('focusin')
  layer.children[0].emit('pointerleave')
  assert.deepEqual([...attrs], ['data-near-focus'])
  layer.children[1].emit('focusout')
  assert.equal(attrs.size, 0)
})

test('node menu follows links in either direction without saving or dispatching', async t => {
  const { layer, root, doc, transform } = await loadCanvas(t)
  const fetch = t.mock.method(globalThis, 'fetch', () => assert.fail('unexpected request'))
  const initial = transform()[2]
  for (const [i, name] of [[0, '下一步 · B'], [1, '上一步 · A']]) {
    layer.children[i].emit('contextmenu', { clientX: 99, clientY: 120 })
    const menu = root.children.at(-1)
    const [edit, next] = menu.children
    assert.equal(doc.activeElement, edit)
    edit.emit('keydown', { key: 'ArrowDown', currentTarget: edit })
    assert.equal(doc.activeElement, next)
    assert.equal(next.textContent, name)
    next.emit('click')
    assert.equal(doc.activeElement, layer.children[1-i])
    assert.equal(transform()[2], initial)
    assert.ok(menu.removed)
  }
  assert.equal(fetch.mock.callCount(), 0)
})

for (const span of [1650, 900]) {
  test('saved graph holds position on height-only expansion and return, span ' + span, async t => {
    const row = span === 1650 ? 499 : 699
    const nodes = [{ title: 'A', kind: 'input', x: 40, y: 60 },
      { title: 'B', kind: 'review', x: 40 + span, y: 60 },
      { title: 'C', kind: 'output', x: 40 + span, y: row }]
    const { viewport, transform, controls } = await loadCanvas(t, undefined, (root, _layer, _controls, doc, box) => {
      Object.assign(box, { width: 1424, height: 624 })
      doc.getElementById = () => ({ textContent: JSON.stringify({ nodes, edges: [[0, 1]] }) })
    })
    t.mock.timers.enable({ apis: ['setTimeout'] })
    viewport.resize(1424, 624)
    const original = transform()
    if (span === 1650) assert.equal(original[2], .75)
    const positions = [original]
    for (const height of [781, 1015, 781, 624]) {
      viewport.resize(1424, height)
      t.mock.timers.tick(150)
      positions.push(transform())
    }
    t.diagnostic('trajectory ' + span + ' ' + JSON.stringify(positions.map(([x, y, k]) => [x, y, k, y + 60 * k, y + row * k])))
    for (const frame of positions) assert.deepEqual(frame, original)
    viewport.resize(1424, 1015)
    controls.get('[data-fit]').emit('click')
    assert.notDeepEqual(transform(), original)
    viewport.resize(1424, 624)
    t.mock.timers.tick(150)
    assert.deepEqual(transform(), original)
    viewport.resize(1424, 1015)
    t.mock.timers.tick(150)
    assert.notDeepEqual(transform(), original, 'explicit Fit continues tracking the viewport')
    assert.equal(fetch.mock.callCount(), 0)
  })
}

test('height growth still recovers clipped saved graphs and width changes refit', async t => {
  const { viewport, transform } = await loadCanvas(t, undefined, (_root, _layer, _controls, _doc, box) => {
    Object.assign(box, { height: 80 })
  })
  t.mock.timers.enable({ apis: ['setTimeout'] })
  viewport.resize(480, 80)
  const clipped = transform()
  viewport.resize(480, 320)
  t.mock.timers.tick(150)
  assert.notDeepEqual(transform(), clipped)
  const fitted = transform()
  viewport.resize(480, 155)
  t.mock.timers.tick(150)
  assert.notDeepEqual(transform(), fitted)
  viewport.resize(660, 320)
  t.mock.timers.tick(150)
  assert.notEqual(transform()[0], fitted[0])
  assert.equal(fetch.mock.callCount(), 0)
})

async function previewCanvas(t) {
  let panel, pin, heading, content, invalidate
  const original = Object.getOwnPropertyDescriptor(globalThis, 'MutationObserver')
  globalThis.MutationObserver = class {
    constructor(callback) { invalidate = callback }
    observe() {}
  }
  t.after(() => original ? Object.defineProperty(globalThis, 'MutationObserver', original) : delete globalThis.MutationObserver)
  const fixture = await loadCanvas(t, undefined, (root, layer, controls, doc) => {
    heading = doc.createElement()
    content = doc.createElement()
    content.replaceChildren = () => { content.children = [] }
    pin = doc.createElement()
    pin.hasAttribute = () => false
    pin.closest = () => pin
    panel = Object.assign(doc.createElement(), {
      parentElement: root, hidden: true, contains: target => target === pin,
      querySelector: key => ({ '[data-step-heading]': heading, '[data-step-content]': content, '[data-step-pin]': pin })[key],
    })
    controls.set('[data-node-preview]', panel)
    doc.getElementById = () => ({ textContent: JSON.stringify({
      nodes: [
        { kind: 'input', title: 'fixture-title', description: 'fixture-data', x: 20, y: 10 },
        { kind: 'review', title: 'fixture-peer', x: 250, y: 10 },
      ],
      edges: [[0, 1]],
    }) })
  })
  const [a, b] = fixture.layer.children
  a.getBoundingClientRect = () => ({ left: 32, top: 30, width: 190, height: 96 })
  b.getBoundingClientRect = () => ({ left: 302, top: 262, width: 190, height: 96 })
  const text = item => [item.textContent, ...item.children.map(text)].join(' ')
  return { ...fixture, panel, pin, heading, a, b, invalidate, metadata: () => text(content) }
}

test('node preview shows safe topology, flips at edges and supports keyboard selection without dispatch', async t => {
  const { panel, pin, heading, a, b, doc, root, metadata } = await previewCanvas(t)
  a.emit('click', { detail: 1 })
  assert.equal(heading.textContent, '节点 01 · 输入')
  assert.equal(panel.style.left, '214px')
  assert.equal(panel.style.top, '23px')
  assert.match(metadata(), /下游输出 · 1.*02 · 人工确认/)
  assert.match(metadata(), /说明 12 字/)
  assert.doesNotMatch(metadata(), /fixture/)
  b.emit('keydown', { key: ' ' })
  assert.equal(doc.activeElement, pin)
  assert.equal(heading.textContent, '节点 02 · 人工确认')
  assert.match(metadata(), /上游输入 · 1.*01 · 输入/)
  assert.equal(panel.style.left, '132px')
  assert.equal(panel.style.top, '255px')
  root.emit('keydown', { key: 'Escape', target: pin })
  assert.equal(panel.hidden, true)
  assert.equal(b.dataset.previewed, undefined)
  assert.equal(fetch.mock.callCount(), 0)
})

test('a pinned preview ignores hover and closes immediately on a revision conflict', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const { panel, pin, a, b, root, metadata } = await previewCanvas(t)
  a.emit('pointerenter', { pointerType: 'touch' })
  t.mock.timers.tick(300)
  assert.equal(panel.hidden, true)
  a.emit('pointerenter', { pointerType: 'mouse' })
  t.mock.timers.tick(229)
  assert.equal(panel.hidden, true)
  t.mock.timers.tick(1)
  assert.equal(a.dataset.previewed, 'hover')
  panel.emit('click', { target: pin })
  b.emit('pointerenter', { pointerType: 'mouse' })
  t.mock.timers.tick(300)
  assert.equal(a.dataset.previewed, 'pinned')
  root.emit('workflow-revision-stale')
  assert.equal(panel.hidden, true)
  assert.equal(metadata(), '')
  b.emit('click', { detail: 1 })
  assert.equal(panel.hidden, true)
  assert.equal(fetch.mock.callCount(), 0)
})

test('a replaced canvas invalidates preview even when its revision number is unchanged', async t => {
  const { panel, a, b, root, invalidate } = await previewCanvas(t)
  a.emit('click', { detail: 1 })
  assert.equal(panel.hidden, false)
  root.dataset.canvasId = 'another-document'
  invalidate()
  b.emit('click', { detail: 1 })
  assert.equal(panel.hidden, true)
  assert.equal(fetch.mock.callCount(), 0)
})
