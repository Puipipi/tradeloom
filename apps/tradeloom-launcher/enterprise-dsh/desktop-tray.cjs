'use strict'

const path = require('node:path')
const { existsSync } = require('node:fs')
const quitters = new WeakMap()
const exiting = new WeakSet()

// Editions without an active assistant have no host module to drain.
function nativeHosts() {
  return require.cache[require.resolve('./native-host.cjs')]?.exports
}

function requestDesktopQuit(app) {
  const quit = quitters.get(app)
  return quit ? quit() : app.quit()
}

// A window can disappear before its assistant closes the IPC pipe and
// releases its profile. Join the existing bounded stop without forcing exit.
// Only the last window of a trayless application uses this path.
const lastWindowStops = new WeakMap()
async function quitAfterLastWindow(app, BrowserWindow) {
  if (lastWindowStops.has(app)) return
  const hosts = nativeHosts()
  if (!hosts) return app.quit()
  const resume = () => {
    lastWindowStops.delete(app)
    hosts.allowNativeHosts()
  }
  lastWindowStops.set(app, resume)
  app.once('browser-window-created', resume)
  try {
    await hosts.stopNativeHosts()
  } catch {
    // There is no tray to retry from. Preserve a normal, cancellable quit
    // after the existing shutdown deadline, never force the app out.
    console.warn('织贸助手未能确认关闭，将按正常流程退出。')
  }
  // A replacement window owns any later shutdown, even if it closed again.
  if (lastWindowStops.get(app) !== resume) return
  app.removeListener('browser-window-created', resume)
  resume()
  if (!BrowserWindow.getAllWindows().length) app.quit()
}

function isDesktopQuitting(app) { return exiting.has(app) }

// Even probing toast support can register the current executable in Windows.
// A side-by-side session can opt out without changing the installed user's settings.
function systemNotificationsEnabled() {
  return process.env.TRADELOOM_SYSTEM_NOTIFICATIONS !== 'off'
}

// The application process owns this object. Only primary windows opt in,
// never hidden browser-session hosts, setup helpers or modal dialogs.
async function createDesktopTray({ app, Tray, Menu, dialog, Notification }, { title, stop, busy }) {
  let icon
  const file = path.join(__dirname, 'workbench.ico')
  const branded = existsSync(file)
  const setWindowIcon = (_event, win) => { if (!win.isDestroyed()) win.setIcon(file) }
  try {
    const image = branded ? file : await app.getFileIcon(process.execPath, { size: 'small' })
    if (!branded && image.isEmpty()) return null
    icon = new Tray(image)
    icon.setToolTip(title)
  } catch {
    icon?.destroy()
    return null // Without a usable tray, leave the normal close action intact.
  }

  let active = null
  let closing = false
  let quitting = false
  let restoring = false
  let notified = false
  const artwork = path.join(__dirname, 'notification.png')
  const hasArtwork = existsSync(artwork)
  let notice
  function clearNotice() {
    const previous = notice
    notice = undefined
    try { previous?.close() } catch { /* Windows may have dismissed it already. */ }
  }
  function notify(content) {
    // Windows can stretch the small tray bitmap in a balloon. Give the
    // notification its own full resolution artwork instead.
    const showTip = () => {
      if (!icon.isDestroyed()) icon.setToolTip(title + ' · ' + content)
    }
    try {
      if (!hasArtwork || !systemNotificationsEnabled() || !Notification?.isSupported?.()) return showTip()
      clearNotice()
      const next = new Notification({ title, body: content, icon: artwork, silent: true })
      notice = next
      next.once('click', () => { if (notice === next) void restore() })
      next.once('failed', () => { if (notice === next) showTip() })
      next.show()
    } catch { showTip() }
  }
  function watch(win, enabled = () => true) {
    const activate = () => {
      if (!enabled()) return
      active = win
      if (!closing && !quitting && !icon.isDestroyed()) {
        clearNotice()
        icon.setToolTip(title)
      }
    }
    function hide(event) {
      if (quitting || icon.isDestroyed() || !enabled() || win.enterpriseWorkbenchCloseReason) return
      event.preventDefault()
      active = win
      win.hide()
      if (!notified) {
        notified = true
        notify('已收至系统托盘。双击图标恢复，右键可彻底退出。')
      }
    }
    function detach() {
      if (active === win) active = null
      win.removeListener('show', activate)
      win.removeListener('close', hide)
      win.removeListener('closed', detach)
    }
    win.on('show', activate)
    win.on('close', hide)
    win.once('closed', detach)
    if (win.isVisible()) activate()
    return detach
  }
  async function restore() {
    if (closing || quitting || restoring) return
    const win = active
    if (!win || win.isDestroyed()) return
    restoring = true
    try {
      if (!win.isVisible() && win.recheckBeforeRestore && !await win.recheckBeforeRestore()) {
        if (active === win && !win.isDestroyed()) {
          dialog.showErrorBox(title, '暂时无法确认当前账号权限，请检查连接后再试。')
        }
        return
      }
      if (closing || quitting || active !== win || win.isDestroyed()) return
      if (win.isMinimized()) win.restore()
      win.show()
      win.focus()
    } catch {
      if (!quitting && active === win) dialog.showErrorBox(title, '窗口暂时无法恢复，请稍后重试。')
    } finally { restoring = false }
  }
  const exitLabel = stop ? '彻底退出（同时停止本机服务）' : '彻底退出'
  let exitItem
  function progress(label) {
    if (icon.isDestroyed()) return
    icon.setToolTip(label ? title + ' · ' + label : title)
    if (exitItem) {
      exitItem.enabled = !label
      exitItem.label = label || exitLabel
    }
  }
  let watchdog
  function markQuitting() {
    quitting = true
    exiting.add(app)
    if (watchdog !== undefined) return
    // Both window close and will-quit can be cancelled. Keep the tray usable
    // until the final quit event, including direct application quit requests.
    watchdog = setTimeout(() => {
      if (!icon.isDestroyed() && quitting) resetExit('有窗口阻止了退出。请打开窗口确认未保存的内容，再重试退出。')
    }, 8000)
    watchdog.unref?.()
  }
  function resetExit(reason) {
    clearTimeout(watchdog)
    watchdog = undefined
    quitting = false
    clearNotice()
    exiting.delete(app)
    nativeHosts()?.allowNativeHosts()
    progress('')
    dialog.showErrorBox(title, reason)
  }
  async function exit() {
    if (closing || quitting) return
    if (busy?.()) {
      dialog.showErrorBox(title, '正在执行启动、登录或维护操作，请等操作结束再退出。')
      return
    }
    closing = true
    let reason = '未能确认本机服务已停止，已保留托盘入口。请检查服务状态后重试。'
    try {
      if (stop) {
        progress('正在停止本机服务，请稍候…')
        notify('正在关闭本机服务和数据库，完成后将自动退出。')
        const result = await stop()
        if (result?.ok !== true || result.running === true || result.database_running === true || (result.installed !== false &&
            (result.running !== false || result.database_running !== false))) {
          if (result?.running || result?.database_running) {
            reason = (result.running ? '网页服务' : '数据库') + '仍在运行，已保留托盘入口。请等待片刻再重试。'
          }
          throw new Error('Shutdown not confirmed')
        }
      }
      progress('正在关闭助手…')
      reason = '助手尚未关闭，已保留托盘入口。请稍后重试。'
      await nativeHosts()?.stopNativeHosts()
      markQuitting()
      app.quit()
    } catch {
      resetExit(reason)
    } finally { closing = false }
  }
  try {
    const menu = Menu.buildFromTemplate([
      { label: title, enabled: false },
      { label: '打开窗口', click: restore },
      { type: 'separator' },
      { id:'tray-exit', label:exitLabel, click:exit },
    ])
    exitItem = menu.getMenuItemById?.('tray-exit')
    icon.setContextMenu(menu)
    icon.on('double-click', restore)
    app.on('second-instance', restore)
    if (branded) app.on('browser-window-created', setWindowIcon)
    quitters.set(app, exit)
    app.on('before-quit', markQuitting)
    app.once('quit', () => {
      clearTimeout(watchdog)
      app.removeListener('before-quit', markQuitting)
      clearNotice()
      quitters.delete(app)
      app.removeListener('browser-window-created', setWindowIcon)
      app.removeListener('second-instance', restore)
      if (!icon.isDestroyed()) icon.destroy()
    })
    return { watch, isQuitting: () => quitting || closing }
  } catch {
    icon.destroy()
    return null
  }
}

module.exports = { quitAfterLastWindow, createDesktopTray, requestDesktopQuit, isDesktopQuitting, systemNotificationsEnabled }
