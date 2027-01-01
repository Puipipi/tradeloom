const { test } = require('node:test')
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const code = readFileSync(require.resolve('../enterprise-dsh/assistant-tabs.js'), 'utf8')

function element(tag, className = '', textContent = '') {
  const attrs = new Map(), listeners = {}
  return {
    tag, className, textContent, dataset: {}, children: [], style: {}, title: '',
    append(...items) { this.children.push(...items) },
    replaceChildren(...items) { this.children = items },
    setAttribute(k, v) { attrs.set(k, v) },
    getAttribute(k) { return attrs.get(k) ?? null },
    removeAttribute(k) { attrs.delete(k) },
    addEventListener(k, fn) { listeners[k] = fn },
    click() { listeners.click({ stopPropagation() {} }) },
    remove() {}, focus() {}, getBoundingClientRect() { return { width: 10, bottom: 10, left: 0 } },
    querySelector(query) {
      for (const child of this.children) {
        if (query === 'button' && child.tag === 'button') return child
        if (query === '[aria-selected="true"]' && child.getAttribute('aria-selected') === 'true') return child
        const nested = child.querySelector(query)
        if (nested) return nested
      }
    },
  }
}

function fixture(role, grouped = true) {
  const component = id => {
    const button = element('button', '', '自定名称')
    button.dataset.componentTab = id
    button.setAttribute('aria-selected', String(id === 'chat'))
    button.title = '自定名称 · 拖到其他面板标题栏合并，左右拖动排序'
    return button
  }
  const title = element('div', '', '自定名称'), strip = element('div'), body = element('body')
  const first = component('chat'), other = component('file')
  strip.append(first, other)
  const header = { querySelector: q => q === '.panel-title' ? title : q === '.pi-component-tabs' && grouped ? strip : null }
  const panel = { dataset: { panelId: 'chat' }, querySelector: () => header }
  let tabs, sync
  title.after = row => { tabs = row.children[0] }
  const mounted = []
  const window = {
    enterprisePanelRenderers: { 'enterprise-surface': m => { mounted.push(m.surfaceId); return () => {} } },
    enterpriseWorkbench: { closeAssistantTab() {} }, sourcePanelInteractions: { adoptMenu() {}, dismissMenu() {} },
  }
  class Observer {
    constructor(update) { sync = update }
    observe() {}
    disconnect() {}
  }
  runInNewContext(code, { window, document: { body }, el: element, MutationObserver: Observer })
  const finish = window.enterprisePanelRenderers['enterprise-assistant-tabs']({
    fixedAssistant: { id: 'fixed', label: '自定名称', roleId: role },
    optionalAssistants: [{ id: 'added', label: '自定名称', roleId: 'order-production' }],
  }, { parentElement: panel })
  sync()
  return { first, other, strip, tabs, sync, mounted, finish, component,
    add() { window.enterpriseAssistantTabs.open(panel); body.children[0].children[0].click(); sync() } }
}

function expectHint(button, topic) {
  const hint = button.getAttribute('aria-description')
  assert.match(hint ?? '', /展开.*工具调用.*输出/)
  assert(hint.includes(topic) && button.title.endsWith(hint))
  assert.doesNotMatch(hint, /已查|已读|已改|已提交|成功|失败|已完成/)
  assert.equal(button.textContent, '自定名称')
}

for (const [role, topic] of [['user-profile', '单元格'], ['order-production', '订单']]) {
  test(role + ' keeps the label and keyboard selection, with a read hint in either tab strip', () => {
    const f = fixture(role)
    expectHint(f.tabs.children[0], topic)
    expectHint(f.first, topic)
    assert.equal(f.tabs.children[0].getAttribute('aria-selected'), 'true')
    assert.equal(f.other.getAttribute('aria-description'), null)
    const once = f.first.title
    f.sync()
    assert.equal(f.first.title, once)
    assert.match(once, /拖到其他面板标题栏合并/)
    assert.deepEqual(f.mounted, ['fixed'])
    f.finish()
    assert.equal(f.first.title, f.other.title)
    assert.equal(f.first.getAttribute('aria-description'), null)
  })
}
test('adding and closing a different seat does not leave the fixed hint on the grouped component', () => {
  const f = fixture('user-profile')
  f.add()
  assert.equal(f.first.getAttribute('aria-description'), null)
  expectHint(f.tabs.children[1].children[0], '订单')
  assert.equal(f.tabs.children[1].children[0].getAttribute('aria-selected'), 'true')
  f.tabs.children[1].children[1].click()
  f.sync()
  expectHint(f.first, '单元格')
  assert.deepEqual(f.mounted, ['fixed', 'added', 'fixed'])
  f.finish()
})
test('replaced tab, another component description and unrelated seats retain their own metadata', () => {
  const f = fixture('order-production')
  const next = f.component('chat')
  next.setAttribute('aria-description', '自定义说明')
  f.strip.replaceChildren(next)
  f.sync()
  assert.equal(next.getAttribute('aria-description'), '自定义说明')
  assert.equal(f.first.getAttribute('aria-description'), null)
  f.finish()
  for (const role of ['product', 'center', 'delivery', 'unknown']) {
    const t = fixture(role)
    assert.equal(t.tabs.children[0].title, '自定名称')
    assert.equal(t.tabs.children[0].getAttribute('aria-description'), null)
    assert.equal(t.first.title, t.other.title)
    t.finish()
  }
})
test('a different selected component receives no advice and a later description survives disposal', () => {
  const f = fixture('order-production')
  f.first.setAttribute('aria-selected', 'false')
  f.other.setAttribute('aria-selected', 'true')
  f.sync()
  assert.equal(f.first.getAttribute('aria-description'), null)
  assert.equal(f.other.getAttribute('aria-description'), null)
  f.first.setAttribute('aria-selected', 'true')
  f.other.setAttribute('aria-selected', 'false')
  f.sync()
  expectHint(f.first, '订单')
  f.first.title = '自定义标题'
  f.first.setAttribute('aria-description', '自定义说明')
  f.sync()
  f.finish()
  assert.equal(f.first.title, '自定义标题')
  assert.equal(f.first.getAttribute('aria-description'), '自定义说明')
})
test('a standalone seat needs no component strip or new button', () => {
  const f = fixture('user-profile', false)
  expectHint(f.tabs.children[0], '单元格')
  assert.equal(f.tabs.children.length, 2)
  assert.equal(f.first.getAttribute('aria-description'), null)
  f.finish()
})
