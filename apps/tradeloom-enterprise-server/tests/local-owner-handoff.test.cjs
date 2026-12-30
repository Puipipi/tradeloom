'use strict'

const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')
const { localOwnerConsoleOrigin } = require('../local-owner-edition.cjs')
const { startupPresentation } = require('../startup-presentation.cjs')
const flush = () => new Promise(resolve => setImmediate(resolve))
const owner = { origin: 'http://127.0.0.1:27417', sessionKey: 'a'.repeat(32), companyId: 'fixture' }
const limit = 60_000

async function launch(t, { block, secondary = true } = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const gates = Object.fromEntries(['service', 'cookie', 'home', 'workbench'].map(key => [key, Promise.withResolvers()]))
  const calls = [], exits = [], shown = [], errors = [], windows = []
  let settled = false, request
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true, getPath: () => 'D:/fixture/owner/app.exe',
    setName() {}, setPath() {}, setAppUserModelId() {}, requestSingleInstanceLock: () => true,
    whenReady: async () => {}, quit() { calls.push('quit') }, exit(code) { exits.push(code) },
  })
  const webSession = {
    cookies: { async set(cookie) {
      assert.equal(cookie.url, owner.origin + '/enterprise/')
      assert.equal(cookie.value, owner.sessionKey)
      assert.equal(cookie.httpOnly, true)
      assert.equal(cookie.sameSite, 'strict')
      calls.push('cookie')
      if (block === 'cookie' || block === 'all') await gates.cookie.promise
    } },
    webRequest: { onBeforeRequest() {} },
    setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
  }
  class Window extends EventEmitter {
    constructor(options) {
      super()
      this.kind = options.kind || (options.webPreferences.preload ? 'splash' : 'parent')
      this.options = options
      const frame = { url: '' }
      this.webContents = Object.assign(new EventEmitter(), {
        session: webSession, mainFrame: frame, getURL: () => frame.url, isDestroyed: () => this.isDestroyed(),
        setWindowOpenHandler() {}, send() {},
      })
      windows.push(this)
    }
    setMenu() {}
    isVisible() { return false }
    isDestroyed() { return !!this.dead }
    destroy() { assert.ok(!this.dead); this.dead = true; this.emit('closed') }
    getBounds() { return this.options }
    getMinimumSize() { return [0, 0] }
    setBounds(bounds) { assert.ok(bounds.x >= 1920) }
    showInactive() { shown.push(this.kind + ':inactive') }
    show() { shown.push(this.kind + ':ordinary') }
    async loadURL(url) {
      if (this.kind === 'splash') return
      calls.push('home')
      assert.equal(url, owner.origin + '/enterprise/')
      if (block === 'home' || block === 'all') await gates.home.promise
      if (!this.dead) this.webContents.mainFrame.url = url
    }
  }
  const backend = Object.assign(() => assert.fail('unexpected service action'), {
    startLocalOwner() { calls.push('service'); return gates.service.promise },
  })
  const desktop = {
    app, BrowserWindow: Window, protocol: { registerSchemesAsPrivileged() {} },
    Menu: { setApplicationMenu() {}, buildFromTemplate: rows => rows },
    dialog: { showErrorBox: (...args) => errors.push(args) },
    screen: {
      screenToDipPoint: p => p, getPrimaryDisplay: () => ({ id: 1 }),
      getDisplayNearestPoint: () => ({ id: 2, workArea: { x: 1920, y: 0, width: 1920, height: 1080 } }),
    },
  }
  const host = { async openEnterpriseWorkbench(options) {
    request = options
    calls.push('workbench')
    const child = new Window({ kind: 'child', width: 1440, height: 920 })
    options.parent.once('closed', () => { if (!child.isDestroyed()) child.destroy() })
    if (block === 'workbench' || block === 'all') await gates.workbench.promise
    if (child.isDestroyed() || options.canShow?.() === false) return null
    if (options.startupPresentation) options.startupPresentation.show(child)
    else child.show()
    return child
  } }
  const modules = {
    electron: desktop, 'node:fs': require('./fresh-package.cjs')(p => p.endsWith('host.cjs')),
    './startup-presentation.cjs': { startupPresentation },
    './cloudflare-publish.cjs': {}, './connection-protocol.cjs': {},
    './local-account.cjs': { localAccountAuthority: () => null },
    './client-endpoint.cjs': { createClientEndpoint: () => ({ isActivating: () => false }) },
    './local-owner-edition.cjs': {
      localOwnerConsoleOrigin, packagedEdition: () => 'local-owner',
      localOwnerOptions: opts => opts, localOwnerBackend: raw => raw,
    },
    './backend.cjs': { backendConfig: () => ({ DataRoot: 'D:/fixture/owner' }), makeBackend: () => backend },
    './enterprise-dsh/desktop-tray.cjs': { async createDesktopTray() {
      calls.push('tray')
      return { watch() {}, isQuitting: () => !!app.trayExitPending }
    } },
  }
  const main = require.resolve('../main.cjs')
  const mod = { exports: {} }
  const argv = ['fixture']
  if (secondary) argv.push('--tradeloom-cua-secondary-inactive=1921,10')
  compileFunction(readFileSync(main, 'utf8'), ['require', 'module', '__dirname', 'process'])(
    name => {
      if (name.endsWith('host.cjs')) return host
      if (Object.hasOwn(modules, name)) return modules[name]
      assert.match(name, /^node:/)
      return require(name)
    }, mod, path.dirname(main), { argv, platform: 'win32', env: { LOCALAPPDATA: 'D:/fixture' } })
  const running = mod.exports.start().then(() => { settled = true })
  const advance = async ms => { t.mock.timers.tick(ms); await flush() }
  await flush()
  await advance(250)
  return {
    app, calls, exits, errors, shown, windows, gates, advance, running,
    get settled() { return settled }, get request() { return request },
    async service(result = owner) { gates.service.resolve(result); await flush() },
    window(kind) { return windows.find(w => w.kind === kind) },
  }
}

for (const block of ['cookie', 'home', 'workbench']) {
  test('LocalOwner bounds pending ' + block + ' only after service readiness and rejects late completion', async t => {
    const f = await launch(t, { block })
    await f.advance(8 * 60_000)
    assert.deepEqual(f.calls, ['service'])
    assert.equal(f.settled, false)
    assert.deepEqual(f.exits, [])
    await f.service()
    assert.equal(f.calls.at(-1), block)
    await f.advance(limit - 1)
    assert.equal(f.settled, false)
    await f.advance(1)
    assert.equal(f.settled, true, 'handoff still pending after its deadline')
    assert.deepEqual(f.exits, [1])
    assert.ok(f.windows.every(w => w.isDestroyed()))
    assert.deepEqual(f.errors, [])
    assert.deepEqual(f.shown, ['splash:inactive'])
    const before = [...f.calls]
    f.gates[block].resolve()
    await flush()
    assert.deepEqual(f.calls, before)
    assert.deepEqual(f.shown, ['splash:inactive'])
    assert.deepEqual(f.exits, [1])
    if (f.request) assert.equal(f.request.canShow(), false)
  })
}

test('Closing the splash cancels a pending owner window without a delayed failure or a late show', async t => {
  const f = await launch(t, { block: 'workbench' })
  await f.service()
  f.window('splash').destroy()
  await flush()
  assert.equal(f.settled, true)
  assert.ok(f.windows.every(w => w.isDestroyed()))
  assert.equal(f.calls.filter(x => x === 'quit').length, 1)
  f.gates.workbench.reject(new Error('late load rejection'))
  await f.advance(limit * 2)
  assert.deepEqual(f.shown, ['splash:inactive'])
  assert.deepEqual(f.exits, [])
  assert.deepEqual(f.errors, [])
})

test('Normal launch gives actionable timeout guidance once and clears pending windows', async t => {
  const f = await launch(t, { block: 'home', secondary: false })
  await f.service()
  await f.advance(limit)
  assert.equal(f.settled, true)
  assert.deepEqual(f.exits, [1])
  assert.equal(f.errors.length, 1)
  assert.match(f.errors[0].join(' '), /超时/)
  assert.doesNotMatch(f.errors[0].join(' '), /127\.0\.0\.1|a{32}/)
  assert.ok(f.windows.every(w => w.isDestroyed()))
})

test('A successful owner handoff stays on its requested display and survives the deadline', async t => {
  const f = await launch(t, { block: 'workbench' })
  await f.service()
  await f.advance(limit - 1)
  assert.equal(f.request.requireOwner, true)
  assert.equal(f.request.mode, 'personal')
  assert.equal(f.request.ownerCompany, owner.companyId)
  assert.equal(f.request.origin, owner.origin)
  f.gates.workbench.resolve()
  await f.running
  await f.advance(2 * limit)
  assert.deepEqual(f.exits, [])
  assert.deepEqual(f.shown, ['splash:inactive', 'child:inactive'])
  assert.ok(f.window('splash').isDestroyed())
  assert.ok(!f.window('parent').isDestroyed() && !f.window('child').isDestroyed())
})

test('Closing during backend preparation never reaches owner navigation on later success', async t => {
  const f = await launch(t)
  f.window('splash').destroy()
  await f.service()
  await f.running
  assert.deepEqual(f.calls, ['service', 'quit'])
  assert.deepEqual(f.exits, [])
  assert.deepEqual(f.errors, [])
})

test('A workbench resolving in the same turn as timeout may not flash open', async t => {
  const f = await launch(t, { block: 'workbench' })
  await f.service()
  t.mock.timers.tick(limit)
  f.gates.workbench.resolve()
  await flush()
  assert.deepEqual(f.shown, ['splash:inactive'])
  assert.deepEqual(f.exits, [1])
  assert.ok(f.windows.every(w => w.isDestroyed()))
})

test('The pending owner workbench rechecks the hidden page identity before showing', async t => {
  const f = await launch(t, { block: 'workbench' })
  await f.service()
  f.window('parent').webContents.mainFrame.url = owner.origin + '/accounts/login/'
  f.gates.workbench.resolve()
  await flush()
  assert.deepEqual(f.shown, ['splash:inactive'])
  assert.deepEqual(f.exits, [1])
  assert.ok(f.windows.every(w => w.isDestroyed()))
})

test('Closing the hidden console aborts a pending home, even if navigation never settles', async t => {
  const f = await launch(t, { block: 'home' })
  await f.service()
  f.window('parent').destroy()
  await flush()
  assert.equal(f.settled, true)
  assert.ok(f.windows.every(w => w.isDestroyed()))
  assert.deepEqual(f.exits, [1])
  await f.advance(2 * limit)
  assert.deepEqual(f.exits, [1])
})

test('Owner cookie, navigation and workbench share a single deadline', async t => {
  const f = await launch(t, { block: 'all' })
  await f.service()
  for (const step of ['cookie', 'home']) {
    assert.equal(f.calls.at(-1), step)
    await f.advance(25_000)
    f.gates[step].resolve()
    await flush()
  }
  assert.equal(f.calls.at(-1), 'workbench')
  await f.advance(9_999)
  assert.equal(f.settled, false)
  await f.advance(1)
  assert.equal(f.settled, true)
  assert.deepEqual(f.exits, [1])
  assert.ok(f.windows.every(w => w.isDestroyed()))
})

test('A refused owner identity never opens a console or starts a retry', async t => {
  const f = await launch(t)
  await f.service({ ...owner, origin: 'https://example.invalid' })
  await f.advance(2 * limit)
  assert.deepEqual(f.calls, ['service'])
  assert.deepEqual(f.shown, ['splash:inactive'])
  assert.deepEqual(f.exits, [1])
  assert.deepEqual(f.errors, [])
  assert.ok(f.windows.every(w => w.isDestroyed()))
})

async function readyForClose(t, secondary = true) {
  const f = await launch(t, { secondary })
  await f.service()
  await f.running
  const parent = f.window('parent')
  const child = f.window('child')
  const clear = Promise.withResolvers()
  const requests = []
  assert.equal(parent.options.show, false)
  assert.match(parent.options.webPreferences.partition, /^tradeloom-server-console-/)
  f.request.session.clearStorageData = options => { requests.push(options); return clear.promise }
  // Supply the Electron event only when the fake window list is actually empty.
  parent.once('closed', () => {
    if (f.windows.every(w => w.isDestroyed())) f.app.emit('window-all-closed')
  })
  const quits = () => f.calls.filter(x => x === 'quit').length
  return { ...f, parent, child, clear, requests, quits }
}

test('No-tray LocalOwner releases the hidden parent if cookie cleanup stays pending', async t => {
  const f = await readyForClose(t)
  assert.ok(!f.calls.includes('tray'))
  f.child.destroy()
  assert.deepEqual(f.requests, [{ origin: owner.origin, storages: ['cookies'] }])
  await f.advance(4999)
  assert.equal(f.quits(), 0)
  assert.ok(!f.parent.isDestroyed())
  await f.advance(1)
  assert.ok(f.parent.isDestroyed(), 'the hidden parent still prevents window-all-closed')
  assert.equal(f.quits(), 1)
  f.clear.reject(new Error('late cleanup failure'))
  await f.advance(180_000)
  assert.equal(f.quits(), 1)
  assert.deepEqual(f.exits, [])
  assert.deepEqual(f.errors, [])
})

for (const outcome of ['resolve', 'reject']) {
  test('No-tray LocalOwner closes immediately on cookie cleanup ' + outcome, async t => {
    const f = await readyForClose(t)
    f.child.destroy()
    assert.equal(f.quits(), 0)
    f.clear[outcome](outcome === 'reject' ? new Error('cleanup failed') : undefined)
    await flush()
    assert.ok(f.parent.isDestroyed())
    assert.deepEqual(f.calls, ['service', 'cookie', 'home', 'workbench', 'quit'])
    await f.advance(180_000)
    assert.equal(f.quits(), 1)
    assert.deepEqual(f.exits, [])
  })
}

test('No-tray LocalOwner retiring its old workbench leaves the replacement session intact', async t => {
  const f = await readyForClose(t)
  assert.equal(await f.request.onEditionSwitch('server'), true)
  f.child.destroy()
  await f.advance(180_000)
  assert.deepEqual(f.requests, [])
  assert.equal(f.quits(), 0)
  assert.ok(!f.parent.isDestroyed())
  assert.ok(f.windows.some(w => w.kind === 'child' && !w.isDestroyed()))
})

test('A tray-backed LocalOwner still waits for cookie cleanup when its workbench is destroyed', async t => {
  const f = await readyForClose(t, false)
  assert.ok(f.calls.includes('tray'))
  f.child.destroy()
  await f.advance(180_000)
  assert.equal(f.requests.length, 1)
  assert.ok(!f.parent.isDestroyed())
  assert.equal(f.quits(), 0)
  f.clear.resolve()
  await flush()
  assert.equal(f.quits(), 1)
})

for (const reason of ['authorization-changed', 'signed-out']) {
  test('A tray-backed revoked owner cannot hold the instance lock indefinitely on ' + reason, async t => {
    const f = await readyForClose(t, false)
    assert.ok(f.calls.includes('tray'))
    f.child.enterpriseWorkbenchCloseReason = reason
    f.child.destroy()
    assert.deepEqual(f.requests, [{ origin: owner.origin, storages: ['cookies'] }])
    await f.advance(4999)
    assert.equal(f.quits(), 0)
    await f.advance(1)
    assert.ok(f.parent.isDestroyed(), 'revoked owner is still holding the hidden console')
    assert.equal(f.quits(), 1)
    f.clear.reject(new Error('late cleanup failure'))
    await f.advance(180_000)
    assert.equal(f.quits(), 1)
    assert.deepEqual(f.exits, [])
    assert.deepEqual(f.errors, [])
  })
}

test('A tray-backed owner switching editions keeps the newly authorized window', async t => {
  const f = await readyForClose(t, false)
  assert.ok(f.calls.includes('tray'))
  assert.equal(await f.request.onEditionSwitch('server'), true)
  f.child.enterpriseWorkbenchCloseReason = 'edition-switch'
  f.child.destroy()
  await f.advance(180_000)
  assert.deepEqual(f.requests, [])
  assert.equal(f.quits(), 0)
  assert.ok(!f.parent.isDestroyed())
  assert.ok(f.windows.some(w => w.kind === 'child' && !w.isDestroyed()))
})

for (const outcome of ['timeout', 'resolve', 'reject']) {
  test('An ongoing tray shutdown keeps ownership of final quit on cleanup ' + outcome, async t => {
    const f = await readyForClose(t, false)
    f.child.enterpriseWorkbenchCloseReason = 'signed-out'
    f.child.destroy()
    f.app.trayExitPending = true
    if (outcome !== 'timeout') f.clear[outcome]()
    await f.advance(5000)
    assert.ok(!f.parent.isDestroyed())
    assert.equal(f.quits(), 0)
    assert.equal(f.requests.length, 1)
  })
}
