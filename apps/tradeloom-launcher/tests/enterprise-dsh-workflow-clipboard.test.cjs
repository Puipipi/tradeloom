'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const Module = require('node:module')
const { pathToFileURL } = require('node:url')

const turn = () => new Promise(resolve => setImmediate(resolve))

// A projected but unmounted workflow seat takes the clipboard fallback.
// Exercise the actual host IPC and confirmation gate without an Electron process.
async function fixture(t, writeText, expireAt) {
  let guest, previews = 0, policy = 200, ownsSession = true
  const original = Module._load
  t.mock.method(Module, '_load', function (request, ...args) {
    if (request === 'electron') return { app: {}, clipboard: { writeText } }
    return original.call(this, request, ...args)
  })
  t.mock.method(require('../enterprise-dsh/stage-renderer.cjs'), 'stageRenderer', () => {})
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  const makeContents = () => Object.assign(new EventEmitter(), {
    ipc: Object.assign(new EventEmitter(), { handlers: new Map(), handle(key, fn) { this.handlers.set(key, fn) } }),
    mainFrame: {}, setWindowOpenHandler() {}, getURL() { return this.mainFrame.url },
    close() { this.closed = true; this.emit('destroyed') }, isDestroyed() { return !!this.closed },
    send() {}, async loadURL(url) { this.mainFrame.url = url }, async executeJavaScript() {},
  })
  class Window extends EventEmitter {
    webContents = makeContents()
    contentView = { addChildView() {}, removeChildView() {} }
    constructor(options) {
      super()
      if (!options.modal) return
      previews++
      const sender = this.webContents
      sender.loadURL = async url => {
        sender.mainFrame.url = url
        if (expireAt === 'preview') ownsSession = false
        sender.ipc.emit('enterprise-dsh:workflow-preview-choice', { sender, senderFrame: sender.mainFrame }, true)
      }
    }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    isMinimized() { return false }
    getContentBounds() { return { width: 1200, height: 800 } }
    show() {}
    isDestroyed() { return !!this.closed }
    destroy() { this.closed = true; this.emit('closed') }
  }
  class View {
    constructor() { guest = this.webContents = makeContents() }
    setVisible() {}
    setBounds() {}
  }
  const origin = 'http://127.0.0.1:27417'
  const win = await openEnterpriseWorkbench({ BrowserWindow: Window, WebContentsView: View, origin,
    mode: 'personal', requireOwner: true, nativeAssistant: { open: assert.fail }, sessionFromPartition: assert.fail,
    nativeAccount: { ownsSession: () => ownsSession },
    session: { async fetch(url) {
      if (url === origin + '/enterprise/capabilities/?ui=1') {
        if (policy !== 200) return new Response(null, { status: policy })
        return Response.json({ role: 'owner', authentication: { windows_local_owner: true },
          ui_revision: 'a'.repeat(64), configuration_conflict: false, workbench: { personal: ['records', 'workflows'] } })
      }
      assert.equal(url, origin + '/enterprise/workbench/panes/workflow-canvas/?ticket=draft')
      if (expireAt === 'ticket') ownsSession = false
      return Response.json({ title: 'Fixture', nodes: [{ title: 'Check', kind: 'review', description: '' }], edges: [] })
    } },
  })
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  const event = { senderFrame: win.webContents.mainFrame }
  const activate = id => win.webContents.ipc.emit('enterprise-dsh:active-local-scene', event, id)
  activate('agent-center')
  win.webContents.ipc.emit('enterprise-dsh:place', event, ['agent-center/business-main', [0, 0, 640, 400]])
  await turn()
  const start = guest.ipc.handlers.get('enterprise-dsh:workflow-start')
  return {
    start: () => start({ sender: guest, senderFrame: guest.mainFrame }, null),
    count: () => previews,
    navigate: () => guest.emit('did-start-navigation', { isMainFrame: true }),
    leave: () => activate('center'),
    close: () => win.destroy(),
    expire: () => { ownsSession = false },
    async recheck(status) { policy = status; await win.recheckBeforeRestore() },
  }
}

for (const phase of ['before', 'paused', 'ticket', 'preview']) {
  test('lost ownership prevents new clipboard writes at ' + phase, async t => {
    const attempts = []
    const d = await fixture(t, text => attempts.push(text), phase)
    if (phase === 'before') d.expire()
    if (phase === 'paused') await d.recheck(503)
    const result = await d.start()
    assert.deepEqual({ result, previews: d.count(), writes: attempts.length }, {
      result: { status: 'denied' }, previews: phase === 'preview' ? 1 : 0, writes: 0,
    })
  })
}

for (const fail of [false, true]) {
  test('synchronous clipboard ' + (fail ? 'exception offers manual copy' : 'void confirms copy'), async t => {
    let ticket
    const d = await fixture(t, text => { ticket = text; if (fail) throw Error('clipboard busy') })
    const result = await d.start()
    assert.match(ticket, /Fixture/)
    assert.deepEqual(result, fail ? { status: 'manual', text: ticket } : { status: 'copied' })
  })

  for (const action of ['stay', 'navigate', 'leave', 'close', 'revoked', 'paused', 'expire']) {
    test('delayed clipboard ' + (fail ? 'failure' : 'success') + ' after ' + action, async t => {
      const write = Promise.withResolvers()
      const attempts = []
      const d = await fixture(t, text => { attempts.push(text); return write.promise })
      let settled = false
      const result = d.start().then(value => { settled = true; return value })
      await turn()
      assert.equal(attempts.length, 1)
      assert.equal(settled, false)
      assert.deepEqual(await d.start(), { status: 'denied' })
      assert.equal(d.count(), 1)
      if (action === 'revoked') await d.recheck(403)
      else if (action === 'paused') await d.recheck(503)
      else if (action !== 'stay') d[action]()
      if (fail) write.reject(Error('clipboard busy'))
      else write.resolve()
      const expected = fail ? { status: 'manual', text: attempts[0] } : { status: 'copied' }
      assert.deepEqual(await result, action === 'stay' ? expected : { status: 'denied' })
      assert.equal(attempts.length, 1)
    })
  }
}
