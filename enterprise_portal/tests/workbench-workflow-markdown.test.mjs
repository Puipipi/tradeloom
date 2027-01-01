import assert from 'node:assert/strict'
import test from 'node:test'

const canvasModule = new URL('../static/enterprise_portal/workbench-workflow-canvas.js', import.meta.url)

async function mountCanvas(t, title, graph, clipboard, viewport) {
  const message = { hidden: true }
  const edgeLayer = { replaceChildren() {}, append() {} }
  const layer = { querySelector: () => edgeLayer, append() {}, style: {} }
  const controller = { addEventListener() {} }
  const controls = () => ({ addEventListener(type, callback) { this[type] = callback } })
  const bounds = viewport ?? { width: 0, height: 0 }
  const surface = {
    ...controls(), getBoundingClientRect: () => bounds,
    get clientWidth() { return bounds.width }, get clientHeight() { return bounds.height },
    focus() {}, setPointerCapture() {},
  }
  let click
  const selectors = new Map([
    ['.tl-wf-tabs [aria-current="page"]', { title }],
    ['.tl-wf-surface', surface],
    ['.tl-wf-layer', layer],
    ['.tl-wf-counts', {}],
    ['[data-node-message]', message],
    ['[data-reload]', controller],
    ['[data-fit]', controls()],
    ['[data-zoom="reset"]', controls()],
    ['[data-zoom="in"]', controls()],
    ['[data-zoom="out"]', controller],
    ['[data-copy-markdown]', { addEventListener(event, handler) { assert.equal(event, 'click'); click = handler } }],
  ])
  if (viewport) selectors.set('.tl-wf-tabs a[aria-current="page"]', { title })
  const root = {
    addEventListener() {},
    dataset: {}, ownerDocument: { defaultView: { ResizeObserver: globalThis.ResizeObserver, navigator: { clipboard }, devicePixelRatio: 1.25 } },
    querySelector: selector => selectors.get(selector), querySelectorAll: () => [],
  }
  t.mock.method(globalThis, 'fetch', () => { throw new Error('Copy must not make a request') })
  globalThis.document = {
    addEventListener() {},
    querySelector: () => root,
    getElementById: () => ({ textContent: JSON.stringify(graph) }),
    createElement: () => ({ style: { setProperty() {} }, append() {}, setAttribute() {} }),
    createElementNS: () => ({ setAttribute() {}, remove() {} }),
  }
  t.after(() => { delete globalThis.document })
  await import(`${canvasModule.href}?fixture=${encodeURIComponent(t.name)}`)
  return { click, message, surface, controls: selectors, transform() {
    const [, x, y, scale] = layer.style.transform.match(/^translate\(([-.\d]+)px, ([-.\d]+)px\) scale\(([.\d]+)\)$/)
    return { x: Number(x), y: Number(y), scale: Number(scale) }
  } }
}

test('copy matches the Stage 6.17 headings and displayed graph order', async t => {
  const writes = []
  const { click, message } = await mountCanvas(t, '订单 #1', {
    nodes: [
      { kind: 'input', title: '资料_[一]', x: 10, y: 10, instruction: 'hidden-fixture' },
      { kind: 'output', title: '商品|输出', x: 20, y: 20 },
      { kind: 'review', title: '人工\r\n复核', x: 0, y: 0 },
    ],
    edges: [[0, 2], [2, 1]],
  }, { async writeText(text) { writes.push(text) } })

  assert.deepEqual(writes, [])
  await click()
  assert.deepEqual(writes, [[
    '# 订单 \\#1', '', '## 节点',
    '- **资料\\_\\[一\\]**（输入）', '- **商品\\|输出**（输出）', '- **人工<br>复核**（人工确认）',
    '', '## 连线与依赖', '- 资料\\_\\[一\\] → 人工<br>复核', '- 人工<br>复核 → 商品\\|输出',
  ].join('\n')])
  assert.deepEqual(message, { hidden: false, textContent: '工作流 Markdown 已复制到剪贴板。' })
})

test('copy handles the default input-only draft', async t => {
  const clipboard = { async writeText(text) { assert.equal(text, '# 未命名工作流\n\n## 节点\n- **输入**（输入）\n\n## 连线与依赖\n- （空）') } }
  const { click, message } = await mountCanvas(t, '未命名工作流', {
    nodes: [{ kind: 'input', title: '输入', x: 40, y: 60 }], edges: [],
  }, clipboard)
  await click()
  assert.equal(message.textContent, '工作流 Markdown 已复制到剪贴板。')
})

test('copy reports clipboard rejection visibly', async t => {
  const clipboard = { async writeText() { throw new Error('权限被拒绝') } }
  const { click, message } = await mountCanvas(t, '草稿', { nodes: [], edges: [] }, clipboard)
  await click()
  assert.deepEqual(message, { hidden: false, textContent: '复制工作流 Markdown 失败：权限被拒绝' })
})

test('copy reports an unavailable clipboard visibly', async t => {
  const { click, message } = await mountCanvas(t, '草稿', { nodes: [], edges: [] })
  await click()
  assert.deepEqual(message, { hidden: false, textContent: '复制工作流 Markdown 失败：当前窗口未提供剪贴板写入能力' })
})

const small = { nodes: [{ kind: 'input', title: '输入', x: 20, y: 40 }], edges: [] }

test('an untouched starter keeps its original layout in a roomy viewport', async t => {
  const { transform } = await mountCanvas(t, '画布', small, null, { width: 800, height: 500 })
  assert.deepEqual(transform(), { x: 0, y: 0, scale: 1 })
})

test('opening a small workflow keeps native size, explicit fit and reset remain available', async t => {
  const { controls, transform, surface } = await mountCanvas(t, '画布', small, null, { width: 801, height: 503 })
  assert.equal(transform().scale, 1)
  controls.get('[data-fit]').click({ type: 'click' })
  assert.equal(transform().scale, 1.6)
  controls.get('[data-zoom="reset"]').click()
  assert.equal(transform().scale, 1)
  surface.pointerdown({ isPrimary: true, button: 0, pointerId: 1, target: { closest() {} }, clientX: 0, clientY: 0 })
  surface.pointermove({ pointerId: 1, clientX: .25, clientY: .5 })
  await surface.pointerup({ pointerId: 1 })
  for (const value of [transform().x, transform().y]) assert.ok(Number.isInteger(value * 1.25))
})

test('opening a sparse workflow shows the entry node, explicit Fit still shows both ends', async t => {
  const graph = { nodes: [{ kind: 'output', title: '输出', x: 5000, y: -3500 }, ...small.nodes], edges: [[1, 0]] }
  const { controls, transform } = await mountCanvas(t, '画布', graph, null, { width: 801, height: 503 })
  const { x, y, scale } = transform()
  assert.equal(scale, .9)
  assert.ok(x + 20 * scale >= 0 && x + 210 * scale <= 801)
  assert.ok(y + 40 * scale >= 0 && y + 136 * scale <= 503)
  controls.get('[data-fit]').click()
  const all = transform()
  assert.ok(all.x + 20 * all.scale >= 0 && all.x + 5190 * all.scale <= 801)
  assert.ok(all.y - 3500 * all.scale >= 0 && all.y + 136 * all.scale <= 503)
})

for (const manual of [false, true]) {
  test('hidden canvas waits for layout and respects manual zoom: ' + manual, async t => {
    let notify, disconnected = false
    globalThis.ResizeObserver = class {
      constructor(callback) { notify = () => callback([{ contentRect: { ...viewport } }]) }
      observe() {}
      disconnect() { disconnected = true }
    }
    t.after(() => { delete globalThis.ResizeObserver })
    const viewport = { width: 0, height: 0 }
    // Exercise a real step. A single unsaved input intentionally keeps its original position.
    const review = { ...small, nodes: [{ ...small.nodes[0], kind: 'review', title: '人工确认' }] }
    const { controls, transform } = await mountCanvas(t, '画布', review, null, viewport)
    viewport.width = 800
    notify()
    assert.equal(disconnected, false)
    if (manual) controls.get('[data-zoom="in"]').click()
    viewport.height = 500
    notify()
    assert.equal(disconnected, false)
    const final = transform()
    assert.equal(final.scale, manual ? 1.1 : 1)
    if (!manual) assert.ok(Math.abs(final.x - 285) < 1)
    viewport.width = 1200
    notify()
    // The observer stays connected for splitter changes. Only untouched views refit.
    await new Promise(resolve => setTimeout(resolve, 140))
    if (manual) assert.deepEqual(transform(), final)
    else {
      assert.equal(transform().scale, 1)
      assert.ok(Math.abs(transform().x - 485) < 1)
    }
  })
}

test('a connected review template fits a narrow split on first load', async t => {
  const graph = {
    nodes: ['input', 'review', 'output'].map((kind, i) => ({ kind, title: kind, x: 40 + 262 * i, y: 60 })),
    edges: [[0, 1], [1, 2]],
  }
  const { controls, transform } = await mountCanvas(t, '交付', graph, null, { width: 520, height: 363 })
  const { x, scale } = transform()
  assert.ok(scale >= .65 && scale <= 1)
  assert.ok(x + 40 * scale >= 0 && x + 754 * scale <= 520)
  controls.get('[data-zoom="reset"]').click()
  assert.equal(transform().scale, 1)
})
