'use strict'
const assert = require('node:assert/strict')
const { test } = require('node:test')
const { EventEmitter } = require('node:events')
const { createDesktopTray, requestDesktopQuit, isDesktopQuitting } = require('../enterprise-dsh/desktop-tray.cjs')

async function fixture(options = {}, Notification, create = createDesktopTray) {
  const app = new EventEmitter()
  let icon, quit = 0
  app.getFileIcon = async () => ({ isEmpty: () => false })
  app.quit = () => { quit++; app.emit('before-quit'); app.emit('will-quit'); app.emit('quit') }
  const errors = []
  class Tray extends EventEmitter {
    constructor() { super(); icon = this }
    setToolTip(t) { this.tip = t }
    setContextMenu(items) { this.items = items }
    isDestroyed() { return !!this.dead }
    destroy() { this.dead = true }
  }
  const tray = await create({ Tray, app, Notification, Menu: { buildFromTemplate: t => t },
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
  assert.match(icon.tip, /已收至系统托盘/)
  icon.emit('double-click')
  assert.ok(w.visible && w.focused)
  assert.equal(icon.tip, 'Test')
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

test('tray-only mode avoids Windows notification registration on hide and shutdown', async t => {
  // Artwork is normally added by the Windows stager.
  const fs = require('node:fs')
  const exists = fs.existsSync
  t.mock.method(fs, 'existsSync', name => String(name).endsWith('notification.png') || exists(name))
  const file = require.resolve('../enterprise-dsh/desktop-tray.cjs')
  const savedModule = require.cache[file]
  const original = process.env.TRADELOOM_SYSTEM_NOTIFICATIONS
  t.after(() => {
    require.cache[file] = savedModule
    if (original === undefined) delete process.env.TRADELOOM_SYSTEM_NOTIFICATIONS
    else process.env.TRADELOOM_SYSTEM_NOTIFICATIONS = original
  })
  delete require.cache[file]
  const trayModule = require(file)
  let probes = 0
  class Notification {
    static isSupported() { probes++; return false }
  }
  for (const mode of ['off', 'default']) {
    if (mode === 'off') process.env.TRADELOOM_SYSTEM_NOTIFICATIONS = mode
    else delete process.env.TRADELOOM_SYSTEM_NOTIFICATIONS
    const { window, tray, icon, exit, quitCount } = await fixture({
      stop: async () => ({ ok: true, running: false, database_running: false }),
    }, Notification, trayModule.createDesktopTray)
    const w = window()
    tray.watch(w)
    w.close()
    assert.match(icon.tip, /已收至系统托盘/)
    await exit()
    assert.equal(quitCount(), 1)
    assert.equal(probes, mode === 'off' ? 0 : 2)
  }
})

test('only an authorized current window may be restored', async () => {
  const { icon, tray, window, errors } = await fixture()
  const w = window()
  w.recheckBeforeRestore = async () => false
  tray.watch(w)
  w.close()
  await icon.items[1].click()
  assert.ok(!w.visible && errors.length === 1)
  assert.match(icon.tip, /已收至系统托盘/)
  let allow
  w.recheckBeforeRestore = () => new Promise(resolve => { allow = resolve })
  const restoring = icon.items[1].click()
  const next = window()
  tray.watch(next)
  assert.equal(icon.tip, 'Test')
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

test('a cancelled will-quit retains a working tray and allows retry', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const { app, icon, tray, exit, quitCount, errors } = await fixture()
  const finish = app.quit
  app.quit = () => { app.emit('before-quit'); app.emit('will-quit') }
  await exit()
  assert.equal(icon.isDestroyed(), false)
  t.mock.timers.tick(8001)
  assert.equal(tray.isQuitting(), false)
  assert.equal(isDesktopQuitting(app), false)
  assert.equal(errors.length, 1)
  app.quit = finish
  await requestDesktopQuit(app)
  assert.equal(quitCount(), 1)
  assert.equal(icon.isDestroyed(), true)
  t.mock.timers.tick(8001)
  assert.equal(errors.length, 1)
})

test('a cancelled direct quit has the same recovery, with one timer per attempt', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const { app, tray, errors, exit, icon } = await fixture()
  for (let i = 1; i <= 3; i++) {
    app.emit('before-quit')
    app.emit('before-quit')
    t.mock.timers.tick(8001)
    assert.equal(errors.length, i)
    assert.equal(tray.isQuitting(), false)
    assert.equal(app.listenerCount('will-quit'), 0)
  }
  await exit()
  assert.equal(icon.isDestroyed(), true)
})

test('contradictory service status never allows exit while the database runs', async () => {
  const { exit, quitCount, errors } = await fixture({
    stop: async () => ({ ok: true, installed: false, database_running: true }),
  })
  await exit()
  assert.equal(quitCount(), 0)
  assert.match(errors[0][1], /数据库/)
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
