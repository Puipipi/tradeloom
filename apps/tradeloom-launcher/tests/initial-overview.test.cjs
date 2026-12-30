'use strict'

const { test } = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { pathToFileURL } = require('node:url')
const { openEnterpriseWorkbench } = require('../enterprise-dsh/host.cjs')

const origin = 'http://127.0.0.1:27417'
const workflow = 'agent-center/business-main'
const canvas = origin + '/enterprise/workbench/panes/workflow-canvas/'
const home = origin + '/enterprise/workbench/panes/overview/'
const products = origin + '/enterprise/workbench/panes/products/'
const turn = () => new Promise(resolve => setImmediate(resolve))

class Contents extends EventEmitter {
  mainFrame = { url: '' }
  ipc = Object.assign(new EventEmitter(), { handle() {} })
  setWindowOpenHandler() {}
  getURL() { return this.mainFrame.url }
  isDestroyed() { return this.closed === true }
  close() { this.closed = true }
  async executeJavaScript() {}
  send(name, ...args) { this.emit(name, ...args) }
  commit(url, code) {
    this.mainFrame.url = url
    this.emit('did-navigate', {}, url, code, '')
    this.emit('dom-ready')
    this.emit('did-finish-load')
  }
}

class Window extends EventEmitter {
  webContents = new Contents()
  contentView = { addChildView() {}, removeChildView() {} }
  async loadFile(file) { this.webContents.mainFrame.url = pathToFileURL(file).href }
  getContentBounds() { return { width: 1150, height: 740 } }
  isDestroyed() { return this.closed === true }
  show() {}
  destroy() { this.closed = true; this.emit('closed') }
}

async function fixture(t, responses, id = 'center/business-main') {
  const views = [], signals = [], loads = []
  const personal = ['products', 'records', 'orders']
  if (id === workflow) personal.push('workflows')
  let policyReads = 0
  const session = { fetch: async url => {
    assert.equal(url, origin + '/enterprise/capabilities/?ui=1')
    if (policyReads++) {
      if (responses[0]?.policy) await responses[0].policy
      if (responses[0]?.deny) return new Response(null, { status: 403 })
      if (responses[0]?.pause) return new Response(null, { status: 503 })
    }
    return Response.json({ ui_revision: 'current', role: 'owner', configuration_conflict: false,
      authentication: { windows_local_owner: true, email_verified: false },
      workbench: { personal, server: ['console'], agents: [] } })
  } }
  class View {
    webContents = new Contents()
    constructor() {
      views.push(this)
      const guest = this.webContents
      guest.loadURL = async url => {
        this.initialBounds = this.bounds
        loads.push(url)
        const response = responses.shift()
        guest.emit('did-start-navigation', { isMainFrame: true, url }, url, false, true)
        if (response.wait) await response.wait
        if (response.fail) throw Error('network unavailable')
        if (response.redirect) {
          let blocked = false
          guest.emit('will-redirect', { url: response.redirect, preventDefault() { blocked = true } }, response.redirect)
          if (blocked) throw Error('redirect blocked')
        }
        guest.emit('did-frame-navigate', {}, products, 500, '', false)
        guest.commit(response.redirect || url, response.code ?? 200)
        if (response.finish) await response.finish
        if (response.final) guest.mainFrame.url = response.final
      }
    }
    setBounds(bounds) { this.bounds = bounds }
    setVisible(value) { this.visible = value }
  }
  const win = await openEnterpriseWorkbench({ BrowserWindow: Window, WebContentsView: View, origin, session,
    mode: 'personal', requireOwner: true, onEditionSwitch: () => false })
  assert.ok(win)
  t.after(() => { if (!win.isDestroyed()) win.destroy() })
  const shell = win.webContents
  for (const kind of ['ready', 'unavailable']) {
    shell.on('enterprise-dsh:panel-' + kind, (key, generation) => signals.push([kind, key, generation]))
  }
  const event = { senderFrame: shell.mainFrame }
  if (id === workflow) shell.ipc.emit('enterprise-dsh:active-local-scene', event, 'agent-center')
  async function place(generation, rect = [0, 0, 780, 540]) {
    shell.ipc.emit('enterprise-dsh:place', event, [id, rect, generation, false])
    await turn()
  }
  function remove(generation) { shell.ipc.emit('enterprise-dsh:remove', event, id, 'discard', generation) }
  return { id, win, views, signals, loads, place, remove, reads: () => policyReads }
}

for (const failure of [{ code: 400 }, { code: 403 }, { code: 500 }, { code: 599 },
  { redirect: products }, { redirect: products, final: home }, { final: products }, { fail: true }]) {
  test('first overview failure is unavailable until explicit retry ' + JSON.stringify(failure), async t => {
    const f = await fixture(t, [failure, {}])
    await f.place(1)
    assert.deepEqual(f.signals, [['unavailable', f.id, 1]])
    assert.equal(f.views[0].webContents.isDestroyed(), true)
    assert.equal(f.views[0].visible, false)
    assert.equal(f.win.isDestroyed(), false)
    assert.equal(f.reads(), 2)
    assert.deepEqual(f.loads, [home])
    f.remove(1)
    await f.place(2)
    assert.deepEqual(f.signals, [['unavailable', f.id, 1], ['ready', f.id, 2]])
    assert.deepEqual(f.loads, [home, home])
    assert.equal(f.views[1].visible, true)
  })
}

test('late failure from discarded overview cannot remove a replacement', async t => {
  const old = Promise.withResolvers()
  const f = await fixture(t, [{ wait: old.promise, code: 503 }, {}])
  await f.place(1)
  f.remove(1)
  await f.place(2)
  old.resolve()
  await turn()
  assert.deepEqual(f.signals, [['ready', f.id, 2]])
  assert.equal(f.views[1].visible, true)
  assert.equal(f.views[1].webContents.isDestroyed(), false)
})

test('one pending overview handed to a new generation reports only to that generation', async t => {
  const pending = Promise.withResolvers()
  const f = await fixture(t, [{ wait: pending.promise, code: 502 }])
  await f.place(1)
  await f.place(2)
  pending.resolve()
  await turn()
  assert.deepEqual(f.signals, [['unavailable', f.id, 2]])
  assert.deepEqual(f.loads, [home])
})

test('each new visible business document resumes frames without reloading or waking a hidden tab', async t => {
  const f = await fixture(t, [{}])
  const shell = f.win.webContents
  shell.ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: shell.mainFrame }, 'center')
  await f.place(1)
  const guest = f.views[0].webContents
  const writes = []
  let throttled = guest.backgroundThrottling
  assert.equal(throttled, false)
  Object.defineProperty(guest, 'backgroundThrottling', {
    get: () => throttled,
    set(value) { writes.push(value); throttled = value },
  })
  const page = origin + '/enterprise/business/automation/'
  guest.commit(page, 200)
  guest.commit(home, 200)
  guest.emit('did-navigate-in-page', {}, home + '#anchor', true)
  assert.deepEqual(writes, [false, false])
  shell.ipc.emit('enterprise-dsh:place', { senderFrame: shell.mainFrame }, [f.id, null, 1])
  assert.equal(throttled, true)
  writes.length = 0
  guest.commit(page, 200)
  assert.deepEqual(writes, [])
  await f.place(1)
  assert.equal(throttled, false)
  f.win.isMinimized = () => true
  f.win.emit('minimize')
  guest.commit(home, 200)
  assert.equal(throttled, true)
  assert.deepEqual(f.loads, [home])
  assert.deepEqual(f.signals, [['ready', f.id, 1]])
})

test('a live business anchor resumes painting without navigating or revealing other tabs', async t => {
  const f = await fixture(t, [{}])
  const shell = f.win.webContents
  const event = { senderFrame: shell.mainFrame }
  shell.ipc.emit('enterprise-dsh:active-local-scene', event, 'center')
  await f.place(1)
  const view = f.views[0]
  const guest = view.webContents
  const report = origin + '/enterprise/workbench/panes/trade-operations/?report=risks&level=1'
  guest.commit(report, 200)
  const draws = []
  let throttled = guest.backgroundThrottling
  Object.defineProperty(guest, 'backgroundThrottling', {
    get: () => throttled,
    set(value) { throttled = value; draws.push(value) },
  })
  guest.invalidate = () => draws.push('repaint')
  const funds = report + '#funds'
  const jump = (url, main = true) => guest.emit('did-navigate-in-page', {}, url, main, 23, 7)
  guest.mainFrame.url = funds
  jump(funds, false)
  jump(report + '#old')
  assert.deepEqual(draws, [])
  jump(funds)
  assert.deepEqual(draws, [false, 'repaint'])
  assert.equal(view.visible, true)
  assert.equal(guest.getURL(), funds)

  draws.length = 0
  f.win.isMinimized = () => true
  jump(funds)
  f.win.isMinimized = () => false
  f.win.isVisible = () => false
  jump(funds)
  f.win.isVisible = () => true
  view.getVisible = () => false
  jump(funds)
  view.getVisible = () => view.visible
  guest.mainFrame.url = origin + '/other/#funds'
  jump(guest.mainFrame.url)
  guest.mainFrame.url = report
  jump(report)
  assert.deepEqual(draws, [])
  shell.ipc.emit('enterprise-dsh:place', event, [f.id, null, 1])
  draws.length = 0
  guest.mainFrame.url = funds
  jump(funds)
  assert.equal(view.visible, false)
  assert.deepEqual(draws, [])
  await f.place(1)
  f.remove(1)
  draws.length = 0
  jump(funds)
  assert.deepEqual(draws, [])
  assert.deepEqual(f.loads, [home])
  assert.deepEqual(f.signals, [['ready', f.id, 1]])
})

test('normal overview ignores subframe failures, later form validation and in-pane navigation', async t => {
  const f = await fixture(t, [{ final: home + '?view=current#record-new' }])
  await f.place(1)
  const guest = f.views[0].webContents
  guest.commit(home, 422)
  guest.commit(products, 200)
  await f.place(1)
  assert.deepEqual(f.signals, [['ready', f.id, 1]])
  assert.equal(guest.isDestroyed(), false)
  assert.equal(guest.getURL(), products)
  assert.deepEqual(f.loads, [home])
  assert.equal(f.reads(), 2)
})

test('unrelated initial business panels keep existing behavior', async t => {
  const f = await fixture(t, [{ code: 422 }], 'products/business-main')
  await f.place(1)
  assert.deepEqual(f.signals, [['ready', f.id, 1]])
  assert.deepEqual(f.loads, [products])
})

test('policy denial and sign-out keep existing window-level handling', async t => {
  for (const [response, reason] of [[{ deny: true }, 'authorization-changed'],
    [{ redirect: origin + '/accounts/login/' }, 'signed-out']]) {
    const f = await fixture(t, [response])
    await f.place(1)
    assert.equal(f.win.enterpriseWorkbenchCloseReason, reason)
    assert.deepEqual(f.signals, [])
    assert.equal(f.loads.length, response.deny ? 0 : 1)
  }
})

test('desktop forecast shortcut reveals the retained form in place without starting navigation', () => {
  const path = '/enterprise/workbench/panes/trade-operations/'
  const script = require('node:fs').readFileSync(require.resolve('../enterprise-dsh/draft-preload.cjs'), 'utf8')
  function activate({ pathname = path, frame = false, absent = false, ...overrides } = {}) {
    const calls = []
    const summary = { focus: opts => calls.push(['focus', opts.preventScroll]) }
    const disclosure = {
      open: false,
      querySelector: selector => selector === 'summary' ? summary : null,
      scrollIntoView: opts => calls.push(['scroll', opts.block, opts.behavior]),
    }
    const target = { closest: selector => selector === 'details' ? disclosure : null }
    const listeners = {}
    const document = {
      getElementById: id => id === 'funds' && !absent ? target : null,
      addEventListener(type, fn) { listeners[type] = fn },
    }
    const window = {}
    window.top = frame ? {} : window
    require('node:vm').runInNewContext(script, { document, window, location: { pathname },
      require: name => { assert.equal(name, 'electron'); return { ipcRenderer: {} } } })
    const click = { button: 0, target: { closest: selector => selector === 'a[href="#funds"]' ? {} : null },
      preventDefault: () => calls.push('cancel'), ...overrides }
    listeners.click?.(click)
    return [disclosure.open, calls]
  }
  assert.deepEqual(activate(), [true, ['cancel', ['focus', true], ['scroll', 'start', 'instant']]])
  for (const input of [{ pathname: '/enterprise/other/' }, { frame: true }, { absent: true },
    { defaultPrevented: true }, { button: 1 }, { ctrlKey: true }, { metaKey: true }, { shiftKey: true },
    { altKey: true }, { target: { closest: () => null } }]) {
    assert.deepEqual(activate(input), [false, []])
  }
})

for (const committed of [false, true]) {
  test('stalled initial overview allows explicit retry, committed=' + committed, async t => {
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const pending = Promise.withResolvers()
    const f = await fixture(t, [{ wait: pending.promise }, {}])
    await f.place(1)
    const first = f.views[0].webContents
    if (committed) {
      first.mainFrame.url = home
      first.emit('did-navigate', {}, home, 200, '')
      first.emit('dom-ready')
    }
    t.mock.timers.tick(59_999)
    await f.place(2)
    assert.deepEqual(f.signals, [])
    assert.equal(Boolean(f.views[0].visible), false)
    t.mock.timers.tick(1)
    await turn()
    assert.deepEqual(f.signals, [['unavailable', f.id, 2]])
    assert.equal(first.isDestroyed(), true)
    assert.equal(f.win.isDestroyed(), false)
    assert.deepEqual(f.loads, [home])
    f.remove(2)
    await f.place(3)
    pending.resolve()
    await turn()
    t.mock.timers.tick(120_000)
    await turn()
    assert.deepEqual(f.signals, [['unavailable', f.id, 2], ['ready', f.id, 3]])
    assert.deepEqual(f.loads, [home, home])
    assert.equal(f.views[1].visible, true)
  })
}

test('a second placement keeps an unfinished overview explicitly hidden', async t => {
  const pending = Promise.withResolvers()
  const f = await fixture(t, [{ wait: pending.promise }])
  await f.place(1)
  await f.place(1)
  assert.equal(f.views[0].visible, false)
  assert.deepEqual(f.signals, [])
  pending.resolve()
  await turn()
  assert.equal(f.views[0].visible, true)
  assert.deepEqual(f.signals, [['ready', f.id, 1]])
})

test('completed overview and slow unrelated documents remain untouched', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const pending = Promise.withResolvers()
  const f = await fixture(t, [{ wait: pending.promise }])
  const other = await fixture(t, [{ wait: pending.promise }], 'products/business-main')
  await f.place(1)
  await other.place(1)
  t.mock.timers.tick(59_999)
  pending.resolve()
  await turn()
  f.views[0].webContents.commit(products, 422)
  const slow = await fixture(t, [{ wait: new Promise(() => {}) }], 'products/business-main')
  await slow.place(1)
  t.mock.timers.tick(120_000)
  await turn()
  for (const item of [f, other]) {
    assert.deepEqual(item.signals, [['ready', item.id, 1]])
    assert.equal(item.views[0].webContents.isDestroyed(), false)
    assert.equal(item.views[0].visible, true)
  }
  assert.equal(f.views[0].webContents.getURL(), products)
  assert.deepEqual(slow.signals, [])
  assert.equal(slow.views[0].webContents.isDestroyed(), false)
})

test('discarding or closing a loading overview leaves no delayed failure', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const pending = Promise.withResolvers()
  const f = await fixture(t, [{ wait: pending.promise }, {}])
  const other = await fixture(t, [{ wait: pending.promise }])
  await f.place(1)
  await other.place(1)
  f.remove(1)
  await f.place(2)
  other.win.destroy()
  t.mock.timers.tick(120_000)
  pending.resolve()
  await turn()
  assert.deepEqual(f.signals, [['ready', f.id, 2]])
  assert.deepEqual(other.signals, [])
  assert.equal(f.views[1].visible, true)
})

for (const failure of [{ code: 503 }, { final: products }]) {
  test('failed initial workflow canvas stays hidden until explicit retry ' + JSON.stringify(failure), async t => {
    const f = await fixture(t, [failure, {}], workflow)
    await f.place(1)
    assert.deepEqual(f.signals, [['unavailable', workflow, 1]])
    assert.equal(f.views[0].visible, false)
    assert.equal(f.views[0].webContents.isDestroyed(), true)
    assert.deepEqual(f.loads, [canvas])
    await f.place(2)
    assert.equal(f.views[1].visible, true)
    assert.deepEqual(f.loads, [canvas, canvas])
    // Later commits are not initial loads.
    f.views[1].webContents.commit(canvas, 422)
    await turn()
    assert.equal(f.views[1].webContents.isDestroyed(), false)
    assert.deepEqual(f.signals, [['unavailable', workflow, 1], ['ready', workflow, 2]])
  })
}

test('stalled workflow canvas expires once without closing its replacement', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const pending = Promise.withResolvers()
  const f = await fixture(t, [{ wait: pending.promise }, {}], workflow)
  await f.place(1)
  const first = f.views[0].webContents
  first.mainFrame.url = canvas
  first.emit('did-navigate', {}, canvas, 200, '')
  first.emit('dom-ready')
  t.mock.timers.tick(59_999)
  await f.place(2)
  assert.deepEqual(f.signals, [])
  assert.equal(f.views[0].visible, false)
  t.mock.timers.tick(1)
  await turn()
  assert.deepEqual(f.signals, [['unavailable', workflow, 2]])
  assert.deepEqual(f.loads, [canvas])
  assert.equal(first.isDestroyed(), true)
  await f.place(3)
  pending.resolve()
  await turn()
  t.mock.timers.tick(120_000)
  await turn()
  assert.deepEqual(f.signals, [['unavailable', workflow, 2], ['ready', workflow, 3]])
  assert.deepEqual(f.loads, [canvas, canvas])
  assert.equal(f.views[1].visible, true)
  assert.equal(f.views[1].webContents.isDestroyed(), false)
})

test('a cold workflow waits for a usable rectangle without spending a policy read or its deadline', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const f = await fixture(t, [{}], workflow)
  await f.place(1, null)
  await f.place(1, [2, 12, 2, 600])
  t.mock.timers.tick(61_000)
  assert.deepEqual(f.loads, [])
  assert.equal(f.reads(), 1)
  assert.deepEqual(f.signals, [])
  await f.place(1, [10, 20, 790, 560])
  assert.deepEqual(f.views[0].initialBounds, { x: 10, y: 20, width: 780, height: 540 })
  assert.deepEqual(f.loads, [canvas])
  assert.equal(f.reads(), 2)
  assert.deepEqual(f.signals, [['ready', workflow, 1]])
})

test('a successful cold workflow prepares frames behind the shell status without exposing an unfinished guest', async t => {
  const finish = Promise.withResolvers()
  const f = await fixture(t, [{ finish: finish.promise }], workflow)
  await f.place(1)
  const view = f.views[0]
  assert.equal(view.visible, false)
  assert.equal(view.webContents.backgroundThrottling, false)
  assert.deepEqual(f.signals, [])
  await f.place(1, null)
  assert.equal(view.webContents.backgroundThrottling, true)
  await f.place(1, [20, 30, 720, 510])
  assert.equal(view.webContents.backgroundThrottling, false)
  assert.deepEqual(view.bounds, { x: 20, y: 30, width: 700, height: 480 })
  assert.equal(view.visible, false)
  assert.deepEqual(f.signals, [])
  finish.resolve()
  await turn()
  assert.equal(view.visible, true)
  assert.deepEqual(f.signals, [['ready', workflow, 1]])
  assert.deepEqual(f.loads, [canvas])
  assert.equal(f.reads(), 2)
})

test('a denied cold workflow stays unmounted; a rejected commit never requests foreground frames', async t => {
  const denied = await fixture(t, [{ deny: true }], workflow)
  await denied.place(1, null)
  await denied.place(1)
  assert.deepEqual(denied.loads, [])
  assert.equal(denied.views.length, 0)
  const finish = Promise.withResolvers()
  const f = await fixture(t, [{ code: 503, finish: finish.promise }], workflow)
  await f.place(1)
  assert.notEqual(f.views[0].webContents.backgroundThrottling, false)
  assert.equal(f.views[0].visible, false)
  finish.resolve()
  await turn()
  assert.deepEqual(f.signals, [['unavailable', workflow, 1]])
})

test('foreground preparation follows the active scene, parent and access pause; disposal cancels delivery', async t => {
  const finish = Promise.withResolvers()
  const outage = {}
  const f = await fixture(t, [{ finish: finish.promise }, outage], workflow)
  const shell = f.win.webContents
  const activate = scene => shell.ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: shell.mainFrame }, scene)
  await f.place(1)
  const view = f.views[0]
  const check = expected => {
    assert.equal(view.webContents.backgroundThrottling, expected)
    assert.equal(view.visible, false)
    assert.deepEqual(f.signals, [])
  }
  check(false)
  f.win.isVisible = () => false
  f.win.emit('hide')
  check(true)
  f.win.isVisible = () => true
  f.win.emit('show')
  check(false)
  f.win.isMinimized = () => true
  f.win.emit('minimize')
  check(true)
  f.win.isMinimized = () => false
  f.win.emit('restore')
  check(false)
  activate('center')
  check(true)
  activate('agent-center')
  check(true)
  await f.place(1)
  check(false)
  outage.pause = true
  assert.equal(await f.win.recheckBeforeRestore(), false)
  check(true)
  f.win.emit('focus')
  check(true)
  outage.pause = false
  assert.equal(await f.win.recheckBeforeRestore(), true)
  check(false)
  f.remove(1)
  assert.equal(view.webContents.isDestroyed(), true)
  finish.resolve()
  await turn()
  assert.deepEqual(f.signals, [])
  assert.deepEqual(f.loads, [canvas])
})

test('an overlay during the authorization wait preserves size but cannot start foreground frames', async t => {
  const pending = Promise.withResolvers()
  const finish = Promise.withResolvers()
  const f = await fixture(t, [{ policy: pending.promise, finish: finish.promise }], workflow)
  await f.place(1)
  await f.place(1, null)
  assert.deepEqual(f.loads, [])
  pending.resolve()
  await turn()
  const view = f.views[0]
  assert.deepEqual(view.initialBounds, { x: 0, y: 0, width: 780, height: 540 })
  assert.notEqual(view.webContents.backgroundThrottling, false)
  finish.resolve()
  await turn()
  assert.equal(view.visible, false)
  assert.deepEqual(f.signals, [])
  await f.place(1)
  assert.deepEqual(f.signals, [['ready', workflow, 1]])
  assert.deepEqual(f.loads, [canvas])
  assert.equal(f.reads(), 2)
})

test('a scene switch invalidates the cold canvas rectangle even before remove arrives', async t => {
  const finish = Promise.withResolvers()
  const f = await fixture(t, [{ finish: finish.promise }], workflow)
  const shell = f.win.webContents
  const activate = scene => shell.ipc.emit('enterprise-dsh:active-local-scene', { senderFrame: shell.mainFrame }, scene)
  await f.place(1)
  activate('center')
  finish.resolve()
  await turn()
  assert.equal(f.views[0].visible, false)
  assert.deepEqual(f.signals, [])
  assert.equal(f.views[0].webContents.backgroundThrottling, true)
  activate('agent-center')
  assert.deepEqual(f.signals, [])
  await f.place(2)
  assert.deepEqual(f.signals, [['ready', workflow, 2]])
  assert.deepEqual(f.loads, [canvas])
})
