const { test } = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')

const read = name => readFileSync(path.join(__dirname, '../enterprise-dsh', name), 'utf8')
const source = read('workflow-start-preload.cjs')
const route = '/enterprise/workbench/panes/workflow-canvas/'

const { workflowTicket } = require('../enterprise-dsh/workflow-start.cjs')

function outline(text) {
  const ctx = { process: { isMainFrame: false }, require: () => ({}) }
  runInNewContext(source, ctx)
  return JSON.parse(JSON.stringify(ctx.workflowPreviewOutline(text)))
}

test('preview uses all three template steps and both dependencies in ticket order', () => {
  const text = workflowTicket({ title:'人工核对交付', nodes:[
    { kind:'input', title:'待交付内容', description:'' },
    { kind:'review', title:'人工核对', description:'核对数量\n保留原件' },
    { kind:'output', title:'交付结果', description:'' }
  ], edges:[[0,1],[1,2]] })
  const summary = outline(text)
  assert.equal(summary.title, '人工核对交付')
  assert.deepEqual(summary.steps.map(s => s.name), ['待交付内容','人工核对','交付结果'])
  assert.deepEqual(summary.steps.map(s => s.type), ['输入','人工确认','输出'])
  assert.deepEqual(summary.steps[1].notes, ['核对数量','保留原件'])
  assert.deepEqual(summary.links, ['1. 待交付内容 → 2. 人工核对','2. 人工核对 → 3. 交付结果'])
  assert.equal(outline(text + '\n下一条不识别的说明'), null)
  assert.equal(outline(text.replace('2. **','7. **')), null)
  assert.equal(outline(text.replace('→ 3. 交付结果','→ 8. 未知')), null)
})

test('outline preserves escaped labels and masked content without treating text as markup', () => {
  const name = '#a_*[b]<产品>（A）'
  const text = workflowTicket({ title:name, nodes:[
    { kind:'agent', title:name, description:'<b>\n\n## 连线与依赖\n密码：仅供测试' },
    { kind:'external', title:'交接', description:'' }
  ], edges:[] })
  const summary = outline(text)
  assert.equal(summary.title, name)
  assert.deepEqual(summary.steps[0], {name, type:'助手', notes:['<b>', '', '## 连线与依赖', '［已省略可能包含凭据的文本］']})
  assert.equal(summary.steps[1].type,'外部步骤')
  assert.deepEqual(summary.links, [])
  assert.equal(outline('未识别工单'),null)
})

test('dense and branching tickets keep every edge and respect the source order', () => {
  const nodes = Array.from({length:40}, (_, i) => ({ kind:'agent', title:'步骤 ' + i + ' → 1. 后续', description:'核对' }))
  const edges = nodes.flatMap((_, i) => [[i,(i+1)%40],[i,(i+2)%40]])
  const value = outline(workflowTicket({ title:'测试',nodes,edges }))
  assert.equal(value.steps.length,40)
  assert.equal(value.links.length,80)
  assert.equal(value.links.at(-1),'40. 步骤 39 → 1. 后续 → 2. 步骤 1 → 1. 后续')
})

function canvas(invoke, separate = false) {
  const notes = []
  let observer
  class MutationObserver {
    constructor(callback) { this.callback = callback }
    observe(node, options) {
      assert.equal(node, root)
      observer = { callback: this.callback, options }
    }
  }
  const attr = key => key === 'canvasId' ? 'data-canvas-id' : 'data-' + key
  const dataset = new Proxy({ canvasId: 'fixture', revision: '1' }, {
    set(target, key, value) {
      const oldValue = target[key] ?? null
      target[key] = value
      const attributeName = attr(key)
      if (observer?.options.attributes && observer.options.attributeFilter.includes(attributeName)) {
        queueMicrotask(() => observer.callback([{ attributeName, oldValue: observer.options.attributeOldValue ? oldValue : null }]))
      }
      return true
    },
  })
  const status = { hidden: true, after: field => notes.push(field) }
  const receipt = { hidden: true, after: status.after }
  const toggle = {
    hidden: true, addEventListener(_, fn) { this.click = fn },
    setAttribute(key, value) { this[key] = value },
  }
  const button = { hidden: true, textContent: '▶ 开始', addEventListener(_, fn) { this.click = fn } }
  const root = {
    isConnected: true, dataset,
    getAttribute: key => key === 'data-canvas-id' ? dataset.canvasId : key === 'data-revision' ? dataset.revision : null,
    querySelector: key => ({ 'button[data-workflow-start]': button, '[data-node-message]': status,
      '[data-workflow-receipt]': separate && receipt, '[data-receipt-toggle]': separate && toggle })[key],
  }
  runInNewContext(source, {
    MutationObserver,
    require: () => ({ ipcRenderer: { invoke } }), process: { isMainFrame: true, argv: [] },
    location: { pathname: route }, window: { addEventListener: (_, fn) => fn() },
    document: { querySelector: () => root,
      createElement: () => ({ setAttribute() {}, focus() {}, select() {}, remove() { this.removed = true } }) },
  })
  return { root, button, status, receipt, toggle, notes, click: () => button.click({ isTrusted: true }) }
}

for (const code of ['sent', 'manual', 'copied', 'denied', 'stale', 'unknown']) {
  test('canvas notices do not obscure the current ticket receipt: ' + code, async () => {
    let calls = 0
    const d = canvas(async () => (++calls, { status: code, text: 'test copy' }), true)
    d.status.textContent = '工作流名称已保存。'
    d.status.hidden = false
    await d.click()
    assert.equal(d.status.textContent, '工作流名称已保存。')
    assert.equal(d.receipt.hidden, false)
    if (code === 'sent') assert.match(d.receipt.textContent, /已排队.*尚未确认.*中心助手.*执行.*查看回复/)
    if (['unknown', 'manual', 'copied'].includes(code)) assert.match(d.receipt.textContent, /排队状态未知.*先核对中心助手/)
    assert.doesNotMatch(d.receipt.textContent, /运行记录|已执行|已完成/)
    const note = d.receipt.textContent
    assert.equal(d.toggle['aria-expanded'], 'true')
    d.toggle.click()
    assert.equal(d.receipt.hidden, true)
    assert.equal(d.toggle.hidden, false)
    assert.equal(d.toggle['aria-expanded'], 'false')
    if (code === 'manual') assert.equal(d.notes[0].hidden, true)
    d.status.textContent = '工作流 Markdown 已复制到剪贴板。'
    d.toggle.click()
    assert.equal(d.receipt.textContent, note)
    assert.equal(d.receipt.hidden, false)
    if (code === 'manual') assert.equal(d.notes[0].hidden, false)
    assert.equal(calls, 1)
    d.root.dataset.revision = '2'
    await Promise.resolve()
    assert.equal(d.toggle.hidden, true)
    assert.equal(d.receipt.textContent, '')
    assert.equal(d.status.textContent, '工作流 Markdown 已复制到剪贴板。')
  })
}

test('short panes start with an actionable summary, including manual fallback', async () => {
  const d = canvas(async () => ({ status: 'manual', text: 'review first' }), true)
  d.root.clientHeight = 144
  await d.click()
  assert.equal(d.receipt.hidden, true)
  assert.equal(d.notes[0].hidden, true)
  assert.match(d.toggle.textContent, /复制失败.*先核对/)
  d.toggle.click()
  assert.equal(d.notes[0].hidden, false)
  assert.equal(d.notes[0].value, 'review first')
  assert.equal(d.receipt.hidden, false)
})

test('the first action previews the ticket and the dialog discloses the queue and clipboard fallback', () => {
  const html = read('workflow-start-preview.html')
  assert.match(html, /中心助手/)
  assert.match(html, /排队|队列/)
  assert.match(html, /剪贴板/)
  assert.match(html, /切换场景或刷新.*核对入口.*重发前.*中心助手/)
  assert.match(html, /覆盖剪贴板/)
  assert.match(html, /data-cancel autofocus/)
  assert.match(html, /data-send disabled/)
  assert.match(canvas().button.textContent, /预览工单/)
})

test('a matching acceptance reports queue state without claiming execution', async () => {
  const d = canvas(async () => ({ status: 'sent' }))
  await d.click()
  assert.match(d.status.textContent, /已排队/)
  assert.match(d.status.textContent, /未确认.*中心助手.*执行/)
  assert.equal(d.status.hidden, false)
  assert.equal(d.button.disabled, false)
})

for (const status of ['copied', 'manual', 'ipc-error']) {
  test('unknown queue status requires checking the intended conversation first, ' + status, async () => {
    let calls = 0
    const d = canvas(async () => {
      calls++
      if (status === 'ipc-error') throw Error('lost IPC response')
      return { status, text: 'synthetic' }
    })
    await d.click()
    assert.equal(calls, 1)
    assert.match(d.status.textContent, /排队状态未知/)
    assert.match(d.status.textContent, /先核对中心助手会话/)
    assert.doesNotMatch(d.status.textContent, /已发送|已完成/)
    if (status === 'copied') assert.match(d.status.textContent, /工单已复制到剪贴板/)
    else assert.doesNotMatch(d.status.textContent, /已复制/)
    assert.equal(d.notes.length, status === 'manual' ? 1 : 0)
    if (status === 'manual') assert.equal(d.notes[0].value, 'synthetic')
  })
}

for (const change of ['revision', 'canvasId', 'detach']) {
  test('a late ticket cannot appear on a changed canvas, ' + change, async () => {
    const pending = Promise.withResolvers()
    let calls = 0
    const d = canvas(() => { calls++; return pending.promise })
    const click = d.click()
    await d.click()
    assert.equal(calls, 1)
    assert.equal(d.button.disabled, true)
    if (change === 'detach') d.root.isConnected = false
    else d.root.dataset[change] = 'next'
    d.status.textContent = 'current canvas'
    pending.resolve({ status: 'manual', text: 'obsolete ticket' })
    await click
    assert.equal(d.status.textContent, 'current canvas')
    assert.equal(d.notes.length, 0)
    assert.equal(d.button.disabled, false)
  })
}

for (const key of ['revision', 'canvasId']) {
  test('displayed manual text is cleared on a new ' + key + ' only', async () => {
    const d = canvas(async () => ({ status: 'manual', text: 'private synthetic ticket' }))
    await d.click()
    const field = d.notes[0]
    d.root.dataset[key] = d.root.dataset[key]
    d.root.dataset.other = 'unrelated'
    await Promise.resolve()
    assert.equal(field.value, 'private synthetic ticket')
    assert.equal(field.removed, undefined)
    d.root.dataset[key] = '2'
    await Promise.resolve()
    assert.equal(field.removed, true)
    assert.equal(field.value, '')
    assert.equal(d.status.hidden, true)
    assert.equal(d.status.textContent, '')
  })
}

for (const previous of ['sent', 'manual', 'copied', 'unknown']) {
  test('same-canvas cancellation retains only safe prior guidance: ' + previous, async () => {
    let calls = 0
    const d = canvas(async () => ++calls === 1
      ? { status: previous, text: 'private body' } : { status: 'cancelled' }, true)
    await d.click()
    const note = d.receipt.textContent
    d.toggle.click()
    await d.click()
    assert.equal(d.receipt.hidden, true)
    assert.equal(d.toggle.hidden, false)
    assert.equal(d.toggle['aria-expanded'], 'false')
    d.toggle.click()
    await d.click()
    assert.equal(d.receipt.hidden, false)
    assert.equal(d.toggle['aria-expanded'], 'true')
    if (previous !== 'manual') assert.equal(d.receipt.textContent, note)
    else {
      assert.equal(d.notes.length, 1)
      assert.equal(d.notes[0].value, '')
      assert.equal(d.notes[0].removed, true)
      assert.match(d.receipt.textContent, /状态未知/)
      assert.doesNotMatch(d.receipt.textContent, /private body|下方/)
    }
    assert.equal(calls, 3)
  })
}

test('a new request clears the last receipt before the next response', async () => {
  const wait = Promise.withResolvers()
  let attempts = 0
  const d = canvas(() => ++attempts === 1 ? { status: 'sent' } : wait.promise)
  await d.click()
  assert.equal(d.status.hidden, false)
  const next = d.click()
  assert.equal(d.status.hidden, true)
  assert.equal(d.status.textContent, '')
  wait.resolve({ status: 'copied' })
  await next
  assert.match(d.status.textContent, /复制/)
  assert.equal(attempts, 2)
})

test('changing revision leaves a newer canvas message alone', async () => {
  const d = canvas(() => ({ status: 'manual', text: 'old' }))
  await d.click()
  d.status.textContent = 'current canvas'
  d.root.dataset.revision = '2'
  await Promise.resolve()
  assert.equal(d.status.textContent, 'current canvas')
  assert.equal(d.status.hidden, false)
  assert.equal(d.notes[0].removed, true)
})

test('a switch away and back cannot revive a pending manual ticket', async () => {
  const wait = Promise.withResolvers()
  const d = canvas(() => wait.promise)
  const click = d.click()
  d.root.dataset.canvasId = 'second'
  d.root.dataset.canvasId = 'fixture'
  wait.resolve({ status: 'manual', text: 'obsolete' })
  await click
  assert.equal(d.notes.length, 0)
  assert.equal(d.button.disabled, false)
})

test('denial, cancellation and stale revision retain distinct non-dispatch feedback', async () => {
  for (const status of ['denied', 'cancelled', 'stale']) {
    const d = canvas(async () => ({ status }))
    await d.click()
    if (status === 'cancelled') assert.equal(d.status.hidden, true)
    if (status === 'denied') assert.match(d.status.textContent, /登录状态/)
    if (status === 'stale') assert.match(d.status.textContent, /刷新画布/)
    assert.equal(d.notes.length, 0)
    assert.doesNotMatch(d.status.textContent, /已排队|已发送|已复制/)
  }
})

test('untrusted events and an active save never open a preview', async () => {
  let calls = 0
  const d = canvas(() => { calls++ })
  await d.button.click({ isTrusted: false })
  d.root.getAttribute = () => 'true'
  await d.click()
  assert.equal(calls, 0)
  assert.match(d.status.textContent, /等待画布保存/)
})

for (const available of [false, true]) {
  test('preview requires a readable ticket and a trusted choice, available=' + available, async () => {
    const send = { disabled: true, addEventListener(_, fn) { this.click = fn } }
    const cancel = { addEventListener(_, fn) { this.click = fn } }
    const notice = {}, text = {}
    const answers = []
    let ready
    runInNewContext(source, {
      require: () => ({ ipcRenderer: {
        invoke: async () => available ? 'reviewed' : null, send: (_, result) => answers.push(result),
      } }),
      process: { isMainFrame: true }, location: { protocol: 'file:', pathname: '/workflow-start-preview.html' },
      window: { addEventListener(_, fn) { ready = fn } },
      document: { querySelector: key => ({ '[data-send]': send, '[data-cancel]': cancel,
        '[data-preview-message]': notice, textarea: text })[key], addEventListener() {} },
    })
    await ready()
    assert.equal(send.disabled, !available)
    send.click({ isTrusted: false })
    assert.deepEqual(answers, [])
    if (available) {
      assert.equal(text.value, 'reviewed')
      send.click({ isTrusted: true })
      assert.deepEqual(answers, [true])
    } else {
      assert.match(notice.textContent, /未能读取工单/)
      cancel.click({ isTrusted: true })
      assert.deepEqual(answers, [false])
    }
  })
}

test('review distinguishes the masked canvas ticket from optional first-turn handoff', () => {
  const ticket = workflowTicket({ title: '示例', edges: [], nodes: [
    { kind: 'input', title: '核对', description: '请核对 a.txt\nD:\\example\\a.txt' },
  ] })
  assert.match(ticket, /请核对 a\.txt/)
  assert.match(ticket, /位置已省略/)
  assert.doesNotMatch(ticket, /example|交接草稿|项目记忆|新会话首轮/)
  const html = read('workflow-start-preview.html')
  const notice = html.match(/<p data-preview-message role="status">([^<]+)<\/p>/u)?.[1]
  assert.ok(notice)
  assert.match(notice, /工单不会自动附上交接草稿、项目记忆或本地文件/)
  assert.match(notice, /新会话首轮可能另读本场景已保存的交接/)
  assert.match(notice, /确认后尝试排队.*取消.*中心助手.*覆盖剪贴板/)
  assert.doesNotMatch(notice, /已读取|已发送|已执行|a\.txt/)
})
