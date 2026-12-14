'use strict'

// The application process owns this object. Only primary windows opt in,
// never hidden browser-session hosts, setup helpers or modal dialogs.
async function createDesktopTray({ app, Tray, Menu, dialog }, { title, stop, busy }) {
  let icon
  try {
    const image = await app.getFileIcon(process.execPath, { size: 'small' })
    if (image.isEmpty()) return null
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
  function watch(win, enabled = () => true) {
    const activate = () => { if (enabled()) active = win }
    function hide(event) {
      if (quitting || icon.isDestroyed() || !enabled() || win.enterpriseWorkbenchCloseReason) return
      event.preventDefault()
      active = win
      win.hide()
      if (!notified && typeof icon.displayBalloon === 'function') {
        notified = true
        try {
          icon.displayBalloon({ title, content: '已收至系统托盘。双击图标恢复，右键可彻底退出。', noSound: true })
        } catch { /* Windows notifications may be disabled. */ }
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
  async function exit() {
    if (closing || quitting) return
    if (busy?.()) {
      dialog.showErrorBox(title, '正在执行启动、登录或维护操作，请等操作结束再退出。')
      return
    }
    closing = true
    try {
      if (stop) {
        icon.setToolTip(title + ' · 正在停止本机服务')
        const result = await stop()
        if (!result?.ok || (result.installed !== false &&
            (result.running !== false || result.database_running !== false))) {
          throw new Error('Shutdown not confirmed')
        }
      }
      quitting = true
      app.quit()
    } catch {
      quitting = false
      if (!icon.isDestroyed()) icon.setToolTip(title)
      dialog.showErrorBox(title, '未能确认本机服务已停止，已保留托盘入口。请检查服务状态后重试。')
    } finally { closing = false }
  }
  try {
    icon.setContextMenu(Menu.buildFromTemplate([
      { label: title, enabled: false },
      { label: '打开窗口', click: restore },
      { type: 'separator' },
      { label: stop ? '彻底退出（同时停止本机服务）' : '彻底退出', click: exit },
    ]))
    icon.on('double-click', restore)
    icon.on('balloon-click', restore)
    app.on('second-instance', restore)
    app.on('before-quit', () => { quitting = true })
    app.once('will-quit', () => {
      app.removeListener('second-instance', restore)
      if (!icon.isDestroyed()) icon.destroy()
    })
    return { watch, isQuitting: () => quitting || closing }
  } catch {
    icon.destroy()
    return null
  }
}

module.exports = { createDesktopTray }
