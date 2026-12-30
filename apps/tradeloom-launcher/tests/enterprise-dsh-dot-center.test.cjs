const assert = require('node:assert/strict')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { tick } = require('../enterprise-dsh/dot.cjs')

function shell() {
  const ipcRenderer = new EventEmitter()
  const sent = []
  ipcRenderer.invoke = async name => { sent.push(name); return 'unavailable' }
  ipcRenderer.send = name => sent.push(name)
  const noop = () => {}
  const window = { addEventListener: noop, removeEventListener: noop }
  const contextBridge = { exposeInMainWorld(key, value) { window[key] = value } }
  const read = file => readFileSync(require.resolve('../enterprise-dsh/' + file), 'utf8')
  runInNewContext(read('preload.cjs'), { require: () => ({ contextBridge, ipcRenderer }) })
  const el = (tag, className, text = '') => ({
    tag, className, style: {}, children: [], textContent: text, isConnected: true, closest: () => null,
    setAttribute(key, value) { this[key] = value },
    addEventListener(key, listener) { this[key] = listener },
    append(...items) { for (const item of items) { item.parentElement = this; this.children.push(item) } },
    prepend(item) { item.parentElement = this; this.children.unshift(item) },
    replaceChildren(...items) { this.children = []; this.append(...items) },
    get lastElementChild() { return this.children.at(-1) },
    remove() { const p = this.parentElement; p.children = p.children.filter(x => x !== this) },
    set innerHTML(value) { throw new Error('Message markup is forbidden') },
  })
  class Observer { observe() {} disconnect() {} }
  const document = { body: el('body'), getElementById: () => null, createElement: el,
    addEventListener: noop, removeEventListener: noop }
  runInNewContext(read('panel-renderers.js'), {
    window, document, el, requestAnimationFrame: () => 1, cancelAnimationFrame: noop,
    ResizeObserver: Observer, MutationObserver: Observer, setTimeout: () => 1, clearTimeout: noop,
  })
  function mount(surfaceId = 'center/native-chat') {
    const viewport = el('section'), content = el('div')
    viewport.querySelector = () => el('div')
    viewport.append(content)
    const dispose = window.enterprisePanelRenderers['enterprise-surface']({
      surfaceId, assistantPopout: true, fixedAssistant: { id: 'center/native-chat', roleId: 'center', fixed: true },
    }, content)
    const all = node => [node, ...node.children.flatMap(all)]
    return { dispose, nodes: () => all(content), text: () => all(content).map(x => x.textContent).join(' ') }
  }
  return { mount, sent, mail: (id, text) => ipcRenderer.emit('enterprise-dsh:dot-mail', {}, id, text) }
}

test('Dot cards are inert, owner-window local and recover on returning to the fixed center seat', () => {
  const a = shell(), b = shell()
  const other = a.mount('center/assistant-product')
  const text = 'watch@example.invalid <img onerror=reply()> RFQ. Check pricing.'
  const id = 'c'.repeat(32)
  a.mail(id, text)
  assert.ok(!other.text().includes(text))
  other.dispose()
  const center = a.mount()
  const peer = b.mount()
  assert.ok(center.text().includes(text))
  assert.match(center.text(), /Dot/)
  assert.ok(!peer.text().includes(text))
  a.mail(id, text)
  assert.equal(center.text().split(text).length, 2)
  assert.equal(center.nodes().some(x => x.tag === 'a' || x.tag === 'img'), false)
  const log = center.nodes().find(x => x.role === 'log')
  assert.equal(log['aria-live'], 'polite')
  const close = center.nodes().find(x => x.tag === 'button' && x.textContent === '知道了')
  close.click()
  assert.ok(!center.text().includes(text))
  a.mail(id, text)
  assert.ok(!center.text().includes(text))
  a.mail('d'.repeat(32), text)
  assert.ok(center.text().includes(text))
  center.dispose()
  a.mail('e'.repeat(32), 'Second event')
  assert.equal(center.text(), '')
  const restored = a.mount()
  assert.ok(restored.text().includes('Second event'))
  assert.ok(restored.text().includes(text))
  assert.ok(a.sent.every(x => ['enterprise-dsh:assistant-placement','enterprise-dsh:remove'].includes(x)))
  assert.ok(!peer.text().includes('Second event'))
  restored.dispose()
  peer.dispose()
})

test('The local log bounds its window and rejects malformed events', () => {
  const view = shell()
  const center = view.mount()
  view.mail('bad', 'Invalid receipt')
  view.mail('f'.repeat(32), 'x'.repeat(2001))
  view.mail('a'.repeat(32), { html:'bad' })
  assert.equal(center.nodes().filter(n => n.tag === 'article').length, 0)
  for (let n = 1; n <= 22; ++n) view.mail(String(n).padStart(32, '0'), 'Entry #' + n + '.')
  assert.equal(center.nodes().filter(n => n.tag === 'article').length, 20)
  assert.ok(!center.text().includes('Entry #1.'))
  assert.ok(center.text().includes('Entry #22.'))
  center.dispose()
})

test('A broken local card cannot alter notification receipts or dispatch a prompt', async () => {
  const statuses = []
  let events = 0
  await tick({
    signal: new AbortController().signal, base: 'https://fixture.invalid', revision: 'fixture',
    authorize: async () => true, dispatch() { assert.fail('No mail prompts') },
    onMail() { events++; throw new Error('closed') }, notify: () => true,
    session: { async fetch(url, options) {
      if (!options.body) return Response.json({ enabled: true, token: 'e'.repeat(64) })
      const params = new URLSearchParams(options.body)
      if (params.get('action') === 'claim') return Response.json({ job: {
        id:'a'.repeat(32), kind:'mail', role:'center', text:'Header only' } })
      statuses.push(params.get('status'))
      return Response.json({ ok:true })
    } },
  })
  assert.equal(events, 1)
  assert.deepEqual(statuses, ['notified'])
})
