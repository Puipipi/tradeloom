'use strict'
const assert = require('node:assert/strict')
const { test } = require('node:test')
const { EventEmitter } = require('node:events')
const { createDesktopTray, requestDesktopQuit, isDesktopQuitting } = require('../enterprise-dsh/desktop-tray.cjs')

async function fixture(options = {}) {
  const app = new EventEmitter()
  let icon, quit = 0
  app.getFileIcon = async () => ({ isEmpty: () => false })
  app.quit = () => { quit++; app.emit('before-quit'); app.emit('will-quit') }
  const errors = []
  class Tray extends EventEmitter {
    constructor() { super(); icon = this }
    setToolTip(t) { this.tip = t }
    setContextMenu(items) { this.items = items }
    isDestroyed() { return !!this.dead }
    destroy() { this.dead = true }
  }
  const tray = await createDesktopTray({ Tray, app, Menu: { buildFromTemplate: t => t },
    dialog: { showErrorBox: (...args) => errors.push(args) } }, { title: 'Test', ...options })
  const window = () => {
    const w = new EventEmitter()
    w.visible = true
    w.isVisible = () => w.visible
    w.isDestroyed = () => Boolean(w.dead)
    w.isMinimized = () => false
    w.hide = () => { w.visible = false }
    w.show = () => { w.visible = true; w.emit('show') }
    w.focus = () => { w.focused = true }
    w.close = () => {
      let blocked = false
      w.emit('close', { preventDefault() { blocked = true } })
      if (!blocked) { w.dead = true; w.emit('closed') }
    }
    return w
  }
  return { app, icon, tray, window, errors, quitCount: () => quit, exit: () => icon.items.at(-1).click() }
}

test('main window hides, double click and second launch restore; secondary window closes normally', async () => {
  const { app, icon, tray, window, exit, quitCount } = await fixture()
  const w = window()
  const detach = tray.watch(w)
  w.close()
  assert.ok(!w.visible && !w.dead && !quitCount())
  icon.emit('double-click')
  assert.ok(w.visible && w.focused)
  w.close()
  app.emit('second-instance')
  assert.ok(w.visible)
  const dialog = window()
  tray.watch(dialog, () => false)
  dialog.close()
  assert.ok(dialog.dead)
  detach()
  w.close()
  assert.ok(w.dead)
  await exit()
  assert.equal(quitCount(), 1)
  assert.ok(icon.dead)
})

test('only an authorized current window may be restored', async () => {
  const { icon, tray, window, errors } = await fixture()
  const w = window()
  w.recheckBeforeRestore = async () => false
  tray.watch(w)
  w.close()
  await icon.items[1].click()
  assert.ok(!w.visible && errors.length === 1)
  let allow
  w.recheckBeforeRestore = () => new Promise(resolve => { allow = resolve })
  const restoring = icon.items[1].click()
  const next = window()
  tray.watch(next)
  allow(true)
  await restoring
  assert.ok(!w.visible)
  next.enterpriseWorkbenchCloseReason = 'authorization-changed'
  next.close()
  assert.ok(next.dead)
})

test('exit waits for confirmed stop, rejects busy or failed stops, coalesces repeats', async () => {
  let busy = true, finish, calls = 0
  const { exit, tray, window, quitCount, icon } = await fixture({
    busy: () => busy,
    stop: () => { calls++; return new Promise(resolve => { finish = resolve }) },
  })
  const w = window()
  tray.watch(w)
  await exit()
  assert.equal(calls, 0)
  busy = false
  let job = exit()
  await exit()
  assert.equal(calls, 1)
  finish({ ok: true, running: false, database_running: true })
  await job
  assert.ok(!icon.dead && !quitCount())
  job = exit()
  finish({ ok: true, running: false, database_running: false })
  await job
  assert.equal(quitCount(), 1)
  w.close()
  assert.ok(w.dead)
})

test('no hidden app when native tray cannot be created', async () => {
  const app = { getFileIcon: async () => ({ isEmpty: () => true }) }
  assert.equal(await createDesktopTray({ app }, { title: 'Test' }), null)
})

test('menu and tray share the stop check and let detached windows close only on confirmed exit', async () => {
  let attempts = 0
  const { app, icon, quitCount } = await fixture({
    stop: async () => ({ ok: true, running: false, database_running: ++attempts === 1 }),
  })
  let allowed = false
  app.on('before-quit', () => { allowed = isDesktopQuitting(app) })
  await requestDesktopQuit(app)
  assert.equal(isDesktopQuitting(app), false)
  assert.equal(icon.tip, 'Test')
  assert.equal(quitCount(), 0)
  await requestDesktopQuit(app)
  assert.equal(attempts, 2)
  assert.equal(allowed, true)
  assert.equal(quitCount(), 1)
})
