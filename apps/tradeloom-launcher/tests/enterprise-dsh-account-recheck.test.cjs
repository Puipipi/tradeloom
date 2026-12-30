'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { mkdtempSync, realpathSync, rmSync, writeFileSync } = require('node:fs')
const { tmpdir } = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
const { createAccountProvider } = require('../enterprise-dsh/account-provider.cjs')

class Contents extends EventEmitter {
  mainFrame = {}
  handlers = new Map()
  ipc = Object.assign(new EventEmitter(), { handle: (name, fn) => this.handlers.set(name, fn) })
  invoke(name, ...args) { return this.handlers.get(name)({ sender: this, senderFrame: this.mainFrame }, ...args) }
  send(...args) { this.emit(...args) }
  setWindowOpenHandler() {}
  focus() {}
  close() { this.closed = true }
  isDestroyed() { return !!this.closed }
}
class Window extends EventEmitter {
  webContents = new Contents()
  contentView = { addChildView() {}, removeChildView() {} }
  async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
  getContentBounds() { return { width: 1200, height: 800 } }
  show() {}
  destroy() { this.closed = true; this.emit('closed') }
  isDestroyed() { return !!this.closed }
}

// Use the actual host, guest and account provider. Only Electron, the network
// and the native child process are replaced.
async function fixture(t, edition = 'local') {
  const root = realpathSync.native(mkdtempSync(path.join(tmpdir(), 'account-recheck-')))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  writeFileSync(path.join(root, 'release-manifest.json'), '{}')
  const revision = 'a'.repeat(64)
  const mode = edition === 'server' ? 'server' : 'personal'
  const requireOwner = edition === 'local'
  const origin = requireOwner ? 'http://127.0.0.1:39123' : 'https://account.fixture.test'
  const policy = { role: 'owner', ui_revision: revision, configuration_conflict: false,
    authentication: requireOwner ? { windows_local_owner: true } : { email_verified: true },
    capabilities: { local_workbench: true, owner_tools: true },
    workbench: { personal: ['products', 'records'], server: ['console', 'login-security'] } }
  const calls = []
  const state = { calls, policy, owns: true, scope: 'b'.repeat(64), transport: new AbortController() }
  const session = { async fetch(url, options) {
    assert.equal(options.cache, 'no-store')
    assert.equal(options.credentials, 'include')
    assert.equal(options.redirect, 'error')
    if (url === origin + '/enterprise/capabilities/?ui=1') {
      calls.push('policy')
      if (state.hold) await state.hold.promise
      if (state.offline) return new Response(null, { status: 503 })
      return Response.json(policy)
    }
    assert.equal(url, origin + '/enterprise/workbench/assistant-scope/')
    calls.push('scope')
    const scope = state.scope
    state.onScope?.()
    return Response.json({ revision, scope })
  } }
  const nativeAccount = createAccountProvider({ origin, session, mode, ownsSession: () => state.owns,
    runtime: { root }, profileBase: path.join(root, 'profiles'), launchHost: async ({ signal }) => {
      state.childSignal = signal
      calls.push('launch')
      state.onLaunch?.()
      return { signal: AbortSignal.any([signal, state.transport.signal]), stop() { calls.push('stop') } }
    } })
  class View {
    webContents = new Contents()
    constructor({ webPreferences }) {
      const guest = state.guest = this.webContents
      guest.backgroundThrottling = webPreferences.backgroundThrottling ?? true
      guest.loadURL = async url => {
        guest.mainFrame.url = url
        const descriptor = await guest.invoke('dsh-desktop:native-surface-descriptor')
        state.beforeMount?.()
        await guest.invoke('dsh-desktop:native-surface-mounted', descriptor)
      }
    }
    setBounds() {}
    setVisible(visible) { state.visible = visible }
  }
  const win = await openEnterpriseWorkbench({ BrowserWindow: Window, WebContentsView: View, origin, session,
    mode, requireOwner, assistantWindows: state.assistantWindows = new Map(), nativeAccount: { ...nativeAccount, async open(args) {
      calls.push('open')
      if (state.defer) await Promise.resolve()
      return nativeAccount.open(args)
    } }, sessionFromPartition: () => Object.assign(new EventEmitter(), {
      protocol: { handle() {}, unhandle() {} }, webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
      setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
    }) })
  assert.ok(win)
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  calls.length = 0
  return Object.assign(state, { win, open: () => win.webContents.invoke('enterprise-dsh:account') })
}

for (const edition of ['local', 'personal', 'server']) {
  test(edition + ' cold Account shares only the synchronous first scope admission', async t => {
    const s = await fixture(t, edition)
    assert.equal(await s.open(), true)
    assert.equal(s.visible, true)
    t.diagnostic(edition + ' RPCs through first display = ' + s.calls.join(' '))
    assert.deepEqual(s.calls.slice(0, s.calls.indexOf('launch') + 3),
      ['policy', 'open', 'scope', 'policy', 'scope', 'launch', 'policy', 'scope'])
    assert.equal(await s.open(), true) // collapse
    s.calls.length = 0
    assert.equal(await s.open(), true)
    assert.deepEqual(s.calls, ['policy', 'scope'])
    s.policy.role = 'member'
    assert.equal(await s.win.recheckBeforeRestore(), false)
    assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed')
  })
}

for (const edition of ['local', 'personal', 'server']) {
  test(edition + ' cold Account wakes the mounted renderer on its first visible frame', async t => {
    const s = await fixture(t, edition)
    const frames = []
    s.beforeMount = () => {
      let throttled = s.guest.backgroundThrottling
      assert.equal(throttled, false)
      Object.defineProperty(s.guest, 'backgroundThrottling', {
        get() { return throttled },
        set(value) { throttled = value; frames.push([s.visible, value]) },
      })
    }
    assert.equal(await s.open(), true)
    assert.deepEqual(frames, [[true, false]], 'a new renderer can have the same previous JS flag')
    assert.equal(await s.open(), true)
    assert.deepEqual(frames.at(-1), [false, true])
    assert.equal(await s.open(), true)
    assert.deepEqual(frames.at(-1), [true, false])
    assert.equal(s.calls.filter(call => call === 'launch').length, 1)
  })
}

for (const [hide, restore] of [['minimize', 'restore'], ['hide', 'show']]) {
  for (const early of [true, false]) {
    test('Account respects ' + hide + (early ? ' before attachment' : ' before mount acknowledgement'), async t => {
      const s = await fixture(t)
      let hidden = false, throttledAtMount
      s.win.isVisible = () => !(hidden && hide === 'hide')
      s.win.isMinimized = () => hidden && hide === 'minimize'
      const conceal = () => { hidden = true; s.win.emit(hide) }
      if (early) s.onLaunch = conceal
      s.beforeMount = () => {
        if (!early) conceal()
        throttledAtMount = s.guest.backgroundThrottling
      }
      assert.equal(await s.open(), true)
      assert.equal(throttledAtMount, true, 'hidden parent during attachment')
      assert.equal(s.visible, true, 'selection is retained')
      assert.equal(s.guest.backgroundThrottling, true, 'late display must not restart hidden frames')
      hidden = false
      s.win.emit(restore)
      assert.equal(s.guest.backgroundThrottling, false)
      assert.equal(await s.open(), true) // collapse
      assert.equal(s.visible, false)
      assert.equal(s.guest.backgroundThrottling, true)
      assert.equal(s.calls.filter(call => call === 'launch').length, 1)
    })
  }
}

test('a deferred first scope check and an admission joining an older check stay fresh', async t => {
  for (const deferred of [true, false]) {
    const s = await fixture(t)
    s.defer = deferred
    const restore = !deferred && s.win.recheckBeforeRestore()
    assert.equal(await s.open(), true)
    if (restore) assert.equal(await restore, true)
    assert.deepEqual(s.calls.slice(0, 4), ['policy', 'open', 'policy', 'scope'])
  }
})

test('opening from a paused window verifies recovery and checks scope independently', async t => {
  const s = await fixture(t)
  s.offline = true
  assert.equal(await s.win.recheckBeforeRestore(), false)
  assert.deepEqual(s.calls, ['policy', 'policy'])
  s.calls.length = 0
  s.offline = false
  assert.equal(await s.open(), true)
  assert.deepEqual(s.calls.slice(0, 4), ['policy', 'open', 'policy', 'scope'])
})

test('preparation and a pending click share one launch, with fresh checks on display and disconnect', async t => {
  const s = await fixture(t)
  const sender = s.win.webContents
  s.hold = Promise.withResolvers()
  sender.ipc.emit('enterprise-dsh:prepare-account', { sender, senderFrame: sender.mainFrame })
  const click = s.open()
  assert.deepEqual(s.calls, ['policy'])
  s.hold.resolve()
  assert.equal(await click, true)
  assert.equal(s.visible, true)
  assert.equal(s.calls.filter(call => call === 'launch').length, 1)
  assert.deepEqual(s.calls.slice(0, 4), ['policy', 'open', 'scope', 'policy'])
  assert.deepEqual(s.calls.slice(-2), ['policy', 'scope'])
  s.transport.abort()
  assert.equal(s.visible, false)
  assert.equal(s.guest.isDestroyed(), true)
  s.policy.ui_revision = 'f'.repeat(64)
  assert.equal(await s.open(), false)
  assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed')
})

test('scope change or transport loss during launch stops the child before exposure', async t => {
  for (const change of ['scope', 'disconnect']) {
    const s = await fixture(t)
    s.onLaunch = () => {
      if (change === 'scope') s.scope = 'c'.repeat(64)
      else s.transport.abort()
    }
    assert.equal(await s.open(), false)
    assert.deepEqual(s.calls.slice(-4), ['launch', 'policy', 'scope', 'stop'])
    assert.equal(s.guest, undefined)
  }
})

test('loss of policy, scope, frame, ownership or window prevents account display', async t => {
  for (const reason of ['role', 'scope', 'frame', 'owner', 'closed', 'offline']) {
    const s = await fixture(t)
    if (reason === 'role') s.onScope = () => { s.policy.role = 'member' }
    if (reason === 'scope') s.onScope = () => { s.scope = 'c'.repeat(64) }
    if (reason === 'offline') s.offline = true
    s.hold = Promise.withResolvers()
    const opening = s.open()
    if (reason === 'owner') s.owns = false
    if (reason === 'frame') s.win.webContents.mainFrame = { ...s.win.webContents.mainFrame }
    if (reason === 'closed') s.win.destroy()
    s.hold.resolve()
    assert.equal(await opening, false, reason)
    assert.ok(!s.visible && !s.calls.includes('launch'), reason)
    if (!['scope', 'role'].includes(reason)) assert.ok(!s.calls.includes('open'), reason)
    if (reason === 'role') assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed')
    if (reason === 'offline') {
      assert.equal(s.win.isDestroyed(), false)
      s.offline = false
      assert.equal(await s.win.recheckBeforeRestore(), true)
    }
    if (!s.win.isDestroyed()) s.win.destroy()
  }
})

// Keep the real host and account provider. The clock and available memory are test inputs.
async function preparedAccount(t, edition = 'local', idle = true) {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  t.mock.method(performance, 'now', () => Date.now())
  const s = await fixture(t, edition)
  s.freeGiB = 5
  t.mock.method(require('node:os'), 'freemem', () => s.freeGiB * 1024 ** 3)
  s.win.isVisible = () => !s.hidden
  s.win.isMinimized = () => !!s.minimized
  s.prepare = () => prepare(s, idle)
  const mounted = Promise.withResolvers()
  s.beforeMount = mounted.resolve
  s.prepare()
  await mounted.promise
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(s.calls.filter(c => c === 'launch').length, 1)
  assert.equal(s.guest.backgroundThrottling, true)
  return s
}

test('visible LocalOwner reuses one idle preparation after four minutes and checks before showing', async t => {
  const s = await preparedAccount(t)
  const original = s.guest
  t.mock.timers.tick(240000)
  assert.equal(original.isDestroyed(), false)
  s.prepare()
  s.calls.length = 0
  assert.equal(await s.open(), true)
  assert.equal(s.guest, original)
  assert.deepEqual(s.calls, ['policy', 'scope'])
  assert.equal(await s.open(), true)
  s.hidden = true
  s.win.emit('hide')
  t.mock.timers.tick(300000)
  assert.equal(original.isDestroyed(), false, 'must preserve already requested sessions')
})

test('unused LocalOwner preparation has a hard five-minute limit and never restarts itself', async t => {
  const s = await preparedAccount(t)
  t.mock.timers.tick(299999)
  assert.equal(s.guest.isDestroyed(), false)
  t.mock.timers.tick(1)
  t.mock.timers.tick(600000)
  assert.equal(s.guest.isDestroyed(), true)
  assert.equal(s.childSignal.aborted, true)
  assert.equal(s.calls.filter(c => c === 'launch').length, 1)
})

for (const reason of ['minimize', 'hide', 'memory', 'lost-session']) {
  test('unrequested preparation releases resources on ' + reason, async t => {
    const s = await preparedAccount(t)
    if (reason === 'hide' || reason === 'minimize') {
      s.hidden = reason === 'hide'
      s.minimized = reason === 'minimize'
      s.win.emit(reason)
    } else {
      if (reason === 'memory') s.freeGiB = 2
      else s.owns = false
      t.mock.timers.tick(30000)
    }
    assert.equal(s.guest.isDestroyed(), true)
    assert.equal(s.childSignal.aborted, true)
  })
}

for (const edition of ['local', 'personal', 'server']) {
  test(edition + ' hover alone keeps the original short expiration', async t => {
    const s = await preparedAccount(t, edition, false)
    t.mock.timers.tick(89999)
    assert.equal(s.guest.isDestroyed(), false)
    t.mock.timers.tick(1)
    assert.equal(s.guest.isDestroyed(), true)
  })
}

function prepare(s, idle = true) {
  const sender = s.win.webContents
  sender.ipc.emit('enterprise-dsh:prepare-account', { sender, senderFrame: sender.mainFrame }, idle)
}

test('idle preparation rechecks visibility after a delayed authorization', async t => {
  const s = await fixture(t)
  t.mock.method(require('node:os'), 'freemem', () => 5 * 1024 ** 3)
  s.win.isVisible = () => !s.hidden
  s.win.isMinimized = () => false
  s.hold = Promise.withResolvers()
  prepare(s)
  assert.deepEqual(s.calls, ['policy'])
  s.hidden = true
  s.win.emit('hide')
  s.hold.resolve()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(s.calls, ['policy'])
})

test('a click while authorization is pending owns the prepared account past expiry', async t => {
  const s = await preparedAccount(t)
  t.mock.timers.tick(299999)
  s.hold = Promise.withResolvers()
  const opening = s.open()
  s.hidden = true
  s.win.emit('hide')
  t.mock.timers.tick(2)
  assert.equal(s.childSignal.aborted, false)
  s.hold.resolve()
  assert.equal(await opening, true)
  assert.equal(s.calls.filter(c => c === 'launch').length, 1)
})

test('an unused LocalOwner preparation yields to a detached assistant window', async t => {
  const s = await preparedAccount(t)
  s.assistantWindows.set('customer', { detached: true })
  t.mock.timers.tick(30000)
  assert.equal(s.childSignal.aborted, true)
})

test('a different scope after preparation denies display even if the guest was retained', async t => {
  const s = await preparedAccount(t)
  t.mock.timers.tick(121000)
  s.scope = 'c'.repeat(64)
  assert.equal(await s.open(), false)
  assert.equal(s.childSignal.aborted, true)
  assert.ok(!s.visible)
})
