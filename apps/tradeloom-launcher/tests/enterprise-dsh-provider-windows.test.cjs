const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync } = require('node:fs')
const { runInNewContext } = require('node:vm')
const path = require('node:path')
const { fileURLToPath, pathToFileURL } = require('node:url')
const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')

test('Enterprise provider shortcuts use authorized IPC, isolated persistent sessions, and single windows', async () => {
  const handlers = new Map()
  const windows = []
  let policy = {
    ui_revision: 'current', authentication: { email_verified: true },
    configuration_conflict: false, role: 'owner', workbench: { personal: ['products'], server: ['console'] },
  }
  let failLoad = false
  class Window extends EventEmitter {
    constructor(options) {
      super()
      this.options = options
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: {},
        ipc: Object.assign(new EventEmitter(), { handle: (channel, fn) => handlers.set(channel, fn) }),
        setWindowOpenHandler: fn => { this.popup = fn },
        session: { setPermissionRequestHandler() {}, setPermissionCheckHandler() {} },
      })
      windows.push(this)
    }
    async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
    async loadURL(url) {
      this.url = url
      if (failLoad) throw new Error('load failed')
    }
    isDestroyed() { return Boolean(this.closed) }
    destroy() { this.closed = true; this.emit('closed') }
    isVisible() { return Boolean(this.visible) }
    isMinimized() { return Boolean(this.minimized) }
    restore() { this.minimized = false }
    show() { this.visible = true }
    focus() { this.focused = true }
  }
  const options = {
    BrowserWindow: Window, mode: 'personal', origin: 'https://empresa.example',
    session: { fetch: async () => ({ ok: true, json: async () => policy }) },
  }
  const owner = await openEnterpriseWorkbench(options)
  try {
    const rendererPath = path.join(path.dirname(fileURLToPath(owner.webContents.mainFrame.url)), 'replica-ui/renderer.js')
    const renderer = readFileSync(rendererPath, 'utf8')
    const shortcut = renderer.slice(renderer.indexOf('function openWebAiWindow('), renderer.indexOf('function initWebAiAuthState('))
    const bindings = renderer.split('\n').filter(line => line.includes("?.addEventListener('click', () => openWebAiWindow("))
    const clicks = new Map()
    const requests = []
    runInNewContext(shortcut + bindings.join('\n'), {
      document: { getElementById: id => ({ addEventListener: (_type, fn) => clicks.set(id, fn) }) },
      window: { enterpriseWorkbench: { openProvider: async id => { requests.push(id); return true } } },
    })
    clicks.get('btn-deepseek')()
    clicks.get('btn-doubao')()
    assert.deepEqual(requests, ['deepseek', 'doubao'])

    const open = handlers.get('enterprise-dsh:open-provider')
    const senderFrame = owner.webContents.mainFrame
    const event = { senderFrame }
    assert.equal(owner.popup().action, 'deny')
    assert.equal(await open({ senderFrame: { url: senderFrame.url } }, 'deepseek'), false)
    assert.equal(await open(event, 'https://chat.deepseek.com/'), false)
    assert.equal(windows.length, 1)
    assert.equal(await open(event, 'deepseek'), true)
    assert.equal(await open(event, 'doubao'), true)
    const [, deepseek, doubao] = windows
    assert.equal(deepseek.url, 'https://chat.deepseek.com/')
    assert.equal(doubao.url, 'https://www.doubao.com/chat/')
    for (const [id, window] of [['deepseek', deepseek], ['doubao', doubao]]) {
      const prefs = window.options.webPreferences
      assert.match(prefs.partition, new RegExp('^persist:tradeloom-enterprise-web-provider-' + id + '-[a-f0-9]{64}$'))
      assert.equal(prefs.preload, undefined)
      assert.equal(prefs.sandbox, true)
      assert.equal(prefs.contextIsolation, true)
      assert.equal(prefs.nodeIntegration, false)
      assert.equal(window.popup().action, 'deny')
    }
    for (const url of [
      'https://chat.deepseek.com/sign_in', 'https://platform.deepseek.com/',
      'http://chat.deepseek.com/', 'https://chat.deepseek.com.evil.test/',
      'https://chat.deepseek.com:8443/', 'https://empresa.example/', 'file:///tmp/index.html',
    ]) {
      let prevented = false
      deepseek.webContents.emit('will-redirect', { preventDefault: () => { prevented = true } }, url, false, true)
      assert.equal(prevented, !['https://chat.deepseek.com/sign_in', 'https://platform.deepseek.com/'].includes(url), url)
    }
    deepseek.minimized = true
    deepseek.focused = false
    assert.equal(await open(event, 'deepseek'), true)
    assert.equal(windows.length, 3)
    assert.equal(deepseek.isMinimized(), false)
    assert.equal(deepseek.focused, true)
    deepseek.destroy()
    failLoad = true
    assert.equal(await open(event, 'deepseek'), false)
    assert.equal(windows.at(-1).isDestroyed(), true)
    failLoad = false
    assert.equal(await open(event, 'deepseek'), true)
    assert.equal(windows.at(-1).options.webPreferences.partition, deepseek.options.webPreferences.partition)
    policy = { ...policy, authentication: {} }
    assert.equal(await open(event, 'deepseek'), false)
    assert.ok(windows.every(window => window.isDestroyed()))
    policy = { ...policy, ui_revision: 'another-user', authentication: { email_verified: true } }
    const next = await openEnterpriseWorkbench(options)
    try {
      assert.equal(await handlers.get('enterprise-dsh:open-provider')({ senderFrame: next.webContents.mainFrame }, 'deepseek'), true)
      assert.notEqual(windows.at(-1).options.webPreferences.partition, deepseek.options.webPreferences.partition)
    } finally {
      next.destroy()
    }
    const server = await openEnterpriseWorkbench({ ...options, mode: 'server' })
    try {
      const open = handlers.get('enterprise-dsh:open-provider')
      const event = { senderFrame: server.webContents.mainFrame }
      const personalPartition = windows.at(-2).options.webPreferences.partition
      assert.equal(await open(event, 'deepseek'), true)
      assert.notEqual(windows.at(-1).options.webPreferences.partition, personalPartition)
      assert.equal(await open(event, 'doubao'), true)
      policy = { ...policy, authentication: {} }
      assert.equal(await open(event, 'deepseek'), false)
      assert.equal(await openEnterpriseWorkbench({ ...options, mode: 'server' }), null)
      assert.ok(windows.every(window => window.isDestroyed()))
    } finally {
      server.destroy()
    }
  } finally {
    if (!owner.isDestroyed()) owner.destroy()
  }
})
