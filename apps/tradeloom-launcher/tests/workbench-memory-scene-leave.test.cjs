'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { tmpdir } = require('node:os')
const { EventEmitter } = require('node:events')
const { createRequire } = require('node:module')
const { pathToFileURL } = require('node:url')
const vm = require('node:vm')
const dsh = path.join(__dirname, '../enterprise-dsh')
const read = name => fs.readFileSync(path.join(dsh, name), 'utf8').replaceAll('\r\n', '\n')
const noop = () => {}
const tick = () => new Promise(resolve => setImmediate(resolve))
function section(text, left, right) {
  const a = text.indexOf(left), b = text.indexOf(right, a + left.length)
  assert(a >= 0 && b > a, left)
  return text.slice(a, b)
}

// Run the actual renderer substitutions in memory without staging an application.
const stage = read('stage-renderer.cjs')
const renderer = vm.runInNewContext(section(stage, 'const stage617ShellScales =', 'function stageRenderer(')
  + section(stage, '  let source = readFileSync(file', '  writeFileSync(file, source)') + '\nsource', {
  readFileSync: fs.readFileSync, file: path.join(dsh, '../stage5-source06/asar/renderer/source-shell/replica-ui/renderer.js'),
  paletteKeys: require('../enterprise-dsh/panel-theme.cjs').paletteKeys,
  ...require('../enterprise-dsh/projection.cjs'),
})
new vm.Script(renderer)
const queue = section(renderer, 'let currentTab = null', 'const rendererScriptUrl')
  + section(renderer, 'function commitScenario(scene)', 'function updateSidebarScene(scene)')
const host = read('host.cjs')
const handlers = section(host, '  const memoryAvailable =', '  let accountGeneration')
  + section(host, '  function localSender(event)', '  const legacyLayoutRequestAllowed')
  + section(host, "  contents.ipc.on('enterprise-dsh:active-local-scene'", '  if (localFiles) {')
const memoryChannel = 'enterprise-dsh:prepare-memory-leave'
class Element extends EventEmitter {
  constructor(tag) { super(); this.tag = tag; this.children = []; this.dataset = {} }
  addEventListener(type, fn) { this.on(type, fn) }
  prepend(...items) { this.children.unshift(...items) }
  append(...items) { this.children.push(...items) }
  replaceChildren(...items) { this.children = items }
  get childElementCount() { return this.children.length }
  querySelector(tag) { return this.tag === tag ? this : this.children.map(el => el.querySelector(tag)).find(Boolean) }
  setAttribute(name, value) { this[name] = value }
}
function expose(file, ipcRenderer) {
  let result
  const contextBridge = { exposeInMainWorld(_key, value) { result = value } }
  vm.runInNewContext(read(file), { require: () => ({ contextBridge, ipcRenderer }) })
  return result
}

async function fixture(t, start = 'customers', owner = true, integrated = false) {
  const root = fs.mkdtempSync(path.join(tmpdir(), 'memory-leave-'))
  const file = path.join(root, 'workbench-memory.json')
  const disk = () => fs.readFileSync(file, 'utf8')
  const store = require('../enterprise-dsh/workbench-memory.cjs').createWorkbenchMemoryStore(root, { authorize: () => true })
  await store.update(start, 0, { type: 'save-handoff', previous: 'Saved' }, { owner: 'test', title: 'Same' })
  const before = disk()
  const s = { live: true, current: true, response: 0, prompts: [], writes: 0, persisted: [], messages: [], choices: [], checks: [] }
  const app = {}, ipc = { handle(k, f) { app[k] = f }, on(k, f) { app[k] = f } }
  const mainFrame = { url: 'file:///local-shell.html' }
  const contents = { ipc, mainFrame, executeJavaScript: async code => vm.runInContext(code, shell) }
  const win = Object.assign(new EventEmitter(), { webContents: contents })
  const invoke = (key, ...args) => {
    const result = app[key]({ sender: contents, senderFrame: mainFrame }, ...args)
    if (integrated && key === 'enterprise-dsh:active-local-scene') {
      s.activations.push(args[0])
      s.gap = s.atAnnouncement?.()
    }
    return result
  }
  const api = expose('preload.cjs', { on: noop, invoke, send: invoke })
  const scenes = ['customers', 'products', 'agent-center'].map(id => ({ id, name: 'Same', panels: [] }))
  const shell = vm.createContext({
    window: { enterpriseWorkbench: api }, enterpriseWorkbenchMemory: owner, data: { scenes },
    URLSearchParams, location: { search: '' }, clearTimeout,
    $: () => null, setStatus: text => s.messages.push(text), clearScene: noop, makePanel: noop,
    grid: { style: { setProperty: noop } }, tabListOf: () => [], applyTabCollapse: noop,
    updateSidebarScene: noop, measureTabWidths: noop, persistActiveScene: id => s.persisted.push(id),
  })
  shell.$ = sel => sel === '#scenario-tabs' ? { revealSceneTab: noop } : null
  vm.runInContext(queue, shell)
  s.shell = shell
  s.go = id => vm.runInContext('loadScenario(' + JSON.stringify(id) + ', true)', shell)
  s.mounted = () => vm.runInContext('mountedSceneId', shell)
  app['enterprise-dsh:prepare-workflow-leave'] = async () => {
    s.choices.push('node')
    return s.workflow ? s.workflow() : 'ok'
  }
  const dialog = { async showMessageBox(parent, options) {
    assert.equal(parent, win)
    s.prompts.push(options)
    s.choices.push('memory')
    await s.during?.(options)
    return { response: s.response }
  } }
  class Child extends EventEmitter {
    constructor() {
      super()
      s.child = this
      const events = {}
      this.webContents = {
        mainFrame: {}, setWindowOpenHandler: noop, on: noop, ipc: { handle(k, f) { events[k] = f }, on(k, f) { events[k] = f } },
        executeJavaScript: async code => {
          const value = vm.runInContext(code, this.context)
          s.checks.push(value)
          return value
        },
      }
      const send = (key, ...args) => {
        assert.equal(key, 'workbench-memory:invalidate-leave')
        assert.deepEqual(args, [])
        events[key]({ senderFrame: this.webContents.mainFrame })
      }
      this.api = expose('workbench-memory-preload.cjs', { send, invoke: (key, ...args) => {
        if (key === 'workbench-memory:update') s.writes++
        return this.operation = events[key]({ senderFrame: this.webContents.mainFrame }, ...args)
      } })
    }
    async loadFile(page) {
      this.webContents.mainFrame.url = pathToFileURL(page).href
      const elements = {}
      const querySelector = id => elements[id] ||= new Element(id)
      const document = { querySelector, createElement: tag => new Element(tag), documentElement: { dataset: {} } }
      this.tab = label => elements['#tabs'].children.find(el => el.textContent === label).emit('click')
      this.field = () => elements['#content'].querySelector('textarea')
      this.edit = value => { this.field().value = value; this.field().emit('input') }
      this.submit = () => elements['#content'].querySelector('form').emit('submit', { preventDefault: noop })
      const window = { workbenchMemory: this.api, addEventListener: (name, f) => this.once(name, f) }
      this.context = vm.createContext({ document, window, TextEncoder })
      vm.runInContext(read('workbench-memory-ui.js'), this.context)
      await this.operation
      await tick()
    }
    show() {}
    focus() { this.focused = true }
    isDestroyed() { return !!this.closed }
    destroy() { this.closed = true; this.emit('pagehide'); this.emit('closed') }
  }
  const localRequire = createRequire(path.join(dsh, 'workbench-memory-window.cjs'))
  const memory = vm.runInNewContext(read('workbench-memory-window.cjs') + '\nmodule.exports', {
    module: {}, __dirname: dsh, AbortController, setInterval, clearInterval, clearTimeout,
    setTimeout: (fn, ms) => s.timeout ? s.timeout(fn, ms) : setTimeout(fn, ms),
    require: id => id === 'electron' ? { dialog } : localRequire(id),
  })
  const ctx = {
    win, contents, localPage: { href: mainFrame.url }, stillCurrent: () => s.live,
    BrowserWindow: Child, startupPresentation: null, authorize: noop, panelThemeState: { colorScheme: 'dark' },
    nativeAccount: { ownsSession: () => s.live, resolveMemoryScope: async () => ({
      profileRoot: root, identity: 'test', verify: async () => s.verify ? s.verify() : s.current,
    }) },
    projection: { owner, scenes }, require: id => { assert.equal(id, './workbench-memory-window.cjs'); return memory },
    activeScene: undefined, accountVisible: false, sceneId: undefined, orderScene: 'orders', pendingWorkflowReturn: null,
    resetNativeEditTarget: noop, clearDragPreview: noop, panels: new Map(), syncPlanReturn: noop, localFiles: null,
    workflowScene: 'agent-center', workflowPanel: 'canvas', closeNodeEditor: noop, startingWorkflow: null,
  }
  if (integrated) await withAssistant(t, s, win, Child, memory, root, api)
  else vm.runInNewContext(handlers + '\nthis.forceClose = () => memory?.close()', ctx)
  t.after(() => { ctx.forceClose?.(); fs.unlinkSync(file); fs.rmdirSync(root) })
  s.open = async () => {
    assert.equal(await api.openMemory(), true)
    s.child.tab('场景交接')
    return s.child
  }
  s.unchanged = () => { assert.equal(disk(), before); assert.equal(s.writes, 0) }
  s.ctx = ctx
  s.app = app
  s.disk = disk
  await s.go(start)
  assert.equal(integrated ? s.activations[0] : ctx.activeScene, start)
  s.persisted.length = 0
  if (owner) await s.open()
  return s
}

test('stay keeps a hidden handoff draft mounted and never changes stored bytes', async t => {
  const s = await fixture(t)
  const child = s.child
  assert.equal(child.field().value, 'Saved')
  child.edit('PRIVATE')
  child.tab('记忆概览')
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  assert.equal(s.mounted(), 'customers')
  assert.deepEqual(s.persisted, [])
  assert.equal(child.isDestroyed(), false)
  child.tab('场景交接')
  assert.equal(child.field().value, 'PRIVATE')
  assert.equal(s.prompts.length, 1)
  assert.equal(s.prompts[0].defaultId, 0)
  assert.equal(s.prompts[0].cancelId, 0)
  assert(!JSON.stringify([s.prompts, s.checks]).includes('PRIVATE'))
  s.unchanged()
})

test('only explicit discard switches same-title scenes and restores saved data on return', async t => {
  const s = await fixture(t)
  const child = s.child
  child.edit('PRIVATE')
  s.response = 1
  await s.go('products')
  assert.equal(s.prompts.length, 1)
  assert(child.isDestroyed())
  assert.deepEqual(s.persisted, ['products'])
  assert.equal((await s.open()).field().value, '')
  await s.go('customers')
  assert.equal((await s.open()).field().value, 'Saved')
  assert.equal(s.prompts.length, 1)
  s.unchanged()
})

test('same scene and reverted input need no approval', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  await s.go('customers')
  assert.equal(s.child.field().value, 'PRIVATE')
  s.child.edit('Saved')
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'products')
  assert.equal(s.prompts.length, 0)
  s.unchanged()
})

test('discard cannot authorize replacement input, even if reverted to the same draft text', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  s.response = 1
  s.during = () => { s.child.edit('Other'); s.child.edit('PRIVATE') }
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  assert.equal(s.child.field().value, 'PRIVATE')
  s.unchanged()
})

test('a newer target gets a fresh decision, never a stale discard', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  s.during = () => {
    s.response = s.prompts.length === 1 ? 1 : 0
    if (s.response) void s.go('agent-center')
  }
  await s.go('products')
  assert.equal(s.prompts.length, 2)
  assert.deepEqual(s.persisted, [])
  assert.equal(s.ctx.activeScene, 'customers')
  s.unchanged()
})

test('a late memory read cannot repopulate a retired editor or replace the reopened scene draft', async t => {
  const s = await fixture(t)
  const old = s.child
  const read = old.api.read
  const release = Promise.withResolvers()
  old.api.read = async () => {
    const reply = await read()
    await release.promise
    return reply
  }
  const initial = old.operation
  vm.runInContext("reload.emit('click')", old.context)
  assert.notEqual(old.operation, initial)
  assert.equal((await old.operation).snapshot.scene.handoff.previous, 'Saved')
  s.ctx.forceClose()
  assert(old.isDestroyed())
  const fresh = await s.open()
  assert.notEqual(fresh, old)
  fresh.edit('New draft')
  release.resolve()
  await tick()
  assert.equal(vm.runInContext('snapshot', old.context), undefined)
  assert.equal(fresh.field().value, 'New draft')
  assert.equal(vm.runInContext('snapshot.scene.handoff.previous', fresh.context), 'Saved')
  s.unchanged()
})

test('pending explicit save blocks leaving, saved content then needs no discard', async t => {
  const s = await fixture(t)
  s.child.edit('Explicit save')
  const gate = Promise.withResolvers()
  const update = s.child.api.update
  s.child.api.update = async (...args) => { await gate.promise; return update(...args) }
  s.child.submit()
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  assert.match(s.messages.at(-1), /读写/)
  s.unchanged()
  gate.resolve()
  await tick()
  await s.child.operation
  await tick()
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'products')
  assert.equal(s.prompts.length, 0)
  assert.equal(s.writes, 1)
  assert.equal(JSON.parse(s.disk()).scenes[0].handoff.previous, 'Explicit save')
})

test('scope revoked during the question closes immediately on verification, without saving', async t => {
  const s = await fixture(t)
  s.response = 1
  s.child.edit('PRIVATE')
  s.during = () => { s.current = false }
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  assert(s.child.isDestroyed())
  s.unchanged()
})

test('forced account teardown aborts an open question without waiting for it', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  const waiting = Promise.withResolvers(), reply = Promise.withResolvers()
  s.during = options => { waiting.resolve(options); return reply.promise }
  const switching = s.go('products')
  const options = await Promise.race([waiting.promise, switching.then(() => null)])
  assert(options)
  s.live = false
  s.ctx.forceClose()
  assert(s.child.isDestroyed())
  assert(options.signal.aborted)
  s.response = 1
  reply.resolve()
  await switching
  assert.deepEqual(s.persisted, [])
  s.unchanged()
})

test('rejects foreign senders and frame changes while waiting', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  assert.equal(await s.app[memoryChannel]({ senderFrame: {} }, 1, false), 'cancel')
  assert.equal(s.prompts.length, 0)
  s.during = () => { s.child.webContents.mainFrame = { ...s.child.webContents.mainFrame } }
  s.response = 1
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  s.unchanged()
})

test('stalled inspection fails closed, late state cannot trigger a dialog', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  const state = Promise.withResolvers()
  s.child.webContents.executeJavaScript = () => state.promise
  let expire
  s.timeout = (fn, ms) => { assert.equal(ms, 2000); expire = fn }
  const switching = s.go('products')
  await tick()
  assert(expire)
  expire()
  await switching
  state.resolve(1)
  await tick()
  assert.match(s.messages.at(-1), /无法核对/)
  assert.equal(s.ctx.activeScene, 'customers')
  assert.equal(s.prompts.length, 0)
  s.unchanged()
})

test('both editors must allow departure, including rechecking memory after the node question', async t => {
  const s = await fixture(t, 'agent-center')
  s.child.edit('PRIVATE')
  s.response = 1
  s.workflow = () => 'cancel'
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'agent-center')
  assert.equal(s.child.field().value, 'PRIVATE')
  s.workflow = () => { s.child.edit('Later'); return 'ok' }
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'agent-center')
  assert.equal(s.child.field().value, 'Later')
  s.workflow = () => 'ok'
  await s.go('products')
  assert.deepEqual(s.choices, ['memory', 'node', 'memory', 'node', 'memory', 'node'])
  assert.deepEqual(s.persisted, ['products'])
  s.unchanged()
})

test('unavailable memory capability leaves workflow-only and ordinary routes intact', async t => {
  const s = await fixture(t, 'agent-center', false)
  s.workflow = () => 'cancel'
  await s.go('customers')
  assert.equal(s.ctx.activeScene, 'agent-center')
  s.workflow = () => 'ok'
  await s.go('customers')
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'products')
  assert.deepEqual(s.choices, ['node', 'node'])
  s.unchanged()
})

// Exercise the actual host and Product keyboard path alongside the mounted
// memory child. Mock only Electron, policy I/O, the shortcut catalog and DSH.
async function withAssistant(t, s, win, Child, memory, root, api) {
  const load = createRequire(path.join(dsh, 'host.cjs'))
  function isolated(name, overrides) {
    const mod = {}
    vm.compileFunction(read(name), ['module', 'require', '__dirname'])(
      mod, id => overrides[id] ?? load(id), dsh)
    return mod.exports
  }
  const protocol = {
    parseShortcutDefinitions: rows => rows, effectiveShortcuts: rows => rows, bindingKey: JSON.stringify,
    ShortcutPersistence: class {
      snapshot = { status: 'ready', revision: 'fixture', document: {} }
      setDefinitions() {}
      dispose() {}
    },
  }
  const { attachShortcuts } = load('./assistant-shortcuts.cjs')
  const { openEnterpriseWorkbench } = isolated('host.cjs', {
    'node:fs': { existsSync: p => p === path.join(dsh, 'renderer/source-entry.html') },
    './workbench-memory-window.cjs': memory,
    './dot.cjs': { startDot: noop },
    './assistant-guest.cjs': isolated('assistant-guest.cjs', {
      './assistant-shortcuts.cjs': { attachShortcuts: opts => attachShortcuts({ ...opts, load: () => protocol }) },
    }),
  })
  class View {
    constructor() {
      const g = this.webContents = new EventEmitter()
      g.mainFrame = g.focusedFrame = { send: (...args) => g.emit(...args) }
      Object.assign(g, {
        ipc: Object.assign(new EventEmitter(), { handle(key, fn) { this[key] = fn } }),
        isFocused: () => !s.blurred, setWindowOpenHandler: noop, send: (...args) => g.emit(...args),
        getURL: () => g.mainFrame.url, loadURL: async url => { g.mainFrame.url = url },
        isDestroyed: () => !!g.closed, close: () => { g.closed = true },
      })
    }
    setBounds() {}
    setVisible(value) { this.visible = value }
  }
  const views = new Set()
  const wc = win.webContents
  Object.assign(wc, { setWindowOpenHandler: noop, send: noop, on: noop })
  Object.assign(win, {
    contentView: { addChildView: v => views.add(v), removeChildView: v => views.delete(v) },
    loadFile: async file => { wc.mainFrame.url = pathToFileURL(file).href },
    getContentBounds: () => ({ width: 900, height: 620 }), show: noop,
    isDestroyed: () => !s.live, destroy() { if (s.live) { s.live = false; this.emit('closed') } },
  })
  s.role = 'owner'
  s.owned = true
  s.opens = []
  s.activations = []
  const policy = { ui_revision: 'test', authentication: { email_verified: true }, configuration_conflict: false,
    workbench: { personal: ['products', 'customers', 'workflows'], server: [], agents: [] } }
  const opened = await openEnterpriseWorkbench({
    mode: 'personal', origin: 'https://example.test', WebContentsView: View,
    BrowserWindow: class { constructor(options) { return options.parent ? new Child() : win } },
    session: { fetch: async () => ({ ok: true, json: async () => ({ ...policy, role: s.role, ui_revision: s.policyRevision ?? policy.ui_revision }) }) },
    nativeAccount: {
      ownsSession: () => s.owned,
      resolveMemoryScope: async ({ authorize }) => ({
        profileRoot: root, identity: 'test', verify: async () => s.owned && await authorize(),
      }),
    },
    nativeAssistant: { async open({ sceneId, signal }) {
      s.opens.push(sceneId)
      return { sessionId: sceneId + '-test', bindingRevision: '1', isCurrent: () => !signal.aborted,
        frontendRoot: __dirname, preloadPath: __filename, shortcutProfile: __dirname,
        transport: { signal, invalidateGrants: noop }, verifyWorkflowBinding: async valid => valid() }
    } },
    sessionFromPartition: () => Object.assign(new EventEmitter(), {
      protocol: { handle: noop, unhandle: noop }, webRequest: { onBeforeRequest: noop, onBeforeSendHeaders: noop },
      setPermissionRequestHandler: noop, setPermissionCheckHandler: noop, closeAllConnections: async () => {},
    }),
  })
  assert.equal(opened, win)
  t.after(() => win.destroy())
  assert.equal((await api.scenes()).workbenchMemory, true)
  s.win = win
  const product = 'products/native-chat'
  s.mount = async id => {
    const before = new Set(views)
    api.placePanel(id + '/native-chat', [0, 0, 320, 260], 1)
    await tick()
    const view = [...views].find(v => !before.has(v))
    assert(view, 'guest mounted for ' + id)
    const g = view.webContents
    const ask = (key, ...args) => g.ipc['dsh-desktop:' + key]({ sender: g, senderFrame: g.mainFrame }, ...args)
    const descriptor = await ask('native-surface-descriptor')
    assert.equal(descriptor.sceneId, id)
    await ask('native-surface-mounted', descriptor)
    await ask('shortcuts-get', [{ id: 'fixture.open', binding: { code: 'KeyK', modifiers: ['control'] }, conflicts: [] }])
    let sent = 0
    g.on('dsh-desktop:shortcuts-input', () => sent++)
    return () => {
      const prior = sent
      let consumed = false
      const ev = { preventDefault() { consumed = true } }
      for (const type of ['keyDown', 'keyUp']) g.emit('before-input-event', ev, { type, code: 'KeyK', control: true })
      return { sent: sent - prior, consumed }
    }
  }
  s.announce = id => api.activateLocalScene(id)
  s.remove = () => api.removePanel(product, 'scene-change', 1)
}

const silent = { sent: 0, consumed: false }
const delivered = { sent: 1, consumed: true }
async function pendingChoice(t) {
  const s = await fixture(t, 'products', true, true)
  s.product = await s.mount('products')
  assert.deepEqual(s.product(), delivered)
  s.child.edit('PRIVATE')
  const shown = Promise.withResolvers(), reply = Promise.withResolvers()
  s.during = options => { shown.resolve(options); return reply.promise }
  const pending = s.go('agent-center')
  s.question = await Promise.race([shown.promise, pending.then(() => null)])
  assert(s.question, 'draft decision must precede announcement')
  s.answer = async response => {
    s.response = response
    if (response instanceof Error) reply.reject(response)
    else reply.resolve()
    await pending
  }
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.opens, ['products'])
  assert.deepEqual(s.persisted, [])
  assert.equal(s.mounted(), 'products')
  s.blurred = true
  assert.deepEqual(s.product(), silent)
  s.blurred = false
  return s
}

test('stay during a distinct role request preserves Product, with no early removal or foreign input', async t => {
  const s = await pendingChoice(t)
  await s.answer(0)
  assert.equal(s.child.field().value, 'PRIVATE')
  assert(!s.child.isDestroyed())
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.persisted, [])
  assert.deepEqual(s.opens, ['products'])
  assert.deepEqual(s.product(), delivered)
  s.unchanged()
})

test('after discard only Workflow receives input, even at the announcement before cleanup', async t => {
  const s = await pendingChoice(t)
  s.atAnnouncement = s.product
  await s.answer(1)
  assert.deepEqual(s.activations, ['products', 'agent-center'])
  t.diagnostic(JSON.stringify({ boundary: 'after-discard', product: s.gap }))
  assert.deepEqual(s.gap, silent, 'Product received a shortcut after the Workflow announcement')
  assert(s.child.isDestroyed())
  assert.deepEqual(s.persisted, ['agent-center'])
  s.remove()
  const workflow = await s.mount('agent-center')
  assert.deepEqual(s.opens, ['products', 'agent-center'])
  const current = { product: s.product(), workflow: workflow() }
  t.diagnostic(JSON.stringify({ boundary: 'after-mount', ...current }))
  assert.deepEqual(current, { product: silent, workflow: delivered })
  s.unchanged()
})

test('a replacement target while the question is open requires a new choice, stay cancels both', async t => {
  const s = await pendingChoice(t)
  void s.go('customers')
  s.during = () => { s.response = 0 }
  await s.answer(1)
  assert.equal(s.prompts.length, 2)
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.persisted, [])
  assert.deepEqual(s.product(), delivered)
  assert.equal(s.child.field().value, 'PRIVATE')
  s.unchanged()
})

test('an accepted host role change while the question is open aborts it and retires Product', async t => {
  const s = await pendingChoice(t)
  // Deliver a separate host announcement before the old renderer receives its reply.
  s.atAnnouncement = s.product
  s.announce('agent-center')
  assert(s.child.isDestroyed() && s.question.signal.aborted)
  t.diagnostic(JSON.stringify({ boundary: 'during-question', product: s.gap }))
  assert.deepEqual(s.gap, silent, 'Product received a shortcut during a superseding activation')
  s.remove()
  const workflow = await s.mount('agent-center')
  await s.answer(1)
  assert.deepEqual(s.activations, ['products', 'agent-center'])
  assert.deepEqual(s.persisted, [])
  assert.deepEqual(s.product(), silent)
  assert.deepEqual(workflow(), delivered)
  s.unchanged()
})

test('a role downgrade while confirming tears down both windows before a late discard', async t => {
  const s = await pendingChoice(t)
  s.role = 'member'
  assert.equal(await s.win.recheckBeforeRestore(), false)
  assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed')
  assert(s.win.isDestroyed() && s.child.isDestroyed() && s.question.signal.aborted)
  assert.deepEqual(s.product(), silent)
  await s.answer(1)
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.persisted, [])
  assert.deepEqual(s.product(), silent)
  s.unchanged()
})

test('losing session ownership during confirmation retires the child on reply without waiting for the timer', async t => {
  const s = await pendingChoice(t)
  s.owned = false
  await s.answer(1)
  assert(s.child.isDestroyed() && s.question.signal.aborted, 'revoked child must retire immediately')
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.persisted, [])
  s.unchanged()
})

test('a policy change is rechecked on Stay even without a separate host refresh', async t => {
  const s = await pendingChoice(t)
  s.role = 'member'
  await s.answer(0)
  assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed')
  assert(s.child.isDestroyed() && s.question.signal.aborted)
  assert.deepEqual(s.product(), silent)
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.persisted, [])
  s.unchanged()
})

test('a rejected dialog after ownership loss also retires the revoked child', async t => {
  const s = await pendingChoice(t)
  s.owned = false
  await s.answer(new Error('Dialog closed'))
  assert(s.child.isDestroyed() && s.question.signal.aborted, 'rejected prompt left revoked child open')
  assert.deepEqual(s.activations, ['products'])
  assert.deepEqual(s.persisted, [])
  s.unchanged()
})

// Exercise both real leave handlers in the same generated scene transaction.
// The popup/inline form and the native question are synthetic.
async function pair(t, popup) {
  const s = await fixture(t, 'agent-center')
  const c = s.ctx
  const { originalPaneRoutes } = require('../enterprise-dsh/projection.cjs')
  const route = originalPaneRoutes.workflowCanvas
  c.projection.routes = new Map([[c.workflowPanel, route]])
  Object.assign(c, { originalPaneRoutes, assistants: new Map(), setTimeout, clearTimeout, workflowWindow: null, policyPaused: false,
    lifecycle: new AbortController(), base: 'https://fixture.invalid' })
  const url = c.base + route + '?canvas=00000000-0000-0000-0000-000000000001' + (popup ? '&node=0&revision=1' : '')
  const title = { value: 'Node draft', defaultValue: 'Saved' }
  const submit = { disabled: false }
  const form = {
    elements: { node_title: title, description: { value: '', defaultValue: '' } },
    querySelector: () => submit, addEventListener(type, fn) { this[type] = fn },
  }
  const editor = { open: !popup, querySelector: () => form }
  const canvas = { querySelector: () => editor, getAttribute: () => null }
  const guest = { mainFrame: { url }, getURL: () => url, isDestroyed: () => false,
    executeJavaScript: async code => vm.runInNewContext(code, {
      location: { href: url }, document: { querySelector: () => popup ? editor : canvas },
    }) }
  const panel = { ready: true, surfaceGeneration: 1, view: { webContents: guest } }
  if (popup) Object.assign(panel, { nodeEditor: { webContents: guest, isDestroyed: () => false }, nodeEditorURL: url })
  c.panels.set(c.workflowPanel, panel)
  c.win.contentView = { children: popup ? [] : [panel.view] }
  c.win.getChildWindows = () => popup ? [panel.nodeEditor, s.child] : [s.child]
  let calls = 0
  c.require = name => {
    assert.equal(name, 'electron')
    return { dialog: { async showMessageBox() {
      calls++
      return { response: s.nodeQuestion ? await s.nodeQuestion(calls) : 1 }
    } } }
  }
  vm.runInContext(section(host, 'const canvasQuery = ', 'const erpNextStatusPath =')
    + section(host, "  contents.ipc.handle('enterprise-dsh:prepare-workflow-leave'",
      "  contents.ipc.handle('enterprise-dsh:workflow-refresh'"), c)
  s.child.edit('PRIVATE')
  s.response = 1

  return Object.assign(s, { panel, title, form, guest, submit, editor, calls: () => calls })
}

function assertRetired(s) {
  assert(s.child.isDestroyed(), 'revoked memory editor must close')
  assert(vm.runInContext('retired && !snapshot && !drafts.size && !content.childElementCount', s.child.context))
  assert(!JSON.stringify([s.prompts, s.checks, s.messages]).includes('PRIVATE'))
  s.unchanged()
}

for (const popup of [true, false]) {
  const kind = popup ? 'popup' : 'inline'
  test(kind + ' node and memory must both approve the same request', async t => {
    const s = await pair(t, popup)
    s.nodeQuestion = calls => {
      if (calls === 2) { s.title.value = 'Later node'; s.form.input() }
      if (calls === 3) s.child.edit('Later memory')
      return calls === 1 ? 0 : 1
    }
    for (let i = 1; i <= 3; i++) {
      await s.go('products')
      assert.equal(s.calls(), i)
      assert.equal(s.mounted(), 'agent-center')
      assert.deepEqual(s.persisted, [])
      assert.equal(s.child.field().value, i === 3 ? 'Later memory' : 'PRIVATE')
      assert.equal(s.title.value, i >= 2 ? 'Later node' : 'Node draft')
    }
    await s.go('products')
    assert.equal(s.calls(), 4)
    assert.equal(s.prompts.length, 4)
    assert.deepEqual(s.persisted, ['products'])
    assertRetired(s)
  })

  for (const action of ['edit', 'revert', 'clean-to-dirty', 'save', 'replacement', 'new-form']) {
    test(kind + ' rejects ' + action + ' during the last memory verification', async t => {
      const s = await pair(t, popup)
      if (action === 'clean-to-dirty') s.title.value = s.title.defaultValue
      const waiting = Promise.withResolvers(), resume = Promise.withResolvers()
      // Hold only the final check, after both ordinary questions have resolved.
      const prepare = s.app[memoryChannel]
      s.app[memoryChannel] = (event, version, recheck) => {
        if (recheck) s.verify = () => { waiting.resolve(true); return resume.promise }
        return prepare(event, version, recheck)
      }
      const pending = s.go('products')
      assert(await Promise.race([waiting.promise, pending.then(() => false)]))
      assert.equal(s.calls(), action === 'clean-to-dirty' ? 0 : 1)
      assert.equal(s.prompts.length, 1)
      if (action === 'save') s.submit.disabled = true
      else if (action === 'new-form') {
        const replacement = { ...s.form, workflowEditVersion: undefined }
        s.editor.querySelector = () => replacement
      }
      else if (action === 'replacement') s.guest.mainFrame = { ...s.guest.mainFrame }
      else {
        s.title.value = 'Later node'
        s.form.input?.()
        if (action === 'revert') { s.title.value = 'Node draft'; s.form.input() }
      }
      resume.resolve(true)
      await pending
      t.diagnostic(JSON.stringify({ kind, action, activated: s.ctx.activeScene, recorded: s.persisted.length }))
      assert.equal(s.mounted(), 'agent-center', 'late node state invalidates the prior discard')
      assert.deepEqual(s.persisted, [])
      assert.equal(s.child.field().value, 'PRIVATE')
      s.unchanged()
      s.submit.disabled = false
      s.app[memoryChannel] = prepare
      s.verify = undefined
      await s.go('customers')
      assert.deepEqual(s.persisted, ['customers'])
      assertRetired(s)
    })
  }

  test(kind + ' second destination needs fresh answers, then stay and retry', async t => {
    const s = await pair(t, popup)
    s.nodeQuestion = calls => {
      if (calls === 1) void s.go('customers')
      return calls === 2 ? 0 : 1
    }
    await s.go('products')
    assert.equal(s.calls(), 2)
    assert.equal(s.prompts.length, 2)
    assert.deepEqual(s.persisted, [])
    assert.equal(s.child.field().value, 'PRIVATE')
    assert.equal(s.mounted(), 'agent-center')
    await s.go('customers')
    assert.deepEqual(s.persisted, ['customers'])
    assertRetired(s)
  })

  for (const response of [0, 1]) {
    test(kind + ' revoked scope during node question, response ' + response, async t => {
      const s = await pair(t, popup)
      s.nodeQuestion = () => { s.current = false; return response }
      await s.go('products')
      assert.equal(s.calls(), 1)
      assert.deepEqual(s.persisted, [])
      assertRetired(s)
    })
  }

  test(kind + ' forced logout destroys memory before the delayed node reply', async t => {
    const s = await pair(t, popup)
    const shown = Promise.withResolvers(), reply = Promise.withResolvers()
    s.nodeQuestion = () => { shown.resolve(true); return reply.promise }
    const pending = s.go('products')
    assert(await Promise.race([shown.promise, pending.then(() => false)]))
    s.live = false
    s.ctx.lifecycle.abort()
    s.ctx.forceClose()
    s.ctx.panels.clear()
    assertRetired(s)
    reply.resolve(1)
    await pending
    assert.deepEqual(s.persisted, [])
    assertRetired(s)
  })
}

test('a replacement window during node approval invalidates even an identical draft counter', async t => {
  const s = await fixture(t, 'agent-center')
  const original = s.child
  original.edit('PRIVATE')
  s.response = 1
  s.workflow = async () => {
    s.ctx.forceClose()
    const other = await s.open()
    other.edit('Replacement')
    return 'ok'
  }
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'agent-center')
  assert(original.isDestroyed())
  assert.equal(s.child.field().value, 'Replacement')
  assert.deepEqual(s.persisted, [])
  s.unchanged()
})

test('an obsolete state inspection cannot ask for the wrong target', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  const read = s.child.webContents.executeJavaScript
  s.child.webContents.executeJavaScript = async code => {
    s.child.webContents.executeJavaScript = read
    void s.go('customers')
    return read(code)
  }
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  assert.equal(s.prompts.length, 0)
  assert.equal(s.child.field().value, 'PRIVATE')
  s.unchanged()
})

test('session loss during the question retires the child instead of resuming it', async t => {
  const s = await fixture(t)
  s.child.edit('PRIVATE')
  s.during = () => { s.live = false }
  await s.go('products')
  assert.equal(s.ctx.activeScene, 'customers')
  assert(s.child.isDestroyed())
  assert(!s.child.focused)
  assert.deepEqual(s.persisted, [])
  s.unchanged()
})

test('editing memory while the last node read is delayed cancels the departure', async t => {
  const s = await pair(t, true)
  const read = s.guest.executeJavaScript
  const prepare = s.app[memoryChannel]
  let fired = false
  s.app[memoryChannel] = (event, version, recheck) => {
    if (recheck) s.guest.executeJavaScript = async code => {
      const state = await read(code)
      await tick()
      fired = true
      s.child.edit('Later memory')
      return state
    }
    return prepare(event, version, recheck)
  }
  await s.go('products')
  assert(fired, 'missing final node check')
  assert.deepEqual(s.persisted, [], 'late memory input must veto node approval')
  assert.equal(s.child.field().value, 'Later memory')
  s.unchanged()
})

test('a second switch during the recheck cannot reuse either approval', async t => {
  const s = await pair(t, false)
  const prepare = s.app[memoryChannel]
  let changed = false
  s.app[memoryChannel] = (event, version, recheck) => {
    if (recheck && !changed) {
      changed = true
      s.response = 0
      void s.go('customers')
    }
    return prepare(event, version, recheck)
  }
  await s.go('products')
  assert(changed)
  assert.deepEqual(s.persisted, [])
  assert.equal(s.mounted(), 'agent-center')
  assert.equal(s.calls(), 1)
  assert.equal(s.prompts.length, 2)
  assert.equal(s.child.field().value, 'PRIVATE')
  s.unchanged()
})

test('unrelated guests are never probed and an unavailable editor cannot approve', async t => {
  const s = await pair(t, true)
  let probes = 0
  const views = s.ctx.win.contentView.children
  for (const url of ['dsh-app://app/', 'https://fixture.invalid/enterprise/workbench/panes/customers/',
    s.guest.mainFrame.url + '&extra=1', 'file:///workbench-memory.html']) {
    views.push({ webContents: { mainFrame: { url }, executeJavaScript() { probes++ } } })
  }
  const prepare = s.app[memoryChannel]
  s.app[memoryChannel] = (event, version, recheck) => {
    if (recheck) s.guest.executeJavaScript = async () => null
    return prepare(event, version, recheck)
  }
  await s.go('products')
  assert.equal(probes, 0)
  assert.equal(s.mounted(), 'agent-center', 'unknown final state cannot discard')
  s.unchanged()
})

// The generated scene queue owns activation, teardown and remount. Use real
// folder reads and the local companion. Only the dialog, IPC and DOM are modeled.
const domModule = process.env.TRADELOOM_DOM_MODULE
const previewTest = (name, handler) => test('preview + draft: ' + name, { skip: !domModule, timeout: 12000 }, handler)

async function companion(t, popup = true) {
  const s = await pair(t, popup)
  const scene = 'agent-center'
  const { JSDOM } = require(domModule)
  const { window } = new JSDOM('', { runScripts: 'outside-only' })
  const { document } = window
  const dir = fs.mkdtempSync(path.join(tmpdir(), 'draft-preview-'))
  const names = ['A.md', 'B.md']
  const write = (name, text) => fs.writeFileSync(path.join(dir, name), text)
  for (const name of names) write(name, 'Text ' + name)
  const calls = [], disposers = [], removals = []
  let gate, receive
  const rejected = []
  const pause = async op => {
    if (gate?.op !== op) return
    const pending = gate
    gate = undefined
    pending.started.resolve()
    await pending.release.promise
  }
  const files = s.ctx.localFiles = require('../enterprise-dsh/local-files.cjs').createLocalFiles({
    scenes: [{ id: scene }], win: { isFocused: () => true },
    platform: { dialog: { showOpenDialog: async () => ({ canceled: false, filePaths: [dir] }) } },
    authorize: async () => { await pause('authorize'); return s.current && s.live },
    localSender: event => event.senderFrame === s.ctx.contents.mainFrame && s.live,
  })
  files.activate(s.ctx.activeScene)
  s.app['enterprise-dsh:local-files'] = async (event, id, request) => {
    const op = request.operation
    assert(['current', 'pick', 'preview', 'resume', 'return-list'].includes(op), op)
    assert.equal(id, scene)
    assert.deepEqual(Object.keys(request).sort(), ['preview', 'resume', 'return-list'].includes(op)
      ? ['id', 'operation'] : ['operation'])
    calls.push(op)
    const result = await files.request(event, id, request).catch(error => { rejected.push(op); throw error })
    await pause(op)
    // A metadata-only component stub, no PDF bytes or renderer.
    if (s.component && result?.name === 'A.md' && op === 'preview') {
      return { ...result, preview: { type: 'application/pdf', data: null } }
    }
    return structuredClone(result)
  }
  window.enterprisePanelRenderers = {}
  window.enterpriseWorkbench = {
    localFiles: s.shell.window.enterpriseWorkbench.localFiles,
    onWorkflowFolderChanged: () => noop,
    onWorkflowNodeFile(fn) { receive = fn; return noop },
  }
  window.eval(read('local-files-ui.js'))
  const panes = s.shell.data.scenes.find(item => item.id === scene).panels
  panes.push({ hostPanelId: 'files' }, { hostPanelId: 'preview' })
  const mount = s.shell.makePanel = panel => {
    assert.equal(panel.sceneId, scene)
    const root = document.createElement('main')
    document.body.append(root)
    disposers.push(window.enterprisePanelRenderers['enterprise-local-files'](panel, root))
  }
  const unmount = s.shell.clearScene = reason => {
    if (disposers.length) removals.push(reason)
    for (const dispose of disposers.splice(0)) dispose(reason)
    document.body.replaceChildren()
  }
  t.after(() => {
    gate?.release.resolve()
    unmount('discard')
    window.close()
    for (const name of names) fs.unlinkSync(path.join(dir, name))
    fs.rmdirSync(dir)
  })
  for (const pane of panes) mount({ ...pane, sceneId: scene })
  const q = selector => document.querySelector('[data-directory-view="preview"] ' + selector)
  const text = () => q('pre')?.textContent
  const row = name => document.querySelector('.tl-workflow-directory-row[title="' + name + '"]')
  const button = name => [...document.querySelectorAll('button')].find(b =>
    b.textContent === name || b.getAttribute('aria-label') === name)
  const click = name => {
    const target = row(name) || button(name)
    assert(target && !target.disabled, 'enabled: ' + name)
    target.click()
  }
  async function wait(predicate, name) {
    for (let i = 0; i < 400; i++) {
      if (predicate()) return
      await new Promise(resolve => setTimeout(resolve, 5))
    }
    assert.fail(name)
  }
  const idle = () => wait(() => {
    const body = document.querySelector('[data-directory-view="files"] .tl-workflow-directory-body')
    return body && !body.directoryBusy && !document.querySelector('.tl-workflow-directory-row:disabled') &&
      !button('选择文件夹')?.disabled && !q('.tl-workflow-directory-path[role=status]')
  }, 'preview settlement')
  const act = async name => {
    const before = calls.length
    click(name)
    await wait(() => calls.length > before, 'request: ' + name)
    await idle()
  }
  const hold = (op = 'preview') => {
    assert(!gate)
    const pending = gate = { op, started: Promise.withResolvers(), release: Promise.withResolvers() }
    t.after(() => pending.release.resolve())
    return { started: pending.started.promise, release: () => pending.release.resolve() }
  }
  await idle()
  await act('选择文件夹')
  return Object.assign(s, { text, q, rejected, callsToFiles: calls, removals, button, click, idle, act, hold, window, write,
    associate: () => receive(scene, { id: 'canvas', revision: '1', index: 0, title: 'Fixture node' }),
    async back() { await s.go(scene); await idle(); assert.equal(s.mounted(), scene) },
    stillEditing() {
      assert.equal(s.mounted(), scene)
      assert.equal(s.ctx.activeScene, scene)
      assert.equal(s.child.field().value, 'PRIVATE')
      assert.equal(s.title.value, 'Node draft')
      assert.deepEqual(removals, [])
      assert.deepEqual(s.persisted, [])
      s.unchanged()
    },
  })
}

previewTest('file replacement while memory Stay is pending keeps both drafts', async t => {
  const s = await companion(t)
  await s.act('A.md')
  assert.equal(s.text(), 'Text A.md')
  const held = s.hold()
  s.click('A.md')
  await held.started
  s.click('B.md')
  s.response = 0
  s.during = async () => {
    held.release()
    await s.idle()
    assert.equal(s.text(), 'Text B.md')
  }
  await s.go('products')
  assert.equal(s.prompts.length, 1)
  assert.equal(s.calls(), 0)
  assert.equal(s.text(), 'Text B.md')
  s.stillEditing()
})

previewTest('inline node Cancel preserves selection, explicit close never auto-restores', async t => {
  const s = await companion(t, false)
  await s.act('A.md')
  s.nodeQuestion = () => 0
  await s.go('products')
  assert.equal(s.calls(), 1)
  assert.equal(s.text(), 'Text A.md')
  s.stillEditing()
  s.click('关闭预览')
  assert.equal(s.text(), undefined)
  s.nodeQuestion = () => 1
  await s.go('products')
  assert.deepEqual(s.removals, ['scene-change'])
  assertRetired(s)
  await s.back()
  assert.equal(s.text(), undefined)
  assert(!s.button('继续上次预览'))
  assert(!s.callsToFiles.includes('return-list'))
  await s.act('A.md')
  assert.equal(s.text(), 'Text A.md')
  assert.equal((await s.open()).field().value, 'Saved')
})

previewTest('memory Save blocks departure, then restores just the confirmed edit and offers resume', async t => {
  const s = await companion(t)
  await s.act('B.md')
  const save = Promise.withResolvers()
  const update = s.child.api.update
  s.child.api.update = async (...args) => { await save.promise; return update(...args) }
  s.child.submit()
  await s.go('products')
  assert.equal(s.prompts.length, 0)
  assert.match(s.messages.at(-1), /读写/)
  assert.equal(s.text(), 'Text B.md')
  s.stillEditing()
  save.resolve()
  await tick()
  await s.child.operation
  await tick()
  assert.equal(s.writes, 1)
  assert.equal(JSON.parse(s.disk()).scenes[0].handoff.previous, 'PRIVATE')
  assert(!/Text [AB]\.md|Node draft/.test(s.disk()))
  await s.go('products')
  assert.equal(s.prompts.length, 0)
  assert.equal(s.calls(), 1)
  assert.equal(s.mounted(), 'products')
  assert(s.child.isDestroyed())
  await s.back()
  assert.equal(s.text(), undefined)
  await s.act('继续上次预览')
  assert.equal(s.text(), 'Text B.md')
  assert.deepEqual(s.callsToFiles.slice(-2), ['return-list', 'resume'])
  assert.equal((await s.open()).field().value, 'PRIVATE')
  assert.equal(s.writes, 1)
})

previewTest('late read after explicit close cannot re-open or discard a draft', async t => {
  const s = await companion(t)
  const held = s.hold()
  s.click('A.md')
  await held.started
  s.click('关闭预览')
  held.release()
  await s.idle()
  assert.equal(s.text(), undefined)
  s.response = 0
  await s.go('products')
  s.stillEditing()
  await s.act('B.md')
  assert.equal(s.text(), 'Text B.md')
})

previewTest('late preview reply from a disposed scene cannot repaint a new mount', async t => {
  const s = await companion(t)
  const held = s.hold()
  s.click('A.md')
  await held.started
  await s.go('products')
  assertRetired(s)
  assert.deepEqual(s.removals, ['scene-change'])
  await s.back()
  assert(!s.button('继续上次预览'))
  await s.act('B.md')
  held.release()
  await tick()
  await s.idle()
  assert.equal(s.text(), 'Text B.md')
  assert.equal((await s.open()).field().value, 'Saved')
  s.unchanged()
})

previewTest('only an unchanged completed preview is resumable after both approvals', async t => {
  const s = await companion(t)
  await s.act('A.md')
  await s.go('products')
  assertRetired(s)
  s.write('A.md', 'Replacement contents are different')
  await s.back()
  assert.equal(s.text(), undefined)
  assert(!s.button('继续上次预览'))
  assert(s.callsToFiles.includes('return-list'))
  await s.act('A.md')
  assert.equal(s.text(), 'Replacement contents are different')
  assert.equal((await s.open()).field().value, 'Saved')
})

previewTest('customer component failure stays separate from file association and draft consent', async t => {
  const s = await companion(t)
  s.component = true
  s.window.TradeLoomPdfPreviewReady = Promise.resolve({})
  await s.act('A.md')
  await tick()
  assert.match(s.q('.tl-pdf-preview-host')?.textContent || '', /组件加载失败/, 'customer failure feedback')
  s.associate()
  await s.act('关联此文件')
  assert.match(s.window.document.body.textContent, /仅关联文件版本 · 内容需核验/)
  s.response = 0
  await s.go('products')
  s.stillEditing()
  await s.act('B.md')
  assert.equal(s.text(), 'Text B.md')
})

for (const popup of [true, false]) {
  previewTest((popup ? 'popup' : 'inline') + ' edit as a late preview arrives vetoes stale discard', async t => {
    const s = await companion(t, popup)
    const held = s.hold()
    s.click('A.md')
    await held.started
    const prepare = s.app[memoryChannel]
    s.app[memoryChannel] = (event, version, recheck) => {
      if (recheck) s.verify = async () => {
        held.release()
        await s.idle()
        assert.equal(s.text(), 'Text A.md')
        s.title.value = 'Late node'
        s.form.input()
        return true
      }
      return prepare(event, version, recheck)
    }
    await s.go('products')
    t.diagnostic(JSON.stringify({ popup, mounted: s.mounted(), removed: s.removals.length }))
    assert.equal(s.mounted(), 'agent-center', 'stale discard after late preview')
    assert.equal(s.title.value, 'Late node')
    assert.equal(s.child.field().value, 'PRIVATE')
    assert.equal(s.text(), 'Text A.md')
    assert.deepEqual(s.persisted, [])
    assert.deepEqual(s.removals, [])
    s.unchanged()
  })
}

// Execute the real popup script. Only the canvas reply and window close are
// synthetic. Never send a test edit to an actual account or service.
function popupEditor(s) {
  const source = path.resolve(__dirname, '../../../enterprise_portal/static/enterprise_portal/workbench-workflow-node-editor.js')
  const listeners = {}, outgoing = []
  const origin = s.ctx.base
  const button = () => ({ disabled: false, addEventListener(name, fn) { this[name] = fn } })
  const cancel = button(), message = {}
  const controls = { '[type=submit]': s.submit, '[data-node-cancel]': cancel,
    '[data-remove-node]': button(), '[data-editor-message]': message }
  Object.assign(s.title, { focus: noop, select: noop })
  s.editor.dataset = { node: '0', revision: '1' }
  s.form.querySelector = selector => controls[selector]
  const opener = { postMessage(data, target) {
    assert.equal(target, origin)
    assert.equal(data.type, 'workflow-node-change')
    assert.equal(data.change, 'rename')
    assert.equal(data.title, 'Node draft')
    assert(!JSON.stringify(data).includes('Text '))
    outgoing.push(data.change)
  } }
  const window = {
    opener, addEventListener(name, fn) { listeners[name] = fn },
    close() {
      window.closed = true
      s.panel.nodeEditor = undefined
      const url = origin + s.ctx.originalPaneRoutes.workflowCanvas
      const canvas = { mainFrame: { url }, isDestroyed: () => false, getURL: () => url,
        executeJavaScript: async code => vm.runInNewContext(code, {
          location: { href: url }, document: { querySelector: () => ({ querySelector: () => ({ open: false }) }) },
        }) }
      s.panel.view = { webContents: canvas }
      s.ctx.win.getChildWindows = () => [s.child]
      s.ctx.win.contentView.children = [s.panel.view]
    },
  }
  vm.runInNewContext(fs.readFileSync(source, 'utf8'), {
    document: { querySelector: () => s.editor }, window, location: { origin },
  })
  return { window, outgoing, message, cancel: () => cancel.click(), save: () => s.form.submit({ preventDefault: noop }),
    reply: (saved, revision = '1') => listeners.message({ source: opener, origin,
      data: { type: 'workflow-node-result', index: 0, revision, saved, error: 'retry' } }) }
}

previewTest('popup Save blocks departure across a file switch until the matching reply', async t => {
  const s = await companion(t)
  const node = popupEditor(s)
  await s.act('A.md')
  node.save()
  assert(s.submit.disabled && s.title.readOnly)
  await s.act('B.md')
  await s.go('products')
  assert.match(s.messages.at(-1), /节点保存/)
  s.stillEditing()
  assert.equal(s.calls(), 0)
  assert.equal(s.text(), 'Text B.md')
  node.reply(true, '2')
  assert(!node.window.closed && s.submit.disabled)
  node.reply(true)
  assert(node.window.closed)
  assert.deepEqual(node.outgoing, ['rename'])
  s.response = 0
  await s.go('products')
  assert.equal(s.mounted(), 'agent-center')
  assert.equal(s.child.field().value, 'PRIVATE')
  s.response = 1
  await s.go('products')
  assertRetired(s)
  await s.back()
  await s.act('继续上次预览')
  assert.equal(s.text(), 'Text B.md')
  assert.equal((await s.open()).field().value, 'Saved')
})

previewTest('failed popup Save keeps edits, popup Cancel leaves memory and preview alone', async t => {
  const s = await companion(t)
  const node = popupEditor(s)
  await s.act('A.md')
  node.save()
  node.reply(false)
  assert.equal(node.message.textContent, 'retry')
  assert(!s.submit.disabled && !node.window.closed)
  s.nodeQuestion = () => 0
  await s.go('products')
  assert.equal(s.calls(), 1)
  s.stillEditing()
  node.cancel()
  assert(node.window.closed)
  assert.deepEqual(node.outgoing, ['rename'])
  assert.equal(s.text(), 'Text A.md')
  s.response = 0
  await s.go('products')
  assert.equal(s.child.field().value, 'PRIVATE')
  assert.equal(s.calls(), 1)
  s.unchanged()
})

previewTest('explicit memory close and reopen invalidate pending node approval', async t => {
  const s = await companion(t, false)
  await s.act('A.md')
  const old = s.child
  s.nodeQuestion = async () => {
    old.destroy()
    await s.open()
    return 1
  }
  await s.go('products')
  assert(old.isDestroyed() && !s.child.isDestroyed())
  assert.equal(s.child.field().value, 'Saved')
  assert.equal(s.title.value, 'Node draft')
  assert.equal(s.text(), 'Text A.md')
  assert.deepEqual(s.persisted, [])
  assert.deepEqual(s.removals, [])
  s.unchanged()
})

previewTest('closing a delayed resume requires deliberate reselection', async t => {
  const s = await companion(t)
  await s.act('A.md')
  await s.go('products')
  await s.back()
  const held = s.hold('resume')
  s.click('继续上次预览')
  await held.started
  s.click('关闭预览')
  held.release()
  await s.idle()
  assert.equal(s.text(), undefined)
  assert(!s.button('继续上次预览'))
  await s.act('B.md')
  assert.equal(s.text(), 'Text B.md')
  assert.equal((await s.open()).field().value, 'Saved')
  s.unchanged()
})

previewTest('two destinations during delayed preview need fresh draft approval', async t => {
  const s = await companion(t)
  const held = s.hold()
  s.click('A.md')
  await held.started
  s.nodeQuestion = async () => {
    void s.go('customers')
    held.release()
    await s.idle()
    s.response = 0
    return 1
  }
  await s.go('products')
  assert.equal(s.prompts.length, 2)
  assert.equal(s.calls(), 1)
  assert.equal(s.text(), 'Text A.md')
  s.stillEditing()
  s.nodeQuestion = () => 1
  s.response = 1
  await s.go('customers')
  assert.deepEqual(s.persisted, ['customers'])
  assertRetired(s)
})

previewTest('host rejects a read authorized after leaving and returning to the same scene', async t => {
  const s = await companion(t, false)
  const held = s.hold('authorize')
  s.click('A.md')
  await held.started
  await s.go('products')
  assertRetired(s)
  await s.back()
  await s.act('B.md')
  held.release()
  await tick()
  assert.deepEqual(s.rejected, ['preview'])
  assert.equal(s.text(), 'Text B.md')
  assert.equal((await s.open()).field().value, 'Saved')
  s.unchanged()
})

previewTest('closing the preview during a node question leaves both live drafts when cancelled', async t => {
  const s = await companion(t)
  await s.act('A.md')
  s.nodeQuestion = () => {
    s.click('关闭预览')
    return 0
  }
  await s.go('products')
  assert.equal(s.calls(), 1)
  assert.equal(s.text(), undefined)
  s.stillEditing()
  await s.act('B.md')
  assert.equal(s.text(), 'Text B.md')
  s.stillEditing()
})

// Exercise the memory footer and the selected file independently. A successful
// preview or an explicit Close does not confirm a memory edit.
function memoryDisplay(s, value, draft, feedback) {
  const read = code => vm.runInContext(code, s.child.context)
  assert.equal(s.child.field().value, value)
  assert.equal(read("content.querySelector('h2').textContent"), draft ? '交接草稿（未保存）' : '当前交接')
  assert.equal(read("document.querySelector('#scene').textContent.includes('草稿未保存')"), draft)
  assert.match(read('status.textContent'), feedback)
}

function previewSource(s, name) {
  const rows = s.window.document.querySelectorAll('.tl-workflow-directory-row[aria-current="true"]')
  assert.deepEqual(Array.from(rows, row => row.title), name ? [name] : [])
  const title = s.q('.tl-workflow-directory-path')
  if (name) {
    assert.equal(title.textContent, name)
    assert(path.isAbsolute(title.title))
    assert.equal(path.basename(title.title), name)
  } else {
    assert.doesNotMatch(title.textContent, /[AB]\.md/)
    assert.equal(s.text(), undefined)
  }
}

previewTest('correction stays unconfirmed across a failed preview, pending close and memory Stay', async t => {
  const s = await companion(t)
  s.child.edit('Correction pending')
  const field = s.child.field()
  s.component = true
  s.window.TradeLoomPdfPreviewReady = Promise.resolve({})
  await s.act('A.md')
  await tick()
  assert.match(s.q('.tl-pdf-preview-host').textContent, /组件加载失败/)
  previewSource(s, 'A.md')
  memoryDisplay(s, 'Correction pending', true, /^$/)
  const read = s.hold()
  s.click('B.md')
  await read.started
  assert.match(s.q('.tl-workflow-directory-path[role=status]').textContent, /B\.md/)
  s.click('关闭预览')
  read.release()
  await s.idle()
  previewSource(s)
  assert.equal(s.q('.tl-pdf-preview-host'), null)
  assert.equal(s.prompts.length, 0)
  s.unchanged()
  assert(!s.child.focused)
  s.response = 0
  await s.go('products')
  assert.equal(s.child.focused, true)
  assert.equal(s.child.field(), field)
  assert.equal(s.calls(), 0)
  assert.deepEqual(s.persisted, [])
  memoryDisplay(s, 'Correction pending', true, /^$/)
  s.unchanged()
})

previewTest('an explicit correction survives two reopens, late preview and a separate discarded edit do not', async t => {
  const s = await companion(t, false)
  await s.act('B.md')
  const row = s.window.document.querySelector('.tl-workflow-directory-row[title="B.md"]')
  row.focus()
  const focus = s.hold('current')
  s.window.dispatchEvent(new s.window.Event('focus'))
  await focus.started
  focus.release()
  await tick()
  assert.equal(s.window.document.activeElement, row)
  previewSource(s, 'B.md')
  s.child.edit('Confirmed correction')
  s.child.submit()
  assert.equal((await s.child.operation).ok, true)
  await tick()
  memoryDisplay(s, 'Confirmed correction', false, /^已保存。$/)
  const committed = s.disk()
  const scene = JSON.parse(committed).scenes[0]
  assert.equal(scene.handoff.previous, 'Confirmed correction')
  assert.equal(scene.archive.at(-1).handoff.previous, 'Saved')
  assert.doesNotMatch(committed, /Text [AB]\.md|Node draft/)
  const late = s.hold()
  s.click('A.md')
  await late.started
  await s.go('products')
  assert.equal(s.prompts.length, 0)
  await s.back()
  await s.open()
  memoryDisplay(s, 'Confirmed correction', false, /^$/)
  await s.act('B.md')
  late.release()
  await tick()
  await s.idle()
  previewSource(s, 'B.md')
  assert.equal(s.text(), 'Text B.md')
  s.child.edit('Unconfirmed second edit')
  s.click('关闭预览')
  assert.equal(s.text(), undefined)
  // The completed row remains a list selection only. The open source is cleared.
  assert.equal(s.window.document.querySelector('.tl-workflow-directory-row[aria-current="true"]').title, 'B.md')
  assert.doesNotMatch(s.q('.tl-workflow-directory-path').textContent, /B\.md/)
  memoryDisplay(s, 'Unconfirmed second edit', true, /^$/)
  assert.equal(s.disk(), committed)
  s.response = 1
  await s.go('products')
  assert.equal(s.prompts.length, 1)
  assert(s.child.isDestroyed())
  await s.back()
  await s.open()
  memoryDisplay(s, 'Confirmed correction', false, /^$/)
  previewSource(s)
  assert(!s.button('继续上次预览'))
  assert.equal(s.writes, 1)
  assert.equal(s.disk(), committed)
})

previewTest('a conflict warning survives source replacement and cannot approve a memory correction', async t => {
  const s = await companion(t)
  const scope = await s.ctx.nativeAccount.resolveMemoryScope()
  const store = require('../enterprise-dsh/workbench-memory.cjs').createWorkbenchMemoryStore(scope.profileRoot, {
    authorize: () => s.current && s.live,
  })
  const identity = { owner: scope.identity, title: 'Same' }
  const base = await store.snapshot('agent-center', identity)
  s.child.edit('Unapproved correction')
  await store.update('agent-center', base.revision, { type: 'save-handoff', previous: 'Newer save' }, identity)
  const newer = s.disk()
  s.child.submit()
  assert.equal((await s.child.operation).code, 'MEMORY_STALE')
  await tick()
  await s.act('A.md')
  await s.act('B.md')
  previewSource(s, 'B.md')
  memoryDisplay(s, 'Unapproved correction', true, /在别处更新/)
  s.click('关闭预览')
  s.child.tab('记忆概览')
  assert.equal(vm.runInContext("content.querySelector('h2').textContent", s.child.context), '上次读取的交接')
  s.child.tab('场景交接')
  memoryDisplay(s, 'Unapproved correction', true, /在别处更新/)
  assert.equal(s.disk(), newer)
  assert.equal(s.writes, 1)
  await s.go('products')
  assert.equal(s.prompts.length, 1)
  await s.back()
  await s.open()
  memoryDisplay(s, 'Newer save', false, /^$/)
  assert.equal(s.disk(), newer)
  assert.equal(s.writes, 1)
})

async function pendingMemoryDismissal(t) {
  const s = await fixture(t, 'products', true, true)
  s.child.edit('PRIVATE')
  const shown = Promise.withResolvers(), answer = Promise.withResolvers()
  s.during = options => { shown.resolve(options); return answer.promise }
  const move = s.go('agent-center')
  s.question = await Promise.race([shown.promise, move.then(() => null)])
  assert(s.question && !s.question.signal.aborted)
  assert.equal(s.question.defaultId, 0)
  assert.equal(s.question.cancelId, 0)
  s.finish = async failed => {
    if (failed) answer.reject(new Error('Question closed'))
    else answer.resolve() // normal Stay
    await move
    assert.equal(s.mounted(), 'products')
    assert.deepEqual(s.activations, ['products'])
    assert.deepEqual(s.persisted, [])
    assert.deepEqual(s.choices, ['memory'])
    assert.equal(s.prompts.length, 1)
    s.unchanged()
  }
  return s
}

for (const failed of [false, true]) {
  test('memory dismissal preserves an authorized edit, rejected=' + failed, async t => {
    const s = await pendingMemoryDismissal(t)
    await s.finish(failed)
    assert(!s.child.isDestroyed() && !s.question.signal.aborted)
    assert.equal(s.child.field().value, 'PRIVATE')
    if (failed) {
      assert(!s.child.focused)
      assert.equal(s.checks.length, 1, 'a failed question needs no second draft read')
      assert.match(s.messages.at(-1), /无法核对工作台记忆草稿/)
    } else assert(s.child.focused)
  })

  test('memory dismissal rechecks owner policy before returning, rejected=' + failed, async t => {
    const s = await pendingMemoryDismissal(t)
    s.role = 'member'
    s.policyRevision = 'member-revision'
    await s.finish(failed)
    assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed', 'owner policy was not rechecked')
    assert(s.win.isDestroyed() && s.question.signal.aborted)
    assertRetired(s)
  })
}

test('memory dismissal retires a changed account revision with local ownership intact', async t => {
  const s = await pendingMemoryDismissal(t)
  s.policyRevision = 'other-account-revision'
  await s.finish(true)
  assert(s.owned)
  assertRetired(s)
  assert(s.question.signal.aborted)
  assert.equal(s.win.enterpriseWorkbenchCloseReason, 'authorization-changed')
})

test('memory dismissal cannot close a replacement editor on a late rejection', async t => {
  const s = await pendingMemoryDismissal(t)
  const old = s.child
  old.destroy()
  assert(s.question.signal.aborted)
  const replacement = await s.open()
  replacement.edit('NEW DRAFT')
  await s.finish(true)
  assert.notEqual(old, replacement)
  assert(!replacement.isDestroyed() && !replacement.focused)
  assert.equal(replacement.field().value, 'NEW DRAFT')
})

test('memory dismissal bounds the scope check and retires on a late denial', async t => {
  const s = await fixture(t)
  const started = Promise.withResolvers(), decision = Promise.withResolvers()
  let expire, checks = 0
  s.child.edit('PRIVATE')
  s.during = () => {
    s.timeout = (fn, ms) => { assert.equal(ms, 2000); expire = fn }
    s.verify = () => { checks++; started.resolve(true); return decision.promise }
    throw new Error('Question closed')
  }
  const move = s.go('products')
  assert(await Promise.race([started.promise, move.then(() => false)]), 'no dismissal verification')
  expire()
  await move
  assert.equal(s.mounted(), 'customers')
  assert.equal(s.child.field().value, 'PRIVATE')
  assert(!s.child.focused)
  assert.match(s.messages.at(-1), /无法核对工作台记忆草稿/)
  assert.equal(s.checks.length, 1)
  assert.equal(checks, 1)
  assert.equal(s.prompts.length, 1)
  decision.resolve(false)
  await tick()
  assertRetired(s)
  assert.deepEqual(s.persisted, [])
})
