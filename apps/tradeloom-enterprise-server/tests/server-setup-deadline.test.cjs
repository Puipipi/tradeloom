'use strict'
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { dirname } = require('node:path')
const { createRequire } = require('node:module')
const { test } = require('node:test')
const { setImmediate: turn } = require('node:timers/promises')
const { compileFunction } = require('node:vm')

const limit = 12_000
async function fixture(t, { secondary = false, incomplete = false } = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const windows = [], dialogs = [], exits = [], handlers = new Map(), actions = []
  const tray = { closing: false, watch(win) { win.watched = true; return () => { win.watched = false } }, isQuitting() { return this.closing } }
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true, getPath: () => 'D:/fixture/server-workbench/app.exe', setName() {}, setPath() {},
    requestSingleInstanceLock: () => true, setAppUserModelId() {}, whenReady: async () => {},
    exit(code) { exits.push(code); for (const win of windows) win.destroy() },
    quit() { exits.push('quit'); for (const win of windows) win.close() },
  })
  class BrowserWindow extends EventEmitter {
    constructor(options) {
      super()
      assert.equal(options.show, false)
      this.splash = options.width === 480
      this.options = options
      this.sent = []
      this.shown = []
      this.loading = Promise.withResolvers()
      this.webContents = Object.assign(new EventEmitter(), {
        session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
        send: (channel, data) => this.sent.push([channel, data]),
        setWindowOpenHandler() {}, isDestroyed: () => this.isDestroyed(),
        stop: () => this.loading.reject(new Error('fixture navigation stopped')),
      })
      windows.push(this)
    }
    static getAllWindows() { return windows.filter(win => !win.isDestroyed()) }
    isDestroyed() { return Boolean(this.closed) }
    destroy() {
      if (this.closed) return
      this.closed = true
      this.emit('closed')
    }
    close() {
      if (this.closed) return
      let prevented = false
      this.emit('close', { preventDefault() { prevented = true } })
      if (!prevented) this.destroy()
    }
    loadFile() { return this.loading.promise }
    async loadURL() { assert.ok(this.splash) }
    load() { this.webContents.emit('did-finish-load'); this.loading.resolve() }
    paint() { this.emit('ready-to-show') }
    show() { this.shown.push('show') }
    showInactive() { this.shown.push('inactive') }
    hide() { this.hidden = true }
    get hints() { return this.sent.filter(([name]) => name === 'tl-server:startup-hint').map(([, hint]) => hint) }
  }
  const entry = require.resolve('../main.cjs')
  const load = createRequire(entry)
  const backend = Object.assign(async action => { actions.push(action); throw Error('unexpected backend operation') }, {
    statusWithConsoleTarget: async () => {
      actions.push('status')
      return incomplete ? { ok: true, installed: true, running: true, has_admin: false, detail: 'private' }
        : { ok: true, installed: false, running: false }
    },
  })
  const modules = {
    electron: {
      app, BrowserWindow, Menu: { setApplicationMenu() {} }, protocol: { registerSchemesAsPrivileged() {} },
      dialog: {
        showMessageBox(options) { const gate = Promise.withResolvers(); dialogs.push({ options, ...gate }); return gate.promise },
        showErrorBox(title) { exits.push(title) },
      },
      ipcMain: {
        handle(name, handler) { assert.ok(!handlers.has(name), 'duplicate IPC handler'); handlers.set(name, handler) },
        removeHandler(name) { assert.ok(handlers.delete(name), 'duplicate IPC removal') },
      },
    },
    'node:fs': require('./fresh-package.cjs')(),
    './enterprise-dsh/desktop-tray.cjs': { createDesktopTray: async () => tray },
    './backend.cjs': { backendConfig: () => ({ DataRoot: 'D:/fixture/data' }), makeBackend: () => backend, isReady: () => false },
    './local-owner-edition.cjs': { packagedEdition: () => 'server' },
    './client-endpoint.cjs': { createClientEndpoint: () => ({ isActivating: () => false }) },
    './startup-presentation.cjs': { startupPresentation: () => ({
      inactive: true, options: () => ({}), show: win => win.showInactive(),
    }) },
  }
  const instance = { exports: {} }
  const argv = ['fixture']
  if (secondary) argv.push('--tradeloom-cua-secondary-inactive=10,20')
  compileFunction(readFileSync(entry, 'utf8'), ['require', 'module', '__dirname', 'process'])(
    name => Object.hasOwn(modules, name) ? modules[name] : load(name), instance, dirname(entry), { argv, platform: 'win32' })
  const started = instance.exports.start()
  await turn()
  const setups = () => windows.filter(win => !win.splash)
  const splash = () => windows.find(win => win.splash)
  const tick = async ms => { t.mock.timers.tick(ms); await turn() }
  assert.equal(setups().length, 1)
  return { started, tray, setups, first: setups()[0], splash, dialogs, exits, handlers, actions, tick }
}

test('Server pending local setup stops waiting at 12 s and a single explicit retry owns the new window', async t => {
  const f = await fixture(t)
  await f.tick(limit - 1)
  assert.deepEqual(f.splash().shown, ['inactive'])
  assert.equal(f.dialogs.length, 0)
  await f.tick(1)
  assert.equal(f.dialogs.length, 1)
  assert.deepEqual(f.dialogs[0].options.buttons, ['重试', '关闭'])
  assert.equal(f.dialogs[0].options.cancelId, 1)
  assert.ok(f.splash().hidden || f.splash().closed)
  f.first.paint()
  f.first.loading.reject(new Error('private late rejection'))
  await f.tick(limit * 2)
  assert.deepEqual(f.first.shown, [])
  assert.deepEqual(f.exits, [])
  assert.equal(f.dialogs.length, 1)
  f.dialogs[0].resolve({ response: 0 })
  await turn()
  const second = f.setups()[1]
  assert.ok(second && f.first.closed)
  assert.equal(f.first.watched, false)
  assert.equal(f.handlers.size, 1)
  f.first.load()
  assert.deepEqual(f.first.hints, [])
  second.paint()
  assert.deepEqual(second.shown, [])
  second.load()
  await turn()
  assert.deepEqual(second.shown, ['show'])
  assert.deepEqual(second.hints, [{ autoStartFresh: true, initialSetupState: null, localOwner: false }])
  assert.ok(f.splash().closed)
  await f.tick(limit * 2)
  assert.equal(f.dialogs.length, 1)
  assert.deepEqual(f.exits, [])
  assert.deepEqual(f.actions, ['status'])
  second.destroy()
  assert.equal(f.handlers.size, 0)
})

for (const firstEvent of ['load', 'paint']) {
  test('Server setup requires both signals after ' + firstEvent + ' alone and never auto-starts a hidden attempt', async t => {
    const f = await fixture(t)
    f.first[firstEvent]()
    await turn()
    assert.deepEqual(f.first.shown, [])
    assert.deepEqual(f.first.hints, [])
    await f.tick(limit)
    assert.equal(f.dialogs.length, 1)
    f.first.load()
    f.first.paint()
    await turn()
    assert.deepEqual(f.first.hints, [])
    assert.deepEqual(f.first.shown, [])
    f.dialogs[0].resolve({ response: 1 })
    await turn()
    assert.ok(f.first.closed && f.splash().closed)
    assert.equal(f.handlers.size, 0)
    assert.deepEqual(f.exits, ['quit'])
  })
}

test('Server rejected setup load offers immediate retry and keeps the safe initial state', async t => {
  const f = await fixture(t, { incomplete: true })
  f.first.loading.reject(new Error('private path'))
  await turn()
  assert.equal(f.dialogs.length, 1)
  assert.doesNotMatch(JSON.stringify(f.dialogs[0].options), /private path/)
  f.dialogs[0].resolve({ response: 0 })
  await turn()
  const second = f.setups()[1]
  second.load()
  await turn()
  assert.equal(second.hints.length, 0)
  second.paint()
  await turn()
  assert.deepEqual(second.shown, ['show'])
  assert.deepEqual(second.hints, [{ autoStartFresh: false, localOwner: false,
    initialSetupState: { ok: true, installed: true, running: true, has_admin: false } }])
  second.webContents.emit('did-finish-load')
  assert.equal(second.hints[1].initialSetupState, null)
  await f.tick(limit * 2)
  assert.equal(f.dialogs.length, 1)
  assert.deepEqual(f.exits, [])
})

test('Server splash cancellation detaches readiness and ignores a late setup failure', async t => {
  const f = await fixture(t)
  await f.tick(250)
  f.splash().close()
  f.first.paint()
  f.first.loading.reject(new Error('late'))
  await f.tick(limit * 2)
  assert.deepEqual(f.dialogs, [])
  assert.deepEqual(f.exits, ['quit'])
  assert.ok(f.first.closed)
  assert.equal(f.handlers.size, 0)
  assert.deepEqual(f.first.shown, [])
})

test('Server secondary presentation fails closed without a modal or foreground setup', async t => {
  const f = await fixture(t, { secondary: true })
  await f.tick(limit)
  assert.deepEqual(f.dialogs, [])
  assert.deepEqual(f.exits, [1])
  assert.ok(f.first.closed && f.splash().closed)
  assert.equal(f.handlers.size, 0)
  assert.deepEqual(f.first.shown, [])
})

test('Server successful secondary setup stays inactive with no delayed prompt or duplicate start', async t => {
  const f = await fixture(t, { secondary: true })
  f.first.paint()
  f.first.load()
  await turn()
  await f.tick(limit * 2)
  assert.deepEqual(f.first.shown, ['inactive'])
  assert.equal(f.first.hints.length, 1)
  assert.equal(f.first.hints[0].autoStartFresh, true)
  assert.deepEqual(f.dialogs, [])
  assert.deepEqual(f.exits, [])
})

test('Server pending setup cannot leave only an endless splash after two minutes of fake time', async t => {
  const f = await fixture(t)
  await f.tick(250)
  await f.tick(120_000)
  t.diagnostic(JSON.stringify({ elapsed: 120250, setupShown: f.first.shown.length, prompts: f.dialogs.length,
    splashVisible: !f.splash().hidden && !f.splash().closed, registered: f.handlers.size }))
  assert.equal(f.dialogs.length, 1)
  assert.ok(f.splash().hidden || f.splash().closed)
  assert.equal(f.handlers.size, 0)
  f.first.destroy()
  f.dialogs[0].resolve({ response: 0 })
  await f.tick(limit * 2)
  assert.equal(f.setups().length, 1)
  assert.ok(f.splash().closed)
})

test('Server stops waiting for a failed recovery dialog and releases IPC', async t => {
  const f = await fixture(t)
  await f.tick(limit)
  assert.equal(f.dialogs.length, 1)
  f.dialogs[0].reject(new Error('fixture dialog unavailable'))
  await f.tick(limit * 2)
  assert.deepEqual(f.exits, ['quit'])
  assert.equal(f.handlers.size, 0)
  assert.ok(f.first.closed && f.splash().closed)
  assert.equal(f.dialogs.length, 1)
})

test('Server setup failure during tray stop does not race a prompt or lose retry after a denied stop', async t => {
  const f = await fixture(t)
  f.tray.closing = true
  await f.tick(limit)
  assert.equal(f.dialogs.length, 0)
  assert.deepEqual(f.exits, [])
  f.tray.closing = false
  await f.tick(1000)
  assert.equal(f.dialogs.length, 1)
  assert.equal(f.first.trayExitBusy(), true)
  f.dialogs[0].resolve({ response: 0 })
  await turn()
  const retry = f.setups()[1]
  retry.load()
  retry.paint()
  await turn()
  assert.deepEqual(retry.shown, ['show'])
  await f.tick(limit * 2)
  assert.deepEqual(retry.shown, ['show'])
  assert.equal(retry.trayExitBusy(), false)
  assert.equal(f.dialogs.length, 1)
  assert.equal(f.handlers.size, 1)
})

test('Server setup cancellation while the retry dialog is open cannot recreate a window', async t => {
  const f = await fixture(t)
  await f.tick(limit)
  assert.equal(f.dialogs.length, 1)
  f.splash().close()
  f.dialogs[0].resolve({ response: 0 })
  await f.tick(limit * 2)
  assert.equal(f.setups().length, 1)
  assert.equal(f.handlers.size, 0)
  assert.deepEqual(f.exits, ['quit'])
  assert.ok(f.first.closed)
})
