'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { join } = require('node:path')
const { runInNewContext } = require('node:vm')

const ui = readFileSync(join(__dirname, '../enterprise-dsh/workbench-memory-ui.js'), 'utf8')
const tick = () => new Promise(resolve => setImmediate(resolve))

// Only the DOM used by the overview and handoff form. No assistant identity
// or permission data is available through the memory window's bridge.
class Element {
  constructor(tag) {
    this.tag = tag
    this.children = []
    this.dataset = {}
    this.events = {}
    this.attributes = {}
    this.text = ''
  }
  focus() { this.focused = true }
  setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end }
  get childElementCount() { return this.children.length }
  get textContent() { return this.text + this.children.map(child => child.textContent).join('') }
  set textContent(value) { this.text = value; this.children = [] }
  append(...children) { this.children.push(...children) }
  prepend(child) { this.children.unshift(child) }
  replaceChildren() { this.children = [] }
  setAttribute(name, value) { this.attributes[name] = value }
  addEventListener(type, listener) { (this.events[type] ??= []).push(listener) }
  emit(type) { for (const listener of this.events[type]) listener({ preventDefault() {} }) }
  all() { return [this, ...this.children.flatMap(child => child.all())] }
  querySelector(tag) { return this.all().find(node => node.tag === tag) }
}

async function viewer(id, title) {
  const nodes = Object.fromEntries(['content', 'scene', 'tabs', 'status', 'reload'].map(key => ['#' + key, new Element(key)]))
  const document = { documentElement: new Element('html'), createElement: tag => new Element(tag), querySelector: key => nodes[key] }
  const window = new Element('window')
  const scene = { id, title, projects: [], markdown: '# ALPHA', handoff: { previous: '已存进展' }, archive: [] }
  const calls = []
  const bridge = window.workbenchMemory = {
    read: async () => ({ ok: true, snapshot: { revision: 7, scene, shared: { notices: [], tasks: [], index: [] } } }),
    async update(revision, command) {
      calls.push([revision, { ...command }])
      if (bridge.failure) return { ok: false, code: bridge.failure }
      return { ok: true, snapshot: { revision: 8, scene: { ...scene, handoff: command } } }
    },
  }
  const clipboard = { writes: [], async writeText(value) { this.writes.push(value) } }
  runInNewContext(ui, { document, window, TextEncoder, navigator: { clipboard } })
  await tick()
  return {
    content: nodes['#content'], status: nodes['#status'], bridge, calls, clipboard, scene, window,
    reload: nodes['#reload'], scope: nodes['#scene'],
    find(label) {
      const control = nodes['#content'].all().find(el => el.tag === 'button' && el.textContent === label)
      assert.ok(control, 'Missing ' + label)
      Object.defineProperty(control, 'isConnected', { configurable: true, get: () => nodes['#content'].all().includes(control) })
      return control
    },
    tab(label) { nodes['#tabs'].children.find(child => child.textContent === label).emit('click') },
  }
}

test('customer scope is visible on read and edit, keyed by scene even when labels collide', async () => {
  const view = await viewer('customers', '自定义名称')
  const handoff = view.content.querySelector('section')
  assert.match(handoff.textContent, /客户页和商品页共用助手时.*主窗口的客户页不会自动读取交接/)
  assert.match(handoff.textContent, /客户页单独添加的助手有权限时.*才可能.*新对话第一轮读取/)
  view.tab('场景交接')
  const form = view.content.querySelector('form')
  const submit = form.querySelector('button')
  const note = form.children.find(item => item.id && item.id === submit.attributes['aria-describedby'])
  assert.match(note.textContent, /主窗口的客户页不会自动读取交接/)
  assert.ok(handoff.textContent.includes(note.textContent))
  for (const id of ['products', 'center', 'customers-copy']) {
    const other = await viewer(id, '客户')
    assert.doesNotMatch(other.content.textContent, /客户页和商品页共用助手时|客户页单独添加的助手/)
    other.tab('场景交接')
    assert.doesNotMatch(other.content.textContent, /客户页和商品页共用助手时|客户页单独添加的助手/)
  }
})

test('saving reports account and scene storage only, without changing the draft or command contract', async () => {
  const view = await viewer('customers', '自定义名称')
  view.tab('场景交接')
  const input = view.content.querySelector('textarea')
  input.value = '客户草稿'
  input.emit('input')
  view.tab('记忆概览')
  assert.match(view.content.textContent, /已存进展/)
  assert.doesNotMatch(view.content.textContent, /客户草稿/)
  view.tab('场景交接')
  const form = view.content.querySelector('form')
  assert.equal(form.querySelector('textarea').value, '客户草稿')
  view.bridge.failure = 'MEMORY_STALE'
  form.emit('submit')
  await tick()
  assert.match(view.status.textContent, /在别处更新/)
  assert.equal(view.content.querySelector('textarea').value, '客户草稿')
  view.bridge.failure = null
  form.emit('submit')
  await tick()
  const command = { type: 'save-handoff', previous: '客户草稿', activeProjects: '', changes: '',
    next: '', blockers: '', responsible: '', deliverable: '', reviewer: '', approval: '' }
  assert.deepEqual(view.calls, [[7, command], [7, command]])
  assert.match(view.status.textContent, /^客户交接已保存到当前账号。这里无法查看助手是否已读。$/)
  view.tab('记忆概览')
  assert.match(view.content.textContent, /客户草稿/)

  const other = await viewer('products', '客户')
  other.tab('场景交接')
  other.content.querySelector('form').emit('submit')
  await tick()
  assert.equal(other.status.textContent, '已保存。')
  view.tab('场景交接')
  view.bridge.failure = 'MEMORY_FORBIDDEN'
  view.content.querySelector('form').emit('submit')
  await tick()
  assert.equal(view.content.textContent, '')
  assert.match(view.status.textContent, /无法确认当前账号或场景/)
})

test('copy preserves the exact visible draft and never mistakes a stale snapshot for it', async () => {
  const v = await viewer('center', '中心')
  v.tab('场景交接')
  const input = v.content.querySelector('textarea')
  assert.equal(v.find('复制草稿').hidden, true)
  input.value = '  BETA\n第二行  '
  input.emit('input')
  assert.equal(v.find('复制草稿').hidden, false)
  v.bridge.failure = 'MEMORY_STALE'
  v.content.querySelector('form').emit('submit')
  await tick()
  assert.match(v.status.textContent, /在别处更新/)
  v.find('复制草稿').emit('click')
  await tick()
  assert.match(v.clipboard.writes[0], /上次进展\n  BETA\n第二行  /)
  assert.doesNotMatch(v.clipboard.writes[0], /ALPHA|已存进展/)
  assert.match(v.status.textContent, /草稿已复制.*未保存.*在别处更新/)
  v.find('复制上次读取的交接 Markdown').emit('click')
  await tick()
  assert.equal(v.clipboard.writes[1], '# ALPHA')
  assert.match(v.status.textContent, /不含草稿.*在别处更新/)
  v.tab('记忆概览')
  v.tab('场景交接')
  assert.match(v.status.textContent, /在别处更新/)
  v.window.confirm = () => false
  v.reload.emit('click')
  assert.equal(v.content.querySelector('textarea').value, input.value)
  v.content.querySelector('form').emit('submit')
  await tick()
  assert.deepEqual(v.calls.map(c => c[0]), [7, 7])
  v.scene.handoff.previous = 'GAMMA'
  v.window.confirm = () => true
  v.reload.emit('click')
  await tick()
  assert.doesNotMatch(v.status.textContent, /在别处更新/)
  assert.equal(v.content.querySelector('textarea').value, 'GAMMA')
  assert.equal(v.find('复制草稿').hidden, true)
})

test('copy failures, a late clipboard resolution and restoring the original text', async () => {
  const v = await viewer('center', '中心')
  v.tab('场景交接')
  const input = v.content.querySelector('textarea')
  input.value = '草稿'
  input.emit('input')
  const control = v.find('复制草稿')
  v.clipboard.writeText = async () => { throw new Error('refused') }
  control.emit('click')
  await tick()
  assert.match(v.status.textContent, /复制失败/)
  let done
  v.clipboard.writeText = () => new Promise(resolve => { done = resolve })
  control.emit('click')
  input.value = '已存进展'
  input.emit('input')
  done()
  await tick()
  assert.equal(control.hidden, true)
  assert.equal(v.status.textContent, '')
  assert.deepEqual(v.calls, [])
})

test('a project draft can be kept before the first save, without saving it', async () => {
  const v = await viewer('center', '中心')
  v.tab('项目记忆')
  const name = v.content.querySelector('input')
  name.value = '未定价的样品'
  name.emit('input')
  v.find('复制草稿').emit('click')
  await tick()
  assert.match(v.clipboard.writes[0], /项目名称\n未定价的样品/)
  assert.equal(v.calls.length, 0)
})

test('a pending second copy replaces old success and guards draft discard until failure', async () => {
  const v = await viewer('center', '中心')
  v.tab('场景交接')
  const input = v.content.querySelector('textarea')
  input.value = '未核定'
  input.emit('input')
  const draft = v.find('复制草稿')
  const snapshot = v.find('复制上次读取的交接 Markdown')
  snapshot.emit('click')
  await tick()
  assert.match(v.status.textContent, /已复制上次/)
  const gate = Promise.withResolvers()
  let attempts = 0
  v.clipboard.writeText = value => {
    attempts++
    return gate.promise.then(() => v.clipboard.writes.push(value))
  }
  draft.emit('click')
  assert.match(v.status.textContent, /正在复制/)
  assert.doesNotMatch(v.status.textContent, /已复制/)
  assert.equal(v.reload.disabled, true)
  let confirms = 0
  v.window.confirm = () => { confirms++; return true }
  v.reload.emit('click')
  snapshot.emit('click')
  draft.emit('click')
  assert.equal(attempts, 1)
  assert.equal(confirms, 0)
  gate.reject(new Error('busy'))
  await tick()
  assert.equal(v.reload.disabled, false)
  assert.equal(v.content.querySelector('textarea').value, '未核定')
  assert.match(v.status.textContent, /复制失败/)
  assert.deepEqual(v.clipboard.writes, ['# ALPHA'])
  v.clipboard.writeText = async value => v.clipboard.writes.push(value)
  draft.emit('click')
  await tick()
  assert.match(v.status.textContent, /草稿已复制/)
  assert.match(v.clipboard.writes[1], /未核定/)
})

test('clipboard completion cannot release an in-flight save or override its outcome', async () => {
  const v = await viewer('center', '中心')
  v.tab('场景交接')
  const input = v.content.querySelector('textarea')
  input.value = '第二版'
  input.emit('input')
  const writing = Promise.withResolvers()
  const saving = Promise.withResolvers()
  v.clipboard.writeText = () => writing.promise
  v.bridge.update = () => saving.promise
  v.find('复制草稿').emit('click')
  v.content.querySelector('form').emit('submit')
  writing.resolve()
  await tick()
  assert.equal(v.reload.disabled, true)
  saving.resolve({ ok: false, code: 'MEMORY_STALE' })
  await tick()
  assert.equal(v.reload.disabled, false)
  assert.match(v.status.textContent, /在别处更新/)
  assert.doesNotMatch(v.status.textContent, /正在复制|已复制/)
  assert.equal(v.content.querySelector('textarea').value, '第二版')
})

test('account-wide tabs must disclose scope without changing a scene draft or writing', async () => {
  const v = await viewer('customers', '同名')
  v.tab('场景交接')
  const draft = v.content.querySelector('textarea')
  draft.value = '未提交的场景草稿'
  draft.emit('input')
  for (const tab of ['共享公告与任务', '文档索引', '全局规则']) {
    v.tab(tab)
    assert.match(v.scope.textContent, /^当前账号 · 各场景共用 · 1 份草稿/)
    assert.doesNotMatch(v.scope.textContent, /当前场景|同名/)
  }
  for (const tab of ['项目记忆', '场景交接']) {
    v.tab(tab)
    assert.match(v.scope.textContent, /^当前账号 · 当前场景「同名」/)
  }
  assert.equal(v.content.querySelector('textarea').value, '未提交的场景草稿')
  assert.deepEqual(v.calls, [])
})

test('handoff titles distinguish unsaved edits from the saved overview and other drafts', async () => {
  const v = await viewer('customers', '样品')
  const title = () => v.content.querySelector('h2').textContent
  v.tab('项目记忆')
  const project = v.content.querySelector('input')
  project.value = '未保存的项目'
  project.emit('input')
  v.tab('场景交接')
  assert.equal(title(), '当前交接')
  const input = v.content.querySelector('textarea')
  input.value = '仅草稿'
  input.emit('input')
  assert.equal(title(), '交接草稿（未保存）')
  assert.equal(v.content.querySelector('textarea'), input)
  v.tab('记忆概览')
  assert.equal(title(), '当前交接仅当前场景')
  assert.match(v.content.textContent, /已存进展/)
  assert.doesNotMatch(v.content.textContent, /仅草稿/)
  v.tab('场景交接')
  assert.equal(title(), '交接草稿（未保存）')
  const restored = v.content.querySelector('textarea')
  restored.value = v.scene.handoff.previous
  restored.emit('input')
  assert.equal(title(), '当前交接')
  assert.match(v.scope.textContent, /1 份草稿未保存/)
  assert.deepEqual(v.calls, [])
})

test('a rejected revision labels the previous read, including an empty snapshot, until reload', async () => {
  for (const previous of ['已存进展', '']) {
    const v = await viewer('products', '样品')
    v.scene.handoff.previous = previous
    const title = () => v.content.querySelector('h2').textContent
    v.tab('场景交接')
    v.bridge.failure = 'MEMORY_STALE'
    v.content.querySelector('form').emit('submit')
    await tick()
    assert.equal(title(), '上次读取的交接')
    const input = v.content.querySelector('textarea')
    input.value = '修改中'
    input.emit('input')
    assert.equal(title(), '交接草稿（未保存）')
    assert.match(v.status.textContent, /在别处更新/)
    v.tab('记忆概览')
    assert.equal(title(), '上次读取的交接仅当前场景')
    assert.match(v.content.textContent, previous ? /已存进展/ : /上次读取时没有交接内容/)
    assert.doesNotMatch(v.content.textContent, /修改中|当前场景还没有交接内容/)
    v.tab('场景交接')
    assert.equal(v.content.querySelector('textarea').value, '修改中')
    v.window.confirm = () => true
    v.scene.handoff.previous = '新内容'
    v.reload.emit('click')
    await tick()
    assert.equal(title(), '当前交接')
    assert.equal(v.content.querySelector('textarea').value, '新内容')
    assert.equal(v.calls.length, 1)
  }
})

test('loading an archive is only a draft until explicitly saved', async () => {
  const v = await viewer('products', '样品')
  v.scene.archive.push({ title: '样品', markdown: '# Older', handoff: { previous: '归档进展' } })
  v.tab('场景交接')
  v.content.querySelector('form').scrollIntoView = () => {}
  v.find('载入上方交接草稿').emit('click')
  assert.equal(v.content.querySelector('h2').textContent, '交接草稿（未保存）')
  assert.equal(v.content.querySelector('textarea').value, '归档进展')
  assert.deepEqual(v.calls, [])
  v.tab('记忆概览')
  assert.match(v.content.textContent, /已存进展/)
  assert.doesNotMatch(v.content.textContent, /归档进展/)
  v.tab('场景交接')
  v.content.querySelector('form').emit('submit')
  await tick()
  assert.equal(v.calls.length, 1)
  assert.equal(v.calls[0][1].previous, '归档进展')
  assert.equal(v.content.querySelector('h2').textContent, '当前交接')
})

test('document status is attributed to manual input even after a fresh read', async () => {
  const v = await viewer('products', '同名')
  const read = v.bridge.read
  const first = { id: 'a', title: '核对表', reference: 'A.md#L1', status: '已核验' }
  v.bridge.read = async () => {
    const reply = await read()
    reply.snapshot.shared.index = [first, { ...first, id: 'b', reference: 'B.md#L2', status: '' }]
    return reply
  }
  v.tab('文档索引')
  v.reload.emit('click')
  await tick()
  const rows = v.content.all().filter(node => node.tag === 'details')
  assert.deepEqual(rows.map(row => row.querySelector('summary').textContent), ['核对表 · 手填状态「已核验」', '核对表'])
  assert.match(v.content.textContent, /重新读取不会检查文件。文件变动后，请手动更新条目。/)
  assert.doesNotMatch(v.content.textContent, /A\.md|B\.md/)
  assert.match(v.scope.textContent, /当前账号 · 各场景共用/)
  assert.deepEqual(v.calls, [])

  const row = rows[0]
  row.removeEventListener = (type, listener) => { row.events[type] = row.events[type].filter(fn => fn !== listener) }
  row.open = true
  row.emit('toggle')
  const form = row.querySelector('form')
  const fields = form.all().filter(node => node.tag === 'input')
  assert.deepEqual(fields.map(field => field.value), ['核对表', 'A.md#L1', '已核验'])
  assert.match(form.textContent, /状态（手动填写）/)
  fields[2].value = '文件已移除'
  fields[2].emit('input')
  v.bridge.failure = 'MEMORY_STALE'
  form.emit('submit')
  await tick()
  assert.deepEqual(v.calls, [[7, { type: 'save-index', ...first, status: '文件已移除' }]])
  assert.equal(fields[2].value, '文件已移除')
  assert.match(v.status.textContent, /已在别处更新/)
  assert.equal(first.status, '已核验')
})

// A saved index change is evidence about a row, never about file availability.
async function citationView({ text = '按 A.md#L1 核对', draft, change = {}, failure, sceneId = 'customers' } = {}) {
  const v = await viewer(sceneId, '同名')
  const first = { id: 'doc-a', title: '核对表', reference: 'A.md#L1', status: '待审' }
  const second = { ...first, id: 'doc-b', reference: 'B.md#L1' }
  v.scene.handoff.previous = text
  const read = v.bridge.read
  v.bridge.read = async () => {
    const result = await read()
    result.snapshot.shared.index = [second, first]
    return result
  }
  v.bridge.update = async (revision, command) => {
    v.calls.push([revision, { ...command }])
    if (failure) return { ok: false, code: failure }
    const result = await read()
    result.snapshot.revision++
    result.snapshot.shared.index = [{ ...first, ...change }, second]
    return result
  }
  v.reload.emit('click')
  await tick()
  if (draft !== undefined) {
    v.tab('场景交接')
    const field = v.content.querySelector('textarea')
    field.value = draft
    field.emit('input')
  }
  v.tab('文档索引')
  const row = v.content.all().filter(n => n.tag === 'details')[1]
  row.removeEventListener = (type, fn) => { row.events[type] = row.events[type].filter(f => f !== fn) }
  row.open = true
  row.emit('toggle')
  const form = row.querySelector('form')
  for (const [i, key] of ['title', 'reference', 'status'].entries()) {
    if (change[key] === undefined) continue
    const field = form.all().filter(n => n.tag === 'input')[i]
    field.value = change[key]
    field.emit('input')
  }
  form.emit('submit')
  await tick()
  assert.deepEqual(v.calls, [[7, { type: 'save-index', ...first, ...change }]])
  const action = v.status.querySelector('button')
  if (action) Object.defineProperty(action, 'isConnected', { get: () => v.status.all().includes(action) })
  return { v, action }
}

test('a confirmed index correction locates the first matching text in the current draft without editing it', async () => {
  const draft = '原 📎 A.md#L10，另见「A.md#L1」和 A.md#L1'
  const { v, action } = await citationView({ text: '原记录', draft, change: { reference: 'A.md#L2' } })
  assert.ok(action, 'missing index correction action')
  assert.match(v.status.textContent, /交接草稿/)
  assert.doesNotMatch(v.status.textContent, /原记录|A\.md|已失效|已过期/)
  action.emit('click')
  const field = v.content.querySelector('textarea')
  assert.equal(field.value, draft)
  assert.equal(field.focused, true)
  assert.equal(field.selectionStart, draft.indexOf('「') + 1)
  assert.equal(draft.slice(field.selectionStart, field.selectionEnd), 'A.md#L1')
  assert.match(v.scope.textContent, /当前场景.*1 份草稿/)
  assert.match(v.status.textContent, /首处/)
  assert.equal(v.calls.length, 1)
  assert.equal(v.scene.handoff.previous, '原记录')
})

test('title or status changes allow review without inferring a rename or removal from free text', async () => {
  for (const change of [{ title: '改名' }, { status: '文件已移除' }]) {
    const { v, action } = await citationView({ change })
    assert.ok(action, 'missing status or title review')
    assert.doesNotMatch(v.status.textContent, /改名|已移除|失效|已过期/)
    v.tab('记忆概览')
    action.emit('click')
    assert.equal(v.content.querySelector('textarea'), undefined)
    v.find('核对交接引用').emit('click')
    assert.equal(v.content.querySelector('textarea').value, v.scene.handoff.previous)
    assert.equal(v.content.querySelector('textarea').focused, true)
    assert.match(v.status.textContent, /手动修改/)
    assert.equal(v.calls.length, 1)
  }
  const closed = await citationView({ change: { reference: 'C.md#L2' } })
  closed.v.window.emit('pagehide')
  closed.action.emit('click')
  assert.equal(closed.v.content.textContent, '')
  assert.equal(closed.v.calls.length, 1)
})

test('no targeted action on unchanged, rejected, unrelated or partial references', async () => {
  for (const options of [{}, { text: 'B.md#L1', sceneId: 'products' }, { text: 'A.md#L10 /A.md#L1 A.md#L1.bak' },
    { text: '核对表' }, { draft: '已改用新文档' }, { failure: 'MEMORY_STALE' }, { failure: 'MEMORY_FORBIDDEN' }]) {
    const change = Object.keys(options).length ? { reference: 'C.md#L2' } : {}
    const { v, action } = await citationView({ ...options, change })
    assert.equal(action, undefined)
    if (options.failure === 'MEMORY_STALE') assert.match(v.status.textContent, /在别处更新/)
    if (options.failure === 'MEMORY_FORBIDDEN') assert.equal(v.content.textContent, '')
  }
})

test('identical index captions distinguish rows without exposing paths or changing the saved target', async () => {
  const v = await viewer('customers', '同名')
  const read = v.bridge.read
  const first = { id: 'a', title: '核对表', reference: 'North/Lot.md', status: '可用' }
  const second = { ...first, id: 'b', reference: 'South/Lot.md' }
  const unique = { ...first, id: 'c', reference: 'Other/Lot.md', status: '待查' }
  const unknown = { ...first, id: 'd', reference: 'Unknown/Absent.md' }
  v.bridge.read = async () => {
    const reply = await read()
    reply.snapshot.shared.index = [first, unique, second, unknown,
      { ...first, id: 'e', title: '清单', status: '' }, { ...second, id: 'f', title: '清单', status: '' }]
    return reply
  }
  v.tab('文档索引')
  v.reload.emit('click')
  await tick()
  const rows = v.content.all().filter(node => node.tag === 'details')
  assert.deepEqual(rows.map(row => row.querySelector('summary').textContent), [
    '第 1 条（请核对位置） · 核对表 · 手填状态「可用」', '核对表 · 手填状态「待查」',
    '第 3 条（请核对位置） · 核对表 · 手填状态「可用」', '第 4 条（请核对位置） · 核对表 · 手填状态「可用」',
    '第 5 条（请核对位置） · 清单', '第 6 条（请核对位置） · 清单',
  ])
  assert.doesNotMatch(v.content.textContent, /North|South|Other|Unknown|\.md/)
  assert.deepEqual(v.calls, [])
  const row = rows[2]
  row.removeEventListener = (type, fn) => { row.events[type] = row.events[type].filter(item => item !== fn) }
  row.open = true
  row.emit('toggle')
  const form = row.querySelector('form')
  const location = form.all().filter(node => node.tag === 'input')[1]
  assert.equal(location.value, second.reference)
  location.value = 'Archive/Lot.md'
  location.emit('input')
  v.bridge.failure = 'MEMORY_STALE'
  form.emit('submit')
  await tick()
  assert.deepEqual(v.calls, [[7, { type: 'save-index', ...second, reference: location.value }]])
  assert.equal(location.value, 'Archive/Lot.md')
  assert.equal(second.reference, 'South/Lot.md')
  assert.match(v.status.textContent, /在别处更新/)
})

test('archive details and copies label the generated historical heading without altering source text', async () => {
  const v = await viewer('customers', '同名')
  const prefix = '# 同名 · 场景私有记忆\n\n## §〇 '
  const content = '\n\n### 1) 上次交接\n> ## §〇 当前交接\n> 依据 sample.md#L2\n\n### 2) 当前项目\n> 旧内容'
  const original = prefix + '当前交接' + content
  const archive = prefix + '交接归档' + content
  const handoff = { previous: '## §〇 当前交接\n依据 sample.md#L2', activeProjects: '旧内容' }
  const entry = Object.freeze({ title: '同名', handoff: Object.freeze(handoff), markdown: original })
  v.scene.archive.push(entry)
  v.scene.markdown = prefix + '当前交接\n\n### 1) 上次交接\n> 已存进展'
  v.tab('场景交接')
  assert.equal(v.content.querySelector('details').querySelector('pre').textContent, archive)
  assert.equal(v.clipboard.writes.length, 0)
  v.find('复制归档 Markdown').emit('click')
  await tick()
  v.find('复制上次读取的交接 Markdown').emit('click')
  await tick()
  assert.deepEqual(v.clipboard.writes, [archive, v.scene.markdown])
  assert.equal(entry.markdown, original)
  v.content.querySelector('form').scrollIntoView = () => {}
  v.find('载入上方交接草稿').emit('click')
  assert.equal(v.content.querySelector('textarea').value, handoff.previous)
  assert.equal(v.content.querySelector('h2').textContent, '交接草稿（未保存）')
  assert.deepEqual(v.calls, [])
})

test('archive labels leave unrecognized Markdown and unstructured records intact', async () => {
  const generated = '# 同名 · 场景私有记忆\n\n## §〇 当前交接\n\n### 1) 上次交接\n> 样例'
  for (const entry of [
    { title: '同名', markdown: generated },
    { title: '不同名称', handoff: {}, markdown: generated },
    { title: '同名', handoff: {}, markdown: '附录\n' + generated },
    { title: '同名', handoff: {}, markdown: '# 同名 · 场景私有记忆\n\n## §〇 当前交接\n\n用户填写' },
  ]) {
    const v = await viewer('products', '同名')
    v.scene.archive.push(entry)
    v.tab('场景交接')
    assert.equal(v.content.querySelector('details').querySelector('pre').textContent, entry.markdown)
    v.find('复制归档 Markdown').emit('click')
    await tick()
    assert.deepEqual(v.clipboard.writes, [entry.markdown])
    assert.deepEqual(v.calls, [])
  }
})

test('shared task history distinguishes repeated text without treating completion as a receipt', async () => {
  const v = await viewer('customers', '同名')
  const read = v.bridge.read
  const task = { id: 'private-id-1', text: '核对样品', completed: true, updatedAt: '2026-05-01T06:00:00.000Z' }
  const other = { ...task, id: 'private-id-2', updatedAt: '2026-05-02T06:00:00.000Z' }
  v.bridge.read = async () => {
    const result = await read()
    result.snapshot.shared.tasks = [task, other, { ...task, id: 'pending-id', completed: false }]
    return result
  }
  v.tab('共享公告与任务')
  v.reload.emit('click')
  await tick()
  const records = v.content.all().filter(n => n.tag === 'details')
  assert.equal(records.length, 2)
  for (const [i, record] of records.entries()) {
    const header = record.querySelector('summary')
    const title = v.content.all().find(n => n.id === header.attributes['aria-describedby'])
    assert.equal(title.textContent, task.text)
    assert.equal(header.textContent, '已完成 · 第 ' + (i + 1) + ' 条记录')
    assert.equal(record.querySelector('time').attributes.datetime, [task, other][i].updatedAt)
    assert.match(record.textContent, /共享任务/)
    assert.match(record.textContent, /未提供来源场景、当时的收件内容和回执要求/)
    assert.doesNotMatch(record.textContent, /private-id|已存进展|无需回执|已送达/)
    assert.equal(record.querySelector('button'), undefined)
  }
  assert.deepEqual(v.calls, [])
  v.bridge.failure = 'MEMORY_STALE'
  v.find('标为完成').emit('click')
  await tick()
  assert.deepEqual(v.calls, [[7, { type: 'complete-task', id: 'pending-id' }]])
  assert.match(v.status.textContent, /已在别处更新/)
})

test('legacy completion and missing dates cannot invent a timestamp or reply requirement', async () => {
  const v = await viewer('products', '同名')
  const read = v.bridge.read
  v.bridge.read = async () => {
    const result = await read()
    result.snapshot.shared.tasks = [
      { id: 'old', text: '历史', completedAt: '2024-11-02T00:00:00.000Z' },
      { id: 'missing', text: '', completed: true, updatedAt: 'not a timestamp' },
      { id: 'active', text: '仍待办', completed: false, completedAt: '2024-11-03T00:00:00.000Z' },
    ]
    return result
  }
  v.tab('共享公告与任务')
  v.reload.emit('click')
  await tick()
  const records = v.content.all().filter(n => n.tag === 'details')
  assert.equal(records.length, 2)
  for (const record of records) {
    assert.equal(record.querySelector('time'), undefined)
    assert.match(record.textContent, /更新时间未知/)
  }
  assert.match(v.content.textContent, /未记录任务内容/)
  assert.doesNotMatch(v.content.textContent, /not a timestamp|2024-11|已回复|无需回执/)
  assert.equal(v.content.all().filter(n => n.textContent === '标为完成').length, 1)
  assert.deepEqual(v.calls, [])
})

test('index-only save identifies the unsaved handoff when only its saved version matches', async () => {
  const change = { reference: 'C.md#L2' }
  for (const draft of ['改用 C.md#L2', '']) {
    const { v, action } = await citationView({ draft, change })
    assert.equal(action, undefined)
    assert.match(v.status.textContent, /索引已保存，交接草稿未保存/)
    assert.match(v.status.textContent, /上次保存的交接里仍有与原位置相同的文字/)
    assert.doesNotMatch(v.status.textContent, /A\.md|C\.md|已失效|已读取|已过期/)
    v.tab('记忆概览')
    assert.match(v.content.textContent, /按 A\.md#L1 核对/)
    v.tab('场景交接')
    assert.equal(v.content.querySelector('textarea').value, draft)
    assert.equal(v.calls.length, 1)
    assert.deepEqual(v.clipboard.writes, [])
  }
})

test('index-only saved handoff notice requires an exact old location and confirmed position edit', async () => {
  for (const options of [
    { text: 'A.md#L10' }, { text: 'B.md#L1', sceneId: 'products' }, { change: { status: '已停用' } },
    { change: { title: '新名称' } }, { change: {} }, { failure: 'MEMORY_STALE' }, { failure: 'MEMORY_FORBIDDEN' },
  ]) {
    const { v, action } = await citationView({ change: { reference: 'C.md#L2' }, draft: '改用其他位置', ...options })
    assert.equal(action, undefined)
    assert.doesNotMatch(v.status.textContent, /上次保存的交接里仍有/)
    if (!options.failure) assert.equal(v.status.textContent, '已保存。')
    if (options.failure === 'MEMORY_STALE') assert.match(v.status.textContent, /在别处更新/)
    if (options.failure === 'MEMORY_FORBIDDEN') assert.equal(v.content.textContent, '')
  }
})

test('reloading a matching archive does not report an unsaved handoff', async () => {
  const v = await viewer('products', '同名')
  v.scene.archive.push({ title: '同名', handoff: { ...v.scene.handoff }, markdown: '# 旧交接' })
  v.tab('场景交接')
  v.content.querySelector('form').scrollIntoView = () => {}
  v.find('载入上方交接草稿').emit('click')
  assert.equal(v.content.querySelector('h2').textContent, '当前交接')
  assert.doesNotMatch(v.scope.textContent, /草稿未保存/)
  assert.match(v.status.textContent, /与上次读取的交接内容相同/)
  assert.doesNotMatch(v.status.textContent, /载入草稿|点击保存/)
  assert.deepEqual(v.calls, [])
})

test('copied project details carry a source reminder outside the saved handoff', async () => {
  const v = await viewer('products', '同名')
  const hint = /复制到交接的项目信息不会自动更新，使用前请核对原始资料。/
  v.scene.projects.push({ title: '同名', summary: '18 mm' })
  v.scene.archive.push({ title: '同名', handoff: { previous: '12 mm' }, markdown: '# 旧交接' })
  assert.match(v.content.textContent, hint)
  v.tab('场景交接')
  const form = v.content.querySelector('form')
  form.scrollIntoView = () => {}
  v.find('载入上方交接草稿').emit('click')
  assert.match(v.status.textContent, /从归档载入草稿/)
  assert.match(form.textContent, hint)
  assert.equal(form.querySelector('textarea').value, '12 mm')
  assert.deepEqual(v.calls, [])
  form.emit('submit')
  await tick()
  assert.equal(v.calls[0][1].previous, '12 mm')
  assert.doesNotMatch(JSON.stringify(v.calls), hint)
  v.tab('记忆概览')
  assert.match(v.content.textContent, hint)
  assert.match(v.content.textContent, /12 mm/)
})
