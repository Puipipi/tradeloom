const { createHash } = require('node:crypto')

const sites = new Map([
  ['deepseek', { label: 'DeepSeek', url: 'https://chat.deepseek.com/', domain: 'deepseek.com' }],
  ['doubao', { label: '豆包', url: 'https://www.doubao.com/chat/', domain: 'doubao.com' }],
])

function createProviderWindows(BrowserWindow, owner, mode, enterpriseOrigin, policyRevision) {
  const accountScope = createHash('sha256').update(JSON.stringify([mode, enterpriseOrigin, policyRevision])).digest('hex')
  const windows = new Map()
  owner.once('closed', () => {
    for (const window of windows.values()) {
      if (!window.isDestroyed()) window.destroy()
    }
  })

  return {
    has: id => sites.has(id),
    open(id) {
      const site = sites.get(id)
      if (!site || owner.isDestroyed()) return false
      const current = windows.get(id)
      if (current && !current.isDestroyed()) {
        if (current.isMinimized()) current.restore()
        if (!current.isVisible()) current.show()
        current.focus()
        return true
      }

      const window = new BrowserWindow({
        title: `${site.label} 网页 · 织贸助手`,
        width: 1100, height: 780, minWidth: 420, minHeight: 360,
        show: false, autoHideMenuBar: true,
        webPreferences: {
          partition: `persist:tradeloom-enterprise-web-provider-${id}-${accountScope}`,
          sandbox: true, contextIsolation: true, nodeIntegration: false, webSecurity: true,
          webviewTag: false, navigateOnDragDrop: false,
        },
      })
      windows.set(id, window)
      window.once('closed', () => {
        if (windows.get(id) === window) windows.delete(id)
      })
      const contents = window.webContents
      contents.session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false))
      contents.session.setPermissionCheckHandler(() => false)
      contents.setWindowOpenHandler(() => ({ action: 'deny' }))
      function guardNavigation(event, target, _inPlace, isMainFrame) {
        if ((event.isMainFrame ?? isMainFrame) === false) return
        const url = URL.canParse(event.url ?? target) ? new URL(event.url ?? target) : null
        if (!url || url.protocol !== 'https:' || url.username || url.password || url.port
            || url.origin === enterpriseOrigin
            || (url.hostname !== site.domain && !url.hostname.endsWith('.' + site.domain))) event.preventDefault()
      }
      contents.on('will-navigate', guardNavigation)
      contents.on('will-redirect', guardNavigation)
      contents.on('will-attach-webview', event => event.preventDefault())
      window.show()
      window.focus()
      return window.loadURL(site.url).then(() => !window.isDestroyed(), () => {
        if (!window.isDestroyed()) window.destroy()
        return false
      })
    },
  }
}

module.exports = { createProviderWindows }
