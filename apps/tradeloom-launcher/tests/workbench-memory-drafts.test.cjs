const test = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')
const { setImmediate: settle } = require('node:timers/promises')

class Element {
  constructor(tag) {
    this.tag = tag
    this.children = []
    this.dataset = {}
    this.events = {}
  }
  append(...items) { this.children.push(...items) }
  prepend(...items) { this.children.unshift(...items) }
  get childElementCount() { return this.children.length }
  querySelector(tag) { return this.tag === tag ? this : this.children.map(c => c.querySelector(tag)).find(Boolean) }
  replaceChildren() { this.children = [] }
  setAttribute() {}
  scrollIntoView() {}
  addEventListener(name, fn) { (this.events[name] ??= []).push(fn) }
  removeEventListener(name, fn) { this.events[name] = this.events[name].filter(item => item !== fn) }
  fire(name) { (this.events[name] ?? []).forEach(fn => fn({ preventDefault() {} })) }
  all(tag) {
    return this.children.flatMap(child => child.tag === tag ? [child] : child.all(tag))
  }
  press(label) { this.all('button').find(b => b.textContent === label).fire('click') }
}

test('memory drafts survive changing tabs, other saves, failed reloads and cancelled archive restore', async () => {
  const nodes = Object.fromEntries(['#tabs', '#status', '#content', '#scene', '#reload'].map(k => [k, new Element(k)]))
  const content = nodes['#content'], tabs = nodes['#tabs']
  const snapshot = { revision: 1, rules: '',
    scene: { id: 'orders', title: '资料', handoff: {}, archive: [{ handoff: { next: '归档' } }], projects: [] },
    shared: { notices: [], tasks: [], index: [] } }
  let agreed = false, available = true
  const saved = []
  const read = async () => available ? { ok: true, snapshot } : { ok: false, code: 'MEMORY_UNREADABLE' }
  const update = async (revision, command) => {
    assert.equal(revision, snapshot.revision)
    saved.push(command)
    snapshot.revision++
    return read()
  }
  const ui = path.join(__dirname, '../enterprise-dsh/workbench-memory-ui.js')
  vm.runInNewContext(readFileSync(ui, 'utf8'), {
    window: { workbenchMemory: { read, update }, confirm: () => agreed, addEventListener() {} },
    document: { documentElement: new Element('html'), createElement: t => new Element(t), querySelector: s => nodes[s] },
    TextEncoder,
  })
  await settle()
  function type(i, text) {
    const input = content.all('textarea')[i]
    input.value = text
    input.fire('input')
  }
  tabs.press('场景交接')
  type(0, '交接草稿')
  tabs.press('共享公告与任务')
  type(0, '公告草稿')
  type(1, '新任务')
  content.all('form')[1].fire('submit')
  await settle()
  assert.equal(saved.length, 1)
  assert.equal(saved[0].text, '新任务')
  assert.equal(nodes['#status'].textContent, '已保存。')
  assert.equal(content.all('textarea')[0].value, '公告草稿')
  assert.equal(content.all('textarea')[1].value, '')
  type(0, '公告草稿补充')
  assert.equal(nodes['#status'].textContent, '')
  tabs.press('场景交接')
  content.press('载入上方交接草稿')
  nodes['#reload'].fire('click')
  await settle()
  assert.equal(content.all('textarea')[0].value, '交接草稿')
  agreed = true
  available = false
  nodes['#reload'].fire('click')
  await settle()
  assert.match(nodes['#scene'].textContent, /2 份草稿/)
  content.press('载入上方交接草稿')
  assert.match(content.all('small').find(el => el.textContent.includes('2048')).textContent, /^6 \/ 2048/)
  tabs.press('项目记忆')
  tabs.press('场景交接')
  assert.equal(content.all('textarea')[3].value, '归档')
  available = true
  nodes['#reload'].fire('click')
  await settle()
  assert.equal(content.all('textarea')[3].value, '')
  assert.doesNotMatch(nodes['#scene'].textContent, /草稿/)
  assert.equal(saved.length, 1)
})

test('collapsed project and index mount once on open and restore only their own drafts', async () => {
  const nodes = Object.fromEntries(['#tabs', '#status', '#content', '#scene', '#reload'].map(k => [k, new Element(k)]))
  const content = nodes['#content'], tabs = nodes['#tabs']
  const records = [{ id: 'a', title: 'One' }, { id: 'b', title: 'Two' }]
  const snapshot = { revision: 1, rules: '',
    scene: { id: 'orders', title: '资料', handoff: {}, archive: [], projects: records },
    shared: { notices: [], tasks: [], index: records } }
  const read = async () => ({ ok: true, snapshot })
  const update = async () => ({ ok: false, code: 'MEMORY_LIMIT' })
  const ui = path.join(__dirname, '../enterprise-dsh/workbench-memory-ui.js')
  vm.runInNewContext(readFileSync(ui, 'utf8'), {
    window: { workbenchMemory: { read, update }, addEventListener() {} },
    document: { documentElement: new Element('html'), createElement: t => new Element(t), querySelector: s => nodes[s] },
    TextEncoder,
  })
  await settle()
  for (const tab of ['项目记忆', '文档索引']) {
    tabs.press(tab)
    assert.equal(content.all('form').length, 1)
    const entry = content.all('details')[1]
    entry.open = false
    entry.fire('toggle')
    assert.equal(entry.all('form').length, 0)
    for (const open of [true, false, true]) {
      entry.open = open
      entry.fire('toggle')
      assert.equal(entry.all('form').length, 1)
    }
    const title = entry.all('input')[0]
    title.value = tab + '草稿'
    title.fire('input')
    tabs.press('场景交接')
    tabs.press(tab)
    const [first, second] = content.all('details')
    assert.equal(first.all('form').length, 0)
    assert.equal(second.open, true)
    assert.equal(second.all('input')[0].value, tab + '草稿')
    if (tab === '项目记忆') {
      second.all('form')[0].fire('submit')
      await settle()
      assert.match(nodes['#status'].textContent, /项目记忆未保存/)
      assert.equal(second.all('input')[0].value, tab + '草稿')
    }
  }
})
