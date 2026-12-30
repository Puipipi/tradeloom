'use strict'
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { dirname } = require('node:path')
const { pathToFileURL } = require('node:url')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')
const desktop = require('../../tradeloom-launcher/enterprise-dsh/desktop-tray.cjs')

async function packaged(t, localOwner = false) {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const calls = [], errors = [], windows = []
  const startup = Promise.withResolvers()
  const stop = Promise.withResolvers()
  const work = Promise.withResolvers()
  let exit, invoke
  const app = Object.assign(new EventEmitter(), {
    isPackaged: true, getPath: () => 'D:/fixture/server/app.exe',
    requestSingleInstanceLock: () => true, setName() {}, setPath() {}, setAppUserModelId() {},
    whenReady: async () => {}, getFileIcon: async () => ({ isEmpty: () => false }),
    quit() { calls.push('quit'); app.emit('before-quit'); app.emit('quit') },
    exit() { assert.fail('unexpected app.exit') },
  })
  class Tray extends EventEmitter {
    setToolTip() {}
    setContextMenu(items) { exit = items.at(-1).click }
    isDestroyed() { return !!this.dead }
    destroy() { this.dead = true }
  }
  class BrowserWindow extends EventEmitter {
    static getAllWindows() { return windows }
    constructor() { super(); windows.push(this) }
    webContents = Object.assign(new EventEmitter(), {
      setWindowOpenHandler() {}, session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
    })
    isVisible() { return false }
    isDestroyed() { return false }
    async loadFile(file) { this.webContents.mainFrame = { url: pathToFileURL(file).href } }
  }
  const electron = {
    Tray, app, BrowserWindow, Menu: { setApplicationMenu() {}, buildFromTemplate: items => items },
    dialog: { showErrorBox: (_, message) => errors.push(message) },
    protocol: { registerSchemesAsPrivileged() {} }, ipcMain: { handle(name, fn) { invoke = fn } },
  }
  const backend = action => {
    calls.push(action)
    if (action === 'manage-stop') return stop.promise
    if (action === 'start') return work.promise
    throw new Error('unexpected backend operation')
  }
  backend.statusWithConsoleTarget = backend.startLocalOwner = () => startup.promise
  const open = Object.assign(() => {}, { isActivating: () => false })
  const modules = {
    electron, 'node:fs': require('./fresh-package.cjs')(), './enterprise-dsh/desktop-tray.cjs': desktop,
    './cloudflare-publish.cjs': {}, './connection-protocol.cjs': {}, './local-account.cjs': {},
    './startup-presentation.cjs': {}, './client-endpoint.cjs': { createClientEndpoint: () => open },
    './local-owner-edition.cjs': {
      packagedEdition: () => localOwner ? 'local-owner' : 'server',
      localOwnerOptions: options => options, localOwnerBackend: raw => raw,
    },
    './backend.cjs': {
      backendConfig: () => ({ DataRoot: 'D:/fixture/data' }), makeBackend: () => backend,
      payloadFor: action => assert.equal(action, 'start'), isReady: () => false, publicResult: result => result,
    },
  }
  const main = require.resolve('../main.cjs')
  const module = { exports: {} }
  compileFunction(readFileSync(main, 'utf8'), ['require', 'module', '__dirname', 'process'])(
    name => Object.hasOwn(modules, name) ? modules[name] : require(name), module, dirname(main),
    { argv: ['fixture'], platform: 'win32', env: { LOCALAPPDATA: 'D:/fixture' } })
  const starting = module.exports.start()
  await new Promise(resolve => setImmediate(resolve))
  const ready = async () => {
    startup.resolve(localOwner ? null : { ok: true, installed: false, running: false })
    await starting
  }
  const start = () => {
    const sender = windows[0].webContents
    return invoke({ sender, senderFrame: sender.mainFrame }, 'start')
  }
  return { exit, ready, start, stop, work, calls, errors }
}

for (const owner of [true, false]) {
  test((owner ? 'LocalOwner' : 'Server') + ' blocks tray exit during local startup', async t => {
    const f = await packaged(t, owner)
    await f.exit()
    assert.deepEqual(f.calls, [])
    assert.match(f.errors[0], /启动/)
    await f.ready()
    if (owner) return assert.deepEqual(f.calls, ['quit'])
    const starting = f.start()
    await f.exit()
    assert.deepEqual(f.calls, ['start'])
    assert.equal(f.errors.length, 2)
    f.work.resolve({ ok: true })
    await starting
    f.stop.resolve({ ok: true, database_running: false, running: false })
    await f.exit()
    assert.deepEqual(f.calls, ['start', 'manage-stop', 'quit'])
  })
}

test('Server setup cannot start the service mid-exit and recovers after a denied stop', async t => {
  const f = await packaged(t)
  await f.ready()
  const leaving = f.exit()
  await f.exit()
  const attempt = f.start()
  f.work.resolve({ ok: true })
  const blocked = await attempt
  assert.deepEqual(f.calls, ['manage-stop'])
  assert.equal(blocked.ok, false)
  assert.match(blocked.message, /退出/)
  f.stop.resolve({ ok: false, running: true })
  await leaving
  assert.equal(f.errors.length, 1)
  assert.equal((await f.start()).ok, true)
  assert.deepEqual(f.calls, ['manage-stop', 'start'])
})
