const assert = require('node:assert/strict')
const { test } = require('node:test')
const { runInNewContext } = require('node:vm')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { JSDOM, VirtualConsole } = require(process.env.TRADELOOM_DOM_MODULE || 'jsdom')
const { tick } = require('../enterprise-dsh/dot.cjs')

function shell(t) {
  const ipcRenderer = new EventEmitter()
  const sent = []
  ipcRenderer.invoke = async name => { sent.push(name); return 'unavailable' }
  ipcRenderer.send = name => sent.push(name)
  const noop = () => {}
  const errors = []
  const virtualConsole = new VirtualConsole()
  virtualConsole.on('jsdomError', error => errors.push(error.message))
  const { window } = new JSDOM('', { virtualConsole })
  t.after(() => { window.close(); assert.deepEqual(errors, []) })
  const { document } = window
  const contextBridge = { exposeInMainWorld(key, value) { window[key] = value } }
  const read = file => readFileSync(require.resolve('../enterprise-dsh/' + file), 'utf8')
  runInNewContext(read('preload.cjs'), { require: () => ({ contextBridge, ipcRenderer }) })
  const el = (tag, className = '', text = '') => {
    const node = document.createElement(tag)
    node.className = className
    node.textContent = text
    Object.defineProperty(node, 'innerHTML', { set() { throw new Error('Message markup is forbidden') } })
    return node
  }
  class Observer { observe() {} disconnect() {} }
  runInNewContext(read('panel-renderers.js'), {
    window, document, el, requestAnimationFrame: () => 1, cancelAnimationFrame: noop,
    ResizeObserver: Observer, MutationObserver: Observer, setTimeout: () => 1, clearTimeout: noop,
  })
  function mount(surfaceId = 'center/native-chat') {
    const viewport = el('section'), content = el('div')
    viewport.append(el('div', 'panel-controls'), content)
    document.body.append(viewport)
    const dispose = window.enterprisePanelRenderers['enterprise-surface']({
      surfaceId, assistantPopout: true, fixedAssistant: { id: 'center/native-chat', roleId: 'center', fixed: true },
    }, content)
    return { dispose, content, text: () => content.textContent }
  }
  return { mount, sent, document, mail: (id, text) => ipcRenderer.emit('enterprise-dsh:dot-mail', {}, id, text) }
}

test('Dot cards are inert, owner-window local and recover on returning to the fixed center seat', t => {
  const a = shell(t), b = shell(t)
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
  assert.equal(center.content.querySelector('a, img'), null)
  const log = center.content.querySelector('[role="log"]')
  assert.equal(log.getAttribute('aria-live'), 'polite')
  const close = log.querySelector('article button')
  assert.equal(close.textContent, '知道了')
  close.focus()
  assert.equal(a.document.activeElement, close)
  close.click()
  assert.ok(!center.text().includes(text))
  assert.equal(close.isConnected, false)
  assert.equal(log.hidden, true)
  assert.equal(a.document.activeElement, center.content)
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

test('The local log bounds its window and rejects malformed events', t => {
  const view = shell(t)
  const center = view.mount()
  view.mail('bad', 'Invalid receipt')
  view.mail('f'.repeat(32), 'x'.repeat(2001))
  view.mail('a'.repeat(32), { html:'bad' })
  assert.equal(center.content.querySelectorAll('article').length, 0)
  for (let n = 1; n <= 22; ++n) view.mail(String(n).padStart(32, '0'), 'Entry #' + n + '.')
  assert.equal(center.content.querySelectorAll('article').length, 20)
  assert.ok(!center.text().includes('Entry #1.'))
  assert.ok(center.text().includes('Entry #22.'))
  center.dispose()
})

test('Dot dismissal returns focus to the adjacent card only if the removed card held focus', t => {
  const view = shell(t)
  const { content, dispose } = view.mount()
  for (const id of ['a', 'b', 'c']) view.mail(id.repeat(32), 'Message ' + id)
  const [newest, middle, oldest] = content.querySelectorAll('article button')
  middle.focus()
  middle.click()
  assert.equal(view.document.activeElement, oldest)
  oldest.click()
  assert.equal(view.document.activeElement, newest)
  const outside = view.document.createElement('button')
  view.document.body.append(outside)
  outside.focus()
  newest.click()
  assert.equal(view.document.activeElement, outside)
  assert.equal(content.querySelector('article'), null)
  dispose()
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
