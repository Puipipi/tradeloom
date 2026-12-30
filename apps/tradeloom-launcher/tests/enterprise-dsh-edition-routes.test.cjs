'use strict'
// Offline: exercise the actual entry functions, host policy projection, guest
// protocol and tab controller. No Electron import, profile or client startup.
const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { createHash } = require('node:crypto')
const { readFileSync } = require('node:fs')
const { compileFunction, runInNewContext } = require('node:vm')
const { pathToFileURL } = require('node:url')
const { setImmediate: turn } = require('node:timers/promises')
const path = require('node:path')
const dir = path.resolve(__dirname, '../enterprise-dsh')
const read = name => readFileSync(path.resolve(dir, name), 'utf8').replaceAll('\r\n', '\n')
const prefix = 'enterprise-dsh:'
const role = 'center/native-chat'

function entry(file, start, end, name, env) {
  const src = read('../../tradeloom-enterprise-' + file + '/main.cjs')
  const i = src.indexOf(start), j = src.indexOf(end, i)
  assert.ok(i >= 0 && j > i)
  return compileFunction(src.slice(i, j) + '\nreturn ' + name, Object.keys(env))(...Object.values(env))
}

function moduleWith(name, mocks) {
  const mod = {}
  function use(id) {
    if (Object.hasOwn(mocks, id)) return mocks[id]
    return id.startsWith('.') ? require(path.join(dir, id)) : require(id)
  }
  compileFunction(read(name), ['module', 'require', '__dirname'], { filename: name })(mod, use, dir)
  return mod.exports
}

const guest = moduleWith('assistant-guest.cjs', {
  'node:fs/promises': { async readFile(f) {
    if (f.endsWith('.svg')) throw Error('no brand asset in fixture')
    assert.equal(path.basename(f), 'index.html')
    return Buffer.from('<html><head></head><body><main></main></body></html>')
  } },
})
const host = moduleWith('host.cjs', {
  './assistant-guest.cjs': guest,
  './local-files.cjs': { createLocalFiles() {} },
  './panel-theme.cjs': { ...require('../enterprise-dsh/panel-theme.cjs'),
    createAccountThemeStore: () => ({ read: () => ({}) }) },
  'node:fs': { existsSync: f => f === path.join(dir, 'renderer', 'source-entry.html') },
})

class Contents extends EventEmitter {
  mainFrame = {}
  ipc = Object.assign(new EventEmitter(), { handle(k, fn) { this[k] = fn } })
  ask(name, ...args) { return this.ipc[name]({ sender: this, senderFrame: this.mainFrame }, ...args) }
  send() {}
  focus() {}
  setWindowOpenHandler() {}
  async loadURL(url) { this.mainFrame.url = url }
  getURL() { return this.mainFrame.url }
  isDestroyed() { return !!this.closed }
  close() { this.closed = true }
}

class View {
  webContents = new Contents()
  setVisible(v) { this.visible = v }
  setBounds(rect) { this.bounds = rect }
  async acknowledge(kind) {
    const key = 'dsh-desktop:native-surface-'
    const desc = await this.webContents.ask(key + 'descriptor')
    assert.equal(desc.kind, kind)
    await this.webContents.ask(key + 'mounted', desc)
  }
}

async function launch(t, edition, { member = false, runtime = true, windowsOwner = true } = {}) {
  const calls = { factories: 0, roles: 0, accounts: 0, scopes: 0, described: 0, writes: 0, reads: 0, forwarded: 0 }
  const state = { current: true, calls, opened: [], protocol: new Map(), windows: [] }
  const origin = edition === 'Personal' ? 'https://example.test' : 'http://127.0.0.1:7123'
  const authentication = edition === 'LocalOwner' && windowsOwner
    ? { windows_local_owner: true, email_verified: false } : { email_verified: true }
  const policy = { ui_revision: 'current', authentication,
    role: member ? 'member' : 'owner', configuration_conflict: false,
    workbench: { personal: ['products', 'records'], server: ['console', 'login-security'], agents: [] } }
  const session = {
    async fetch(url) {
      assert.equal(url, origin + '/enterprise/capabilities/?ui=1')
      return { ok: true, json: async () => structuredClone(policy) }
    },
    cookies: { async set() {} }, webRequest: { onBeforeRequest() {} },
    setPermissionRequestHandler() {}, setPermissionCheckHandler() {},
    fromPartition(key) {
      return Object.assign(new EventEmitter(), {
        protocol: {
          handle(scheme, fn) { assert.equal(scheme, 'dsh-app'); state.protocol.set(key, fn) },
          unhandle() { state.protocol.delete(key) },
        },
        webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
        setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, async closeAllConnections() {},
      })
    },
  }
  class Window extends EventEmitter {
    webContents = Object.assign(new Contents(), { session })
    contentView = {
      addChildView: v => { assert(!this.view || v === this.view); this.view = v },
      removeChildView: v => { if (this.view === v) this.view = undefined },
    }
    constructor() { super(); state.windows.push(this) }
    isDestroyed() { return !!this.closed }
    destroy() { if (!this.closed) { this.closed = true; this.emit('closed') } }
    close() { this.destroy() }
    async loadURL(url) { await this.webContents.loadURL(url); this.webContents.emit('did-finish-load') }
    async loadFile(file, { query }) {
      const url = pathToFileURL(file)
      if (query) url.search = new URLSearchParams(query)
      await this.webContents.loadURL(url.href)
    }
    getContentBounds() { return { width: 900, height: 620 } }
    hide() {}
    show() {}
    focus() {}
    setMenu() {}
    ask(k, ...args) { return this.webContents.ask(prefix + k, ...args) }
    emitLocal(k, ...args) { this.webContents.ipc.emit(prefix + k, { senderFrame: this.webContents.mainFrame }, ...args) }
  }
  t.after(() => {
    for (const w of state.windows) w.destroy()
    assert.equal(state.protocol.size, 0)
    assert.equal(calls.forwarded + calls.writes + calls.reads, 0)
  })
  const ownsSession = () => state.current
  function provider(account, options) {
    if (!account) calls.factories++
    if (account && options.localOwnerPersonal === false) {
      assert.equal(options.hasLocalDeepSeekKey, undefined)
      assert.equal(options.readLocalDeepSeekKey, undefined)
    }
    return { ownsSession, async open({ signal }) {
      if (account) calls.accounts++
      else calls.roles++
      return { sessionId: 'synthetic', bindingRevision: '1', frontendRoot: dir, preloadPath: __filename,
        isCurrent: () => !signal.aborted, verify: async () => state.current,
        verifyWorkflowBinding: async current => current() && state.current,
        transport: { signal, invalidateGrants() {}, forward() { calls.forwarded++ } } }
    } }
  }
  const store = { available: () => true, describe() { calls.described++; return { configured: false } },
    read() { calls.reads++ }, set() { calls.writes++ }, unset() { calls.writes++ } }
  const modules = {
    'account-provider.cjs': { createAccountProvider: options => provider(true, options) },
    'assistant-provider.cjs': { createAssistantProvider: options => provider(false, options),
      async readScope() { calls.scopes++; return { scope: 'synthetic', revision: 'current' } } },
    'local-provider-store.cjs': { createLocalProviderStore: () => store },
    'original-runtime-manifest.cjs': { createOriginalRuntime: () => ({}) },
    'host.cjs': { async openEnterpriseWorkbench(options) {
      const win = await host.openEnterpriseWorkbench(options)
      state.opened.push({ options, win })
      return win
    } },
  }
  const context = {
    __dirname: dir, path, fs: { existsSync: f => runtime || !f.endsWith('release-manifest.json') },
    require(f) { const name = path.basename(f); assert(Object.hasOwn(modules, name), name); return modules[name] },
    app: { getPath: () => path.join(dir, 'virtual-only') }, session, BrowserWindow: Window, WebContentsView: View,
    dialog: { showErrorBox: () => assert.fail('client setup failed') }, shell: {}, safeStorage: {},
    desktopTray: undefined, presentation: undefined,
  }
  if (edition === 'Personal') {
    const parent = new Window(), ctx = { win: parent, origin }
    const open = entry('client', 'function enterpriseModule(', 'async function connect(', 'openSharedWorkbench', {
      ...context, SMOKE_ENTERPRISE: false, edition: 'personal', policyContext: () => ctx, currentContext: ownsSession,
      connectedCompanyId: 'fixture', productWindow: parent, assistantScopeHeader: 'test', assistantScopeProof: 'synthetic',
      createHash, rememberWorkbenchBounds() {}, createLocalProviderStore: () => store,
    })
    assert.equal(await open(parent, origin, session), true)
  } else {
    const open = entry('server', 'function openConfiguredWorkbench(', 'class ManagedHttpsStartError', 'openLocalConsole', {
      ...context, presentationOptions: () => ({}), Menu: { buildFromTemplate: () => [] }, randomUUID: () => 'fixture',
      localOwnerConsoleOrigin: url => url === origin + '/enterprise/console/' ? origin : null,
      localAccountAuthority: () => ({ ownsSession }),
    })
    if (edition === 'Server') {
      const parent = await open(origin, false)
      assert.equal(state.opened.length, 0)
      await parent.loadURL(origin + '/enterprise/')
      await turn()
      assert.equal(parent.isDestroyed(), false)
    } else {
      const result = open(origin, false, undefined, undefined, undefined, {}, 'local-owner', 'x'.repeat(32), 'synthetic')
      if (member || !windowsOwner) await assert.rejects(result, /workbench unavailable/)
      else await result
    }
  }
  assert.equal(state.opened.length, 1)
  state.win = state.opened[0].win
  state.html = async () => {
    assert.equal(state.protocol.size, 1)
    const response = await [...state.protocol.values()][0]({ url: 'dsh-app://app/', method: 'GET' })
    assert.equal(response.status, 200)
    return response.text()
  }
  return state
}

async function serverControls(s) {
  const { win, options } = s.opened.at(-1)
  const config = await win.ask('scenes')
  assert.equal(config.mode, 'server')
  assert.equal(config.nativeAccount, true)
  assert.equal(config.personalConnection, false)
  assert.deepEqual(config.assistantSeats, [])
  assert.equal(options.nativeAssistant, null)
  assert.equal(options.editLocalProvider, undefined)
  assert.equal(win.webContents.ipc[prefix + 'local-owner-provider'], undefined)
  assert.equal(await win.ask('assistant-placement', role, 'open'), null)
  assert.equal(await win.ask('account-settings'), false)
  const shown = win.ask('account')
  await turn()
  assert.equal(win.view.visible, false)
  const html = await s.html()
  assert.match(html, /__DSH_BOOT_READY__/)
  assert.doesNotMatch(html, /DeepSeek API Key|--dsh-model-anchor|data-queue-dock|data-input-scroll|data-composer-seat/)
  await win.view.acknowledge('account')
  assert.equal(await shown, true)
  assert.equal(win.view.visible, true)
  assert.equal(await win.ask('account'), true)
  assert.equal(win.view.visible, false)
}

test('Server opens Account without preparing a personal assistant, provider or role controls', async t => {
  const s = await launch(t, 'Server')
  assert.equal(s.opened[0].options.requireOwner, false)
  await serverControls(s)
  assert.equal(await s.win.ask('local-owner-switch', 'personal'), false)
  assert.deepEqual(s.calls, { factories: 0, roles: 0, accounts: 1, scopes: 0, described: 0, writes: 0, reads: 0, forwarded: 0 })
})

for (const edition of ['LocalOwner', 'Personal']) {
  test(edition + ' serves role CSS only after projection and keeps the editor edition-specific', async t => {
    const s = await launch(t, edition)
    const owner = edition === 'LocalOwner'
    const { win, calls } = s
    const config = await win.ask('scenes')
    assert.equal(config.mode, 'personal')
    assert.equal(config.localOwnerEdition, owner)
    assert.equal(config.personalConnection, !owner)
    assert.equal(typeof win.webContents.ipc[prefix + 'local-owner-provider'], owner ? 'function' : 'undefined')
    if (owner) {
      assert.deepEqual(await win.ask('local-owner-provider', 'describe'), { configured: false })
      s.current = false
      assert.equal(await win.ask('local-owner-provider', 'describe'), null)
      s.current = true
      assert.equal(calls.scopes, 1)
    }
    assert.equal(calls.described, Number(owner))
    assert.equal(calls.roles, 0)
    assert.equal(await win.ask('assistant-placement', 'center/assistant-order-production', 'open'), null)
    win.emitLocal('active-local-scene', 'center')
    win.emitLocal('place', [role, [0, 0, 250, 180], 1])
    await turn()
    assert.equal(calls.roles, 1)
    assert.equal(win.view.visible, false)
    const html = await s.html()
    assert.equal(html.includes('DeepSeek API Key'), owner)
    assert.match(html, /--dsh-model-anchor:[^{}]+\{[^}]*overflow-y: auto;[^}]*background: var\(--dsw-alias-bg-layer-1, Canvas\)/)
    assert.match(html, /max-height: max\(2lh, var\(--dsh-composer-text-max-height\)\)/)
    assert.match(html, /data-queue-dock\] button\[aria-expanded="true"\] \+ ul \{\s+max-height: clamp/)
    assert.match(html, /@media \(max-height: 184px\)[^}]+aria-expanded="true"[^}]+data-composer-dock[^]*?data-input-scroll\] \{ max-height: 1lh;/)
    assert.match(html, /@media \(max-width: 260px\) and \(max-height: 260px\)[^}]*--dsh-composer-side-clearance: 0px/)
    await win.view.acknowledge('role')
    assert.equal(win.view.visible, true)
    assert.equal(await win.ask('assistant-placement', role, 'status'), 'docked')
    assert.equal(calls.accounts, 0)
    exerciseTabs(config.assistantSeats.filter(x => x.sceneId === 'center'))
  })
}

test('LocalOwner switching to Server drops personal controls and switching back restores them', async t => {
  const s = await launch(t, 'LocalOwner')
  assert.equal(await s.win.ask('local-owner-switch', 'server'), true)
  assert(s.win.isDestroyed())
  await serverControls(s)
  assert.equal(s.calls.factories, 1)
  assert.equal(s.calls.roles + s.calls.described + s.calls.scopes, 0)
  assert.equal(await s.opened.at(-1).win.ask('local-owner-switch', 'personal'), true)
  const back = s.opened.at(-1).win
  assert.equal((await back.ask('scenes')).mode, 'personal')
  assert.equal(typeof back.webContents.ipc[prefix + 'local-owner-provider'], 'function')
  assert.equal(s.calls.factories, 2)
})

test('detached LocalOwner scene has role controls without the primary provider editor or hint', async t => {
  const s = await launch(t, 'LocalOwner')
  assert.equal(await s.win.ask('detach', 'center'), true)
  const child = s.windows.at(-1)
  assert.notEqual(child, s.win)
  assert.equal(child.webContents.ipc[prefix + 'local-owner-provider'], undefined)
  child.emitLocal('active-local-scene', 'center')
  child.emitLocal('place', [role, [0, 0, 236, 160], 1])
  await turn()
  const html = await s.html()
  assert.match(html, /data-queue-dock/)
  assert.doesNotMatch(html, /DeepSeek API Key/)
  await child.view.acknowledge('role')
  assert(child.view.visible)
  assert.equal(s.calls.described + s.calls.scopes, 0)
})

test('runtime availability cannot grant a member personal seats or a LocalOwner workbench', async t => {
  const local = await launch(t, 'LocalOwner', { member: true })
  assert.equal(local.win, null)
  const emailOnly = await launch(t, 'LocalOwner', { windowsOwner: false })
  assert.equal(emailOnly.win, null)
  assert.equal(emailOnly.calls.roles + emailOnly.calls.described, 0)
  const member = await launch(t, 'Personal', { member: true })
  const absent = await launch(t, 'Personal', { runtime: false })
  assert.equal(member.calls.factories, 1)
  assert.equal(absent.calls.factories, 0)
  for (const s of [member, absent]) {
    assert.deepEqual((await s.win.ask('scenes')).assistantSeats, [])
    assert.equal(await s.win.ask('assistant-placement', role, 'open'), null)
    assert.equal(s.calls.roles + s.calls.described, 0)
  }
  assert.equal(local.calls.roles + local.calls.described, 0)
})

// Tiny DOM with a hidden component strip. Exercise only projected choices.
function exerciseTabs(seats) {
  const fixed = seats.find(x => x.fixed), optional = seats.filter(x => !x.fixed)
  assert.equal(fixed.id, role)
  assert.deepEqual(optional.map(x => x.id), ['center/assistant-product'])
  let menu, focused, row
  const closed = [], surfaces = []
  function el(tag, cls, textContent = '') {
    const children = [], attrs = {}
    return {
      tag, cls, textContent, children, dataset: {}, style: {}, offsetHeight: 48, offsetWidth: 120,
      append(...nodes) { children.push(...nodes) },
      replaceChildren(...nodes) { children.length = 0; children.push(...nodes) },
      remove() {}, setAttribute(k, v) { attrs[k] = v }, removeAttribute(k) { delete attrs[k] },
      addEventListener(k, fn) { this[k] = () => fn({ stopPropagation() {} }) },
      focus() { focused = this }, after(node) { row = node },
      getBoundingClientRect: () => ({ width: 0, left: 0, bottom: 0 }),
      querySelector(key) {
        if (key === '[aria-selected="true"]' && attrs['aria-selected'] === 'true') return this
        if (key === 'button' && tag === key) return this
        for (const child of children) { const match = child.querySelector(key); if (match) return match }
      },
    }
  }
  const trigger = { getBoundingClientRect: () => ({ width: 24, left: 211, bottom: 34 }) }
  const title = el('span', '', fixed.label)
  const header = { querySelector: k => k === '.panel-title' ? title : null, contains: x => x === trigger }
  const viewport = { querySelector: () => header }
  const window = { innerWidth: 260, innerHeight: 160,
    enterpriseWorkbench: { closeAssistantTab: id => closed.push(id) },
    enterprisePanelRenderers: { 'enterprise-surface': panel => { surfaces.push(panel.surfaceId); return () => {} } },
    sourcePanelInteractions: {
      adoptMenu(node, anchor) { assert.equal(anchor, trigger); menu = node },
      dismissMenu() { menu = undefined },
    },
  }
  runInNewContext(read('assistant-tabs.js'), {
    el, window, document: { body: el('body') }, MutationObserver: class { observe() {} disconnect() {} },
  })
  const tabs = window.enterpriseAssistantTabs
  const dispose = window.enterprisePanelRenderers['enterprise-assistant-tabs']({
    fixedAssistant: fixed, optionalAssistants: optional,
  }, { parentElement: viewport })
  tabs.open(viewport, trigger)
  assert.deepEqual(menu.children.map(x => x.textContent), [optional[0].label])
  assert.equal(menu.style.left, '132px')
  assert.equal(menu.style.top, '39px')
  assert.equal(focused, menu.children[0])
  focused.click()
  assert.equal(focused.dataset.assistantTabRole, optional[0].roleId)
  tabs.open(viewport, trigger)
  assert.equal(menu.querySelector('button'), undefined)
  assert.equal(focused, menu)
  const item = row.children[0].children[1]
  assert.equal(item.children[1].title, '关闭' + optional[0].label)
  item.children[1].click()
  assert.deepEqual(closed, [optional[0].id])
  assert.deepEqual(surfaces, [role, optional[0].id, role])
  assert.equal(focused.dataset.assistantFixed, 'true')
  dispose()
  assert.equal(tabs.has(viewport), false)
}
