'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs/promises')
const { tmpdir } = require('node:os')
const { join } = require('node:path')
const { setImmediate: tick } = require('node:timers/promises')
const { createWorkbenchMemoryStore } = require('../enterprise-dsh/workbench-memory.cjs')

const from = name => fs.readFile(join(__dirname, '../enterprise-dsh', name), 'utf8')
const project = (title, summary = '') => ({ type: 'save-project', title, summary, evidence: '核对过的资料' })
const doc = { title: '同名报价', reference: '批准的公开摘要', status: '已归档' }

async function setup(t) {
  const dir = await fs.mkdtemp(join(tmpdir(), 'tl-graph-'))
  t.after(async () => {
    await fs.rm(join(dir, 'workbench-memory.json'), { force: true })
    await fs.rmdir(dir)
  })
  const owner = { owner: 'a'.repeat(64), title: '订单' }
  // Equal timestamps deliberately rule out treating a date as an approval.
  const make = projectOwner => createWorkbenchMemoryStore(dir, {
    projectOwner, authorize: () => true, now: () => new Date('2026-01-01T00:00:00Z'),
  })
  const store = make(owner)
  const read = (scene = 'orders') => store.snapshot(scene, owner)
  const write = async (cmd, scene = 'orders') =>
    store.update(scene, (await read(scene)).revision, cmd, owner)
  return { read, write, store, owner, restricted: () => make(null).snapshot('orders', owner) }
}

async function publish(f) {
  const p = (await f.write(project('同名报价', '本场景私有依据'))).scene.projects[0]
  const result = await f.write({ type: 'propose-index', id: p.id, baseVersion: 1, ...doc })
  const proposal = result.scene.projects[0].review.shares[0]
  assert.equal(result.shared.index.length, 0)
  assert.equal(result.scene.projects[0].review.currentIndexRevision, undefined)
  return f.write({ type: 'review-index', id: p.id, proposalId: proposal.id, decision: 'approve' })
}

test('only the current approved index publication qualifies, even when contents and dates repeat', async t => {
  const f = await setup(t)
  const accepted = await publish(f)
  const share = accepted.scene.projects[0].review.shares[0]
  const id = accepted.shared.index[0].id
  assert.equal(accepted.scene.projects[0].review.currentIndexRevision, share.decidedRevision)
  assert.equal(accepted.publications, undefined)
  const elsewhere = await f.read('products')
  assert.equal(elsewhere.shared.index[0].id, id)
  assert.deepEqual(elsewhere.scene.projects, [])
  assert.doesNotMatch(JSON.stringify(elsewhere), /本场景私有依据|currentIndexRevision|proposalId|ownerKey/)
  assert.deepEqual((await f.restricted()).shared.index, [])
  assert.deepEqual(elsewhere.readOnlyIndexIds, [id])
  await assert.rejects(f.write({ type: 'save-index', id, ...doc, reference: '改写' }, 'products'), { code: 'MEMORY_FORBIDDEN' })
  const previous = accepted.scene.projects[0]
  const proposal = await f.write({ type: 'propose-index', id: previous.id, baseVersion: 1, ...doc })
  const next = proposal.scene.projects[0].review.shares[1]
  const restored = await f.write({ type: 'review-index', id: previous.id, proposalId: next.id, decision: 'approve' })
  assert.deepEqual(restored.shared.index, accepted.shared.index)
  assert.equal(restored.scene.projects[0].review.currentIndexRevision, restored.revision)
  assert.notEqual(restored.scene.projects[0].review.currentIndexRevision, share.decidedRevision)
  assert.equal(restored.scene.projects[0].review.shares[0].status, 'approved')
})

function component(name, fn) {
  test(name, { skip: !process.env.TRADELOOM_DOM_MODULE }, fn)
}

async function open(t, f, scheme = 'dark') {
  const { JSDOM } = require(process.env.TRADELOOM_DOM_MODULE)
  const dom = new JSDOM(await from('workbench-memory.html'), { runScripts: 'outside-only' })
  const { window } = dom
  const { document } = window
  t.after(() => window.close())
  const q = selector => document.querySelector(selector)
  const all = (selector, root = document) => [...root.querySelectorAll(selector)]
  const writes = [], copies = [], errors = []
  let pending, invalidations = 0, observers = 0, response
  window.TextEncoder = TextEncoder
  window.addEventListener('error', event => errors.push(event.error))
  window.ResizeObserver = class {
    observe() { observers++ }
    disconnect() { observers-- }
  }
  Object.defineProperty(window.navigator, 'clipboard', { value: { writeText: async text => copies.push(text) } })
  window.workbenchMemory = {
    read: () => pending = response ? Promise.resolve(response) :
      f.read().then(snapshot => ({ ok: true, snapshot, colorScheme: scheme })),
    update: (revision, command) => {
      writes.push(structuredClone(command))
      return pending = f.store.update('orders', revision, structuredClone(command), f.owner)
        .then(snapshot => ({ ok: true, snapshot, colorScheme: scheme }), error => ({ ok: false, code: error.code }))
    },
    invalidateLeave: () => { invalidations++ },
  }
  window.confirm = () => false
  const settle = async () => { await pending; await tick(); assert.deepEqual(errors, []) }
  const click = (label, root = document) => {
    const btn = all('button', root).find(el => el.textContent === label)
    assert.ok(btn, 'No button ' + label)
    assert.equal(btn.disabled, false)
    btn.click()
  }
  const change = (field, value) => {
    field.value = value
    field.dispatchEvent(new window.Event(field.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }))
  }
  const key = (el, key) => el.dispatchEvent(new window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))
  const neighbor = label => {
    const el = all('.orbit-neighbor').find(n => n.textContent.includes(label))
    assert.ok(el, 'No direct link ' + label)
    el.click()
  }
  window.eval(await from('workbench-memory-ui.js'))
  await settle()
  return { window, document, q, all, writes, copies, click, change, key, settle, neighbor,
    failRead: result => { response = result }, observers: () => observers,
    leave: () => window.eval('memoryLeaveState()'), invalidations: () => invalidations,
    title: () => q('.orbit-inspector h2').textContent, text: () => q('#content').textContent }
}

component('empty scene opens a real editor without committing a record, and one saved handoff appears on the graph', async t => {
  const f = await setup(t)
  const ui = await open(t, f, 'light')
  assert.equal(ui.document.documentElement.dataset.scheme, 'light')
  ui.click('记忆神经元')
  assert.match(ui.text(), /还没有已保存/)
  assert.equal(ui.q('svg'), null)
  ui.click('写场景交接')
  const input = ui.q('.handoff-editor textarea')
  assert.equal(ui.document.activeElement, input)
  ui.change(input, '已核对面料')
  ui.click('记忆神经元')
  assert.equal(ui.q('svg'), null)
  assert.equal(ui.writes.length, 0)
  ui.click('场景交接')
  ui.click('保存修改')
  await ui.settle()
  ui.click('记忆神经元')
  ui.neighbor('当前交接')
  assert.doesNotMatch(ui.text(), /已核对面料/)
  ui.click('打开原记录')
  assert.equal(ui.q('.handoff-editor textarea').value, '已核对面料')
  assert.equal(ui.writes.length, 1)
})

component('current project publication links to its specific index and approval source, never a same-title duplicate', async t => {
  const f = await setup(t)
  await publish(f)
  await f.write({ type: 'save-index', ...doc, reference: '同名的另一项' })
  const ui = await open(t, f)
  ui.click('记忆神经元')
  assert.doesNotMatch(ui.text(), /本场景私有依据|批准的公开摘要/)
  ui.neighbor('同名报价')
  const links = () => ui.all('.orbit-neighbor').map(n => n.textContent)
  assert.equal(links().filter(s => s.includes('已确认共享索引')).length, 1)
  ui.neighbor('索引建议 1')
  ui.click('打开原记录')
  assert.match(ui.document.activeElement.textContent, /文档索引 · 已确认共享/)
  assert.match(ui.document.activeElement.parentElement.textContent, /批准的公开摘要/)
  ui.click('记忆神经元')
  assert.match(ui.title(), /索引建议 1/)
  ui.neighbor('依据项目')
  ui.neighbor('已确认共享索引')
  ui.click('打开原记录')
  const row = ui.document.activeElement.parentElement
  assert.match(row.textContent, /批准的公开摘要/)
  assert.match(row.textContent, /只读/)
  assert.equal(row.querySelector('form'), null)
  const previous = await f.read()
  // A pre-journal snapshot must never recreate a link from title and date alone.
  delete previous.scene.projects[0].review.currentIndexRevision
  ui.failRead({ ok: true, snapshot: previous })
  ui.click('重新读取')
  await ui.settle()
  ui.click('记忆神经元')
  ui.neighbor('同名报价')
  assert.ok(links().some(s => s.includes('索引建议 1')))
  assert.ok(!links().some(s => s.includes('已确认共享索引')))
  assert.deepEqual(ui.writes, [])
})

component('a pending proposal is a dashed edge only, source review needs explicit confirmation and preserves history', async t => {
  const f = await setup(t)
  const saved = (await f.write(project('布料', '原文'))).scene.projects[0]
  await f.write({ ...project('布料', '改写提议'), type: 'propose-project', id: saved.id, baseVersion: 1,
    status: '', risks: '', next: '', artifacts: '' })
  const ui = await open(t, f)
  ui.click('记忆神经元')
  ui.neighbor('布料')
  assert.equal(ui.all('.orbit-edge.pending').length, 1)
  assert.doesNotMatch(ui.text(), /改写提议/)
  ui.neighbor('待审核')
  ui.click('查看原文并审核')
  assert.match(ui.document.activeElement.textContent, /待审核/)
  assert.match(ui.text(), /改写提议/)
  ui.click('采纳并更新项目')
  assert.equal(ui.writes.length, 0)
  ui.window.confirm = () => true
  ui.click('采纳并更新项目')
  await ui.settle()
  assert.deepEqual(ui.writes.map(cmd => cmd.type), ['review-project'])
  assert.equal((await f.read()).scene.projects[0].summary, '改写提议')
  ui.click('记忆神经元')
  ui.neighbor('布料')
  assert.equal(ui.all('.orbit-edge.pending').length, 0)
  ui.neighbor('保留旧版')
  ui.click('打开原记录')
  assert.match(ui.document.activeElement.textContent, /原版本 1/)
  assert.match(ui.document.activeElement.parentElement.textContent, /原文/)
})

component('dense records page in eights, accept keyboard, pan, zoom, search, type filters and restore graph focus', async t => {
  const f = await setup(t)
  for (let i = 1; i <= 12; i++) await f.write(project('面料' + i, '正文仅在编辑器' + i))
  await f.write({ type: 'add-task', text: '采购跟单\n详情需查原文' })
  const ui = await open(t, f)
  ui.click('记忆神经元')
  assert.equal(ui.observers(), 1)
  assert.equal(ui.all('.orbit-vertex').length, 9)
  assert.equal(ui.all('.orbit-neighbor').length, 8)
  assert.doesNotMatch(ui.text(), /正文仅在编辑器/)
  ui.click('下页')
  assert.equal(ui.all('.orbit-vertex').length, 5)
  const graph = ui.q('svg')
  const view = () => graph.getAttribute('viewBox')
  const start = view()
  ui.key(graph, 'ArrowRight')
  assert.notEqual(view(), start)
  ui.key(graph, '+')
  assert.equal(ui.q('output').textContent, '125%')
  ui.key(graph, 'Home')
  assert.equal(view(), start)
  let captured
  graph.setPointerCapture = value => { captured = value }
  const pointer = (action, x) => {
    const event = new ui.window.MouseEvent(action, { bubbles: true, clientX: x })
    Object.defineProperty(event, 'pointerId', { value: 1 })
    graph.dispatchEvent(event)
  }
  pointer('pointerdown', 30)
  pointer('pointermove', 70)
  pointer('pointercancel', 70)
  assert.equal(captured, 1)
  const end = view()
  assert.notEqual(end, start)
  pointer('pointermove', 45)
  assert.equal(view(), end)
  ui.click('复位')
  assert.equal(view(), start)
  ui.key(ui.q('[role="button"]'), 'Enter')
  assert.equal(ui.title(), '面料9')
  assert.equal(ui.document.activeElement, graph)
  ui.key(ui.q('[role="button"]'), ' ')
  assert.equal(ui.title(), '订单')
  ui.change(ui.q('[type="search"]'), '面料1')
  assert.match(ui.q('.orbit-matches').textContent, /1 \/ 4/)
  ui.click('下一条')
  assert.equal(ui.title(), '面料10')
  ui.click('打开原记录')
  assert.match(ui.document.activeElement.textContent, /面料10/)
  ui.click('记忆神经元')
  assert.equal(ui.title(), '面料10')
  ui.change(ui.q('.orbit-filter select'), '任务')
  assert.equal(ui.q('.orbit-layout').hidden, true)
  assert.match(ui.text(), /未找到符合/)
  ui.change(ui.q('input[type="search"]'), '')
  assert.equal(ui.title(), '采购跟单')
  assert.doesNotMatch(ui.text(), /详情需查原文/)
  ui.click('打开原记录')
  assert.match(ui.document.activeElement.textContent, /采购跟单\n详情需查原文/)
  assert.equal(ui.observers(), 0)
  assert.equal(ui.writes.length, 0)
  await ui.settle()
})

async function evidenceScene(t) {
  const f = await setup(t)
  await f.write({ type: 'save-handoff', previous: '另一场景的笔记' }, 'customers')
  await f.write({ type: 'add-task', text: '账号任务不作依据' })
  await f.write({ type: 'save-handoff', previous: '旧版交接' })
  await f.write({ type: 'save-handoff', previous: '已核对的进展' })
  await f.write(project('试样', '客户确认版'))
  return f
}

function fillReview(ui) {
  const fields = ui.all('.retro input, .retro textarea')
  for (const [i, text] of ['本轮复盘', '发现', '下一次先看批号', '跟进试样'].entries()) ui.change(fields[i], text)
}

component('retrospective quotes only selected scene fields, keeps edits across tabs and saves exactly once on request', async t => {
  const f = await evidenceScene(t)
  const ui = await open(t, f)
  ui.click('场景复盘')
  assert.doesNotMatch(ui.text(), /另一场景|账号任务/)
  assert.equal(ui.q('.retro-excerpt').textContent, '已核对的进展')
  ui.click('加入依据')
  assert.equal(typeof ui.leave(), 'number')
  ui.click('加入依据')
  assert.match(ui.q('#status').textContent, /已选过/)
  ui.change(ui.q('.retro select'), '1')
  assert.equal(ui.q('.retro-excerpt').textContent, '旧版交接')
  ui.click('加入依据')
  assert.equal(ui.invalidations(), 1)
  ui.click('打开原记录')
  assert.match(ui.document.activeElement.parentElement.textContent, /旧版交接/)
  ui.click('场景复盘')
  assert.equal(ui.all('.retro-list details').length, 2)
  ui.change(ui.q('.retro select'), '2')
  ui.change(ui.q('.retro select:nth-of-type(2)'), 'summary')
  ui.click('加入依据')
  fillReview(ui)
  ui.click('复制复盘草稿')
  await ui.settle()
  assert.match(ui.copies[0], /版本 1.*摘要\n> 客户确认版/)
  assert.doesNotMatch(ui.copies[0], /另一场景|账号任务|核对过的资料/)
  ui.click('放弃复盘草稿')
  assert.equal(ui.q('.retro input').value, '本轮复盘')
  ui.click('转为项目草稿')
  assert.equal(ui.q('form input').value, '本轮复盘')
  assert.equal(ui.writes.length, 0)
  assert.equal((await f.read()).scene.projects.length, 1)
  assert.equal(typeof ui.leave(), 'number')
  ui.click('保存修改')
  await ui.settle()
  assert.equal(ui.writes.length, 1)
  const row = (await f.read()).scene.projects[1]
  assert.match(row.summary, /下一次先看批号/)
  assert.equal(row.next, '跟进试样')
  for (const text of ['旧版交接', '已核对的进展', '客户确认版']) assert.ok(row.evidence.includes(text))
  assert.doesNotMatch(row.evidence, /另一场景|账号任务|核对过的资料/)
  assert.equal(ui.leave(), 'clean')
  assert.deepEqual((await f.read()).shared.index, [])
})

component('retrospective blocks overwriting an existing project draft or using a changed excerpt', async t => {
  const f = await evidenceScene(t)
  const ui = await open(t, f)
  ui.click('项目记忆')
  ui.change(ui.q('form input'), '原项目草稿')
  ui.click('场景复盘')
  ui.click('加入依据')
  fillReview(ui)
  ui.click('转为项目草稿')
  assert.match(ui.q('#status').textContent, /已有未保存/)
  ui.click('项目记忆')
  assert.equal(ui.q('form input').value, '原项目草稿')
  ui.change(ui.q('form input'), '')
  ui.click('场景交接')
  ui.change(ui.q('form textarea'), '变更进展')
  ui.click('保存修改')
  await ui.settle()
  ui.click('场景复盘')
  assert.match(ui.text(), /来源已变/)
  ui.click('转为项目草稿')
  assert.match(ui.q('#status').textContent, /重新核对/)
  ui.click('移除依据')
  ui.click('加入依据')
  ui.change(ui.q('.retro textarea'), '甲'.repeat(2700))
  ui.click('转为项目草稿')
  assert.match(ui.q('#status').textContent, /过长/)
  assert.equal(ui.q('.retro input').value, '本轮复盘')
  assert.deepEqual(ui.writes.map(c => c.type), ['save-handoff'])
  ui.window.confirm = () => true
  ui.click('放弃复盘草稿')
  assert.equal(ui.leave(), 'clean')
  assert.equal(ui.q('.retro input').value, '')
})

component('retiring or losing a scope removes graph controls, selected evidence and in-memory drafts', async t => {
  const f = await evidenceScene(t)
  const ui = await open(t, f)
  ui.click('场景复盘')
  ui.click('加入依据')
  ui.click('记忆神经元')
  const neighbor = ui.q('.orbit-neighbor')
  assert.equal(ui.observers(), 1)
  ui.click('重新读取')
  assert.equal(ui.observers(), 1)
  ui.window.confirm = () => true
  ui.failRead({ ok: true, snapshot: await f.read('customers') })
  ui.click('重新读取')
  await ui.settle()
  assert.equal(ui.observers(), 0)
  assert.equal(ui.text(), '')
  assert.equal(ui.q('#scene').textContent, '')
  assert.match(ui.q('#status').textContent, /无法确认/)
  neighbor.click()
  assert.equal(ui.text(), '')
  ui.window.dispatchEvent(new ui.window.Event('pagehide'))
  assert.equal(ui.leave(), 'cancel')
  assert.deepEqual(ui.writes, [])
})

component('one to eight direct neighbours fit at compact, default and expanded graph sizes', async t => {
  const f = await setup(t)
  const ui = await open(t, f)
  let width, height
  Object.defineProperties(ui.window.SVGElement.prototype, {
    clientWidth: { get: () => width },
    clientHeight: { get: () => height },
  })
  for (let count = 1; count <= 8; count++) {
    await f.write(project('同名特别长的项目名称'.repeat(4)))
    ui.click('重新读取')
    await ui.settle()
    for (const size of [[300, 244], [480, 380], [960, 610]]) {
      ;[width, height] = size
      ui.click('记忆神经元')
      const vertices = ui.all('.orbit-vertex')
      assert.equal(vertices.length, count + 1)
      assert.equal(ui.all('.orbit-edge').length, count)
      const boxes = []
      for (const vertex of vertices) {
        const rect = vertex.querySelector('rect')
        const w = Number(rect.getAttribute('width'))
        const h = Number(rect.getAttribute('height'))
        const [x, y] = vertex.getAttribute('transform').slice(10, -1).split(' ').map(Number)
        assert.ok(Math.abs(x) + w / 2 <= width / 2 && Math.abs(y) + h / 2 <= height / 2)
        for (const prior of boxes) {
          assert.ok(Math.abs(x - prior.x) >= w || Math.abs(y - prior.y) >= h)
        }
        boxes.push({ x, y })
        if (vertex.getAttribute('role') === 'button') {
          assert.match(vertex.getAttribute('aria-label'), /特别长的项目名称/)
          assert.match(vertex.querySelector('text:last-child').textContent, /…$/)
        }
      }
      ui.click('记忆概览')
      assert.equal(ui.observers(), 0)
    }
  }
  const css = await from('workbench-memory.css')
  assert.match(css, /@media \(prefers-reduced-motion: no-preference\)/)
  assert.match(css, /:focus-visible/)
  await ui.settle()
})
