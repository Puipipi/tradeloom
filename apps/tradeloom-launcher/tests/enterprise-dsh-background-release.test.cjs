const assert = require('node:assert/strict')
const { EventEmitter, getEventListeners } = require('node:events')
const { test } = require('node:test')
const { setImmediate: turn } = require('node:timers/promises')
const { pathToFileURL } = require('node:url')

class Contents extends EventEmitter {
  ipc = Object.assign(new EventEmitter(), { handle() {} })
  mainFrame = { url: 'dsh-app://app/' }
  getURL() { return this.mainFrame.url }
  isDestroyed() { return !!this.closed }
  close() { this.closed = true; this.emit('destroyed') }
  send() {}
  setWindowOpenHandler() {}
}
class Window extends EventEmitter {
  webContents = new Contents()
  views = new Set()
  contentView = { addChildView: view => this.views.add(view), removeChildView: view => this.views.delete(view) }
  async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
  getContentBounds() { return { width: 900, height: 620 } }
  show() {}
  isDestroyed() { return !!this.closed }
  destroy() { this.closed = true; this.emit('closed') }
}
class View {
  webContents = new Contents()
  setBounds() {}
  setVisible(value) { this.visible = value }
}

test('repeated background deliveries release timer ownership without retaining callbacks on a reusable seat', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const scheduled = t.mock.method(globalThis, 'setTimeout')
  const cancelled = t.mock.method(globalThis, 'clearTimeout')
  const releases = () => scheduled.mock.calls.filter(call => call.arguments[1] === 120000)
  let dispatch, lifetime, mounts = 0, suspensions = 0, resumes = 0
  let deliver = async () => 'queued'
  const origin = 'http://127.0.0.1:41951'
  const id = 'user-profile/native-chat'
  const session = { async fetch(url) {
    assert.equal(url, origin + '/enterprise/capabilities/?ui=1')
    return Response.json({
      role: 'owner', authentication: { windows_local_owner: true }, ui_revision: 'a'.repeat(64),
      configuration_conflict: false, capabilities: { local_workbench: true, owner_tools: true },
      workbench: { personal: ['records', 'workflows'] },
    })
  } }
  // Exercise the host's real dispatch, scene IPC, parking and expiry. No remote job or DSH process.
  t.mock.method(require('../enterprise-dsh/dot.cjs'), 'startDot', options => { dispatch = options.dispatch })
  t.mock.method(require('../enterprise-dsh/assistant-guest.cjs'), 'attachAssistantGuest', options => {
    lifetime = options.signal
    mounts++
    options.addView(new View())
    options.registerSuspension({
      suspend() { suspensions++ },
      verify: current => current(),
      resume() { resumes++; return true },
    })
    options.mounted(undefined, undefined, undefined, () => deliver())
  })
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  const win = await openEnterpriseWorkbench({
    BrowserWindow: Window, WebContentsView: View, session, mode: 'personal', origin,
    requireOwner: true, nativeAssistant: { open() {} }, sessionFromPartition() {},
  })
  t.after(() => win.destroy())
  const main = win.webContents
  const emit = (event, ...args) => main.ipc.emit('enterprise-dsh:' + event, { senderFrame: main.mainFrame }, ...args)
  const show = async generation => {
    emit('active-local-scene', 'user-profile')
    emit('place', [id, [0, 0, 420, 360], generation])
    await turn()
  }
  const leave = generation => {
    emit('active-local-scene', 'center')
    emit('remove', id, 'scene-change', generation)
  }
  await show(1)
  const [original] = win.views
  assert.ok(original?.visible)
  const before = getEventListeners(lifetime, 'abort').length
  leave(1)
  assert.equal(suspensions, 1)
  const counts = []
  for (let n = 1; n <= 8; n++) {
    assert.equal(await dispatch({ role: 'user-profile', id: String(n).padStart(32, '0'), text: 'fixture' }), 'queued')
    assert.equal(original.visible, false)
    t.mock.timers.tick(30000)
    counts.push(getEventListeners(lifetime, 'abort').length - before)
  }
  t.mock.timers.tick(89999)
  assert.equal(suspensions, 1, 'only the newest delivery owns the full two-minute grace interval')
  t.mock.timers.tick(1)
  assert.equal(suspensions, 2)
  assert.equal(win.views.size, 0)
  const remaining = getEventListeners(lifetime, 'abort').length - before
  t.diagnostic('extra abort listeners after each queue ' + counts.join(',') + ', after release ' + remaining)
  await show(2)
  assert.equal([...win.views][0], original)
  assert.equal(original.visible, true)
  assert.equal(mounts, 1)
  assert.equal(resumes, 2)
  leave(2)
  t.mock.timers.tick(299999)
  assert.equal(original.webContents.isDestroyed(), false)
  t.mock.timers.tick(1)
  assert.equal(original.webContents.isDestroyed(), true)
  assert.equal(lifetime.aborted, true)
  await show(3)
  const job = { role: 'user-profile', id: '9'.repeat(32), text: 'fixture' }
  assert.equal(await dispatch(job), 'queued')
  const scheduledRelease = releases().at(-1).result
  emit('remove', id, 'discard', 3)
  assert.equal(lifetime.aborted, true)
  assert.ok(cancelled.mock.calls.some(call => call.arguments[0] === scheduledRelease), 'discard cancels a pending release')

  await show(4)
  const pending = Promise.withResolvers()
  deliver = () => pending.promise
  const delivery = dispatch({ ...job, id: 'a'.repeat(32) })
  await turn()
  emit('remove', id, 'discard', 4)
  assert.equal(lifetime.aborted, true)
  const beforeReply = releases().length
  pending.resolve('queued')
  assert.equal(await delivery, 'queued', 'preserve the outcome of an already submitted job')
  assert.equal(releases().length, beforeReply, 'a late reply cannot arm a timer on a discarded seat')
  assert.ok(counts.every(count => count <= 1), 'superseded timers must not accumulate abort listeners')
  assert.equal(remaining, 0, 'expired timers must release their listeners before the panel is disposed')
})
