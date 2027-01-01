const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { createRequire } = require('node:module')
const { compileFunction, runInNewContext } = require('node:vm')
const { pathToFileURL } = require('node:url')
const { setImmediate: turn } = require('node:timers/promises')
const fs = require('node:fs')
const path = require('node:path')

// Load the real host with an installed renderer entry. The fake window never
// reads a page, so this needs neither Electron nor a temporary renderer tree.
const host = require.resolve('../enterprise-dsh/host.cjs')
const load = createRequire(host)
const entry = path.join(path.dirname(host), 'renderer', 'source-entry.html')
const shell = {}
compileFunction(fs.readFileSync(host, 'utf8'), ['module', 'require', '__dirname'], { filename: host })(
  shell, id => id === 'node:fs' ? { ...fs, existsSync: p => p === entry || fs.existsSync(p) } : load(id), path.dirname(host))
const renderer = fs.readFileSync(require.resolve('../enterprise-dsh/panel-renderers.js'), 'utf8')
const id = 'center/native-chat'

class Contents extends EventEmitter {
  focus() { assert.fail('handoff must not focus a guest') }
  mainFrame = {}
  ipc = Object.assign(new EventEmitter(), { handle(name, fn) { this[name] = fn } })
  ask(name, ...args) { return this.ipc[name]({ sender: this, senderFrame: this.mainFrame }, ...args) }
  send(...args) { this.emit(...args) }
  setWindowOpenHandler() {}
  async loadURL(url) { this.mainFrame.url = url }
  getURL() { return this.mainFrame.url }
  isDestroyed() { return this.closed === true }
  close() { this.closed = true }
}
class Window extends EventEmitter {
  focus() { assert.fail('handoff must not focus a window') }
  webContents = new Contents()
  contentView = {
    addChildView: view => { assert(!this.view); this.view = view },
    removeChildView: view => { if (this.view === view) this.view = null },
  }
  async loadFile(file, { query }) {
    const url = pathToFileURL(file)
    if (query) url.search = new URLSearchParams(query)
    this.webContents.mainFrame.url = url.href
  }
  getContentBounds() { return { width: 900, height: 620 } }
  isDestroyed() { return this.closed === true }
  destroy() { this.closed = true; this.emit('closed') }
  show() {}
}
class View {
  webContents = new Contents()
  setBounds() {}
  setVisible(value) { this.visible = value }
  async acknowledge() {
    const prefix = 'dsh-desktop:native-surface-'
    const descriptor = await this.webContents.ask(prefix + 'descriptor')
    await this.webContents.ask(prefix + 'mounted', descriptor)
  }
}

async function fixture(t) {
  const state = { signals: [], revision: 'current', allowed: true, forwarded: 0 }
  t.after(() => assert.equal(state.forwarded, 0))
  const assistantWindows = new Map()
  async function open(sceneId) {
    const win = await shell.exports.openEnterpriseWorkbench({
      BrowserWindow: Window, WebContentsView: View, origin: 'https://example.test', mode: 'personal', sceneId, assistantWindows,
      session: { async fetch() {
        await state.policy?.promise
        return { ok: true, json: async () => ({
          ui_revision: state.revision, authentication: { email_verified: true }, role: 'owner',
          configuration_conflict: false, workbench: { personal: ['products', 'records', 'orders'], server: [], agents: [] },
        }) }
      } },
      nativeAssistant: { async open({ signal }) {
        state.signals.push(signal)
        return {
          sessionId: 'role-session', bindingRevision: '1', frontendRoot: __dirname, preloadPath: __filename,
          transport: { signal, invalidateGrants() {}, forward() { state.forwarded++ } }, isCurrent: () => !signal.aborted,
          async verifyWorkflowBinding(valid) { await state.binding?.promise; return state.allowed && valid() },
        }
      } },
      sessionFromPartition: () => Object.assign(new EventEmitter(), {
        protocol: { handle() {}, unhandle() {} }, webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
        setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, async closeAllConnections() {},
      }),
    })
    t.after(() => { if (!win.isDestroyed()) win.destroy() })
    const c = win.webContents
    win.emitLocal = (name, ...args) => c.ipc.emit('enterprise-dsh:' + name, { senderFrame: c.mainFrame }, ...args)
    win.placement = action => c.ask('enterprise-dsh:assistant-placement', id, action)
    win.emitLocal('active-local-scene', 'center')
    return win
  }
  return { state, main: await open(), scene: await open('center') }
}

function mount(win) {
  let frame, slow
  const ui = { events: [] }
  const listen = name => fn => {
    win.webContents.on(name, fn)
    return () => win.webContents.off(name, fn)
  }
  const window = Object.assign(new EventTarget(), { enterpriseWorkbench: {
    onAssistantPlacement: listen('enterprise-dsh:assistant-placement'),
    onPanelUnavailable: listen('enterprise-dsh:panel-unavailable'),
    assistantPlacement: (_, action) => ui.pending?.promise ?? win.placement(action),
    placePanel: (...args) => win.emitLocal('place', args),
    removePanel: (...args) => win.emitLocal('remove', ...args),
  } })
  win.webContents.on('enterprise-dsh:assistant-placement', (surface, value) => {
    if (surface === id) ui.events.push(value)
  })
  const document = Object.assign(new EventTarget(), {
    body: {}, getElementById: () => null, querySelector: () => null, querySelectorAll: () => [],
  })
  const viewport = { closest: () => null, classList: { contains: () => false },
    querySelector: () => ({ append(button) { ui.button = button } }) }
  const content = { parentElement: viewport, isConnected: true, append(p) { ui.status = p }, replaceChildren() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 340, bottom: 250, width: 340, height: 250 }) }
  class Observer { observe() {} disconnect() {} }
  runInNewContext(renderer, {
    window, document, ResizeObserver: Observer, MutationObserver: Observer, getComputedStyle: () => ({ display: 'block' }),
    el: (_, cls, textContent) => Object.assign(new EventTarget(), {
      textContent, isConnected: true, setAttribute(key, value) { this[key] = value }, remove() { this.isConnected = false },
    }),
    requestAnimationFrame(fn) { frame = fn; return fn }, cancelAnimationFrame() { frame = undefined },
    setTimeout(fn, ms) { assert.equal(ms, 2200); slow = fn; return fn }, clearTimeout() { slow = undefined },
  })
  ui.dispose = window.enterprisePanelRenderers['enterprise-surface']({ surfaceId: id, assistantPopout: true }, content)
  ui.flush = () => { const fn = frame; frame = undefined; fn?.() }
  ui.slow = () => slow?.()
  ui.flush()
  return ui
}

for (const detached of [false, true]) {
  const previous = detached ? 'in-scene-window' : 'in-main-window'
  test('assistant replaces ' + previous + ' during reauthorization and keeps the guest hidden until acknowledgement', async t => {
    const { state, main, scene } = await fixture(t)
    const [owner, next] = detached ? [scene, main] : [main, scene]
    const first = mount(owner)
    await turn()
    await owner.view.acknowledge()
    const ui = mount(next)
    await turn()
    assert.deepEqual(ui.events, [previous])
    assert(ui.status.textContent.includes(detached ? '独立场景窗口' : '主窗口'))
    assert.equal(state.signals.length, 1)
    const stale = ui.pending = Promise.withResolvers()
    ui.dispose.refresh()
    ui.pending = undefined
    state.policy = Promise.withResolvers()
    if (detached) owner.destroy()
    else {
      owner.emitLocal('active-local-scene', 'products')
      first.dispose('scene-change')
    }
    await turn()
    assert(state.signals[0].aborted)
    assert.equal(state.signals.length, 1)
    assert.deepEqual(ui.events, [previous, 'reconnecting'])
    assert.equal(await next.placement('status'), 'reconnecting')
    stale.resolve(previous)
    ui.slow()
    await turn()
    assert.equal(ui.status.role, 'status')
    assert.equal(ui.status.textContent, '正在重新连接助手…')
    assert(ui.button.disabled)
    state.policy.resolve()
    await turn()
    assert.equal(await next.placement('refresh'), 'reconnecting')
    assert.equal(await next.placement('open'), null)
    assert.equal(state.signals.length, 2)
    assert.equal(next.view.visible, false)
    await next.view.acknowledge()
    assert.deepEqual(ui.events, [previous, 'reconnecting', 'docked'])
    assert(next.view.visible && !ui.button.disabled)
    assert.equal(ui.status.textContent, '')
  })
}

test('refused handoff reports failure until the user refreshes and verifies a new guest', async t => {
  const { state, main, scene } = await fixture(t)
  mount(scene)
  await turn()
  await scene.view.acknowledge()
  const ui = mount(main)
  scene.destroy()
  await turn()
  state.allowed = false
  await assert.rejects(main.view.acknowledge(), /binding unavailable/)
  assert(state.signals[1].aborted && !main.view)
  ui.slow()
  assert.equal(ui.status.textContent, '助手暂不可用。请刷新面板。')
  assert(ui.button.disabled)
  assert.equal(state.signals.length, 2)
  state.allowed = true
  ui.dispose.refresh()
  ui.flush()
  await turn()
  assert.equal(ui.status.textContent, '正在加载助手…')
  assert.equal(main.view.visible, false)
  await main.view.acknowledge()
  assert.equal(state.signals.length, 3)
  assert(main.view.visible && !ui.button.disabled)
  assert.equal(ui.status.textContent, '')
})

test('closing during verification discards a late acknowledgement without reporting ready', async t => {
  const { state, main, scene } = await fixture(t)
  mount(scene)
  await turn()
  await scene.view.acknowledge()
  const ui = mount(main)
  scene.destroy()
  await turn()
  state.binding = Promise.withResolvers()
  const view = main.view
  const ack = view.acknowledge()
  await turn()
  main.destroy()
  state.binding.resolve()
  await assert.rejects(ack, /binding unavailable/)
  assert(state.signals.every(signal => signal.aborted))
  assert(!view.visible && !ui.events.includes('docked'))
})
