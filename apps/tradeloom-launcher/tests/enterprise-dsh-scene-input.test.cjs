const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { compileFunction } = require('node:vm')
const { createRequire } = require('node:module')
const { pathToFileURL } = require('node:url')
const { setImmediate: turn } = require('node:timers/promises')
const path = require('node:path')
const fs = require('node:fs')

// Exercise the real scene handler, guest and keyboard routing. Supply a ready
// shortcut catalog in memory so no packaged DSH archive or profile is needed.
const dir = path.dirname(require.resolve('../enterprise-dsh/host.cjs'))
const load = createRequire(path.join(dir, 'host.cjs'))
function isolated(name, overrides) {
  const filename = path.join(dir, name)
  const mod = {}
  compileFunction(fs.readFileSync(filename, 'utf8'), ['module', 'require', '__dirname'], { filename })(
    mod, id => overrides[id] ?? load(id), dir)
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
let dotDispatch
const { openEnterpriseWorkbench } = isolated('host.cjs', {
  'node:fs': { existsSync: p => p === path.join(dir, 'renderer/source-entry.html') },
  './dot.cjs': { startDot({ dispatch }) { dotDispatch = dispatch } },
  './assistant-guest.cjs': isolated('assistant-guest.cjs', {
    './assistant-shortcuts.cjs': { attachShortcuts: opts => attachShortcuts({ ...opts, load: () => protocol }) },
  }),
})

class Contents extends EventEmitter {
  ipc = Object.assign(new EventEmitter(), { handle(name, handler) { this[name] = handler } })
  mainFrame = { send: (...args) => this.send(...args) }
  focusedFrame = this.mainFrame
  focus() {}
  isFocused() { return true } // The last focused frame may still own an already queued key.
  send(...args) { this.emit(...args) }
  setWindowOpenHandler() {}
  getURL() { return this.mainFrame.url }
  async loadURL(url) { this.mainFrame.url = url }
  isDestroyed() { return !!this.closed }
  close() { this.closed = true }
}
class Window extends EventEmitter {
  constructor() {
    super()
    Window.latest = this
  }
  isMinimized() { return !!this.minimized }
  isVisible() { return !this.hidden }
  focus() {}
  webContents = new Contents()
  views = new Set()
  contentView = { addChildView: v => this.views.add(v), removeChildView: v => this.views.delete(v) }
  async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
  getContentBounds() { return { width: 900, height: 620 } }
  show() {}
  isDestroyed() { return !!this.closed }
  destroy() { this.closed = true; this.emit('closed') }
}
class View {
  webContents = new Contents()
  setVisible(value) { this.visible = value }
  getVisible() { return this.visible }
  setBounds() {}
}

test('a distinct committed scene stops Product keyboard routing before cleanup, unlike shared Customers', async t => {
  let invalidations = 0, disconnects = 0, opens = 0, forwarded = 0
  let policyGate, bindingGate
  let editorScopeValid = true
  const win = await openEnterpriseWorkbench({
    mode: 'personal', origin: 'https://example.test', BrowserWindow: Window, WebContentsView: View,
    session: { fetch: async () => ({ ok: true, json: async () => {
      await policyGate?.promise
      return {
        ui_revision: 'current', role: 'owner', authentication: { email_verified: true }, configuration_conflict: false,
        workbench: { personal: ['products', 'customers', 'workflows'], server: [], agents: [] },
      }
    } }) },
    nativeAccount: {
      ownsSession: () => true,
      resolveMemoryScope: async () => ({
        identity: 'editor-test', profileRoot: __dirname, verify: async () => editorScopeValid,
      }),
    },
    nativeAssistant: { async open({ signal }) {
      opens++
      return { sessionId: 'product-test', bindingRevision: '1', isCurrent: () => !signal.aborted,
        frontendRoot: __dirname, preloadPath: __filename, shortcutProfile: __dirname,
        transport: { signal, invalidateGrants() { invalidations++ } },
        verifyWorkflowBinding: async valid => (await bindingGate?.promise) !== false && valid() }
    } },
    sessionFromPartition: () => Object.assign(new EventEmitter(), {
      protocol: { handle() {}, unhandle() {} }, webRequest: { onBeforeRequest() {}, onBeforeSendHeaders() {} },
      setPermissionRequestHandler() {}, setPermissionCheckHandler() {}, async closeAllConnections() { disconnects++ },
    }),
  })
  t.after(() => win.destroy())
  const send = (name, ...args) => win.webContents.ipc.emit('enterprise-dsh:' + name,
    { senderFrame: win.webContents.mainFrame }, ...args)
  const product = 'products/native-chat'
  const place = generation => send('place', [product, [0, 0, 320, 260], generation])
  send('active-local-scene', 'products')
  place(1)
  await turn()
  const [view] = win.views
  const guest = view.webContents
  const ask = (name, ...args) => guest.ipc['dsh-desktop:' + name]({ sender: guest, senderFrame: guest.mainFrame }, ...args)
  await ask('shortcuts-get', [
    { id: 'fixture.open', binding: { code: 'KeyK', modifiers: ['control'] }, conflicts: [] },
    { id: 'fixture.pair', binding: { code: 'KeyD', secondCode: 'KeyF', modifiers: ['control'] }, conflicts: [] },
  ])
  guest.on('dsh-desktop:shortcuts-input', () => forwarded++)
  function press(input = {}) {
    const prior = forwarded
    let consumed = false
    const event = { preventDefault() { consumed = true } }
    guest.emit('before-input-event', event, { type: 'keyDown', code: 'KeyK', control: true, ...input })
    return [forwarded - prior, consumed]
  }
  function down(expected, input) {
    assert.deepEqual(press(input), [Number(expected), expected], 'unexpected shortcut delivery to Product')
  }
  function up(code) {
    guest.emit('before-input-event', { preventDefault() {} }, { type: 'keyUp', code, control: true })
  }
  function key(expected, input = {}) {
    down(expected, input)
    up(input.code ?? 'KeyK')
  }
  await t.test('registered shortcuts wait for the first visible mount', () => {
    assert.equal(view.visible, false)
    key(false)
    view.getVisible = undefined
    try { key(false) } finally { delete view.getVisible }
  })
  await ask('native-surface-mounted', await ask('native-surface-descriptor'))
  key(true)
  send('active-local-scene', 'customers')
  key(true)
  assert(view.visible)
  send('active-local-scene', 'agent-center')
  key(false)
  assert(!view.visible)
  send('remove', product, 'scene-change', 1)
  assert.deepEqual([invalidations, disconnects], [1, 1])
  send('active-local-scene', 'products')
  place(2)
  key(false)
  await turn()
  assert.equal(opens, 1)
  assert(win.views.has(view) && view.visible)
  key(true)

  await t.test('IME and dead-key events never invoke a shortcut', () => {
    key(false, { isComposing: true })
    key(false, { modifiers: ['altgr'] })
    key(false, { key: 'Dead' })
    key(false)
    key(true)
  })
  await t.test('modal cover hides an already mounted role without discarding it', () => {
    send('place', [product, null, 2])
    assert(win.views.has(view) && !view.visible)
    key(false)
    place(2)
    key(true)
  })
  await t.test('a modal arriving during a rapid return keeps a verified guest inactive until revealed', async () => {
    send('active-local-scene', 'agent-center')
    send('remove', product, 'scene-change', 2)
    send('active-local-scene', 'products')
    policyGate = Promise.withResolvers()
    place(3)
    await turn()
    assert(!win.views.has(view))
    key(false)
    send('place', [product, null, 3])
    policyGate.resolve()
    await turn()
    assert(win.views.has(view) && !view.visible)
    key(false)
    place(3)
    assert(view.visible)
    key(true)
    assert.deepEqual([opens, invalidations, disconnects], [1, 2, 2])
  })
  for (const tab of [false, true]) {
    await t.test((tab ? 'inactive tab' : 'modal') + ' clears a partial shortcut even without blur', () => {
      down(false, { code: 'KeyD' })
      key(true, { code: 'KeyF' })
      up('KeyD')
      down(false, { code: 'KeyD' })
      send('place', [product, null, 3, tab])
      assert(win.views.has(view) && !view.visible)
      place(3)
      assert(view.visible)
      key(false, { code: 'KeyF' })
      up('KeyD')
      key(true)
    })
  }
  await t.test('scheduled use retains the guest but stops keyboard delivery at the scene change', async () => {
    bindingGate = Promise.withResolvers()
    const pending = dotDispatch({ role: 'product', text: '', id: 'synthetic' })
    let duringCommit
    try {
      await turn()
      key(true)
      send('active-local-scene', 'agent-center')
      duringCommit = press()
      up('KeyK')
      send('remove', product, 'scene-change', 3)
      assert(win.views.has(view) && !view.visible)
      key(false)
      assert.deepEqual([invalidations, disconnects], [2, 2])
    } finally {
      bindingGate.resolve(false)
    }
    assert.equal(await pending, 'not_sent')
    bindingGate = undefined
    assert.deepEqual([invalidations, disconnects], [3, 3])
    send('active-local-scene', 'products')
    place(4)
    await turn()
    assert(win.views.has(view) && view.visible)
    assert.equal(opens, 1)
    key(true)
    assert.deepEqual(duringCommit, [0, false], 'scheduled ownership must not route an inactive shortcut')
  })
  await t.test('a child window controls its own visibility independently of the dock', async () => {
    const placement = action => win.webContents.ipc['enterprise-dsh:assistant-placement'](
      { senderFrame: win.webContents.mainFrame }, product, action)
    function conceal(owner, minimized, hidden) {
      if (minimized) owner.minimized = hidden
      else owner.hidden = hidden
      owner.emit(minimized ? (hidden ? 'minimize' : 'restore') : (hidden ? 'hide' : 'show'))
    }
    function check(owner) {
      assert(owner.views.has(view))
      for (const minimized of [true, false]) {
        down(false, { code: 'KeyD' })
        conceal(owner, minimized, true)
        conceal(owner, minimized, false)
        key(false, { code: 'KeyF' })
        up('KeyD')
        conceal(owner, minimized, true)
        key(false)
        conceal(owner, minimized, false)
        key(true)
      }
    }
    check(win)
    assert.equal(await placement('open'), 'popped-out')
    const child = Window.latest
    assert.notEqual(child, win)
    conceal(win, true, true)
    key(true)
    check(child)
    conceal(win, true, false)
    assert.equal(await placement('return'), 'docked')
    await turn()
    assert(win.views.has(view) && view.visible)
    key(true)
    assert.equal(opens, 1)
  })
  const openEditor = () => win.webContents.ipc['enterprise-dsh:workbench-memory']({
    senderFrame: win.webContents.mainFrame,
  })
  await t.test('an expired editor blocks shortcuts until the role independently verifies', async () => {
    assert.equal(await openEditor(), true)
    const editor = Window.latest
    assert.equal(await openEditor(), true)
    assert(!editor.isDestroyed())
    key(true)
    down(false, { code: 'KeyD' })
    editorScopeValid = false
    bindingGate = Promise.withResolvers()
    try {
      assert.equal(await openEditor(), false)
      assert(editor.isDestroyed())
      key(false)
      key(false, { isComposing: true })
    } finally {
      bindingGate.resolve(true)
    }
    await turn()
    key(false, { code: 'KeyF' })
    up('KeyD')
    key(true)
    assert(win.views.has(view) && !guest.isDestroyed())
    assert.equal(opens, 1)
  })
  await t.test('a failed editor and role scope check retires the detached guest', async () => {
    editorScopeValid = true
    assert.equal(await openEditor(), true)
    const editor = Window.latest
    assert.equal(await win.webContents.ipc['enterprise-dsh:assistant-placement'](
      { senderFrame: win.webContents.mainFrame }, product, 'open'), 'popped-out')
    const child = Window.latest
    assert(child.views.has(view))
    key(true)
    editorScopeValid = false
    bindingGate = Promise.withResolvers()
    bindingGate.resolve(false)
    assert.equal(await openEditor(), false)
    await turn()
    key(false)
    assert(editor.isDestroyed() && child.isDestroyed() && guest.isDestroyed())
    assert(!win.isDestroyed())
    assert.equal(opens, 1)
  })
})
