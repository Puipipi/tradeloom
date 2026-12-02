import assert from 'node:assert/strict'
import test from 'node:test'

const canvasModule = new URL('../static/enterprise_portal/workbench-workflow-canvas.js', import.meta.url)

async function mountCanvas(t, title, graph, clipboard) {
  const message = { hidden: true }
  const edgeLayer = { replaceChildren() {}, append() {} }
  const layer = { querySelector: () => edgeLayer, append() {}, style: {} }
  const controller = { addEventListener() {} }
  let click
  const selectors = new Map([
    ['.tl-wf-tabs [aria-current="page"]', { title }],
    ['.tl-wf-surface', controller],
    ['.tl-wf-layer', layer],
    ['.tl-wf-counts', {}],
    ['[data-node-message]', message],
    ['[data-reload]', controller],
    ['[data-fit]', controller],
    ['[data-zoom="reset"]', { ...controller }],
    ['[data-zoom="in"]', controller],
    ['[data-zoom="out"]', controller],
    ['[data-copy-markdown]', { addEventListener(event, handler) { assert.equal(event, 'click'); click = handler } }],
  ])
  const root = {
    dataset: {}, ownerDocument: { defaultView: { navigator: { clipboard } } },
    querySelector: selector => selectors.get(selector), querySelectorAll: () => [],
  }
  t.mock.method(globalThis, 'fetch', () => { throw new Error('Copy must not make a request') })
  globalThis.document = {
    querySelector: () => root,
    getElementById: () => ({ textContent: JSON.stringify(graph) }),
    createElement: () => ({ style: { setProperty() {} }, append() {}, setAttribute() {} }),
    createElementNS: () => ({ setAttribute() {} }),
  }
  t.after(() => { delete globalThis.document })
  await import(`${canvasModule.href}?fixture=${encodeURIComponent(t.name)}`)
  return { click, message }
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
