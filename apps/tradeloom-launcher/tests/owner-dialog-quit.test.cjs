'use strict'
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { readFileSync, mkdtempSync, rmSync } = require('node:fs')
const Module = require('node:module')
const path = require('node:path')
const { tmpdir } = require('node:os')
const { pathToFileURL } = require('node:url')
const { runInNewContext } = require('node:vm')
const { stageRenderer } = require('../enterprise-dsh/stage-renderer.cjs')
const { createDesktopTray } = require('../enterprise-dsh/desktop-tray.cjs')

test('Application / Edit retains both menus, admits one pending exit and returns focus on cancel', async t => {
  const dest = mkdtempSync(path.join(tmpdir(), 'tl-owner-exit-'))
  t.after(() => rmSync(dest, { recursive: true, force: true }))
  stageRenderer(dest)
  const src = readFileSync(path.join(dest, 'replica-ui/renderer.js'), 'utf8')
  const code = src.slice(src.indexOf('function showAppsEditor() {'), src.indexOf('function showAssistantCapabilities() {'))
  let buttons, focused, pending = Promise.withResolvers()
  const calls = [], errors = []
  const body = {}
  const context = {
    document: { body, activeElement: body },
    enterpriseApplicationMenus: true, enterpriseLocalOwnerEdition: true, enterpriseOwnerQuit: false,
    openModal(title, build) {
      assert.equal(title, '应用 / 编辑')
      buttons = []
      build({ append: button => buttons.push(button) })
    },
    make: (tag, cls, text) => ({ tag, text, isConnected: true, focus() { focused = this },
      setAttribute(key, value) { this[key] = value },
      addEventListener(key, fn) { this[key] = fn }, getBoundingClientRect: () => ({ left: 30, top: 12, bottom: 40 }) }),
    setStatus: (...args) => errors.push(args),
    window: { enterpriseWorkbench: { openApplicationMenu(...args) { calls.push(args); return pending.promise } } },
  }
  const show = runInNewContext(code + '\nshowAppsEditor', context)
  show()
  assert.deepEqual(buttons.map(b => b.text), ['打开应用菜单', '打开编辑菜单'])
  context.enterpriseOwnerQuit = true
  show()
  assert.deepEqual(buttons.map(b => b.text), ['打开应用菜单', '打开编辑菜单', '退出织贸…'])
  const exit = buttons[2]
  assert.equal(exit.type, 'button')
  assert.equal(exit['aria-haspopup'], 'dialog')
  const running = exit.click()
  assert.equal(exit.disabled, true)
  await exit.click()
  assert.deepEqual(calls, [['quit', 30, 12, false]])
  pending.resolve(true)
  await running
  assert.equal(exit.disabled, false)
  assert.equal(focused, exit)
  assert.deepEqual(errors, [])
  pending = Promise.withResolvers()
  const denied = exit.click()
  focused = context.document.activeElement = buttons[0]
  pending.resolve(false)
  await denied
  assert.equal(focused, buttons[0], 'user focus moved while authorization was pending')
  assert.equal(errors.length, 1)
  assert.equal(exit.disabled, false)
  focused = undefined
  exit.isConnected = false
  await exit.click()
  assert.equal(focused, undefined)
  assert.equal(calls.length, 2)
})

test('Local Owner exit requires a live primary tray, trusted focus, fresh policy and explicit confirmation', async t => {
  const app = new EventEmitter(), errors = [], prompts = [], events = []
  app.getFileIcon = async () => ({ isEmpty: () => false })
  app.quit = () => { events.push('quit'); app.emit('before-quit'); app.emit('quit') }
  class Tray extends EventEmitter {
    setToolTip() {}
    setContextMenu() {}
    isDestroyed() { return false }
    destroy() {}
  }
  let answer, busy = false, databaseRunning = true
  let popup
  const electron = { app, Tray, Menu: { buildFromTemplate: items => Object.assign(items, {
    popup() { popup = items },
  }) },
    dialog: { showErrorBox: (_, text) => errors.push(text),
      async showMessageBox(win, options) { prompts.push([win, options]); return answer() } } }
  const ownerTray = await createDesktopTray(electron, { title: 'Test', busy: () => busy,
    stop: async () => { events.push('stop'); return { ok: true, running: false, database_running: databaseRunning } } })
  assert.ok(ownerTray)
  const load = Module._load
  Module._load = function (id, ...args) { return id === 'electron' ? electron : load.call(this, id, ...args) }
  t.after(() => { Module._load = load })
  const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')
  class Window extends EventEmitter {
    constructor() {
      super()
      this.focused = true
      this.handlers = new Map()
      this.contentView = { addChildView() {}, removeChildView() {} }
      this.webContents = Object.assign(new EventEmitter(), {
        mainFrame: { url: '' }, ipc: Object.assign(new EventEmitter(), {
          handle: (key, fn) => this.handlers.set(key, fn) }),
        getURL: () => this.webContents.mainFrame.url, send() {}, isDestroyed: () => this.isDestroyed(),
        setWindowOpenHandler() {},
      })
    }
    async loadFile(file, { query }) {
      const url = pathToFileURL(file)
      if (query) url.search = new URLSearchParams(query).toString()
      this.webContents.mainFrame.url = url.href
    }
    getContentBounds() { return { width: 900, height: 620 } }
    isDestroyed() { return this.closed === true }
    isFocused() { return this.focused }
    show() {}
    destroy() { this.closed = true; this.emit('closed') }
  }
  const policy = { ui_revision: 'current', role: 'owner', configuration_conflict: false,
    authentication: { windows_local_owner: true, email_verified: false },
    workbench: { personal: ['products', 'records', 'orders'], server: ['console'], agents: [] } }
  let reads = 0
  async function open(extra = {}) {
    const win = await openEnterpriseWorkbench({ BrowserWindow: Window, WebContentsView: class {},
      mode: 'personal', origin: 'http://127.0.0.1:27417', requireOwner: true, onEditionSwitch: async () => false,
      ownerTray, session: { fetch: async () => { reads++; return Response.json(policy) } }, ...extra })
    assert.ok(win)
    t.after(() => { if (!win.isDestroyed()) win.destroy() })
    const event = { sender: win.webContents, senderFrame: win.webContents.mainFrame }
    const config = win.handlers.get('enterprise-dsh:scenes')(event)
    const ask = (e = event, x = 20, editor = false) =>
      win.handlers.get('enterprise-dsh:application-menu')(e, 'quit', x, 40, editor)
    return { win, config, ask }
  }
  for (const options of [{ ownerTray: null }, { mode: 'server' }, { onEditionSwitch: undefined },
    { sceneId: 'products' },
    { startupPresentation: { options: () => ({}), show() {} } }]) {
    const other = await open(options)
    assert.equal(other.config.ownerQuit, false)
    assert.equal(await other.ask(), false)
  }
  const { win, config, ask } = await open()
  assert.equal(config.ownerQuit, true)
  assert.equal(await ask({ senderFrame: {} }), false)
  assert.equal(await ask(undefined, 900), false)
  assert.equal(await ask(undefined, 20, true), false)
  win.focused = false
  assert.equal(await ask(), false)
  win.focused = true
  assert.equal(prompts.length, 0)
  const pending = Promise.withResolvers()
  answer = () => pending.promise
  const request = ask()
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(await ask(), false)
  assert.equal(prompts.length, 1)
  const [parent, prompt] = prompts[0]
  assert.equal(parent, win)
  assert.equal(prompt.defaultId, 0)
  assert.equal(prompt.cancelId, 0)
  assert.deepEqual(prompt.buttons, ['取消', '确认退出'])
  assert.match(prompt.detail, /停止本机服务/)
  pending.resolve({ response: 0 })
  assert.equal(await request, true)
  const trusted = { sender: win.webContents, senderFrame: win.webContents.mainFrame }
  assert.equal(await win.handlers.get('enterprise-dsh:application-menu')(trusted, 'application', 20, 40, false), true)
  const menuQuit = popup.find(item => item.label?.startsWith('退出织贸'))
  answer = () => ({ response: 0 })
  await menuQuit.click()
  assert.equal(prompts.length, 2, 'leaving via the application submenu must warn about service shutdown too')
  assert.equal(prompts.at(-1)[1].defaultId, 0)
  assert.equal(prompts.at(-1)[1].cancelId, 0)
  assert.equal(menuQuit.accelerator, undefined, 'Alt+F4 normally closes to tray')
  assert.deepEqual(events, [])
  answer = () => { throw new Error('dialog unavailable') }
  assert.equal(await ask(), false)
  answer = () => { win.focused = false; return { response: 1 } }
  assert.equal(await ask(), false)
  win.focused = true
  assert.deepEqual(events, [])
  answer = () => ({ response: 1 })
  busy = true
  const before = reads
  assert.equal(await ask(), true)
  assert.equal(reads - before, 2)
  assert.match(errors.at(-1), /正在执行/)
  assert.deepEqual(events, [])
  busy = false
  await ask()
  assert.match(errors.at(-1), /数据库/)
  assert.deepEqual(events, ['stop'])
  databaseRunning = false
  const destroyed = await open()
  answer = () => { destroyed.win.destroy(); return { response: 1 } }
  assert.equal(await destroyed.ask(), false)
  assert.deepEqual(events, ['stop'])
  const revoked = await open()
  answer = () => { policy.ui_revision = 'revoked'; return { response: 1 } }
  assert.equal(await revoked.ask(), false)
  assert.deepEqual(events, ['stop'])
  policy.ui_revision = 'current'
  answer = () => ({ response: 1 })
  await ask()
  assert.deepEqual(events, ['stop', 'stop', 'quit'])
  assert.equal(await ask(), false)
})
